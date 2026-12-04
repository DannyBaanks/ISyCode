"""Shared, bounded helpers for the integration parsers (phases B–E). Display only.

Every string that reaches a ``ResultLine`` or a summary went through
``clean`` + ``clip``: tool output and MCP/bridge results are untrusted data, so
ANSI/OSC, controls, bidi tricks and markup stay inert, and nothing is longer
than one display line.
"""
from __future__ import annotations

import json

from isycode.localization import tr
from isycode.tool_presentation.sanitize import bounded_lines, clean, clip

MAX_ROWS = 40          # rows kept per group in the structured view
MAX_GROUPS = 40
MAX_RESULT_CHARS = 512 * 1024


def line(text: str, limit: int = 400) -> str:
    """One sanitized, clipped display line."""
    return clip(clean(str(text)), limit)[0]


def row(text: str, bullet: str = "", spans=()):
    from isycode.tool_presentation import ResultLine
    return ResultLine(None, line(text), tuple(spans), False, line(bullet, 40))


def group(path: str, rows, *, count: int = 0, hidden: int = 0):
    from isycode.tool_presentation import ResultGroup
    rows = tuple(rows)
    return ResultGroup(line(path, 200), rows[:MAX_ROWS], count, hidden + max(0, len(rows) - MAX_ROWS))


def text_rows(output: str, *, last: bool = False):
    """Non-empty sanitized lines of ``output`` as plain rows, and how many were dropped."""
    lines, _cut = bounded_lines(output or "")
    kept = [item for item in lines if item.strip()]
    hidden = max(0, len(kept) - MAX_ROWS)
    kept = kept[-MAX_ROWS:] if last else kept[:MAX_ROWS]
    return [row(item) for item in kept], hidden


def json_object(result: str) -> dict | None:
    """The tool result as a JSON object, or None (then the card stays generic)."""
    if not isinstance(result, str) or len(result) > MAX_RESULT_CHARS:
        return None
    try:
        value = json.loads(result)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def lines_summary(count: int) -> str:
    return tr("{count} lines", count=count) if count != 1 else tr("1 line")


def exit_summary(exit_code: int | None) -> str:
    if exit_code is None:
        return tr("finished")
    return tr("exit code {code}", code=exit_code)


def plain_presentation(identification, output: str, exit_code: int | None, truncated: bool,
                       summary: str, *, last: bool = False, outcome: str | None = None):
    """A recognised tool whose output has no richer schema: identity + bounded lines."""
    from isycode.tool_presentation import Presentation
    rows, hidden = text_rows(output, last=last)
    if outcome is None:
        outcome = "ok" if exit_code in (0, None) else "error"
    if truncated:
        summary += " · " + tr("output truncated")
    groups = (group("", rows, hidden=hidden),) if rows else ()
    return Presentation(identification, outcome, line(summary, 200), groups,
                        output_truncated=truncated, exit_code=exit_code)
