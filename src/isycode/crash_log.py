"""Durable, redacted crash tracebacks under ISyCode's private state root.

Captures unexpected exceptions from chat turns, background jobs, live slash
commands, and Textual's global app exception handler so faults like a bare
``IndexError`` always leave an inspectable stack trace on disk without leaking
credentials or prompt contents.
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import secrets
import stat
import traceback

from isycode.platform_storage import storage
from isycode.workspace_setup import ensure_state_root

MAX_CRASH_BYTES = 128 * 1024
MAX_RETAINED_LOGS = 50


def crash_directory() -> Path:
    """Private crash-log directory inside the active ISyCode state root."""
    return ensure_state_root() / "crash"


def _sanitize(text: str) -> str:
    try:
        from isycode.chat_sessions import ChatSessionStore
        return ChatSessionStore._sanitize_text(text)
    except Exception:
        return text


def _prune_old_logs(directory: Path, *, keep: int = MAX_RETAINED_LOGS) -> None:
    try:
        entries: list[tuple[float, Path]] = []
        with os.scandir(directory) as it:
            for item in it:
                if not item.name.startswith("crash-") or not item.name.endswith(".log"):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                entries.append((info.st_mtime, Path(item.path)))
        if len(entries) <= keep:
            return
        entries.sort(key=lambda pair: pair[0], reverse=True)
        for _, stale in entries[keep:]:
            try:
                stale.unlink()
            except OSError:
                pass
    except OSError:
        pass


def write_crash_log(
    exc: BaseException,
    *,
    context: str = "app",
    provider: str = "",
    model: str = "",
    extra: dict[str, str] | None = None,
) -> Path | None:
    """Write a private, redacted traceback file and return its path, or None on error."""
    try:
        directory = crash_directory()
        storage.ensure_directory(directory, repair=True)
        now = datetime.now().astimezone()
        stamp = now.strftime("%Y%m%d-%H%M%S")
        path = directory / f"crash-{stamp}-{secrets.token_hex(4)}.log"

        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        if not tb_text.strip():
            tb_text = f"{type(exc).__name__}: {exc}\n"

        lines = [
            "# ISyCode Crash Traceback",
            f"timestamp: {now.isoformat(timespec='seconds')}",
            f"context: {str(context or 'app')[:120]}",
            f"exception: {type(exc).__name__}",
            f"message: {_sanitize(str(exc))[:500]}",
        ]
        if provider:
            lines.append(f"provider: {str(provider)[:80]}")
        if model:
            lines.append(f"model: {str(model)[:120]}")
        if extra:
            for key, value in extra.items():
                clean_key = "".join(ch for ch in str(key) if ch.isalnum() or ch in {"_", "-"})[:40]
                if clean_key:
                    lines.append(f"{clean_key}: {_sanitize(str(value))[:300]}")
        body = "\n".join(lines) + "\n\n" + _sanitize(tb_text)
        encoded = body.encode("utf-8", errors="replace")
        if len(encoded) > MAX_CRASH_BYTES:
            suffix = b"\n...[truncated]\n"
            encoded = encoded[: MAX_CRASH_BYTES - len(suffix)] + suffix

        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        fd = os.open(path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                storage.protect(path)
                stream.write(encoded)
                stream.flush()
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        _prune_old_logs(directory)
        return path
    except Exception:
        return None


__all__ = ["MAX_CRASH_BYTES", "MAX_RETAINED_LOGS", "crash_directory", "write_crash_log"]
