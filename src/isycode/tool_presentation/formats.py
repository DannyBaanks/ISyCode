"""Universal aesthetic format presenter for command/tool output (JSON, Diff, Code).

Display only. Acts as a bounded, safe fallback when no specific ISyCo tool
presenter matched: turns raw one-line JSON blobs (e.g. ``gh pr view --json``),
unified diffs, and source code snippets (``.py``, ``.zig``, ``.ts``, ``.toml``,
``.yaml``, ``.md``, etc.) into clean, syntax-highlighted Rich ``Text`` cards
while preserving ``Space`` cycling between structured view, raw text, and
collapsed summary.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import PurePath
import re
import shlex
from typing import Any, Sequence

from rich.syntax import Syntax
from rich.text import Text

from isycode.tool_presentation import ToolIdentity
from isycode.tool_presentation.sanitize import clean as _sanitize_clean, clip as _sanitize_clip
from isycode.tui_theme import CYAN, GREEN, MUTED, RED, TEXT, YELLOW


def clean_line(text: str, *, limit: int = 400) -> str:
    clipped, _ = _sanitize_clip(_sanitize_clean(text), limit=limit)
    return clipped

MAX_FORMAT_BYTES = 128 * 1024
MAX_JSON_DEPTH = 6
MAX_JSON_ITEMS = 60
MAX_JSON_MULTILINE_LINES = 40
MAX_CODE_LINES = 160
MAX_DIFF_LINES = 200
ACCENT_PURPLE = "#bb8cff"

JSON_IDENTITY = ToolIdentity("format-json", "{}", "[json]", "JSON", CYAN)
DIFF_IDENTITY = ToolIdentity("format-diff", "±", "[diff]", "Diff", ACCENT_PURPLE)

EXT_TO_LEXER: dict[str, tuple[str, str]] = {
    ".py": ("python", "Python"),
    ".pyi": ("python", "Python"),
    ".zig": ("zig", "Zig"),
    ".ts": ("typescript", "TypeScript"),
    ".tsx": ("tsx", "TSX"),
    ".js": ("javascript", "JavaScript"),
    ".jsx": ("jsx", "JSX"),
    ".rs": ("rust", "Rust"),
    ".go": ("go", "Go"),
    ".sh": ("bash", "Shell"),
    ".bash": ("bash", "Shell"),
    ".zsh": ("bash", "Shell"),
    ".toml": ("toml", "TOML"),
    ".yaml": ("yaml", "YAML"),
    ".yml": ("yaml", "YAML"),
    ".md": ("markdown", "Markdown"),
    ".sql": ("sql", "SQL"),
    ".css": ("css", "CSS"),
    ".html": ("html", "HTML"),
    ".c": ("c", "C"),
    ".h": ("c", "C"),
    ".cpp": ("cpp", "C++"),
    ".hpp": ("cpp", "C++"),
    ".json": ("json", "JSON"),
}

_PRIORITY_KEYS = ("number", "id", "name", "title", "state", "status", "conclusion", "mergeable", "ok", "error")
_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_FILE_EXT_RE = re.compile(
    r"(?:^|[\s'\"=:(])([A-Za-z0-9_./~-]+\.(?:pyi?|zig|tsx?|jsx?|rs|go|sh|bash|zsh|toml|ya?ml|md|sql|css|html|c|h|cpp|hpp))(?=$|[\s'\"():,])"
)


@dataclass(frozen=True)
class FormatPresentation:
    """Rendered fallback presentation for structured content formats."""
    identity: ToolIdentity
    summary: str
    collapsed: Text
    expanded: Text


def _code_identity(label: str, lexer: str) -> ToolIdentity:
    return ToolIdentity(f"format-{lexer}", "◇", f"[{lexer[:4]}]", label, CYAN)


def _strip_ansi_and_controls(text: str) -> str:
    return "\n".join(clean_line(line, limit=4096) for line in text.splitlines())


# ---------------------------------------------------------------- JSON / JSONL
def _extract_json_payload(raw: str) -> tuple[str, Any, str] | None:
    """Extract a JSON object/array (or JSONL stream) even with a short prefix/suffix line."""
    text = raw.strip()
    if not text or len(text) > MAX_FORMAT_BYTES:
        return None
    # 1. Whole payload is valid JSON object or array
    if text[0] in "{[":
        try:
            value = json.loads(text)
            if isinstance(value, (dict, list)):
                return "", value, ""
        except json.JSONDecodeError:
            pass
    # 2. JSONL: every non-empty line is a JSON object/array (at least 2 lines)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) >= 2 and all(line[0] in "{[" for line in lines):
        items = []
        ok = True
        for line in lines[:MAX_JSON_ITEMS]:
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                ok = False
                break
            if not isinstance(parsed, (dict, list)):
                ok = False
                break
            items.append(parsed)
        if ok and items:
            extra = max(0, len(lines) - len(items))
            suffix = f"… +{extra} líneas JSONL más" if extra else ""
            return "", items, suffix
    # 3. Single JSON object/array embedded after a short header (e.g. `=== CI ===\n{...}`)
    for idx, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith(("{", "[")) and stripped.endswith(("}", "]")):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, (dict, list)):
                all_lines = text.splitlines()
                prefix = "\n".join(all_lines[:idx]).strip()
                suffix = "\n".join(all_lines[idx + 1:]).strip()
                # Only treat as JSON card if JSON is the dominant content
                if len(stripped) >= max(24, len(prefix)):
                    return prefix, parsed, suffix
    return None


def _scalar_inline(value: Any, *, max_len: int = 80) -> tuple[str, str]:
    if value is None:
        return "null", MUTED
    if isinstance(value, bool):
        return ("true", GREEN) if value else ("false", RED)
    if isinstance(value, (int, float)):
        return str(value), YELLOW
    s = clean_line(str(value), limit=max_len)
    if len(str(value)) > max_len:
        s = s.rstrip() + "…"
    return s, TEXT


def _json_summary(value: Any) -> str:
    if isinstance(value, dict):
        n = len(value)
        highlights = []
        for k in _PRIORITY_KEYS:
            if k in value and not isinstance(value[k], (dict, list)):
                val, _ = _scalar_inline(value[k], max_len=36)
                highlights.append(f"{k}={val}")
            if len(highlights) >= 3:
                break
        extra = f" · {' · '.join(highlights)}" if highlights else ""
        return f"JSON · {n} {'campo' if n == 1 else 'campos'}{extra}"
    if isinstance(value, list):
        n = len(value)
        return f"JSON · {n} {'elemento' if n == 1 else 'elementos'}"
    return "JSON"


def _append_multiline_string(out: Text, text: str, indent: str, *, ascii_only: bool) -> None:
    bar = "| " if ascii_only else "│ "
    raw_lines = text.splitlines()
    shown = raw_lines[:MAX_JSON_MULTILINE_LINES]
    for line in shown:
        cleaned = clean_line(line, limit=240)
        out.append(indent + bar, style=MUTED)
        if cleaned.startswith("#"):
            out.append(cleaned + "\n", style=f"bold {ACCENT_PURPLE}")
        elif cleaned.startswith(("- ", "* ", "• ")):
            out.append(cleaned[:2], style=CYAN)
            out.append(cleaned[2:] + "\n", style=TEXT)
        else:
            out.append(cleaned + "\n", style=TEXT)
    if len(raw_lines) > MAX_JSON_MULTILINE_LINES:
        out.append(f"{indent}{bar}… +{len(raw_lines) - MAX_JSON_MULTILINE_LINES} líneas más\n", style=MUTED)


def _render_json_value(out: Text, value: Any, *, depth: int, ascii_only: bool) -> None:
    indent = "  " * depth
    if depth >= MAX_JSON_DEPTH:
        out.append(indent + clean_line(json.dumps(value, ensure_ascii=False), limit=120) + "\n", style=MUTED)
        return
    if isinstance(value, dict):
        if not value:
            out.append(indent + "{}\n", style=MUTED)
            return
        items = list(value.items())
        for key, val in items[:MAX_JSON_ITEMS]:
            k_clean = clean_line(str(key), limit=80)
            out.append(indent, style=MUTED)
            out.append(k_clean, style=f"bold {CYAN}" if depth == 0 else CYAN)
            if isinstance(val, dict):
                if not val:
                    out.append(": {}\n", style=MUTED)
                else:
                    out.append(f" ({len(val)})\n", style=MUTED)
                    _render_json_value(out, val, depth=depth + 1, ascii_only=ascii_only)
            elif isinstance(val, list):
                if not val:
                    out.append(": []\n", style=MUTED)
                elif all(not isinstance(x, (dict, list)) for x in val) and len(val) <= 8:
                    out.append(": ", style=MUTED)
                    for idx, elem in enumerate(val):
                        if idx:
                            out.append(", ", style=MUTED)
                        s, st = _scalar_inline(elem, max_len=48)
                        out.append(s, style=st)
                    out.append("\n")
                else:
                    out.append(f" [{len(val)}]\n", style=MUTED)
                    _render_json_value(out, val, depth=depth + 1, ascii_only=ascii_only)
            elif isinstance(val, str) and ("\n" in val or len(val) > 120):
                out.append(":\n", style=MUTED)
                _append_multiline_string(out, val, indent + "  ", ascii_only=ascii_only)
            else:
                out.append(": ", style=MUTED)
                s, st = _scalar_inline(val, max_len=120)
                out.append(s + "\n", style=st)
        if len(items) > MAX_JSON_ITEMS:
            out.append(f"{indent}… +{len(items) - MAX_JSON_ITEMS} campos más\n", style=MUTED)
        return
    if isinstance(value, list):
        if not value:
            out.append(indent + "[]\n", style=MUTED)
            return
        bullet = "- " if ascii_only else "• "
        for idx, elem in enumerate(value[:MAX_JSON_ITEMS]):
            if isinstance(elem, (dict, list)):
                out.append(f"{indent}{bullet}[{idx}]\n", style=ACCENT_PURPLE)
                _render_json_value(out, elem, depth=depth + 1, ascii_only=ascii_only)
            else:
                out.append(indent + bullet, style=MUTED)
                s, st = _scalar_inline(elem, max_len=120)
                out.append(s + "\n", style=st)
        if len(value) > MAX_JSON_ITEMS:
            out.append(f"{indent}… +{len(value) - MAX_JSON_ITEMS} elementos más\n", style=MUTED)
        return
    s, st = _scalar_inline(value, max_len=120)
    out.append(indent + s + "\n", style=st)


def _present_json(raw: str, *, ascii_only: bool) -> FormatPresentation | None:
    extracted = _extract_json_payload(raw)
    if extracted is None:
        return None
    prefix, value, suffix = extracted
    summary = _json_summary(value)

    collapsed = Text(summary, style=f"bold {TEXT}")
    if isinstance(value, dict) and value:
        preview_pairs = []
        for k, v in list(value.items())[:4]:
            val_s, _ = _scalar_inline(v if not isinstance(v, (dict, list)) else f"{type(v).__name__}({len(v)})", max_len=32)
            preview_pairs.append((clean_line(str(k), limit=24), val_s))
        collapsed.append("\n")
        for idx, (k, v) in enumerate(preview_pairs):
            if idx:
                collapsed.append("  ·  ", style=MUTED)
            collapsed.append(k + ": ", style=CYAN)
            collapsed.append(v, style=TEXT)
    elif isinstance(value, list) and value:
        first = value[0]
        first_s = _json_summary(first) if isinstance(first, (dict, list)) else _scalar_inline(first, max_len=60)[0]
        collapsed.append("\n  " + first_s, style=MUTED)

    expanded = Text(summary + "\n", style=f"bold {TEXT}")
    if prefix:
        expanded.append("\n" + _strip_ansi_and_controls(prefix) + "\n", style=MUTED)
    expanded.append("\n")
    _render_json_value(expanded, value, depth=0, ascii_only=ascii_only)
    if suffix:
        expanded.append("\n" + _strip_ansi_and_controls(suffix), style=MUTED)
    expanded.rstrip()
    return FormatPresentation(JSON_IDENTITY, summary, collapsed, expanded)


# ---------------------------------------------------------------- Unified Diff
def _present_diff(raw: str, *, ascii_only: bool) -> FormatPresentation | None:
    lines = raw.splitlines()
    if len(lines) < 3:
        return None
    has_diff_git = any(line.startswith("diff --git ") for line in lines[:20])
    has_hunk = any(line.startswith("@@ ") for line in lines[:40])
    has_headers = any(line.startswith("--- ") for line in lines[:20]) and any(line.startswith("+++ ") for line in lines[:20])
    if not (has_diff_git or (has_hunk and has_headers)):
        return None

    files: list[str] = []
    adds = dels = 0
    for line in lines:
        m = _DIFF_FILE_RE.match(line)
        if m:
            files.append(m.group(2))
        elif line.startswith("+") and not line.startswith("+++"):
            adds += 1
        elif line.startswith("-") and not line.startswith("---"):
            dels += 1
    file_count = len(files)
    summary = (
        f"Diff · {file_count} {'archivo' if file_count == 1 else 'archivos'} (+{adds} / -{dels})"
        if file_count else f"Diff · +{adds} / -{dels}"
    )

    collapsed = Text(summary, style=f"bold {TEXT}")
    if files:
        collapsed.append("\n  " + ", ".join(clean_line(f, limit=48) for f in files[:4]), style=MUTED)
        if len(files) > 4:
            collapsed.append(f" … +{len(files) - 4}", style=MUTED)

    expanded = Text(summary + "\n\n", style=f"bold {TEXT}")
    bar = "| " if ascii_only else "│ "
    for line in lines[:MAX_DIFF_LINES]:
        cleaned = clean_line(line, limit=240)
        if cleaned.startswith("diff --git "):
            m = _DIFF_FILE_RE.match(cleaned)
            label = m.group(2) if m else cleaned
            expanded.append(f"\n{label}\n", style=f"bold {CYAN}")
        elif cleaned.startswith(("index ", "--- ", "+++ ")):
            expanded.append(bar + cleaned + "\n", style=MUTED)
        elif cleaned.startswith("@@"):
            expanded.append(bar + cleaned + "\n", style=ACCENT_PURPLE)
        elif cleaned.startswith("+"):
            expanded.append(bar + cleaned + "\n", style=GREEN)
        elif cleaned.startswith("-"):
            expanded.append(bar + cleaned + "\n", style=RED)
        else:
            expanded.append(bar + cleaned + "\n", style=TEXT)
    if len(lines) > MAX_DIFF_LINES:
        expanded.append(f"\n… +{len(lines) - MAX_DIFF_LINES} líneas más", style=MUTED)
    expanded.rstrip()
    return FormatPresentation(DIFF_IDENTITY, summary, collapsed, expanded)


# ---------------------------------------------------------------- Source Code
def _detect_code_language(command: str, raw: str) -> tuple[str, str, str] | None:
    """Return (lexer, label, path_hint) when the output is clearly source code."""
    # 1. Path with known code extension in the command (e.g. `cat foo.py`, `sed ... bar.zig`)
    for match in _FILE_EXT_RE.finditer(command or ""):
        candidate = match.group(1)
        ext = PurePath(candidate).suffix.lower()
        if ext in EXT_TO_LEXER and ext != ".json":
            lexer, label = EXT_TO_LEXER[ext]
            return lexer, label, candidate
    # 2. Safe content signatures (shebang or strong language markers)
    lines = raw.splitlines()
    if len(lines) < 2:
        return None
    first = lines[0].strip()
    if first.startswith("#!") and "python" in first:
        return "python", "Python", ""
    if first.startswith("#!") and ("bash" in first or first.endswith("/sh")):
        return "bash", "Shell", ""
    sample = "\n".join(lines[:30])
    if re.search(r'^\s*const\s+\w+\s*=\s*@import\("', sample, re.MULTILINE):
        return "zig", "Zig", ""
    if (re.search(r"^\s*(?:async\s+)?def\s+\w+\s*\(", sample, re.MULTILINE)
            and re.search(r"^\s*(?:from\s+\S+\s+import|import\s+\S+|class\s+\w+|return\b)", sample, re.MULTILINE)):
        return "python", "Python", ""
    return None


def _present_code(raw: str, command: str, *, ascii_only: bool) -> FormatPresentation | None:
    if not raw.strip() or len(raw) > MAX_FORMAT_BYTES:
        return None
    detected = _detect_code_language(command, raw)
    if detected is None:
        return None
    lexer, label, path_hint = detected
    lines = raw.splitlines()
    if not lines:
        return None
    # Strip control characters while keeping exact line structure for Syntax.highlight
    sanitized_lines = [clean_line(line, limit=400) for line in lines[:MAX_CODE_LINES]]
    shown_code = "\n".join(sanitized_lines)
    total = len(lines)
    name_part = f" · {clean_line(path_hint, limit=60)}" if path_hint else ""
    summary = f"{label}{name_part} · {total} {'línea' if total == 1 else 'líneas'}"

    collapsed = Text(summary, style=f"bold {TEXT}")
    first_nonempty = next((ln.strip() for ln in sanitized_lines if ln.strip()), "")
    if first_nonempty:
        collapsed.append("\n  " + first_nonempty[:96], style=MUTED)

    expanded = Text(summary + "\n\n", style=f"bold {TEXT}")
    bar = "|" if ascii_only else "│"
    width = len(str(len(sanitized_lines)))
    try:
        highlighted = Syntax(shown_code, lexer, theme="monokai", background_color="default").highlight(shown_code)
        hl_lines = highlighted.split("\n")
    except Exception:
        hl_lines = [Text(ln, style=TEXT) for ln in sanitized_lines]
    for idx, line_text in enumerate(hl_lines[:len(sanitized_lines)], start=1):
        expanded.append(f"  {str(idx).rjust(width)} {bar} ", style=MUTED)
        expanded.append_text(line_text)
        expanded.append("\n")
    if total > MAX_CODE_LINES:
        expanded.append(f"\n  … +{total - MAX_CODE_LINES} líneas más", style=MUTED)
    expanded.rstrip()
    return FormatPresentation(_code_identity(label, lexer), summary, collapsed, expanded)


# ---------------------------------------------------------------- Public API
def present_format(
    output: str,
    *,
    command: str = "",
    argv: Sequence[str] | None = None,
    exit_code: int | None = None,
    truncated: bool = False,
    ascii_only: bool = False,
) -> FormatPresentation | None:
    """Detect and render JSON, unified diff, or source code output aesthetically."""
    if not output or not output.strip():
        return None
    cmd_text = command or (shlex.join(argv) if argv else "")
    for builder in (
        lambda: _present_json(output, ascii_only=ascii_only),
        lambda: _present_diff(output, ascii_only=ascii_only),
        lambda: _present_code(output, cmd_text, ascii_only=ascii_only),
    ):
        try:
            result = builder()
        except Exception:
            result = None
        if result is not None:
            return result
    return None
