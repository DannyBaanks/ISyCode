"""Durable conversations, separate from the structural resident's technical log."""

from __future__ import annotations

import json
import asyncio
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager, closing
from pathlib import Path

import psutil

from core import compact_receipts, isycompact
from core.agent.diagnostics import agent_failure
from core.agent.providers.base import sanitize_openai_messages
from core.ide_state import project_state
from core.mincmd import PROJECT_BOOTSTRAP, estimate_tokens, scrub_ephemeral_images, translate
from core.resident.store import utc_now


OPENAI_WIRE = "openai"


def wire_family(protocol: str) -> str:
    """Connections with the same message format can continue each other's tool history."""
    return OPENAI_WIRE if protocol in {"openai", "openai-compatible", "nvidia"} else protocol


def _tool_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            found = json.loads(raw)
            return found if isinstance(found, dict) else {"valor": found}
        except ValueError:
            return {"texto": raw[:2000]}
    return {}


def _result_text(raw) -> str:
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, list):
        text = "\n".join(str(part.get("text") or part.get("content") or "") if isinstance(part, dict) else str(part)
                         for part in raw)
    elif raw is None:
        text = ""
    else:
        text = json.dumps(raw, ensure_ascii=False, default=str)
    if len(text) > 12000:
        text = text[:12000] + "\n\n… Resultado recortado en la vista guardada; el wire conserva el original."
    return text


def _tool_view(name, args) -> tuple[str, dict]:
    """The real tool behind a root command, exactly as the live card named it.

    The model calls ``editar(accion="reemplazar", args=…)`` and the wire keeps that;
    the person saw "Editar archivo".
    """
    name, args = str(name or "herramienta"), _tool_args(args)
    try:
        return translate(name, args) or (name, args)
    except ValueError:  # an action that does not exist: show what was asked
        return name, args


def _fill_result(made: dict, raw) -> None:
    """Unpack the envelope the model receives: the card shows the output, not its JSON."""
    found = raw
    if isinstance(raw, str) and raw.startswith("{"):
        try:
            found = json.loads(raw)
        except ValueError:
            pass  # shortened by the context budget: shown as it was kept
    if isinstance(found, dict) and isinstance(found.get("success"), bool) and "stdout" in found:
        made.update(result=_result_text(found["stdout"]), stderr=_result_text(found.get("stderr")),
                    success=found["success"], error_code=str(found.get("error_code") or ""),
                    returncode=found.get("returncode"),
                    evidence=found["evidence"] if isinstance(found.get("evidence"), dict) else {})
        return
    made["result"] = _result_text(raw)


