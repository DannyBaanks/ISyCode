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


def unavailable_reason() -> str | None:
    """Why compaction cannot run, in words for the person, or None if it can.

    Fail-closed callers show this instead of compacting in silence or
    dropping history: disabled and missing-binary are different fixes.
    """
    if os.environ.get("ISYCODE_ISYCOMPACT", "1").strip() == "0":
        return "isycompact está apagado (ISYCODE_ISYCOMPACT=0)"
    if binary_path() is None:
        return ("no se encontró el binario isycompact (ni en el repo, ni en el "
                "bundle, ni en el PATH; ISYCODE_ISYCOMPACT_BIN lo puede apuntar)")
    return None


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
    """The whole conversation as numbered plain text, never clipped.

    Las imágenes efímeras se sustituyen por placeholder+hash antes: el texto
    completo guardado en disco nunca lleva base64 de una captura.
    """
    from .mincmd import scrub_ephemeral_images
    result = _run("texto", scrub_ephemeral_images(messages), {})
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


_HINT = re.compile(r'(?:lee desde ahí, o )?busca lo que falte con `zigrep -n "texto" "([^"`]+)"`')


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


def read_full_text(directory: str, stem: str, path: object) -> str | None:
    """The text behind ``path`` when it is the one kept for ``stem``, or None.

    Agent tools never enter the host's folder; this opens only what the same
    conversation already said. One line of the result is one cited line.
    """
    if not directory or not stem or not isinstance(path, str):
        return None
    kept = Path(path)
    if kept.parent != Path(directory) or not re.fullmatch(re.escape(stem) + r"(?:-\d{1,2})?\.txt", kept.name):
        return None
    try:
        text = None if kept.is_symlink() else kept.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return None if text is None else re.sub("[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", " ", text)


def compact_history(messages: list[dict], *, texto_path: str | Path | None = None,
                    limite_chars: int | None = None, reciente_chars: int | None = None,
                    max_chars: int | None = None) -> list[dict] | None:
    """System, checkpoint and recent messages, or None to send as-is.

    Limits come from the environment so a small-window provider (the
    Adaption ceiling that motivated this) can tighten them without code:
    ISYCODE_ISYCOMPACT_LIMITE_CHARS / _RECIENTE_CHARS / _MAX_CHARS.
    Explicit limits are the manual /compact: the person asked now, so the
    ceiling scales to this history instead of waiting for the auto one.
    """
    def limit(name: str, default: int, explicit: int | None) -> int:
        if explicit is not None and explicit > 0:
            return explicit
        try:
            value = int(os.environ.get(name, ""))
        except ValueError:
            return default
        return value if value > 0 else default

    return _history(messages, {
        "max-chars": limit("ISYCODE_ISYCOMPACT_MAX_CHARS", 12_000, max_chars),
        "limite-chars": limit("ISYCODE_ISYCOMPACT_LIMITE_CHARS", 96_000, limite_chars),
        "reciente-chars": limit("ISYCODE_ISYCOMPACT_RECIENTE_CHARS", 32_000, reciente_chars),
        "herramienta-chars": 6_000,
        "texto": texto_path,
    })


def fit_history(messages: list[dict], budget_tokens: int, *,
                texto_path: str | Path | None = None) -> list[dict] | None:
    """``messages`` inside ``budget_tokens`` for the middle of a turn, or None.

    Lands at three quarters of the budget, like ``mincmd.compact_history``,
    so that the next steps do not compact again and the provider's cache
    lives. What the person asked last goes whole after the checkpoint when
    the cut left it behind.
    """
    from .mincmd import scrub_ephemeral_images
    messages = scrub_ephemeral_images(messages)
    head = 0
    while head < len(messages) and messages[head].get("role") in {"system", "developer"}:
        head += 1
    system = len(json.dumps(messages[:head], ensure_ascii=False))
    # Four characters a token, less what the JSON around the text adds.
    room = budget_tokens * 4 * 95 // 100 - system
    asked = next((message for message in reversed(messages[head:]) if _is_request(message)), None)
    asked_size = len(json.dumps(asked, ensure_ascii=False)) if asked else 0
    if asked_size > room // 4:
        asked, asked_size = None, 0  # the checkpoint carries as much of it as fits
    room -= asked_size
    if room < 8_000:
        return None
    checkpoint = min(12_000, room // 3)
    out = _history(messages, {
        "max-chars": checkpoint, "limite-chars": room,
        "reciente-chars": max(1, room * 3 // 4 - checkpoint),
        "herramienta-chars": 6_000, "texto": texto_path})
    if out is not None and asked is not None and asked not in out:
        out.insert(head + 1, asked)
    return out


def _is_request(message: dict) -> bool:
    content = message.get("content")
    if message.get("role") != "user" or not content:
        return False
    if isinstance(content, str):
        return not content.startswith(("[host]", "<conversation-checkpoint>"))
    return not any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)


def _history(messages: list[dict], options: dict) -> list[dict] | None:
    from .mincmd import scrub_ephemeral_images
    messages = scrub_ephemeral_images(messages)
    result = _run("historial", messages, options)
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
    return point_to_tools(compacted)
