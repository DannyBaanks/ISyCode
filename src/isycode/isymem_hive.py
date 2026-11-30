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

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

DEFAULT_TIMEOUT = 4.0
NOTICE_GAP = 15.0  # shortest interval between two notices
QUIET_FLUSH = 1.5  # wait this long for a burst to settle before one notice
MAIL_EVENTS = {"mail", "backlog"}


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
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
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
    ) -> None:
        self.cwd = cwd or os.getcwd()
        self.project = _slug(project or os.environ.get("ISYMEM_HIVE_PROJECT") or Path(self.cwd).name)
        self.nick = _slug(nick or os.environ.get("ISYMEM_HIVE_NICK") or f"isycode-{os.getpid():x}")
        self.on_notice = on_notice
        # A bare path (the normal case) or an argv prefix, so tests can run a
        # fake through the current interpreter on every platform.
        found = isymem if isymem is not None else find_isymem()
        self.command: list[str] = [found] if isinstance(found, str) else list(found or ())
        self.isymem = self.command[0] if self.command else None
        self.env = dict(os.environ if env is None else env)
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

    # -- lifecycle -----------------------------------------------------
    def start(self) -> bool:
        if self.env.get("ISYMEM_HIVE_AUTOJOIN", "1") == "0":
            self.reason = "disabled"
            return False
        if not self.isymem:
            self.reason = "isymem not on PATH"
            return False
        joined = self._run("join", "--nick", self.nick, "--project", self.project, "--harness", "isycode")
        if joined is None:
            self.reason = "join failed"
            return False
        self.joined = True
        self._thread = threading.Thread(target=self._listen, name="isymem-hive-listen", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        timer = self._timer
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
            self._run("leave", "--set", "idle")
            self.joined = False

    def _run(self, *args: str) -> str | None:
        """Run one `isymem hive` command; returns stdout or None on any failure."""
        if not self.isymem:
            return None
        try:
            done = subprocess.run(
                [*self.command, "hive", *args],
                cwd=self.cwd,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=DEFAULT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    # -- listener ------------------------------------------------------
    def _listen(self) -> None:
        try:
            self._listener = subprocess.Popen(
                [*self.command, "hive", "listen", "--json"],
                cwd=self.cwd,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except (OSError, subprocess.SubprocessError):
            return
        assert self._listener.stdout is not None
        for line in self._listener.stdout:
            if self._stop.is_set():
                break
            event = parse_event(line)
            if event is None or event.get("event") not in MAIL_EVENTS:
                continue
            self._record()
        try:
            self._listener.stdout.close()
        except OSError:
            pass

    def _record(self) -> None:
        """Count one mailbox event and let the burst settle before showing it."""
        with self._lock:
            self.messages += 1
            self._pending += 1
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
            if not self._pending or now - self._last_notice < self._gap:
                return
            count = self._pending
            self._pending = 0
            self._last_notice = now
        try:
            self.on_notice(count)
        except Exception:  # a callback into the TUI must never kill the listener
            pass


class _Detached:
    """No-op presence used when the TUI is not running interactively."""

    joined = False
    reason = "detached"
    messages = 0

    def stop(self) -> None:
        return None


def attach(app: Any, **kwargs: Any) -> Presence | _Detached:
    """Start the hive presence for a running Textual app and return it.

    Notices go through `app.call_from_thread(app.notify, ...)`: they are queued
    on the TUI loop and dropped if the app is not up yet, which is the safe
    direction. The presence is independent of the app loop, so a slow or absent
    hive never delays the interface.
    """
    notify = getattr(app, "notify", None)
    if notify is None:
        return _Detached()

    def deliver(count: int) -> None:
        try:
            app.call_from_thread(notify, notice_text(count), severity="information")
        except Exception:
            return None  # app not running yet: the mailbox keeps the message

    presence = Presence(on_notice=deliver, **kwargs)
    presence.start()
    return presence
