"""Bounded, cancellable CLI capture, and the registry behind the process monitor.

Every call that launches a process through ``capture_process`` is recorded:
what ran, where, since when, how it ended and the tail of its output, with
secrets redacted. The monitor panel only reads this registry; cancelling from
there kills the process group of a process the IDE itself launched.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import re
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


class ProcessFailure(ValueError):
    pass


@dataclass(frozen=True)
class ProcessOutput:
    returncode: int
    stdout: bytes
    stderr: bytes


# --- the registry -------------------------------------------------------------------------------

ACTIVE = ("queued", "running")
LOG_LIMIT = 8_000          # characters of output kept per process, the tail
KEEP = 120                 # finished records kept for the monitor

_SECRET = re.compile(r"(ghp_|github_pat_|sk-|xox[baprs]-|AKIA)[A-Za-z0-9_\-]{8,}")
_NAMED = re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|authorization|credential)(s?[\"']?\s*[:=]\s*)"
                    r"(?:(?:bearer|basic|token)\s+)?(?:\"[^\"]*\"|'[^']*'|\S+)")
_URL_CRED = re.compile(r"(https?://)[^/@\s]+@")


def redact(text: str) -> str:
    text = _SECRET.sub(r"\1…", str(text))
    text = _NAMED.sub(r"\1\2…", text)
    return _URL_CRED.sub(r"\1…@", text)


_GIT_WORDS = {"status": "revisar cambios", "diff": "ver diferencias", "log": "leer historial",
              "fetch": "traer novedades", "pull": "bajar cambios", "push": "subir commits",
              "commit": "crear commit", "add": "preparar archivos", "branch": "ramas",
              "checkout": "cambiar de rama", "switch": "cambiar de rama", "merge": "unir ramas",
              "rebase": "rebasar", "stash": "guardar en el cajón", "clone": "clonar",
              "rev-parse": "preguntar a Git", "rev-list": "contar commits", "for-each-ref": "leer referencias",
              "config": "configuración", "remote": "remotos", "worktree": "espacios", "rm": "dejar de rastrear"}
_GH_WORDS = {"pr": "pull requests", "issue": "issues", "run": "CI", "repo": "repositorio",
             "api": "API de GitHub", "auth": "cuenta de gh", "release": "versiones"}


def describe(argv) -> tuple[str, str]:
    """(tool, the command in words). Never the raw argv: it may carry secrets."""
    argv = [str(part) for part in argv]
    tool = Path(argv[0]).name if argv else "proceso"
    args = [part for part in argv[1:] if not part.startswith("-")]
    if tool == "git" and args:
        return "Git", "Git · " + _GIT_WORDS.get(args[0], args[0])
    if tool == "gh" and args:
        return "gh", "gh · " + _GH_WORDS.get(args[0], args[0]) + (" " + args[1] if len(args) > 1 and args[0] in _GH_WORDS else "")
    if tool in {"bash", "sh", "zsh"}:
        return "Terminal", "Terminal · comando del agente" if "-c" in argv else "Terminal"
    return tool, tool + (" " + " ".join(args[:2]) if args else "")


@dataclass
class ProcessRecord:
    id: int
    tool: str
    label: str
    repo: str = ""               # folder it runs in, as shown to the person
    kind: str = "process"        # process | operation (a queued GitHub job)
    mutating: bool = False       # writes Git/GitHub: cancelling asks first
    state: str = "running"       # queued | running | done | error | cancelled
    pid: int | None = None
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    last_output: float = field(default_factory=time.monotonic)
    exit_code: int | None = None
    log: str = ""
    cancel_requested: bool = False
    _cancel: object = field(default=None, repr=False)   # callable for operations

    @property
    def active(self) -> bool:
        return self.state in ACTIVE

    def elapsed(self, now: float | None = None) -> float:
        return (self.ended or now or time.monotonic()) - self.started

    def silent_for(self, now: float | None = None) -> float:
        return (now or time.monotonic()) - self.last_output if self.state == "running" else 0.0


class ProcessRegistry:
    """Thread-safe: processes report from worker threads, the panel reads on the UI thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._records: dict[int, ProcessRecord] = {}
        self._ids = itertools.count(1)

    def begin(self, tool: str, label: str, *, repo: str = "", kind: str = "process",
              mutating: bool = False, state: str = "running", cancel=None) -> ProcessRecord:
        with self._lock:
            record = ProcessRecord(next(self._ids), tool, redact(label), repo=str(repo or ""),
                                   kind=kind, mutating=mutating, state=state, _cancel=cancel)
            self._records[record.id] = record
            finished = [r for r in self._records.values() if not r.active]
            for old in finished[:-KEEP] if len(finished) > KEEP else []:
                del self._records[old.id]
            return record

    def update(self, record: ProcessRecord, **fields) -> None:
        with self._lock:
            for key, value in fields.items():
                setattr(record, key, value)

    def append_log(self, record: ProcessRecord, chunk: bytes | str) -> None:
        text = chunk.decode("utf-8", errors="replace") if isinstance(chunk, bytes) else str(chunk)
        if not text:
            return
        with self._lock:
            record.log = (record.log + redact(text))[-LOG_LIMIT:]
            record.last_output = time.monotonic()

    def finish(self, record: ProcessRecord, state: str, exit_code: int | None = None) -> None:
        with self._lock:
            if record.state in ACTIVE:
                record.state = "cancelled" if record.cancel_requested and state != "done" else state
            record.exit_code = exit_code
            record.ended = time.monotonic()

    def cancel(self, record_id: int) -> bool:
        """Only processes the IDE launched. True when something was asked to stop."""
        with self._lock:
            record = self._records.get(record_id)
            if record is None or not record.active:
                return False
            record.cancel_requested = True
            pid, cancel = record.pid, record._cancel
        if cancel is not None:
            cancel()
            return True
        if pid:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                return False
            return True
        return False

    def clear_finished(self) -> int:
        with self._lock:
            gone = [key for key, record in self._records.items() if not record.active]
            for key in gone:
                del self._records[key]
            return len(gone)

    def snapshot(self) -> list[ProcessRecord]:
        with self._lock:
            return sorted(self._records.values(), key=lambda r: (not r.active, -r.started))

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for record in self._records.values() if record.active)


