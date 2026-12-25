"""Deterministic conversation compaction through the native isycompact engine.

The engine (``isycode/native/isycompact``, Zig on ZiGrep) compacts a message
array with rules instead of a model: the person's requests, the open errors
and the files are listed by rule and the rest of the budget is a greedy
weighted cover. The full numbered text is kept on disk, so nothing is lost:
the checkpoint cites its lines (L123) and ZiGrep finds the rest.

Contract, same as ``native_journal``: fail-closed toward the path that
already exists. When the binary is missing, disabled with
``ISYCODE_ISYCOMPACT=0``, times out, or returns anything that does not
validate, every function here returns ``None`` and callers keep their
previous behaviour (the AI summary in the TUI, the untouched history in
the IDE).

    python -m isycode.isycompact build    # needs zig 0.16 on PATH
    python -m isycode.isycompact status
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

NATIVE_DIR = Path(__file__).resolve().parent / "native" / "isycompact"
_EXE = "isycompact.exe" if os.name == "nt" else "isycompact"

# Checkpoint budget in characters (~3-4k tokens): what the AI summary used
# to cost in output, now spent deterministically.
DEFAULT_MAX_CHARS = 12_000
# `historial`: compact once the messages weigh more than this, keep this
# many characters of recent messages, clip older tool results to this.
DEFAULT_LIMITE_CHARS = 96_000
DEFAULT_RECIENTE_CHARS = 32_000
DEFAULT_HERRAMIENTA_CHARS = 6_000
_TIMEOUT_S = 10.0
_ROLES = {"system", "developer", "user", "assistant", "tool"}


def enabled() -> bool:
    return os.environ.get("ISYCODE_ISYCOMPACT", "1").strip() != "0"


def binary_path() -> Path | None:
    """The isycompact binary to run, or None when the old path must be used."""
    if not enabled():
        return None
    override = os.environ.get("ISYCODE_ISYCOMPACT_BIN", "").strip()
    candidates = [Path(override)] if override else []
    candidates.append(NATIVE_DIR / "zig-out" / "bin" / _EXE)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("isycompact")
    return Path(found) if found else None


def _run(mode: str, payload: bytes, options: dict[str, Any]) -> subprocess.CompletedProcess[bytes] | None:
    binary = binary_path()
    if binary is None:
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


def _payload(messages: list[dict]) -> bytes | None:
    try:
        return json.dumps(messages, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return None


def full_text(messages: list[dict]) -> str | None:
    """The whole conversation as numbered plain text, never clipped."""
    payload = _payload(messages)
    result = _run("texto", payload, {}) if payload is not None else None
    if result is None:
        return None
    text = result.stdout.decode("utf-8", errors="replace")
    return text if text.startswith("# Conversación completa (isycompact/") else None


def summarize(messages: list[dict], *, max_chars: int = DEFAULT_MAX_CHARS,
              texto_path: str | Path | None = None) -> str | None:
    """Markdown checkpoint with ISyCode's seven compaction headings."""
    payload = _payload(messages)
    if payload is None:
        return None
    result = _run("resumen", payload,
                  {"max-chars": max_chars, "texto": texto_path})
    if result is None:
        return None
    summary = result.stdout.decode("utf-8", errors="replace").strip()
    if not summary or "## Objective" not in summary:
        return None
    if len(summary) > max_chars + 512:  # headings slack; never trust blindly
        return None
    return summary


def history(messages: list[dict], *, limite_chars: int = DEFAULT_LIMITE_CHARS,
            reciente_chars: int = DEFAULT_RECIENTE_CHARS,
            herramienta_chars: int = DEFAULT_HERRAMIENTA_CHARS,
            max_chars: int = DEFAULT_MAX_CHARS,
            texto_path: str | Path | None = None) -> list[dict] | None:
    """The message array to send: system, checkpoint, recent messages.

    Returns None when nothing was cut or the result does not validate, so
    the caller sends the original history unchanged.
    """
    payload = _payload(messages)
    if payload is None:
        return None
    result = _run("historial", payload, {
        "max-chars": max_chars, "limite-chars": limite_chars,
        "reciente-chars": reciente_chars,
        "herramienta-chars": herramienta_chars, "texto": texto_path})
    if result is None:
        return None
    # stderr carries the receipt: corte=N antes=N despues=N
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
    # The newest message always survives verbatim.
    if messages and compacted[-1] != messages[-1]:
        return None
    return compacted


def write_full_text(directory: str | Path, stem: str, text: str) -> Path | None:
    """Keep the numbered full text on disk without breaking old citations.

    The text of a longer conversation starts with the text of its prefix,
    so a file only grows while the conversation does. After a compaction
    the numbering restarts; that text goes to ``<stem>-2.txt`` and so on,
    and the earlier checkpoint keeps citing the earlier file.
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


def build(optimize: str = "ReleaseFast") -> Path:
    """Build isycompact with zig where ``binary_path`` looks for it."""
    zig = shutil.which("zig")
    if zig is None:
        raise RuntimeError("zig 0.16 is not on PATH")
    subprocess.run([zig, "build", f"-Doptimize={optimize}"],
                   cwd=NATIVE_DIR, check=True)
    built = NATIVE_DIR / "zig-out" / "bin" / _EXE
    if not built.is_file():
        raise RuntimeError(f"zig build did not produce {built}")
    return built


def _main(argv: list[str]) -> int:
    command = argv[0] if argv else "status"
    if command == "build":
        print(build())
        return 0
    if command == "status":
        binary = binary_path()
        print(f"isycompact: {'on ' + str(binary) if binary else 'off (previous path)'}")
        return 0
    print("usage: python -m isycode.isycompact [build|status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
