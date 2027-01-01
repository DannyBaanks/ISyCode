"""What the phone reads and asks for, on top of the same services that the window uses.

``desk`` is the window seen from here (``ui.mobile_desk`` in the IDE, a small double in the tests): it
owns the running turns and the questions that wait for an answer. Everything else comes straight from
the core: the conversation store, the reviewed Git actions and the files of the project.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import difflib
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from core.conversations import ConversationStore, replay_segments
from core.git_map import GitMap, safe_name
from core.github_changes import preselected
from core.github_service import GitHubError, github_identity
from core.mobile_link import WAIT_SECONDS, LinkError
from core.processes import redact
from core.recommendations import split_recommendations
from core.sensitive_paths import has_sensitive_path_part, is_sensitive_path_name

MAX_TEXT = 60_000        # one message
MAX_OUTPUT = 8_000       # what a tool printed
MAX_DIFF = 200_000
MAX_FILE = 400_000
MAX_ATTACHED = 4, 8_000_000     # files of one message, and their bytes together
TURNS = 30               # turns of a conversation at once; the phone asks for more as it scrolls up
PAUSE = 0.2              # a streamed answer reaches the phone at most five times a second
PRIVATE = {".isycode-ide", ".isyvm", ".isyroot"}
_KEPT = re.compile(r"^\d{10,}_[0-9a-f]{32}_")     # what the IDE adds to the name of an attachment that it keeps
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
_DATA = re.compile(r"(?i)\bdata:[a-z]+/[^\s,;]{0,80}(?:;[^\s,]{0,80})?,[A-Za-z0-9+/=_-]{200,}")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")


def clean(text, limit: int = MAX_TEXT, *, tail=False) -> str:
    """Keys never travel, and nothing travels without a limit."""
    text = _BEARER.sub("Bearer …", _DATA.sub("[imagen]", _KEY_BLOCK.sub("[clave privada omitida]", redact(str(text or "")))))
    if len(text) <= limit:
        return text
    return "…" + text[-limit:] if tail else text[:limit] + "…"


def folder_id(path) -> str:
    return hashlib.sha256(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def chat_id(folder, session: str) -> str:
    return f"{folder_id(folder)}.{session}"


def shorten(path) -> str:
    home = str(Path.home())
    path = str(path)
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def _mark(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8", "replace")).hexdigest()[:16]


def _edit_diff(name: str, arguments: dict) -> str:
    """The change of an edit as the card of the IDE shows it. A new file is all additions."""
    if name == "edit":
        before, after = arguments.get("old"), arguments.get("new")
    elif name == "write":
        before, after = "", arguments.get("content")
    else:
        return ""
    if not isinstance(before, str) or not isinstance(after, str) or len(before) + len(after) > MAX_DIFF:
        return ""
    return "\n".join(list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=3))[2:])


class _View:
    """The last picture of one conversation: which blocks it has and when each one last changed."""

    def __init__(self):
        self.lock = threading.Lock()
        self.revision = 0
        self.seen: dict[str, tuple[int, str]] = {}
        self.order: list[str] = []
        self.meta = ""
        self.meta_revision = 0
        self.saved_key = None
        self.saved: list[dict] = []
        self.older = False


class MobileApi:
    def __init__(self, desk):
        self.desk = desk
        self._views: dict[tuple, _View] = {}
        self._lock = threading.Lock()
        #: A phone that remembers a picture of a previous start of the IDE begins again.
        self._epoch = secrets.token_hex(3)

    # --- where things are -----------------------------------------------------------------------
    def _folders(self, device: dict) -> list[dict]:
        rows = self.desk.folders()
        if device["scope"] == "todo":
            return rows
        found = next((row for row in rows if row["path"] == device["folder"]), None)
        if found is None:
            raise LinkError(404, "Abre en la PC la carpeta de esa conversación.")
        return [dict(found, sessions=[s for s in found["sessions"] if s["id"] == device["session"]])]

    def _folder(self, device: dict, identifier: str) -> dict:
        if device["scope"] != "todo":
            raise LinkError(403, "Este teléfono solo tiene una conversación. Para lo demás escribe /movil todo en la PC.")
        found = next((row for row in self._folders(device) if folder_id(row["path"]) == identifier), None)
        if found is None:
            raise LinkError(404, "Esa carpeta ya no está abierta en el IDE.")
        return found

    def _chat(self, device: dict, identifier: str) -> tuple[str, dict]:
        """(folder, conversation) of an identifier that this phone may use."""
        where, _, session = identifier.partition(".")
        for row in self._folders(device):
            if folder_id(row["path"]) == where:
                found = next((item for item in row["sessions"] if item["id"] == session), None)
                if found is not None:
                    return row["path"], found
        raise LinkError(404, "Esa conversación ya no existe.")

    # --- reading ----------------------------------------------------------------------------------
    def read(self, link, device: dict, route: list[str], query: dict) -> dict:
        try:
            match route:
                case ["home"]:
                    return self._until_news(link, device, query, lambda: self._home(device))
                case ["chat", identifier]:
                    return self._read_chat(link, device, identifier, query)
                case ["folder", identifier, "gus"]:
                    from core.gus import task_rows
                    row = self._folder(device, identifier)
                    jobs = task_rows(ConversationStore(row["path"]))
                    self._still_mine(link, device)
                    return {"tasks": [dict(job, session=chat_id(row["path"], job["session"])) for job in jobs]}
                case ["models"]:
                    return self.desk.models()
                case ["folder", identifier, "git"]:
                    return self._git(self._folder(device, identifier))
                case ["folder", identifier, "diff"]:
                    return self._file_diff(self._folder(device, identifier), query.get("path", ""))
                case ["folder", identifier, "commit"]:
                    return self._commit(self._folder(device, identifier), query.get("sha", ""))
                case ["folder", identifier, "files"]:
                    return self._files(self._folder(device, identifier), query.get("path", ""))
                case ["folder", identifier, "file"]:
                    return self._file(self._folder(device, identifier), query.get("path", ""))
                case ["folder", identifier, "pulls"]:
                    return self._pulls(self._folder(device, identifier))
                case ["folder", identifier, "pull"]:
                    return self._pull(self._folder(device, identifier), query.get("number", ""))
        except GitHubError as exc:
            raise LinkError(409, str(exc)) from None
        raise LinkError(404, "Esta versión del IDE no conoce esa función. Actualiza el IDE de la PC.")

    @staticmethod
    def _still_mine(link, device) -> None:
        """A phone that was disconnected while it waited gets nothing."""
        if link.closing:
            raise LinkError(503, "El IDE se está cerrando.")
        if not any(row["id"] == device["id"] for row in link.devices.all()):
            raise LinkError(401, "Este teléfono ya no está conectado.")

    def _until_news(self, link, device, query, build) -> dict:
        since, deadline = query.get("since", ""), time.monotonic() + self._patience(query)
        while True:
            tick = link.tick()
            payload = build()
            mark = _mark(payload)
            left = deadline - time.monotonic()
            if mark != since or left <= 0:
                self._still_mine(link, device)
                return dict(payload, rev=mark)
            link.wait(tick, min(left, 3))
            self._still_mine(link, device)
            time.sleep(PAUSE)

    @staticmethod
    def _patience(query) -> float:
        try:
            return min(max(float(query.get("wait", 0)), 0), WAIT_SECONDS)
        except ValueError:
            return 0

    def _home(self, device) -> dict:
        waiting = {(row["folder"], row["session"]) for row in self.desk.approvals()}
        folders, chats = [], []
        for row in self._folders(device):
            where = folder_id(row["path"])
            folders.append({"id": where, "name": row["label"], "path": shorten(row["path"]), "repo": row["repo"],
                            "current": bool(row["current"]), "mode": row["mode"]})
            for item in row["sessions"]:
                running = item["id"] in row["running"]
                chats.append({"id": f"{where}.{item['id']}", "folder": where, "title": clean(item["title"], 160),
                              "updated": item["updated"], "model": item["model"], "provider": item["provider"],
                              "branch": item.get("branch") or "", "pr": item.get("pr_number") or 0,
                              "pr_state": item.get("pr_state") or "",
                              "status": "waiting" if (row["path"], item["id"]) in waiting else
                                        "running" if running else "idle"})
        chats.sort(key=lambda item: item["updated"], reverse=True)
        return {"scope": device["scope"], "folders": folders, "chats": chats[:400]}

    # --- one conversation ---------------------------------------------------------------------------
    def _read_chat(self, link, device, identifier, query) -> dict:
        folder, _row = self._chat(device, identifier)
        session = identifier.partition(".")[2]
        try:
            turns = min(max(int(query.get("turns", TURNS)), 1), 400)
        except ValueError:
            turns = TURNS
        epoch, _, number = query.get("since", "").partition("-")
        since = int(number) if epoch == self._epoch and number.isdigit() else 0
        with self._lock:
            view = self._views.setdefault((folder, session, turns), _View())
            while len(self._views) > 24:
                self._views.pop(next(iter(self._views)))
        deadline = time.monotonic() + self._patience(query)
        while True:
            tick = link.tick()
            answer = self._picture(view, folder, session, turns, since)
            left = deadline - time.monotonic()
            if answer is not None or left <= 0:
                self._still_mine(link, device)
                return answer or {"rev": f"{self._epoch}-{since}", "same": True}
            link.wait(tick, min(left, 3))
            self._still_mine(link, device)
            time.sleep(PAUSE)

    def _picture(self, view: _View, folder, session, turns, since) -> dict | None:
        """The blocks that changed after ``since``, or None when nothing did."""
        store = ConversationStore(folder)
        row = next((item for item in store.list() if item["id"] == session), None)
        if row is None:
            raise LinkError(404, "Esa conversación ya no existe.")
        live = self.desk.live(folder, session)
        with view.lock:
            turn = live["turn"] if live else ""
            key = (store.stamp(session, turn), turn, bool(live))
            if key != view.saved_key:
                view.saved, view.older = self._saved(store, session, turns, turn, bool(live))
                view.saved_key = key
            blocks = list(view.saved)
            if live:
                blocks += self._live(live, any(block["id"].startswith("m") and block.get("turn") == turn and turn
                                               for block in view.saved))
            approvals = [self._question(item) for item in self.desk.approvals()
                         if (item["folder"], item["session"]) == (folder, session)]
            status = ("waiting" if approvals else "stopping" if live["stopping"] else "running") if live else store.turn_status(session)
            meta = {"id": chat_id(folder, session), "title": clean(row["title"], 160), "status": status,
                    "provider": row["provider"], "model": row["model"], "mode": self.desk.mode(folder),
                    "doing": clean(live["doing"], 200) if live else "", "approvals": approvals, "older": view.older}
            fresh, changed = {}, False
            for block in blocks:
                mark = _mark(block)
                known = view.seen.get(block["id"])
                if known is None or known[1] != mark:
                    fresh[block["id"]] = (view.revision + 1, mark)
                    changed = True
                else:
                    fresh[block["id"]] = known
            order, meta_mark = [block["id"] for block in blocks], _mark(meta)
            if changed or order != view.order or meta_mark != view.meta:
                view.revision += 1
            view.seen, view.order, view.meta = fresh, order, meta_mark
            if view.revision <= since:
                return None
            return dict(meta, rev=f"{self._epoch}-{view.revision}", order=order,
                        blocks=[{k: v for k, v in block.items() if k != "turn"} for block in blocks
                                if fresh[block["id"]][0] > since])

    def _saved(self, store, session, turns, running, live) -> tuple[list[dict], bool]:
        """The turns that are already written, as the window replays them."""
        transcript, events = store.transcript(session), {}
        for event in store.events(session):
            events.setdefault(event.get("turn") or "", []).append(event)
        groups: list[tuple[float, str, list[dict]]] = []
        places: dict[str, list[dict]] = {}
        for item in transcript:
            turn = item.get("turn") or ""
            if turn and turn in places:
                places[turn].append(item)
                continue
            groups.append((item["seq"], turn, [item]))
            if turn:
                places[turn] = groups[-1][2]
        for turn, entries in events.items():
            if turn in places or turn == running and live:
                continue
            through = next((e["payload"].get("through_seq") for e in entries if e["payload"].get("type") == "compaction"), None)
            groups.append(((through or 0) + 0.5 if through is not None else float("inf"), turn, []))
        groups.sort(key=lambda group: group[0])
        older = len(groups) > turns
        groups = groups[-turns:]
        wires = store.turn_wires(session)
        blocks: list[dict] = []
        for _seq, turn, items in groups:
            entries = events.get(turn, []) if turn else []
            blocks += self._turn(turn, items, wires.get(turn, []), entries, prompt_only=live and turn == running and bool(turn))
        return blocks, older

    def _turn(self, turn, items, wire, entries, *, prompt_only=False) -> list[dict]:
        blocks = []
        said = [item for item in items if item["role"] == "user"]
        if said:
            first = said[0]
            attached = [_KEPT.sub("", Path(path).name) for entry in entries if entry["payload"].get("type") == "user_attachments"
                        for path in entry["payload"].get("paths", [])]
            blocks.append({"id": f"m{first['seq']}", "turn": turn, "kind": "user", "text": clean(first["content"]),
                           "files": attached[:20], "when": first["created"]})
        if prompt_only:
            return blocks
        answer = next((item["content"] for item in items if item["role"] == "assistant"), "")
        segments = replay_segments(wire, entries) if wire or entries else []
        number = 0

        def add(kind, **values):
            nonlocal number
            blocks.append({"id": f"{turn or 'x'}.{number}", "kind": kind, **values})
            number += 1

        thought = "".join(entry["payload"].get("text", "") for entry in entries
                          if entry["payload"].get("type") == "provider_reasoning")
        if thought.strip():
            blocks.append({"id": f"{turn or 'x'}.r0", "kind": "reasoning", "text": clean(thought, 20_000)})
        wrote = steered = False
        for segment in segments:
            if segment["kind"] == "tool":
                add("tool", **self._tool(segment["name"], segment["arguments"], {
                    "success": segment["success"], "stdout": segment["result"], "stderr": segment["stderr"],
                    "error_code": segment["error_code"], "returncode": segment["returncode"]},
                    seconds=segment["duration"], over=True))
            elif segment["kind"] == "steer":
                add("user", text=clean(segment["text"]), files=[], when="")
                steered = True
            else:
                text = split_recommendations(segment["text"])[0]
                if text.strip():
                    add("text", text=clean(text))
                    wrote = True
        if not wrote and answer.strip():
            add("text", text=clean(split_recommendations(answer)[0]))
        if not steered:
            for extra in said[1:]:
                blocks.append({"id": f"m{extra['seq']}", "kind": "user", "text": clean(extra["content"]), "files": [],
                               "when": extra["created"]})
        for entry in entries:
            payload = entry["payload"]
            if payload.get("type") == "agent_failed":
                add("failure", text=clean(payload.get("message") or "El turno falló.", 1000), code=str(payload.get("code") or ""))
            elif payload.get("type") == "compaction":
                add("note", text="La conversación se resumió para liberar espacio. Aquí sigue completa.")
        return blocks

    def _live(self, live: dict, prompted: bool) -> list[dict]:
        """The turn that is running, exactly as far as it got.

        Its blocks are numbered as ``_turn`` will number them once it is saved: on the phone the answer
        stays where it was when the turn ends.
        """
        turn, blocks = live["turn"] or "live", []
        if not prompted:
            blocks.append({"id": "live.prompt", "kind": "user", "text": clean(live["prompt"]), "files": [], "when": ""})
        calls: dict[str, dict] = {}
        number = thoughts = 0
        for kind, value in live["items"]:
            count = len(blocks)
            identifier = f"{turn}.r{thoughts}" if kind == "reasoning" else f"{turn}.{number}"
            if kind in {"text", "reasoning"}:
                text = "".join(list(value))
                text = split_recommendations(text)[0] if kind == "text" else text
                if text.strip():
                    blocks.append({"id": identifier, "kind": kind, "text": clean(text)})
            elif kind == "tool_call":
                block = {"id": identifier, "kind": "tool", **self._tool(value.get("tool"), value.get("arguments"), None)}
                calls[str(value.get("id"))] = value
                blocks.append(dict(block, _call=str(value.get("id"))))
            elif kind == "tool_result":
                call = calls.get(str(value.get("id"))) or {}
                done = self._tool(value.get("tool"), call.get("arguments"), value, over=True)
                for index in range(len(blocks) - 1, -1, -1):
                    if blocks[index].get("_call") == str(value.get("id")):
                        blocks[index] = {"id": blocks[index]["id"], "kind": "tool", **done}
                        break
                else:
                    blocks.append({"id": identifier, "kind": "tool", **done})
            elif kind == "steer":
                blocks.append({"id": identifier, "kind": "user", "text": clean(value), "files": [], "when": ""})
            if len(blocks) > count:
                number, thoughts = number + (kind != "reasoning"), thoughts + (kind == "reasoning")
        for index, text in enumerate(live.get("queued", [])):
            blocks.append({"id": f"queued.{index}", "kind": "queued", "text": clean(text)})
        for block in blocks:
            block.pop("_call", None)
        return blocks

    def _tool(self, name, arguments, result, *, seconds=None, over=False) -> dict:
        name, arguments = str(name or "herramienta"), arguments if isinstance(arguments, dict) else {}
        unknown = over and (result or {}).get("success") is None
        shown = self.desk.present(name, arguments, None if result is None or unknown else result)
        state = "running" if result is None else "unknown" if unknown else "ok" if result["success"] else "error"
        output = ""
        if result:
            output = "\n".join(part for part in (str(result.get("stdout") or "").rstrip(), str(result.get("stderr") or "").rstrip()) if part)
        return {"name": name, "title": clean(shown["title"], 120), "summary": clean(shown["summary"], 600),
                "state": state, "output": clean(output, MAX_OUTPUT, tail=True),
                "diff": clean(_edit_diff(name, arguments), 40_000), "path": clean(arguments.get("path"), 400),
                "seconds": round(seconds, 1) if seconds is not None else 0}

    def _question(self, item: dict) -> dict:
        detail = clean(item["detail"], MAX_DIFF)
        #: What is not seen whole is not approved from here.
        whole = len(str(item["detail"] or "")) <= MAX_DIFF
        return {"id": item["id"], "kind": item["kind"], "tool": item["tool"], "title": clean(item["title"], 200),
                "detail": detail, "path": clean(item["path"], 400), "whole": whole}

    # --- acting -------------------------------------------------------------------------------------
    def write(self, link, device: dict, route: list[str], body: dict) -> dict:
        try:
            match route:
                case ["gus", "chats"]:
                    folder = self._folder(device, str(body.get("folder") or ""))["path"]
                    session = self.desk.send(folder, "", self._text(body), *self._model(body), self._attached(body), gus=True)
                    return {"id": chat_id(folder, session)}
                case ["gus", identifier, "send"]:
                    folder, row = self._chat(device, identifier)
                    self.desk.send(folder, row["id"], self._text(body), *self._model(body), self._attached(body), gus=True)
                    return {}
                case ["chats"]:
                    row = self._folder(device, str(body.get("folder") or ""))
                    session = self.desk.send(row["path"], "", self._text(body), *self._model(body), self._attached(body))
                    return {"id": chat_id(row["path"], session)}
                case ["chat", identifier, action]:
                    return self._act(device, identifier, action, body)
                case ["approval", identifier]:
                    return self._answer(device, identifier, body)
                case ["folder", identifier, action]:
                    return self._change(self._folder(device, identifier), action, body)
        except GitHubError as exc:
            raise LinkError(409, str(exc)) from None
        raise LinkError(404, "Esta versión del IDE no conoce esa función. Actualiza el IDE de la PC.")

    @staticmethod
    def _text(body) -> str:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT or "\0" in text:
            raise LinkError(422, "Escribe un mensaje.")
        text.encode("utf-8")
        return text.strip()

    @staticmethod
    def _attached(body) -> list[tuple[str, bytes]]:
        """Photos and files of the phone. The name is only a name: where they are kept is decided by the IDE."""
        rows, (most, heaviest) = body.get("files") or [], MAX_ATTACHED
        if not isinstance(rows, list) or len(rows) > most:
            raise LinkError(422, f"Manda hasta {most} archivos por mensaje.")
        found = []
        for row in rows:
            name, data = (row.get("name"), row.get("data")) if isinstance(row, dict) else (None, None)
            if not isinstance(name, str) or not isinstance(data, str) or not name.strip():
                raise LinkError(422, "Un archivo llegó incompleto. Mándalo otra vez.")
            try:
                raw = base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                raise LinkError(422, "Un archivo llegó incompleto. Mándalo otra vez.") from None
            found.append((Path(name.replace("\\", "/")).name[-120:] or "archivo", raw))
        if sum(len(raw) for _name, raw in found) > heaviest:
            raise LinkError(413, "Los archivos pesan demasiado. Manda menos, o una foto más chica.")
        return found

    @staticmethod
    def _model(body) -> tuple[str, str]:
        provider, model = body.get("provider") or "", body.get("model") or ""
        if not isinstance(provider, str) or not isinstance(model, str) or bool(provider) != bool(model):
            raise LinkError(422, "Elige la conexión y el modelo.")
        return provider[:200], model[:300]

    def _act(self, device, identifier, action, body) -> dict:
        folder, row = self._chat(device, identifier)
        if action == "send":
            self.desk.send(folder, row["id"], self._text(body), *self._model(body), self._attached(body))
        elif action == "stop":
            self.desk.stop(folder, row["id"])
        elif action == "rename":
            title = body.get("title")
            if not isinstance(title, str) or not title.strip():
                raise LinkError(422, "Escribe un título.")
            self.desk.rename(folder, row["id"], title)
        elif action == "delete":
            if device["scope"] != "todo":
                raise LinkError(403, "Este teléfono no puede eliminar conversaciones.")
            self.desk.delete(folder, row["id"])
        else:
            raise LinkError(404, "Esta versión del IDE no conoce esa función.")
        return {}

    def _answer(self, device, identifier, body) -> dict:
        approve = body.get("approve")
        if not isinstance(approve, bool):
            raise LinkError(422, "Falta tu respuesta.")
        item = next((row for row in self.desk.approvals() if row["id"] == identifier), None)
        mine = item is not None and (device["scope"] == "todo"
                                     or (item["folder"], item["session"]) == (device["folder"], device["session"]))
        if not mine:
            raise LinkError(410, "Esa pregunta ya se contestó o el turno terminó.")
        if approve and not self._question(item)["whole"]:
            raise LinkError(409, "Ese cambio es muy largo para revisarlo aquí. Apruébalo en la PC.")
        if approve and item["kind"] == "gus_model":
            pair = (body.get("provider"), body.get("model"))
            if not all(isinstance(part, str) and part for part in pair):
                raise LinkError(422, "Elige el proveedor y el ID del modelo para este encargo.")
            if not self.desk.choose_delegate(identifier, pair):
                raise LinkError(410, "Esa pregunta ya se contestó o el turno terminó.")
            return {}
        if not self.desk.answer(identifier, approve):
            raise LinkError(410, "Esa pregunta ya se contestó o el turno terminó.")
        return {}

    # --- Git and files --------------------------------------------------------------------------------
    async def _repo(self, git: GitMap) -> str:
        found = await git._git(["remote", "get-url", "origin"], allow_failure=True)
        try:
            return github_identity(found.stdout.decode().strip()) if found.returncode == 0 else ""
        except GitHubError:
            return ""

    def _git(self, row) -> dict:
        if not (Path(row["path"]) / ".git").exists():
            return {"git": False}

        async def look():
            git = GitMap(row["path"])
            repo = await self._repo(git)
            changes, left = await git.changes()
            picture = await git.picture()
            return repo, changes, left, picture
        repo, changes, left, picture = asyncio.run(look())
        here = next((branch for branch in picture.branches if branch.current), None)
        chosen = set(preselected(changes))
        state = asyncio.run(_state(row["path"]))
        return {"git": True, "repo": repo, "branch": here.name if here else "", "head": here.sha if here else "",
                "ahead": state.ahead if state else None, "behind": state.behind if state else None,
                "published": bool(state and state.published),
                "changes": [{"path": name, "state": _STATES.get(code, "cambió"), "chosen": name in chosen}
                            for name, code in sorted(changes.items())],
                "left": [{"path": name, "why": why} for name, why in sorted(left.items())][:100],
                "branches": [{"name": b.name, "current": b.current, "remote": b.remote, "ahead": b.ahead, "behind": b.behind,
                              "when": b.when, "title": clean(b.title, 200), "elsewhere": bool(b.folder) and not b.current}
                             for b in picture.branches[:60]],
                "commits": [{"sha": c.sha, "title": clean(c.title, 300), "author": clean(c.author, 80), "when": c.when,
                             "refs": [name for name, _kind in c.refs][:6]} for c in picture.commits if c.sha][:80],
                "saved": len(picture.drawer)}

    def _file_diff(self, row, path) -> dict:
        async def look():
            git = GitMap(row["path"])
            return await git.review(await self._repo(git), [path])
        return {"path": path, "diff": clean(asyncio.run(look()).diff, MAX_DIFF)}

    def _commit(self, row, sha) -> dict:
        return {"sha": sha, "diff": clean(asyncio.run(GitMap(row["path"]).show(sha)), MAX_DIFF)}

    def _change(self, row, action, body) -> dict:
        folder = row["path"]
        if action == "mode":
            if body.get("mode") not in {"plan", "coder"}:
                raise LinkError(422, "Ese modo no existe.")
            self.desk.set_mode(folder, body["mode"])
            return {}
        if action == "review":
            review = asyncio.run(self._review(folder, body))
            if len(review.diff) > MAX_DIFF:
                raise LinkError(409, "Son demasiados cambios para revisarlos aquí. Elige menos archivos.")
            return {"branch": review.branch, "files": list(review.paths), "diff": clean(review.diff, MAX_DIFF),
                    "seen": self._seen(review)}
        why = self.desk.busy(folder)
        if why:
            raise LinkError(409, why)
        if action == "commit":
            return asyncio.run(self._do_commit(folder, body))
        if action == "push":
            return asyncio.run(self._do_push(folder, body))
        if action == "branch":
            return asyncio.run(self._do_branch(folder, body))
        raise LinkError(404, "Esta versión del IDE no conoce esa función.")

    @staticmethod
    def _seen(review) -> str:
        return hashlib.sha256(json.dumps([review.branch, review.head, review.paths, review.diff]).encode()).hexdigest()

    async def _review(self, folder, body):
        paths = body.get("paths")
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            raise LinkError(422, "Elige los archivos.")
        git = GitMap(folder)
        return await git.review(await self._repo(git), paths)

    async def _do_commit(self, folder, body) -> dict:
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise LinkError(422, "Escribe el mensaje del commit.")
        review = await self._review(folder, body)
        if self._seen(review) != body.get("seen"):
            raise LinkError(409, "Los archivos cambiaron desde que los viste. Revísalos otra vez.")
        sha = await GitMap(folder).commit_review(review, message, operator_approved=True)
        self.desk.git_changed(folder)
        return {"sha": sha}

    async def _do_push(self, folder, body) -> dict:
        git = GitMap(folder)
        repo = await self._repo(git)
        if not repo:
            raise LinkError(409, "Esta carpeta no está en GitHub.")
        await git.push_head(repo, str(body.get("branch") or ""), str(body.get("head") or ""), operator_approved=True)
        self.desk.git_changed(folder)
        return {"repo": repo}

    async def _do_branch(self, folder, body) -> dict:
        name, git = str(body.get("name") or ""), GitMap(folder)
        if body.get("create") is True:
            name = safe_name(name)
            await git.new_branch(name, "HEAD", switch=True, operator_approved=True)
        else:
            await git.switch(name, operator_approved=True)
        self.desk.git_changed(folder)
        return {"branch": name}

    def _place(self, row, path) -> tuple[Path, Path]:
        """A path of the project, never a link out of it nor a place for keys."""
        root = Path(row["path"]).resolve()
        target = root / path
        if (Path(path).is_absolute() or ".." in Path(path).parts or "\0" in path or target.resolve() != target
                or has_sensitive_path_part(path) or PRIVATE & set(Path(path).parts)):
            raise LinkError(403, "Ese archivo no se abre desde el teléfono.")
        return root, target

    def _files(self, row, path) -> dict:
        root, target = self._place(row, path)
        if not target.is_dir():
            raise LinkError(404, "Esa carpeta ya no existe.")
        entries = []
        with os.scandir(target) as found:
            for entry in found:
                if (entry.name in PRIVATE or is_sensitive_path_name(entry.name) or entry.is_symlink()
                        or not entry.name.isprintable()):
                    continue
                folder = entry.is_dir(follow_symlinks=False)
                if not folder and not entry.is_file(follow_symlinks=False):
                    continue
                entries.append({"name": entry.name, "path": str(Path(entry.path).relative_to(root)), "folder": folder,
                                "size": 0 if folder else entry.stat(follow_symlinks=False).st_size})
        entries.sort(key=lambda item: (not item["folder"], item["name"].casefold()))
        return {"path": path, "entries": entries[:1000], "more": len(entries) > 1000}

    def _file(self, row, path) -> dict:
        _root, target = self._place(row, path)
        try:
            with target.open("rb") as stream:
                raw = stream.read(MAX_FILE + 1)
            if b"\0" in raw:
                raise UnicodeDecodeError("utf-8", b"", 0, 1, "binary")
            text = raw[:MAX_FILE].decode("utf-8", "strict" if len(raw) <= MAX_FILE else "ignore")
        except UnicodeDecodeError:
            raise LinkError(409, "Ese archivo no es de texto.") from None
        except OSError:
            raise LinkError(404, "Ese archivo ya no existe.") from None
        return {"path": path, "text": clean(text, MAX_FILE), "more": len(raw) > MAX_FILE}

    def _hub_repo(self, row) -> str:
        repo = row["repo"] or asyncio.run(self._repo(GitMap(row["path"])))
        if not repo:
            raise LinkError(409, "Esta carpeta no está en GitHub.")
        return repo

    def _pulls(self, row) -> dict:
        from core.github_hub import GitHubHub
        repo = self._hub_repo(row)
        return {"repo": repo, "pulls": [_pull_row(pull) for pull in asyncio.run(GitHubHub().pulls(repo))]}

    def _pull(self, row, number) -> dict:
        from core.github_hub import GitHubHub
        if not number.isdigit():
            raise LinkError(422, "Falta el número del PR.")
        pull = asyncio.run(GitHubHub().pull(self._hub_repo(row), int(number)))
        return dict(_pull_row(pull), body=clean(pull["body"], 30_000), additions=pull["additions"], deletions=pull["deletions"],
                    checks=[{"name": check["name"], "group": check["group"], "state": check["state"]} for check in pull["checks"]],
                    files=pull["files"][:200],
                    thread=[{"author": item["author"], "text": clean(item["body"], 8000), "when": item["when"]}
                            for item in pull["thread"]][-60:])


_STATES = {"??": "nuevo", "A ": "nuevo", " M": "cambió", "M ": "cambió", " D": "se quitó", "D ": "se quitó"}


def _pull_row(pull: dict) -> dict:
    return {"number": pull["number"], "title": clean(pull["title"], 300), "author": pull["author"], "draft": pull["draft"],
            "state": pull["state"], "ci": pull["ci"], "head": pull["head"], "base": pull["base"],
            "updated": pull["updated"], "url": pull["url"]}


async def _state(folder):
    from core.github_local import local_state
    return await local_state(folder)