REGISTRY = ProcessRegistry()


async def capture_process(argv, *, cwd=None, env=None, timeout=30, limit=2_000_000, input_data=None):
    """No shell. Kill the process group on cancellation, timeout or overflow."""
    tool, label = describe(argv)
    record = REGISTRY.begin(tool, label, repo=str(cwd or ""))
    startup = asyncio.create_task(asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    ))
    try:
        process = await asyncio.shield(startup)
    except asyncio.CancelledError:
        # Cancellation can arrive while asyncio is still creating the child.
        # Recover its handle before leaving; otherwise the child can be orphaned.
        process = await startup
        REGISTRY.update(record, pid=process.pid)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.communicate()
        REGISTRY.finish(record, "cancelled", process.returncode)
        raise
    except BaseException as exc:
        REGISTRY.append_log(record, f"{type(exc).__name__}: {exc}\n")
        REGISTRY.finish(record, "error")
        raise
    REGISTRY.update(record, pid=process.pid)
    total = 0

    async def read(stream):
        nonlocal total
        chunks = []
        while chunk := await stream.read(16_384):
            total += len(chunk)
            REGISTRY.append_log(record, chunk)
            if total > limit:
                raise ProcessFailure("OUTPUT_LIMIT: la salida supera el límite del IDE")
            chunks.append(chunk)
        return b"".join(chunks)

    tasks = [asyncio.create_task(read(process.stdout)), asyncio.create_task(read(process.stderr))]
    if input_data is not None:
        async def write_input():
            process.stdin.write(input_data)
            await process.stdin.drain()
            process.stdin.close()
        tasks.append(asyncio.create_task(write_input()))
    try:
        async with asyncio.timeout(timeout):
            captured = await asyncio.gather(*tasks)
            stdout, stderr = captured[:2]
            returncode = await process.wait()
            REGISTRY.finish(record, "done" if returncode == 0 else "error", returncode)
            return ProcessOutput(returncode, stdout, stderr)
    except BaseException as exc:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await process.wait()
        REGISTRY.append_log(record, f"{type(exc).__name__}: {exc}\n" if not isinstance(exc, asyncio.CancelledError) else "cancelado\n")
        REGISTRY.finish(record, "cancelled" if isinstance(exc, asyncio.CancelledError) else "error", process.returncode)
        raise
