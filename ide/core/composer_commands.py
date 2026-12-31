"""Gramática del composer GUI: ``/comando``, ``@archivo`` y ``!shell``.

Núcleo puro y fail-closed compartido por paleta Ctrl+K, slash del composer
y botones: un solo registro de comandos, sin ejecutar nada por sí mismo.
Los handlers viven en MainWindow; aquí solo se parsea, se buscan archivos
del workspace y se cargan comandos custom ``.md`` con límites duros.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from core.sensitive_paths import has_sensitive_path_part

COMMAND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
MENTION_RE = re.compile(r"(?<![\w@/])@((?:\.{0,2}/)?[A-Za-z0-9_\-][A-Za-z0-9_.\-/]*)")
MAX_MENTIONS = 5
MAX_CUSTOM_COMMANDS = 100
MAX_CUSTOM_BYTES = 32 * 1024
MAX_SCAN_ENTRIES = 15_000
CUSTOM_DIRS = (".isycode/commands", ".isycode-commands")
SKIP_DIRS = frozenset({".git", ".isycode-ide", ".isyvm", ".venv", "venv", ".venv_linux",
                       "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
                       ".ruff_cache", ".cache", "dist", "build", ".tox", ".idea",
                       ".vscode-server"})


@dataclass(frozen=True)
class CommandSpec:
    """Un comando del registro único (paleta = slash = botones)."""

    id: str
    slash: str                 # sin '/', p. ej. "models"
    title: str
    description: str = ""
    icon: str = "[/]"          # icono ASCII, sin emojis
    category: str = "General"
    aliases: tuple[str, ...] = ()
    args_hint: str = ""
    live: bool = False         # vista/estado: corre durante streaming
    needs_args: bool = False   # paleta inserta /slash en vez de ejecutar
    custom: bool = False
    template: str = ""         # solo custom .md
    handler: Callable[[str], None] | None = field(default=None, compare=False, repr=False)

    @property
    def label(self) -> str:
        return f"{self.icon} /{self.slash}"

    @property
    def match_text(self) -> str:
        return " ".join([self.slash, *self.aliases, self.title, self.description,
                         self.category]).strip()


class CommandRegistry:
    """Registro único: la paleta, el slash y los botones leen de aquí."""

    def __init__(self) -> None:
        self._specs: list[CommandSpec] = []
        self._by_name: dict[str, CommandSpec] = {}

    def register(self, spec: CommandSpec) -> CommandSpec:
        for name in (spec.slash, *spec.aliases):
            if name in self._by_name:
                raise ValueError(f"comando duplicado: /{name}")
        self._specs.append(spec)
        for name in (spec.slash, *spec.aliases):
            self._by_name[name] = spec
        return spec

    def add(self, slash: str, title: str, handler, **kw) -> CommandSpec:
        return self.register(CommandSpec(id=kw.pop("id", slash), slash=slash,
                                         title=title, handler=handler, **kw))

    def get(self, name: str) -> CommandSpec | None:
        return self._by_name.get((name or "").strip().lower().lstrip("/"))

    def all(self) -> list[CommandSpec]:
        return list(self._specs)

    def names(self) -> set[str]:
        return set(self._by_name)

    def search(self, query: str, limit: int = 12) -> list[CommandSpec]:
        q = (query or "").strip().lower().lstrip("/")
        if not q:
            return self._specs[:limit]
        scored = []
        for index, spec in enumerate(self._specs):
            names = (spec.slash, *spec.aliases)
            if q in names:
                score = 0
            elif any(name.startswith(q) for name in names):
                score = 1
            elif q in spec.match_text.lower():
                score = 2
            else:
                continue
            scored.append((score, index, spec))
        scored.sort(key=lambda row: (row[0], row[1]))
        return [spec for _s, _i, spec in scored[:limit]]


@dataclass(frozen=True)
class ParsedPrompt:
    kind: str                  # "prompt" | "slash" | "shell" | "unknown_slash"
    text: str = ""
    name: str = ""
    args: str = ""
    command: str = ""          # shell sin '!'


def parse_prompt(text: str, known: Iterable[str] = ()) -> ParsedPrompt:
    """Clasifica el envío. Una ruta absoluta (/home/...) nunca es slash."""
    raw = (text or "").strip()
    if raw.startswith("!") and len(raw) > 1 and not raw.startswith("!="):
        return ParsedPrompt("shell", text=raw, command=raw[1:].strip())
    if raw.startswith("/"):
        first, _sep, rest = raw.partition(" ")
        name = first[1:].lower()
        known_set = {str(k).lower().lstrip("/") for k in known}
        if name in known_set:
            return ParsedPrompt("slash", text=raw, name=name, args=rest.strip())
        # Ruta de filesystem: /home/user/x, ./x ya no entra; tampoco /usr/bin.
        if "/" in first[1:] or Path(first).exists():
            return ParsedPrompt("prompt", text=raw)
        if COMMAND_NAME_RE.match(name):
            return ParsedPrompt("unknown_slash", text=raw, name=name, args=rest.strip())
    return ParsedPrompt("prompt", text=raw)


class MentionNotAFile(ValueError):
    """An @word that names no file of the project: ordinary text, not a mistake."""


def find_mentions(text: str, limit: int = MAX_MENTIONS) -> list[str]:
    found: list[str] = []
    for match in MENTION_RE.finditer(text or ""):
        path = match.group(1).rstrip(".,;:)!?").removeprefix("./")
        if path and path not in found:
            found.append(path)
        if len(found) >= limit:
            break
    return found


def resolve_mention(root: str | Path, mention: str) -> Path:
    """@archivo seguro: dentro del workspace, regular, no sensible, sin symlink."""
    root = Path(root).resolve()
    rel = Path(mention)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"@{mention}: fuera del workspace")
    candidate = root / rel
    # Sin seguir symlinks en ningún tramo: un enlace no saca del workspace.
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        try:
            info = cursor.lstat()
        except OSError:
            raise MentionNotAFile(f"@{mention}: no es un archivo de este proyecto") from None
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"@{mention}: symlink denegado")
    if has_sensitive_path_part(rel):
        raise ValueError(f"@{mention}: puede tener claves y no se adjunta")
    if not stat.S_ISREG(info.st_mode):
        raise MentionNotAFile(f"@{mention}: no es un archivo")
    resolved = candidate.resolve()
    if root not in resolved.parents:
        raise ValueError(f"@{mention}: fuera del workspace")
    return resolved


def scan_workspace_files(root: str | Path, limit: int = MAX_SCAN_ENTRIES) -> list[str]:
    """Lista acotada de archivos relativos para @; salta sensibles y vendored."""
    root = Path(root).resolve()
    files: list[str] = []
    if not root.is_dir():
        return files
    stack = [root]
    visited = 0
    while stack and len(files) < limit:
        folder = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            visited += 1
            if visited > limit * 4:
                return files
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS and not has_sensitive_path_part(Path(entry.name)):
                        stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    rel = Path(entry.path).relative_to(root)
                    if not has_sensitive_path_part(rel):
                        files.append(rel.as_posix())
                        if len(files) >= limit:
                            break
            except OSError:
                continue
    return sorted(files)


def search_files(files: Iterable[str], query: str, limit: int = 12) -> list[str]:
    q = (query or "").strip().lower().lstrip("@")
    rows = list(files)
    if not q:
        return rows[:limit]
    def score(path: str) -> tuple[int, int, str]:
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        if name.startswith(q):
            return (0, len(path), low)
        if q in name:
            return (1, len(path), low)
        if q in low:
            return (2, len(path), low)
        return (3, len(path), low)
    return sorted((p for p in rows if q in p.lower()), key=score)[:limit]


def _description(template: str) -> str:
    for line in template.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:100]
    return "Comando custom del workspace"


def load_custom_commands(root: str | Path, reserved: Iterable[str] = ()) -> list[CommandSpec]:
    """Custom .md del workspace: .isycode/commands y legacy .isycode-commands.

    Límites: 100 archivos, 32 KiB c/u, nombre válido, sin symlinks, nunca
    pisan un builtin. Son plantillas de prompt: no otorgan permisos.
    """
    root = Path(root).resolve()
    reserved_set = {str(r).lower().lstrip("/") for r in reserved}
    found: dict[str, CommandSpec] = {}
    for dirname in CUSTOM_DIRS:
        folder = root / dirname
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for path in entries[:MAX_CUSTOM_COMMANDS]:
            if path.suffix.lower() != ".md":
                continue
            name = path.stem.lower()
            if (not COMMAND_NAME_RE.match(name) or name in reserved_set
                    or name in found):
                continue
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CUSTOM_BYTES:
                    continue
                template = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                continue
            if not template:
                continue
            found[name] = CommandSpec(
                id=f"custom:{name}", slash=name, title=f"/{name} · custom",
                description=_description(template), icon="[*]", category="Custom",
                args_hint="[argumentos]", custom=True, template=template)
            if len(found) >= MAX_CUSTOM_COMMANDS:
                return list(found.values())
    return list(found.values())


def render_custom(spec: CommandSpec, args: str) -> str:
    if "$ARGUMENTS" in spec.template:
        return spec.template.replace("$ARGUMENTS", (args or "").strip())
    return spec.template + (f"\n\n{args.strip()}" if (args or "").strip() else "")


def bash2_wrapped(command: str) -> str:
    """La misma envoltura fail-closed que ejecutar(bash2) del modelo."""
    import shlex
    quoted = shlex.quote(command)
    return (
        'bash2_bin="${ISYCODE_BASH2:-}"; '
        '[ -x "$bash2_bin" ] || bash2_bin="tools/isywatch/bash2"; '
        '[ -x "$bash2_bin" ] || bash2_bin="$HOME/Development/ISyCo/tools/isywatch/bash2"; '
        '[ -x "$bash2_bin" ] || bash2_bin="$(command -v bash2 || true)"; '
        '[ -x "$bash2_bin" ] || { echo "BASH2_UNAVAILABLE: no se encontró bash2; no se usó bash directo" >&2; exit 127; }; '
        f'exec "$bash2_bin" --stream {quoted}'
    )


# --- recibos del composer (hash-chain, sin comando ni salida en claro) ----
_LOCK = threading.Lock()
_GENESIS = "0" * 64
_FIELDS = ("ts", "action", "name", "approval", "result", "exit_code",
           "command_hash", "command_len", "output_hash", "output_bytes",
           "detail")


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "composer-receipts.jsonl"


def _digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return _GENESIS
    for line in reversed(lines):
        if line.strip():
            try:
                return str(json.loads(line).get("hash") or _GENESIS)
            except ValueError:
                return _GENESIS
    return _GENESIS


def append_receipt(workspace, *, action, name="", approval="", result="",
                   exit_code=None, command="", output=b"", detail="") -> dict:
    if isinstance(output, str):
        output = output.encode("utf-8", "replace")
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": str(action)[:40], "name": str(name)[:60],
        "approval": str(approval)[:40], "result": str(result)[:40],
        "exit_code": int(exit_code) if type(exit_code) is int else None,
        "command_hash": hashlib.sha256(command.encode()).hexdigest() if command else "",
        "command_len": len(command or ""),
        "output_hash": hashlib.sha256(output).hexdigest() if output else "",
        "output_bytes": len(output or b""),
        "detail": " ".join(str(detail).split())[:300],
    }
    path = receipts_path(workspace)
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        record["prev_hash"] = _last_hash(path)
        record["hash"] = _digest(record)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify_chain(path) -> tuple[bool, int, str]:
    path = Path(path)
    if not path.exists():
        return True, 0, ""
    prev, count = _GENESIS, 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return False, count, f"línea {number}: JSON inválido"
        if record.get("prev_hash") != prev:
            return False, count, f"línea {number}: prev_hash no encadena"
        body = {key: record[key] for key in _FIELDS if key in record}
        body["prev_hash"] = record.get("prev_hash", "")
        if _digest(body) != record.get("hash"):
            return False, count, f"línea {number}: hash no coincide (editado)"
        prev, count = record["hash"], count + 1
    return True, count, ""
