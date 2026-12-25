"""Deterministic history compaction for the IDE, through isycompact.

The IDE does not import the ``isycode`` package, so this is the small half
of ``isycode.isycompact`` that the IDE needs: find the native binary (Zig
on ZiGrep, built from ``src/isycode/native/isycompact``), keep the full
numbered text on disk, and ask for the message array to send.

Fail-closed: missing binary, ``ISYCODE_ISYCOMPACT=0``, timeout or an
invalid result all return ``None`` and the caller sends the original
history unchanged. No model is called either way.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_EXE = "isycompact.exe" if os.name == "nt" else "isycompact"
_TIMEOUT_S = 10.0
_ROLES = {"system", "developer", "user", "assistant", "tool"}


def _candidates() -> list[Path]:
    override = os.environ.get("ISYCODE_ISYCOMPACT_BIN", "").strip()
    found = [Path(override)] if override else []
    here = Path(__file__).resolve()
    # Repo layout: ide/core/isycompact.py -> src/isycode/native/isycompact
    found.append(here.parents[2] / "src" / "isycode" / "native" / "isycompact"
                 / "zig-out" / "bin" / _EXE)
    # PyInstaller bundle: datas place the binary under isycompact/
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        found.append(Path(bundle) / "isycompact" / _EXE)
    found.append(Path(sys.executable).resolve().parent / "isycompact" / _EXE)
    return found


def binary_path() -> Path | None:
    if os.environ.get("ISYCODE_ISYCOMPACT", "1").strip() == "0":
        return None
    for candidate in _candidates():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("isycompact")
    return Path(found) if found else None


def _run(mode: str, messages: list[dict], options: dict) -> subprocess.CompletedProcess | None:
    binary = binary_path()
    if binary is None:
        return None
    try:
        payload = json.dumps(messages, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return None
    args = [str(binary), mode]
    for key, value in options.items():
        if value is None or value == "":
            continue
        args += [f"--{key}", str(value)]
    try:
        result = subprocess.run(args, input=payload, capture_output=True,
                                timeout=_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result if result.returncode == 0 else None


def full_text(messages: list[dict]) -> str | None:
    """The whole conversation as numbered plain text, never clipped."""
    result = _run("texto", messages, {})
    if result is None:
        return None
    text = result.stdout.decode("utf-8", errors="replace")
    return text if text.startswith("# Conversación completa (isycompact/") else None


def write_full_text(directory: str | Path, stem: str, text: str) -> Path | None:
    """Keep the numbered full text without breaking earlier citations.

    A longer conversation's text starts with its prefix's text, so a file
    only grows; after a compaction the numbering restarts and the new text
    goes to ``<stem>-2.txt`` and so on.
    """
    try:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass
        for index in range(1, 100):
            name = f"{stem}.txt" if index == 1 else f"{stem}-{index}.txt"
            path = folder / name
            if path.is_symlink():
                continue
            if path.exists():
                old = path.read_text(encoding="utf-8", errors="replace")
                if old == text:
                    return path
                if not text.startswith(old):
                    continue
            tmp = path.with_suffix(".txt.tmp")
            fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, path)
            return path
    except OSError:
        return None
    return None


_HINT = re.compile(r'busca lo que falte con `zigrep -n "texto" "([^"`]+)"`')


def point_to_tools(messages: list[dict]) -> list[dict]:
    """The engine tells the model to run zigrep; in the IDE it reads that text with its own tools."""
    out = []
    for message in messages:
        text = message.get("content")
        if isinstance(text, str) and "<conversation-checkpoint>" in text:
            message = {**message, "content": _HINT.sub(
                lambda found: ('léela con leer(accion="archivo", args={"path": "%s", "offset": 123}) o busca con '
                               'buscar(accion="texto", args={"pattern": "palabra", "path": "%s"})') % (found[1], found[1]), text)}
        out.append(message)
    return out


def compact_history(messages: list[dict], *, texto_path: str | Path | None = None) -> list[dict] | None:
    """System, checkpoint and recent messages, or None to send as-is.

    Limits come from the environment so a small-window provider (the
    Adaption ceiling that motivated this) can tighten them without code:
    ISYCODE_ISYCOMPACT_LIMITE_CHARS / _RECIENTE_CHARS / _MAX_CHARS.
    """
    def limit(name: str, default: int) -> int:
        try:
            value = int(os.environ.get(name, ""))
        except ValueError:
            return default
        return value if value > 0 else default

    result = _run("historial", messages, {
        "max-chars": limit("ISYCODE_ISYCOMPACT_MAX_CHARS", 12_000),
        "limite-chars": limit("ISYCODE_ISYCOMPACT_LIMITE_CHARS", 96_000),
        "reciente-chars": limit("ISYCODE_ISYCOMPACT_RECIENTE_CHARS", 32_000),
        "herramienta-chars": 6_000,
        "texto": texto_path,
    })
    if result is None:
        return None
    receipt = result.stderr.decode("utf-8", errors="replace")
    fields = dict(part.split("=", 1) for part in receipt.split() if "=" in part)
    try:
        cut, before, after = (int(fields["corte"]), int(fields["antes"]),
                              int(fields["despues"]))
    except (KeyError, ValueError):
        return None
    if cut <= 0 or after >= before:
        return None
    try:
        compacted = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(compacted, list) or not compacted:
        return None
    if any(not isinstance(m, dict) or m.get("role") not in _ROLES
           for m in compacted):
        return None
    if messages and compacted[-1] != messages[-1]:
        return None
    return compacted
