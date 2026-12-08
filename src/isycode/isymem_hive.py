"""Opt-in presence in the isymem hive (`isymem hive`, protocol isymem.hive/1).

ISyCode joins the hive as `isycode-<pid>`, keeps `isymem hive listen --json`
alive and turns a mailbox event into ONE transient notice per burst. Message
bodies are never read, rendered or injected here: they are untrusted data and
stay in the mailbox until the agent asks for them with `isymem hive inbox`,
`isymem hive read <id>`, `ack` / `done` — exactly what the isymem setup rule
tells every agent to do at a safe point.

This module is deliberately passive:

* no `isymem` on PATH        -> `start()` returns False and nothing happens;
* `ISYMEM_HIVE_AUTOJOIN=0`   -> disabled for this run;
* any failure (spawn, timeout, parse) is swallowed: the TUI never breaks.

Nothing here grants authority, wakes a model or writes outside the hive state
directory that `isymem` already owns.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 4.0
NOTICE_GAP = 15.0  # shortest interval between two notices
QUIET_FLUSH = 1.5  # wait this long for a burst to settle before one notice
POLL_INTERVAL = 5.0  # only used when the upstream socket listener cannot run
MAIL_EVENTS = {"mail", "backlog"}
NICK = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
SCOPE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,63}")
SESSION = re.compile(r"[0-9a-f]{32}")
TOKEN = re.compile(r"[0-9a-f]{64}")
MESSAGE_ID = re.compile(r"[0-9a-f]{8,40}")
MAX_BODY_BYTES = 16 * 1024
MAX_ROWS = 64
MAX_SEEN = 512
MAX_ENVELOPE = 16 * 1024


@dataclass(frozen=True)
class Peer:
    nick: str
    session: str


def project_scope(cwd: str) -> str:
    """Do not share a default mailbox scope between same-named checkouts."""
    workspace = os.path.normcase(str(Path(cwd).resolve()))
    return "isycode-" + hashlib.sha256(os.fsencode(workspace)).hexdigest()[:24]


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_body(body: object) -> bool:
    try:
        return (isinstance(body, str) and bool(body.strip())
                and len(body.encode("utf-8")) <= MAX_BODY_BYTES)
    except UnicodeEncodeError:
        return False


def json_value(raw: str | None) -> Any:
    if raw is None or len(raw) > 2 * 1024 * 1024:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def find_isymem() -> str | None:
    """The `isymem` entry point, or None when the machine has no hive."""
    return shutil.which("isymem")


def _slug(value: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in value.lower())
    return clean.strip("-") or "general"


def notice_text(count: int) -> str:
    """What the user sees. Never the sender, subject or body: they are data."""
    plural = "mensaje" if count == 1 else "mensajes"
    return f"Hive: {count} {plural} nuevo{'s' if count != 1 else ''} · isymem hive inbox"


def parse_event(line: str) -> dict[str, Any] | None:
    """One listener line (`listen --json`) as a dict, or None when it is not JSON."""
    line = line.strip()
    if len(line) > MAX_ENVELOPE or not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except (json.JSONDecodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


class Presence:
    """Registers this ISyCode process in the hive and relays mailbox notices."""

    def __init__(
        self,
        *,
        project: str | None = None,
        nick: str | None = None,
        on_notice: Callable[[int], None] | None = None,
        isymem: str | Sequence[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        quiet: float = QUIET_FLUSH,
        gap: float = NOTICE_GAP,
        poll: float = POLL_INTERVAL,
    ) -> None:
        self.cwd = cwd or os.getcwd()
        self.env = dict(os.environ if env is None else env)
        self.project = project or self.env.get("ISYMEM_HIVE_PROJECT") or project_scope(self.cwd)
        self.nick = _slug(nick or self.env.get("ISYMEM_HIVE_NICK") or f"isycode-{os.getpid():x}")
        self.on_notice = on_notice
        # A bare path (the normal case) or an argv prefix, so tests can run a
        # fake through the current interpreter on every platform.
        found = isymem if isymem is not None else find_isymem()
        self.command: list[str] = [found] if isinstance(found, str) else list(found or ())
        self.isymem = self.command[0] if self.command else None
        # Resolve commands through the registration for this process, never an
        # inherited identity/token for a different mailbox.
        for name in ("ISYMEM_HIVE_SESSION", "ISYMEM_HIVE_TOKEN"):
            self.env.pop(name, None)
        self.session: str | None = None
        self._token: str | None = None
        self.joined = False
        self.reason = ""
        self.messages = 0
        self._listener: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_notice = 0.0
        self._pending = 0
        self._timer: threading.Timer | None = None
        self._quiet = quiet
        self._gap = gap
        self._poll = poll
        self._seen: OrderedDict[str, None] = OrderedDict()

    # -- lifecycle -----------------------------------------------------
    def start(self) -> bool:
        if self.env.get("ISYMEM_HIVE_AUTOJOIN", "1") == "0":
            self.reason = "disabled"
            return False
        if not self.isymem:
            self.reason = "isymem not on PATH"
            return False
        if not SCOPE.fullmatch(self.project) or not NICK.fullmatch(self.nick):
            self.reason = "invalid project or nickname"
            return False
        joined = json_value(self._run("join", "--nick", self.nick, "--project", self.project,
                                      "--harness", "isycode", "--pid", str(os.getpid()), "--json",
                                      "--print-token"))
        if (not isinstance(joined, dict) or not _matches(SESSION, joined.get("session"))
                or not _matches(NICK, joined.get("nick"))
                or joined.get("pid") != os.getpid()
                or not _matches(TOKEN, joined.get("token"))):
            self.reason = "join failed"
            return False
        self.session = joined["session"]
        self._token = joined["token"]
        self.nick = joined["nick"]
        self.joined = True
        self._thread = threading.Thread(target=self._listen, name="isymem-hive-listen", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            timer, self._timer = self._timer, None
            if timer is not None:
                timer.cancel()
        listener = self._listener
        if listener is not None and listener.poll() is None:
            try:
                listener.terminate()
                listener.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                try:
                    listener.kill()
                except OSError:
                    pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
        if self.joined:
            if self._owns_registration():
                self._run("leave", "--set", "idle")
            self.joined = False
        self._token = None

    def _child_env(self) -> dict[str, str]:
        if self._token is None or self.session is None:
            return self.env
        # Bind precisely to our freshly registered session. The upstream
        # ancestry fallback can pick a newer registration in the same tree.
        # Only children of this transport receive its short-lived credential.
        return dict(self.env, ISYMEM_HIVE_SESSION=self.session, ISYMEM_HIVE_TOKEN=self._token)

    def _run(self, *args: str, stdin: str | None = None) -> str | None:
        """Run one `isymem hive` command; returns stdout or None on any failure."""
        if not self.isymem:
            return None
        try:
            done = subprocess.run(
                [*self.command, "hive", *args],
                cwd=self.cwd,
                env=self._child_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                input=stdin,
                timeout=DEFAULT_TIMEOUT,
                check=False,
            )
        except (OSError, UnicodeError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def _owns_registration(self) -> bool:
        status = json_value(self._run("status", "--json"))
        return (self.session is not None and isinstance(status, dict)
                and status.get("session") == self.session and status.get("pid") == os.getpid()
                and status.get("nick") == self.nick and isinstance(status.get("scopes"), list)
                and self.project in status["scopes"])

    def _mailbox(self, *args: str, stdin: str | None = None) -> Any:
        if not self.joined or self._stop.is_set() or not self._owns_registration():
            return None
        return json_value(self._run(*args, stdin=stdin))

    def peers(self) -> list[Peer] | None:
        rows = self._mailbox("who", "--scope", self.project, "--json")
        if not isinstance(rows, list):
            return None
        return sorted({Peer(row["nick"], row["session"]) for row in rows if isinstance(row, dict)
                       and row.get("project") == self.project and row.get("liveness") == "alive"
                       and row.get("nick") != self.nick
                       and _matches(NICK, row.get("nick"))
                       and _matches(SESSION, row.get("session"))},
                      key=lambda peer: (peer.nick, peer.session))[:MAX_ROWS]

    def inbox(self) -> list[dict] | None:
        rows = self._mailbox("inbox", "--json")
        if not isinstance(rows, list):
            return None
        return [row for row in rows if isinstance(row, dict) and row.get("scope") == self.project
                and _matches(MESSAGE_ID, row.get("id"))][-MAX_ROWS:]

    def read(self, message_id: str) -> dict | None:
        if not MESSAGE_ID.fullmatch(message_id):
            return None
        result = self._mailbox("read", message_id, "--json")
        if not isinstance(result, dict) or not isinstance(result.get("to"), dict):
            return None
        if (result.get("id") != message_id or result.get("scope") != self.project
                or result["to"].get("session") != self.session or result.get("trust") != "untrusted-data"):
            return None
        body = result.get("body")
        return result if valid_body(body) else None

    def send(self, peer: Peer, body: str, key: str) -> str | None:
        nick = peer.nick
        if (not valid_body(body)
                or not NICK.fullmatch(nick) or nick == self.nick
                or not SESSION.fullmatch(key)):
            return None
        if peer not in (self.peers() or ()):
            return None
        # A single stdin payload, never shell or argv. The target and scope are
        # exact and the upstream transport rechecks registration and policy.
        if not self.joined or self._stop.is_set() or not self._owns_registration():
            return None
        raw = self._run("send", nick, "-", "--scope", self.project, "--type", "message",
                        "--key", key, "--json", stdin=body)
        if raw is not None:
            # Current upstream emits a text receipt for idempotent replay even
            # with --json. No actual resend occurred.
            duplicate = re.fullmatch(
                r"HIVE DUPLICATE id=([0-9a-f]{8,40}) state=[A-Z_]+ "
                r"\(same --key and same content already stored; nothing re-sent\)", raw.strip())
            if duplicate:
                return duplicate[1]
        result = json_value(raw)
        if (isinstance(result, dict) and result.get("to") == nick
                and _matches(MESSAGE_ID, result.get("id"))):
            return result["id"]
        return None

    # -- listener ------------------------------------------------------
    def _listen(self) -> None:
        self._socket_events()
        # Some hosts disallow AF_UNIX (or cannot bind the upstream socket).
        # Fall back to bounded metadata polling, never a read of message bodies.
        while not self._stop.wait(self._poll):
            for row in self.inbox() or ():
                if row.get("state") in ("QUEUED", "AVAILABLE"):
                    self._ingest({"event": "mail", "id": row["id"]})

    def _socket_events(self) -> None:
        if self._stop.is_set():
            return
        try:
            self._listener = subprocess.Popen(
                [*self.command, "hive", "listen", "--json"],
                cwd=self.cwd,
                env=self._child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except (OSError, subprocess.SubprocessError):
            return
        assert self._listener.stdout is not None
        pipe = self._listener.stdout
        started = False
        backlog = None
        try:
            while not self._stop.is_set():
                line = pipe.readline(MAX_ENVELOPE + 1)
                if not line or len(line) > MAX_ENVELOPE:
                    break
                event = parse_event(line)
                if event is None:
                    continue
                if event.get("event") == "listening":
                    if event.get("session") != self.session or event.get("nick") != self.nick:
                        break  # Identity mismatch: do not handle this mailbox.
                    started = True
                    if backlog is not None:
                        self._ingest(backlog)
                        backlog = None
                elif started:
                    self._ingest(event)
                elif event.get("event") == "backlog":
                    # Protocol writes the initial backlog before the identity event.
                    backlog = event
        except (OSError, UnicodeError):
            pass
        finally:
            pipe.close()
            if self._listener.poll() is None:
                try:
                    self._listener.terminate()
                except OSError:
                    pass

    def _ingest(self, event: dict) -> None:
        event_type, key = event.get("event"), event.get("id")
        if (not isinstance(event_type, str) or event_type not in MAIL_EVENTS
                or not _matches(MESSAGE_ID, key)):
            return
        with self._lock:
            if key in self._seen:
                return
            self._seen[key] = None
            if len(self._seen) > MAX_SEEN:
                self._seen.popitem(last=False)
        count = event.get("count") if event_type == "backlog" else 1
        self._record(min(count, MAX_ROWS) if type(count) is int and count > 0 else 1)

    def _record(self, count: int) -> None:
        """Count one mailbox event and let the burst settle before showing it."""
        with self._lock:
            if self._stop.is_set():
                return
            self.messages += count
            self._pending = min(self._pending + count, MAX_ROWS)
            if self.on_notice is None or self._timer is not None:
                return
            timer = threading.Timer(self._quiet, self._flush)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _flush(self) -> None:
        with self._lock:
            self._timer = None
            now = time.monotonic()
            if not self._pending or self._stop.is_set():
                return
            wait = self._gap - (now - self._last_notice)
            if wait > 0:
                timer = threading.Timer(wait, self._flush)
                timer.daemon = True
                self._timer = timer
                timer.start()
                return
            count = self._pending
            self._pending = 0
            self._last_notice = now
        try:
            self.on_notice(count)
        except Exception:  # noqa: BLE001 - isolate optional UI callbacks
            return


class _Detached:
    """No-op presence used when the TUI is not running interactively."""

    joined = False
    reason = "detached"
    messages = 0

    def stop(self) -> None:
        return None


def attach(app: Any, **kwargs: Any) -> Presence | _Detached:
    """Start the hive presence for a running Textual app and return it.

    Notices go through `app.call_from_thread`: they are queued
    on the TUI loop; if the window is not open, mail stays in the upstream mailbox.
    """
    notify = getattr(app, "notify", None)
    if notify is None:
        return _Detached()

    def deliver(count: int) -> None:
        def on_ui_thread() -> None:
            from isycode.hive_mailbox_tui import on_notice

            on_notice(app, count, presence)
        try:
            app.call_from_thread(on_ui_thread)
        except RuntimeError:
            return  # app not running yet: the mailbox keeps the message

    presence = Presence(on_notice=deliver, **kwargs)
    presence.start()
    return presence
