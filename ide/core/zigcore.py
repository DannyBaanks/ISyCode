"""Núcleo Zig de la IDE: ZiGrep busca, ZiGit lee git, isyctx cuenta/compacta.

Qt sigue pintando y Python orquesta; lo que duele en Python corre en Zig
cuando el binario está, con fallback honesto a la implementación Python/git
cuando falta o falla. Escrituras git siempre por git/gh.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from core.sensitive_paths import has_sensitive_path_part

_cache: dict[str, str | None] = {}


def _find(name: str, env: str, candidates: tuple[Path, ...]) -> str | None:
    if name in _cache:
        return _cache[name]
    found = os.environ.get(env) or shutil.which(name)
    if not found:
        found = next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)
    _cache[name] = found
    return found


def _is_zigrep(path: str) -> bool:
    """gzip installs another ``zgrep``: only the answer to --version tells them apart."""
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and re.match(r"(zgrep|zig+rep) v?\d+\.\d+", out.stdout.strip()) is not None


def find_zgrep() -> str | None:
    if "zgrep" not in _cache:
        found = [os.environ.get("ISYCODE_ZGREP"), *map(shutil.which, ("zigrep", "ziggrep", "zgrep"))]
        _cache["zgrep"] = next((path for path in found if path and _is_zigrep(path)), None)
    return _cache["zgrep"]


def find_zigit() -> str | None:
    home = Path.home()
    return _find("zigit", "ISYCODE_ZIGIT", (
        home / "Development/ISyCo_Git/ZiGit/zig-out/bin/zigit",
    ))


def find_isyctx() -> str | None:
    here = Path(__file__).resolve().parent.parent  # ide/
    return _find("isyctx", "ISYCODE_ISYCTX", (
        here / "zig/zig-out/bin/isyctx",
        Path.home() / ".local/share/isycode-ide-app/repo/ide/zig/zig-out/bin/isyctx",
    ))


def search_text(pattern: str, root: Path, rel: str = ".", limit: int = 30) -> dict | None:
    """Búsqueda literal con ZiGrep; None si no está o falla (fallback Python)."""
    zgrep = find_zgrep()
    if not zgrep:
        return None
    argv = [zgrep, "-F", "--json", f"--max-results={limit + 1}",
            "--exclude=.env*", "--exclude=*.pem", "--exclude=*.key",
            "--", pattern, rel]
    try:
        out = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode not in (0, 1):
        return None
    matches, truncated = [], False
    for line in out.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "summary" and event.get("truncated"):
            truncated = True
        if event.get("type") != "match":
            continue
        path = str(event.get("path", ""))
        if has_sensitive_path_part(path):
            continue
        if len(matches) >= limit:
            truncated = True
            break
        matches.append({"path": path, "line": int(event.get("line", 0)),
                        "text": str(event.get("text", ""))[:300]})
    return {"matches": matches, "truncated": truncated, "engine": "zigrep",
            "syntax": "literal",
            "hint": "Narrow path if truncated; no matches only applies to scanned readable files."}


def _isyctx(mode: str, text: str, extra: str | None = None) -> str | None:
    binary = find_isyctx()
    if not binary:
        return None
    argv = [binary, mode] + ([extra] if extra else [])
    try:
        out = subprocess.run(argv, input=text, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def estimate_tokens_zig(text: str, floor: bool = False) -> int | None:
    out = _isyctx("tokens_floor" if floor else "tokens", text)
    try:
        return int(out.strip()) if out is not None else None
    except ValueError:
        return None


def compact_text_zig(text: str, limit: int) -> str | None:
    return _isyctx("compact", text, str(limit))