def replay_segments(wire, events) -> list[dict]:
    """One turn as the user saw it live: text and tool cards in their real order.

    The wire includes prior turns. A steer or a tool result within this turn
    is not a new prompt. Tool events add success, error code and
    duration, and cover calls whose wire was lost to a provider change: those
    cards say their arguments were not kept instead of pretending there were
    no tools. This is a view; nothing here feeds back into the model history.
    """
    messages = [m for m in (wire or []) if isinstance(m, dict)]
    steers = [payload.get("text") for event in (events or [])
              if (payload := event.get("payload") or event).get("type") == "user_steer"]
    start = 0
    steer_indices = set()
    for i in reversed(range(len(messages))):
        message = messages[i]
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list) and content and all(
                isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
            continue
        if steers and content == steers[-1]:
            steers.pop()
            steer_indices.add(i)
            continue
        start = i + 1
        break
    finished, started = {}, {}
    for event in events or []:
        payload = event.get("payload") or event
        if payload.get("type") == "tool_started":
            started[payload.get("call_id", "")] = event.get("created", "")
        elif payload.get("type") == "tool_finished":
            finished[payload.get("call_id", "")] = (payload, event.get("created", ""))
    segments, cards = [], {}

    def card(call_id, name, args):
        name, args = _tool_view(name, args)
        made = {"kind": "tool", "call_id": str(call_id or ""), "name": name,
                "arguments": args, "result": "", "stderr": "", "success": None,
                "error_code": "", "returncode": None, "evidence": {}, "duration": None, "kept": True}
        segments.append(made)
        if made["call_id"]:
            cards[made["call_id"]] = made
        return made

    for i, message in enumerate(messages[start:], start):
        if i in steer_indices:
            segments.append({"kind": "steer", "text": message["content"]})
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "assistant":
            if isinstance(content, str) and content.strip():
                segments.append({"kind": "text", "text": content})
            for call in message.get("tool_calls") or []:
                if isinstance(call, dict):
                    fn = call.get("function") or {}
                    card(call.get("id"), fn.get("name") or call.get("name"), fn.get("arguments") or call.get("arguments"))
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "text" and str(part.get("text") or "").strip():
                        segments.append({"kind": "text", "text": part["text"]})
                    elif part.get("type") == "tool_use":
                        card(part.get("id"), part.get("name"), part.get("input"))
        elif role == "tool":
            made = cards.get(str(message.get("tool_call_id") or ""))
            if made is not None:
                _fill_result(made, content)
        elif role == "user" and isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "tool_result":
                    made = cards.get(str(part.get("tool_use_id") or ""))
                    if made is not None:
                        _fill_result(made, part.get("content"))
                        if part.get("is_error"):
                            made["success"] = False
        parts = message.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                call = part.get("functionCall") or part.get("function_call")
                if isinstance(call, dict):
                    card(call.get("id") or call.get("name"), call.get("name"), call.get("args") or call.get("arguments"))
                answer = part.get("functionResponse") or part.get("function_response")
                if isinstance(answer, dict):
                    made = cards.get(str(answer.get("id") or answer.get("name") or ""))
                    if made is not None:
                        _fill_result(made, answer.get("response"))
    for call_id, (payload, ended) in finished.items():
        made = cards.get(str(call_id))
        if made is None and call_id == PROJECT_BOOTSTRAP:
            continue  # the IDE's own reading, never a step of the agent
        if made is None:
            made = card(call_id, payload.get("tool"), {})
            made["kept"] = False
            made["result"] = "Los argumentos y el resultado de esta llamada no quedaron guardados; " \
                             "solo su nombre y su estado."
        made["success"] = bool(payload.get("success"))
        made["error_code"] = str(payload.get("error_code") or "")
        began = started.get(call_id, "")
        if began and ended:
            try:
                from datetime import datetime
                delta = (datetime.fromisoformat(ended.replace("Z", "+00:00"))
                         - datetime.fromisoformat(began.replace("Z", "+00:00"))).total_seconds()
                made["duration"] = max(0.0, delta)
            except ValueError:
                pass
    return segments


class ConversationStore:
    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).resolve()
        self.path = project_state(self.workspace) / "conversations.sqlite3"

    @contextmanager
    def _connection(self, *, readonly=False):
        if self.path.is_symlink() or self.path.parent.resolve() != self.workspace / ".isycode-ide":
            raise ValueError("El historial no puede atravesar enlaces simbólicos.")
        if readonly:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                db.row_factory = sqlite3.Row
                yield db
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000;")
            db.execute("PRAGMA journal_mode=WAL;")
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL,
                    updated TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
                    protocol TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
                    pr_number INTEGER, pr_state TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL
                    REFERENCES sessions(id), role TEXT NOT NULL, content TEXT NOT NULL,
                    turn TEXT NOT NULL DEFAULT '', created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),
                    status TEXT NOT NULL, pid INTEGER NOT NULL, process_start TEXT NOT NULL,
                    provider TEXT NOT NULL, model TEXT NOT NULL, created TEXT NOT NULL,
                    updated TEXT NOT NULL, protocol TEXT NOT NULL, wire TEXT NOT NULL DEFAULT '[]'
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_running_turn
                    ON turns(session) WHERE status='running';
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    session TEXT NOT NULL REFERENCES sessions(id),
                    turn TEXT NOT NULL REFERENCES turns(id),
                    kind TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL
                );
            """)
            turn_cols = {row[1] for row in db.execute("PRAGMA table_info(turns)")}
            if "through_seq" not in turn_cols:
                # A compaction turn carries the folded wire and no messages of
                # its own: through_seq is the last message it already covers,
                # so wire_history does not re-append the whole transcript.
                db.execute("ALTER TABLE turns ADD COLUMN through_seq INTEGER NOT NULL DEFAULT 0")
            cols = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            for name, decl in (("branch", "TEXT NOT NULL DEFAULT ''"),
                               ("pr_number", "INTEGER"),
                               ("pr_state", "TEXT NOT NULL DEFAULT ''")):
                if name not in cols:
                    db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {decl}")
            os.chmod(self.path, 0o600)
            yield db

    @staticmethod
    def _process_start(pid: int) -> str:
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            # Keep existing Linux start ticks comparable across upgrades.
            try:
                return f"epoch:{psutil.Process(pid).create_time()}"
            except (psutil.Error, OSError):
                return ""

    def _still_running(self, turn) -> bool:
        """Recover only a confirmed exit or PID reuse, never a failed lookup."""
        pid, saved = turn["pid"], turn["process_start"]
        if pid == os.getpid():
            # An owner in this process cannot be dead unless this PID was reused.
            exists = True
        else:
            exists = psutil.pid_exists(pid)
        if not exists:
            return False
        current = self._process_start(pid)
        if not saved or not current or saved.startswith("epoch:") != current.startswith("epoch:"):
            return True
        return saved == current

    def create(self, title="Nueva conversación", provider="", model="", protocol="", branch="", pr_number=None, pr_state="") -> str:
        identifier, now = uuid.uuid4().hex, utc_now()
        with self._connection() as db:
            db.execute("INSERT INTO sessions(id,title,created,updated,provider,model,protocol,branch,pr_number,pr_state) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (identifier, title[:160], now, now, provider, model, protocol, branch, pr_number, pr_state))
        return identifier

    def list(self, *, creation_order: bool = False) -> list[dict]:
        if not self.path.exists():
            return []
        with self._connection() as db:
            # Several chats can share a timestamp. Insertion breaks ties in the
            # sidebar, while startup and other callers still resume by activity.
            order = "created, rowid" if creation_order else "updated DESC"
            return [dict(row) for row in db.execute("SELECT * FROM sessions ORDER BY " + order)]

    def gus_session(self, provider="", model="") -> str:
        """Una identidad por proyecto, independiente del título editable."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS gus_home (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE
            )""")
            current = db.execute("SELECT session FROM gus_home").fetchone()
            if current:
                return current[0]
            # Adoptar la sesión histórica antes de crear una nueva.
            legacy = db.execute("SELECT id FROM sessions WHERE title='GUS' ORDER BY created, rowid LIMIT 1").fetchone()
            if legacy:
                session = legacy[0]
            else:
                session, now = uuid.uuid4().hex, utc_now()
                db.execute("INSERT INTO sessions(id,title,created,updated,provider,model) VALUES (?,?,?,?,?,?)",
                           (session, "GUS", now, now, provider, model))
            db.execute("INSERT INTO gus_home VALUES (1, ?)", (session,))
            return session

    def rename(self, session: str, title: str) -> str:
        """Rename one conversation in this store; nothing outside it moves."""
        clean = " ".join(str(title or "").split())[:160]
        if not clean:
            raise ValueError("El título no puede quedar vacío.")
        with self._connection() as db:
            cursor = db.execute("UPDATE sessions SET title=?,updated=? WHERE id=?",
                                (clean, utc_now(), session))
            if cursor.rowcount != 1:
                raise ValueError("La conversación no existe.")
        return clean

    def delete(self, session: str) -> None:
        """Delete one conversation from this store only.

        Fail-closed: a session with a turn still running (confirmed alive,
        same check as turn_status) is refused, never orphaned. Rows go in
        one transaction. The only other files touched are the plain-text copies
        that compaction made of this same conversation.
        """
        with self._connection() as db:
            if not db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone():
                raise ValueError("La conversación no existe.")
            running = db.execute(
                "SELECT status,pid,process_start FROM turns WHERE session=? AND status='running'",
                (session,)).fetchall()
            if any(self._still_running(row) for row in running):
                raise ValueError("La conversación tiene un turno corriendo; espera a que termine o cancélalo antes de eliminarla.")
            db.execute("DELETE FROM events WHERE session=?", (session,))
            db.execute("DELETE FROM messages WHERE session=?", (session,))
            db.execute("DELETE FROM turns WHERE session=?", (session,))
            db.execute("DELETE FROM sessions WHERE id=?", (session,))
        copies = self.path.parent / "isycompact"
        if copies.is_dir() and not copies.is_symlink():
            for number in ("", *(f"-{index}" for index in range(2, 100))):
                (copies / f"{session}{number}.txt").unlink(missing_ok=True)

    def fork(self, session: str, count: int | None = None, title: str | None = None) -> str:
        """Copy the first ``count`` messages of ``session`` into a new conversation.

        The source is never modified: retrying or branching from a message
        leaves the original history intact. Events and wire blocks are not
        copied; the fork rebuilds its history from the copied messages.
        """
        with self._connection() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=?", (session,)).fetchone()
            if not row:
                raise ValueError("La conversación no existe.")
            messages = db.execute(
                "SELECT role,content FROM messages WHERE session=? ORDER BY seq", (session,)
            ).fetchall()
            if count is not None:
                if count < 0:
                    raise ValueError("Cantidad de mensajes inválida.")
                messages = messages[:count]
            identifier, now = uuid.uuid4().hex, utc_now()
            db.execute("INSERT INTO sessions(id,title,created,updated,provider,model,protocol,branch,pr_number,pr_state) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (identifier, (title or row["title"])[:160], now, now,
                        row["provider"], row["model"], row["protocol"],
                        row["branch"] if "branch" in row.keys() else "",
                        row["pr_number"] if "pr_number" in row.keys() else None,
                        row["pr_state"] if "pr_state" in row.keys() else ""))
            for item in messages:
                db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)",
                           (identifier, item["role"], item["content"], "", now))
        return identifier

    def create_seeded(self, messages: list[dict], title="Nueva conversación",
                      provider="", model="", protocol="") -> str:
        """New conversation seeded with in-memory messages (unsaved chats)."""
        identifier, now = uuid.uuid4().hex, utc_now()
        with self._connection() as db:
            db.execute("INSERT INTO sessions(id,title,created,updated,provider,model,protocol) VALUES (?,?,?,?,?,?,?)",
                       (identifier, title[:160], now, now, provider, model, protocol))
            for item in messages:
                if item.get("role") in ("user", "assistant") and item.get("content"):
                    db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)",
                               (identifier, item["role"], item["content"], "", now))
        return identifier

    def transcript(self, session: str) -> list[dict]:
        with self._connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM messages WHERE session=? ORDER BY seq", (session,))]

    def stamp(self, session: str, without_turn: str = "") -> tuple:
        """Changes when something saved in this conversation does, except the turn that is still running."""
        with self._connection() as db:
            return (tuple(db.execute("SELECT COUNT(*),MAX(seq),SUM(LENGTH(content)) FROM messages WHERE session=? AND "
                                     "(turn!=? OR role='user')", (session, without_turn)).fetchone()),
                    tuple(db.execute("SELECT COUNT(*),MAX(updated) FROM turns WHERE session=? AND id!=?",
                                     (session, without_turn)).fetchone()),
                    tuple(db.execute("SELECT COUNT(*),MAX(seq) FROM events WHERE session=? AND turn!=?",
                                     (session, without_turn)).fetchone()))

    def recent_chat_text(self, session: str) -> list[dict]:
        """Newest first, excluding turn metadata, wire payloads and tool events."""
        with self._connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT seq,role,substr(content,1,64001) AS content FROM messages
                   WHERE session=? AND role IN ('user','assistant') ORDER BY seq DESC LIMIT 80""",
                (session,))]

    def search_transcripts(self, query: str, *, limit: int = 80) -> list[dict]:
        """Search saved user/assistant text; return one best snippet per session."""
        needle = " ".join(str(query or "").split())
        if len(needle) < 2 or not self.path.exists():
            return []
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._connection() as db:
            rows = db.execute(
                """SELECT m.session, m.role, m.content, m.created, s.title
                   FROM messages m JOIN sessions s ON s.id=m.session
                   WHERE m.role IN ('user','assistant')
                     AND m.content LIKE ? ESCAPE '\\' COLLATE NOCASE
                   ORDER BY m.seq DESC LIMIT ?""",
                (f"%{escaped}%", max(1, min(int(limit), 300))),
            ).fetchall()
        hits, seen = [], set()
        folded = needle.casefold()
        for row in rows:
            if row["session"] in seen:
                continue
            seen.add(row["session"])
            content = " ".join(str(row["content"] or "").split())
            at = content.casefold().find(folded)
            start = max(0, at - 56) if at >= 0 else 0
            snippet = content[start:start + 180]
            if start:
                snippet = "…" + snippet
            if start + 180 < len(content):
                snippet += "…"
            hits.append({"session": row["session"], "role": row["role"],
                         "created": row["created"], "title": row["title"],
                         "snippet": snippet})
        return hits


    @staticmethod
    def _clean_wire(history, family=OPENAI_WIRE):
        """History ready to send. Only the OpenAI wire refuses unknown fields: Gemini and
        Ollama need the tool name and the original parts that this would remove."""
        if family == OPENAI_WIRE:
            history = sanitize_openai_messages(history)
        deduped = []
        for message in history:
            if (deduped and message.get("role") == "user"
                    and deduped[-1].get("role") == "user"
                    and deduped[-1].get("content") == message.get("content")):
                continue
            deduped.append(message)
        return deduped

    def wire_history(self, session: str, protocol: str, exclude_turn: str = "") -> list[dict]:
        """What the model already saw, tool results included.

        A turn that failed or was stopped keeps its finished steps: "continúa" goes on from
        them instead of reading and editing everything again. Connections that share a wire
        format share this history, so changing model or provider midway loses nothing."""
        family = wire_family(protocol)
        with self._connection() as db:
            rows = db.execute("SELECT id,wire,protocol,status,through_seq FROM turns WHERE session=? AND id!=? AND status!='running' ORDER BY created DESC,rowid DESC",
                              (session, exclude_turn)).fetchall()
            for row in rows:
                if wire_family(row["protocol"]) != family:
                    if row["status"] == "completed":
                        break  # newer finished work exists that this wire cannot carry
                    continue
                history = json.loads(row["wire"])
                if not history:
                    continue
                last = db.execute("SELECT MAX(seq) FROM messages WHERE turn=?", (row["id"],)).fetchone()[0] or 0
                last = max(last, row["through_seq"] if "through_seq" in row.keys() else 0)
                if row["status"] != "completed" and history[-1].get("role") == "user" and isinstance(history[-1].get("content"), str) \
                        and not history[-1]["content"].startswith("[host]"):
                    # It ended before any tool: its partial text is only in the messages.
                    partial = db.execute("SELECT content FROM messages WHERE turn=? AND role='assistant'", (row["id"],)).fetchone()
                    if partial and partial["content"].strip():
                        history.append({"role": "assistant", "content": partial["content"]})
                history.extend({"role": item["role"], "content": item["content"]}
                               for item in db.execute("SELECT role,content FROM messages WHERE session=? AND seq>? AND (?='' OR turn!=?) AND role IN ('user','assistant') ORDER BY seq", (session, last, exclude_turn, exclude_turn)))
                return self._clean_wire(scrub_ephemeral_images(history), family)
            # A different wire format cannot reuse the old provider's tool blocks.
            return self._clean_wire([{"role": item["role"], "content": item["content"]}
                    for item in db.execute("SELECT role,content FROM messages WHERE session=? AND (?='' OR turn!=?) AND role IN ('user','assistant') ORDER BY seq", (session, exclude_turn, exclude_turn))], family)

    def begin(self, session: str, prompt: str, provider: str, model: str, protocol: str) -> str:
        identifier, now = uuid.uuid4().hex, utc_now()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone():
                raise ValueError("La conversación no existe.")
            active = db.execute("SELECT * FROM turns WHERE session=? AND status='running'", (session,)).fetchone()
            if active:
                if self._still_running(active):
                    raise ValueError("Esta conversación ya tiene un turno activo.")
                db.execute("UPDATE turns SET status='interrupted',updated=? WHERE id=?", (now, active["id"]))
            db.execute("INSERT INTO turns(id,session,status,pid,process_start,provider,model,created,updated,protocol) VALUES(?,?,'running',?,?,?,?,?,?,?)",
                       (identifier, session, os.getpid(), self._process_start(os.getpid()), provider, model, now, now, protocol))
            db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)", (session, "user", prompt, identifier, now))
            db.execute("UPDATE sessions SET title=CASE WHEN title='Nueva conversación' THEN ? ELSE title END,provider=?,model=?,protocol=?,updated=? WHERE id=?",
                       (prompt[:100], provider, model, protocol, now, session))
        return identifier

    def append_response(self, session: str, turn: str, text: str) -> None:
        if not text:
            return
        with self._connection() as db:
            if not db.execute("SELECT id FROM turns WHERE id=? AND session=? AND status='running'", (turn, session)).fetchone():
                raise ValueError("El turno ya terminó.")
            row = db.execute("SELECT seq FROM messages WHERE turn=? AND role='assistant'", (turn,)).fetchone()
            if row:
                db.execute("UPDATE messages SET content=content||? WHERE seq=?", (text, row["seq"]))
            else:
                db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)", (session, "assistant", text, turn, utc_now()))

    def finish(self, turn: str, status: str, wire: list[dict] | None = None) -> None:
        if status not in {"completed", "cancelled", "failed", "interrupted"}:
            raise ValueError("Estado de turno inválido.")
        # Current system context is rebuilt on every turn, never saved as history.
        # Captura efímera: jamás base64 en el wire guardado, ni si el turno
        # se canceló antes de la primera respuesta del provider.
        wire = scrub_ephemeral_images(
            [message for message in (wire or []) if message.get("role") != "system"])
        with self._connection() as db:
            db.execute("UPDATE turns SET status=?,wire=?,updated=? WHERE id=? AND status='running'",
                       (status, json.dumps(wire, ensure_ascii=False), utc_now(), turn))

    def save_compaction(self, session: str, wire: list[dict], protocol: str,
                        payload: dict) -> str:
        """Persist a manual /compact as its own completed turn.

        The original messages and turn wires stay untouched (nothing is
        deleted or rewritten): the new turn's wire is the folded history
        the next turn sends, through_seq marks what it already covers, and
        the compaction event carries the capsule the GUI replays. Refused
        while a turn of this conversation is really running.
        """
        wire = scrub_ephemeral_images(
            [message for message in (wire or []) if message.get("role") != "system"])
        if not wire:
            raise ValueError("La compactación no produjo historial; no se guardó nada.")
        identifier, now = uuid.uuid4().hex, utc_now()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone():
                raise ValueError("La conversación no existe.")
            running = db.execute(
                "SELECT status,pid,process_start FROM turns WHERE session=? AND status='running'",
                (session,)).fetchall()
            if any(self._still_running(row) for row in running):
                raise ValueError("Esta conversación tiene un turno corriendo; espera a que termine o deténlo antes de /compact.")
            through = db.execute(
                "SELECT MAX(seq) FROM messages WHERE session=?", (session,)).fetchone()[0] or 0
            db.execute(
                "INSERT INTO turns(id,session,status,pid,process_start,provider,model,created,updated,protocol,wire,through_seq)"
                " VALUES(?,?,'completed',?,?,?,?,?,?,?,?,?)",
                (identifier, session, os.getpid(), self._process_start(os.getpid()),
                 "isycompact", "determinista (sin IA)", now, now, protocol,
                 json.dumps(wire, ensure_ascii=False), through))
            event = {**payload, "type": "compaction", "through_seq": through}
            db.execute("INSERT INTO events(session,turn,kind,payload,created) VALUES(?,?,?,?,?)",
                       (session, identifier, "compaction",
                        json.dumps(event, ensure_ascii=False), now))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, session))
        return identifier

    def can_resume(self, session: str, turn: str, prompt: str) -> bool:
        """Only resume the actual failed attempt, never a matching old prompt."""
        with self._connection() as db:
            row = db.execute(
                "SELECT id,status FROM turns WHERE session=? ORDER BY created DESC,rowid DESC LIMIT 1",
                (session,)).fetchone()
            if not row or row["id"] != turn or row["status"] not in {"failed", "interrupted", "cancelled"}:
                return False
            first = db.execute(
                "SELECT content FROM messages WHERE session=? AND turn=? AND role='user' ORDER BY seq LIMIT 1",
                (session, turn)).fetchone()
            return bool(first and first["content"] == prompt)

    def turn_status(self, session: str) -> str:
        with self._connection() as db:
            row = db.execute("SELECT status,pid,process_start FROM turns WHERE session=? ORDER BY created DESC LIMIT 1", (session,)).fetchone()
            if not row:
                return "empty"
            if row["status"] == "running" and not self._still_running(row):
                return "interrupted"
            return row["status"]

    def append_event(self, session, turn, event):
        if not isinstance(event, dict) or event.get("type") not in {"tool_started", "tool_finished", "proposal_prepared", "proposal_decided", "command_decided", "provider_reasoning", "agent_failed", "user_attachments", "usage", "user_steer", "gus_task"}:
            raise ValueError("Evento de conversación no válido.")
        payload = json.dumps(event, ensure_ascii=False)
        if len(payload.encode()) > 65536:
            raise ValueError("El evento supera el límite.")
        with self._connection() as db:
            if not db.execute("SELECT id FROM turns WHERE id=? AND session=? AND status='running'", (turn, session)).fetchone():
                raise ValueError("El turno ya terminó.")
            db.execute("INSERT INTO events(session,turn,kind,payload,created) VALUES(?,?,?,?,?)",
                       (session, turn, event["type"], payload, utc_now()))

    def append_steer(self, session, turn, text):
        """A steer applied mid-turn: user message + event, in real order."""
        text = str(text).strip()
        if not text:
            return
        with self._connection() as db:
            if not db.execute("SELECT id FROM turns WHERE id=? AND session=? AND status='running'", (turn, session)).fetchone():
                raise ValueError("El turno ya terminó.")
            now = utc_now()
            db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)",
                       (session, "user", text, turn, now))
            db.execute("INSERT INTO events(session,turn,kind,payload,created) VALUES(?,?,?,?,?)",
                       (session, turn, "user_steer",
                        json.dumps({"type": "user_steer", "text": text}, ensure_ascii=False), now))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, session))

    def queue_message(self, session, text):
        """Steer that arrived after the turn ended: kept for the next turn."""
        text = str(text).strip()
        if not text:
            return
        with self._connection() as db:
            if not db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone():
                raise ValueError("La conversación no existe.")
            now = utc_now()
            db.execute("INSERT INTO messages(session,role,content,turn,created) VALUES(?,?,?,?,?)",
                       (session, "user", text, "", now))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, session))

    def append_diagnostic(self, session, diagnostic):
        """Persist a failure that died before its turn existed.

        Without this the card said 'consulta el diagnóstico' about a
        diagnostic that was never saved anywhere.
        """
        if not isinstance(diagnostic, dict) or diagnostic.get("type") != "agent_failed":
            raise ValueError("Diagnóstico no válido.")
        payload = json.dumps(diagnostic, ensure_ascii=False)
        if len(payload.encode()) > 65536:
            raise ValueError("El evento supera el límite.")
        with self._connection() as db:
            if not db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone():
                raise ValueError("La conversación no existe.")
            # events.turn references turns: a pre-turn failure still gets a
            # minimal failed turn row so its diagnostic is never lost.
            turn_id, now = uuid.uuid4().hex, utc_now()
            db.execute("INSERT INTO turns(id,session,status,pid,process_start,provider,model,created,updated,protocol,wire) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (turn_id, session, "failed", os.getpid(), self._process_start(os.getpid()),
                        "", "", now, now, "", "[]"))
            db.execute("INSERT INTO events(session,turn,kind,payload,created) VALUES(?,?,?,?,?)",
                       (session, turn_id, "agent_failed", payload, now))

    def events(self, session):
        with self._connection() as db:
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in
                    db.execute("SELECT * FROM events WHERE session=? ORDER BY seq", (session,))]

    def turn_wires(self, session) -> dict:
        """Saved wire per turn, for replaying tool cards. Read-only view data."""
        with self._connection() as db:
            wires = {}
            for row in db.execute("SELECT id,wire FROM turns WHERE session=?", (session,)):
                try:
                    wires[row["id"]] = json.loads(row["wire"] or "[]")
                except ValueError:
                    wires[row["id"]] = []
            return wires


class _ResponseBuffer:
    """Streamed text saved in batches instead of one database transaction per fragment.

    The first fragment is written at once and the rest at most ``SECONDS`` later, also when
    the stream goes quiet: if the process dies, only that last instant is missing. Whoever
    writes something else of the turn flushes first, so the saved order stays the real one.
    A write that fails keeps its text for the next attempt.
    """

    SECONDS = 0.25
    CHARS = 8_000

    def __init__(self, store: ConversationStore, session: str, turn: str):
        self._store, self._session, self._turn = store, session, turn
        self._parts: list[str] = []
        self._size = 0
        self._saved_at = float("-inf")
        self._timer: asyncio.TimerHandle | None = None

    def add(self, text: str) -> None:
        self._parts.append(text)
        self._size += len(text)
        wait = self._saved_at + self.SECONDS - time.monotonic()
        if wait <= 0 or self._size >= self.CHARS:
            self.flush()
        elif self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(wait, self._late)

    def _late(self) -> None:
        self._timer = None
        self.flush_quietly()

    def flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._parts:
            self._store.append_response(self._session, self._turn, "".join(self._parts))
            self._parts, self._size = [], 0
            self._saved_at = time.monotonic()

    def flush_quietly(self) -> None:
        try:
            self.flush()
        except Exception:
            pass  # still pending: the next flush retries it and reports the failure


def _capsule_text(messages: list[dict] | None) -> str:
    """The checkpoint summary inside a folded history, tags stripped."""
    for message in messages or []:
        content = message.get("content")
        if isinstance(content, str) and "<conversation-checkpoint>" in content:
            text = content.split("<conversation-checkpoint>", 1)[1]
            text = text.split("</conversation-checkpoint>", 1)[0]
            return text.replace("<summary>", "").replace("</summary>", "").strip()
    return ""


def _with_focus(messages: list[dict], focus: str) -> list[dict]:
    """Keep the person's focus inside the capsule the model reads next."""
    out = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str) and "</conversation-checkpoint>" in content:
            note = ("\n## Foco pedido al compactar (manual, /compact)\n"
                    f"- {focus}\n")
            message = {**message, "content": content.replace(
                "</conversation-checkpoint>", note + "</conversation-checkpoint>", 1)}
        out.append(message)
    return out


class ConversationService:
    """Run one agent turn with durable messages and a cross-process turn lease."""

    def __init__(self, store: ConversationStore):
        self.store = store
        self.turn_id = ""

    @property
    def compact_dir(self) -> Path:
        """Where the full text of the compacted conversations is kept."""
        return self.store.path.parent / "isycompact"

    def _compacted_history(self, session: str, history: list[dict]) -> list[dict]:
        """Fit a long history under the provider ceiling, without a model.

        isycompact (Zig) replaces the older messages with a deterministic
        checkpoint and keeps the full numbered text next to the
        conversation store, so nothing is lost. Any failure returns the
        history untouched; the saved wire then carries the checkpoint
        forward and the next compaction consolidates it.
        """
        try:
            limite = int(os.environ.get("ISYCODE_ISYCOMPACT_LIMITE_CHARS", ""))
        except ValueError:
            limite = 96_000
        if limite <= 0 or len(json.dumps(history, ensure_ascii=False)) <= limite:
            return history
        texto_path = None
        text = isycompact.full_text(history)
        if text:
            texto_path = isycompact.write_full_text(self.compact_dir, session, text)
        compacted = isycompact.compact_history(history, texto_path=texto_path)
        if compacted is None:
            return history
        try:  # accounting never breaks the turn, like usage events
            compact_receipts.append_receipt(
                self.store.workspace, trigger="auto-turno", session=session,
                result="applied", capsule=_capsule_text(compacted),
                checkpoint_file=str(texto_path or ""), checkpoint_text=text or "",
                messages_before=len(history), messages_after=len(compacted),
                tokens_before_est=estimate_tokens(history),
                tokens_after_est=estimate_tokens(compacted))
        except Exception:
            pass
        return compacted

    def compact_now(self, session: str, focus: str = "") -> dict:
        """Manual /compact: fold this conversation now, with a receipt.

        Same mechanism as the auto-compact (isycompact checkpoint + full
        numbered text on disk, no model), scaled to this history instead
        of waiting for the auto ceiling. Fail-closed: disabled/missing
        engine, no checkpoint file, or a result that does not shrink all
        raise ValueError with the reason and leave the saved history
        exactly as it was. The original messages are never deleted; the
        folded wire is what the next turn sends. ``focus`` is kept inside
        the capsule the model reads next turn (the deterministic engine
        does not select by it, and the GUI says so).
        """
        focus = " ".join(str(focus or "").split())[:500]
        row = next((item for item in self.store.list() if item["id"] == session), None)
        if row is None:
            raise ValueError("La conversación no existe; abre una antes de /compact.")
        if self.store.turn_status(session) == "running":
            raise ValueError("Esta conversación tiene un turno corriendo; espera a que termine o deténlo antes de /compact.")
        protocol = row.get("protocol") or ""
        history = self.store.wire_history(session, protocol)
        before_chars = len(json.dumps(history, ensure_ascii=False))
        before_tokens = estimate_tokens(history) if history else 0

        def refuse(reason: str):
            try:
                compact_receipts.append_receipt(
                    self.store.workspace, trigger="manual", session=session,
                    result="refused", detail=reason, focus=focus,
                    messages_before=len(history), messages_after=len(history),
                    tokens_before_est=before_tokens, tokens_after_est=before_tokens)
            except Exception:
                pass  # the refusal itself is the message; receipt is evidence
            raise ValueError(reason + " Historial intacto, no se compactó nada.")

        if len(history) < 4 or before_chars < 6_000:
            refuse(f"Nada que compactar todavía: {len(history)} mensajes, ~{before_tokens} tokens estimados.")
        reason = isycompact.unavailable_reason()
        if reason:
            refuse(f"No puedo compactar: {reason}.")
        text = isycompact.full_text(history)
        texto_path = (isycompact.write_full_text(self.compact_dir, session, text)
                      if text else None)
        if not texto_path:
            refuse("No pude guardar el texto completo numerado en disco; sin checkpoint citable no compacto.")
        limite = min(96_000, max(6_000, before_chars // 2))
        compacted = isycompact.compact_history(
            history, texto_path=texto_path, limite_chars=limite,
            reciente_chars=max(2_000, limite // 3),
            max_chars=min(12_000, max(2_000, limite // 6)))
        capsule = _capsule_text(compacted) if compacted else ""
        after_tokens = estimate_tokens(compacted) if compacted else before_tokens
        if not compacted or not capsule or after_tokens >= before_tokens:
            refuse("isycompact no redujo este historial (sin cápsula o sin ahorro); el texto completo sí quedó guardado en " + str(texto_path) + ".")
        if focus:
            compacted = _with_focus(compacted, focus)
            capsule = _capsule_text(compacted)
            after_tokens = estimate_tokens(compacted)
        payload = {
            "trigger": "manual", "focus": focus, "capsule": capsule[:24_000],
            "checkpoint_path": str(texto_path),
            "messages_before": len(history), "messages_after": len(compacted),
            "tokens_before_est": before_tokens, "tokens_after_est": after_tokens,
        }
        turn = self.store.save_compaction(session, compacted, protocol, payload)
        receipt, receipt_error = {}, ""
        try:
            receipt = compact_receipts.append_receipt(
                self.store.workspace, trigger="manual", session=session,
                result="applied", focus=focus, capsule=capsule,
                checkpoint_file=str(texto_path), checkpoint_text=text or "",
                messages_before=len(history), messages_after=len(compacted),
                tokens_before_est=before_tokens, tokens_after_est=after_tokens)
        except Exception as exc:  # compaction stands; say the receipt failed
            receipt_error = f"{type(exc).__name__}: {exc}"
        return {**payload, "turn": turn, "receipt_hash": receipt.get("hash", ""),
                "receipt_path": str(compact_receipts.receipts_path(self.store.workspace)),
                "receipt_error": receipt_error}

    async def run_agent(self, agent, prompt: str, attachments: list[str] | None = None):
        config = agent.ctx.provider_config or agent.provider_registry.get_config(agent.ctx.provider_name, agent.ctx.model or None)
        agent.ctx.provider_config = config
        try:
            self.turn_id = ""
            turn = self.store.begin(agent.session_id, prompt, config.name, config.model, config.provider_type)
            self.turn_id = turn
        except Exception as exc:
            try:
                self.store.append_diagnostic(agent.session_id, agent_failure(exc, agent))
                exc.isycode_recorded = True  # the window must not write it a second time
            except Exception:
                pass
            raise
        status = "failed"
        stream = None
        answer = _ResponseBuffer(self.store, agent.session_id, turn)

        def record(event):
            answer.flush()
            self.store.append_event(agent.session_id, turn, event)

        reasoning, reasoning_size, reasoning_truncated = [], 0, False
        previous_reasoning = getattr(agent, "on_reasoning", None)

        def receive_reasoning(text):
            nonlocal reasoning_size, reasoning_truncated
            if previous_reasoning is not None:
                previous_reasoning(text)
            remaining = max(0, 32_000 - reasoning_size)
            encoded = text.encode("utf-8")
            part = encoded[:remaining].decode("utf-8", errors="ignore")
            if part:
                reasoning.append(part)
            reasoning_size += len(part.encode("utf-8"))
            reasoning_truncated = reasoning_truncated or len(encoded) > remaining

        agent.on_reasoning = receive_reasoning
        previous_usage = getattr(agent, "on_usage", None)
        def receive_usage(event):
            if previous_usage is not None:
                previous_usage(event)
            try:
                usage = event.get("usage") if isinstance(event, dict) else None
                record({
                    "type": "usage", "provider": event.get("provider", ""),
                    "model": event.get("model", ""),
                    "usage": usage if isinstance(usage, dict) else None,
                    "seconds": event.get("seconds", 0)})
            except Exception:
                pass  # Accounting must never mask the turn outcome.
        agent.on_usage = receive_usage
        def receive_steer(text):
            try:
                answer.flush()
                self.store.append_steer(agent.session_id, turn, text)
            except Exception:
                pass  # The wire still carries it; replay shows the bubble via wire.
            hook = getattr(agent, "steer_applied_hook", None)
            if hook is not None:
                try:
                    hook(text)
                except Exception:
                    pass
        agent.on_steer_applied = receive_steer
        agent.tool_execution.conversation = agent.session_id
        previous_callback = agent.tool_execution.on_event
        agent.tool_execution.on_event = record
        try:
            if attachments:  # lets a resumed conversation show the same thumbnails
                record({"type": "user_attachments", "paths": [str(path) for path in attachments][:16]})
            agent.ctx.history = self._compacted_history(
                agent.session_id,
                self.store.wire_history(agent.session_id, config.provider_type, exclude_turn=turn))
            agent.ctx.compact_dir = str(self.compact_dir)
            stream = agent.run(prompt)
            async for chunk in stream:
                answer.add(chunk)
                yield chunk
            answer.flush()
            status = "completed"
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        except Exception as exc:
            answer.flush_quietly()
            try:
                self.store.append_event(agent.session_id, turn, agent_failure(exc, agent))
                exc.isycode_recorded = True
            except Exception:
                pass  # Preserve the original failure if diagnostic storage fails.
            raise
        finally:
            try:
                if stream is not None:
                    await stream.aclose()
            finally:
                answer.flush_quietly()
                agent.tool_execution.on_event = previous_callback
                agent.on_reasoning = previous_reasoning
                agent.on_usage = previous_usage
                try:
                    if reasoning_size:
                        saved = {"type": "provider_reasoning", "text": "".join(reasoning),
                            "truncated": reasoning_truncated, "provider": config.name,
                            "model": config.model, "status": status}
                        # JSON escaping can expand control characters beyond the
                        # raw UTF-8 cap. Keep the complete event below storage cap.
                        while len(json.dumps(saved, ensure_ascii=False).encode()) > 64_000 and saved["text"]:
                            saved["text"] = saved["text"][:len(saved["text"]) // 2]
                            saved["truncated"] = True
                        try:
                            self.store.append_event(agent.session_id, turn, saved)
                        except Exception:
                            pass  # Optional display history cannot mask turn outcome.
                finally:
                    leftovers = agent.drain_steers() if hasattr(agent, "drain_steers") else []
                    agent.steer_leftovers = leftovers
                    for text in leftovers:
                        try:
                            self.store.queue_message(agent.session_id, text)
                        except Exception:
                            pass
                    self.store.finish(turn, status, agent.messages)
