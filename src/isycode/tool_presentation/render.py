"""One renderer for every ISyCo tool presentation. Display only.

Everything is built with ``Text.append``: tool output is never parsed as Rich
or Textual markup. The accent colours only the glyph and the tool name; the
body uses the ordinary text/muted tokens, and the outcome is always spelled
out in words, so nothing depends on colour.
"""
from __future__ import annotations

from rich.text import Text

from isycode.localization import tr
from isycode.tool_presentation import Presentation, ToolIdentity
from isycode.tui_theme import MUTED, RED, TEXT, YELLOW

# Three frames, glyph only: the mark breathes while the tool runs. Same cell
# width in every frame, so nothing around it moves.
PULSE_STYLES = ("dim", "", "bold")


def mark(identity: ToolIdentity, *, ascii_only: bool, frame: int | None = None) -> Text:
    """Glyph (or ASCII tag) plus name, accent on both, never on anything else."""
    style = identity.accent
    if frame is not None and not ascii_only:
        extra = PULSE_STYLES[frame % len(PULSE_STYLES)]
        style = f"{extra} {style}".strip()
    result = Text()
    result.append(identity.mark(ascii_only=ascii_only), style=f"bold {style}" if frame is None else style)
    result.append(" " + identity.name, style=identity.accent)
    return result


def _outcome_style(presentation: Presentation) -> str:
    if presentation.outcome in ("error", "timed_out", "denied"):
        return RED
    if presentation.outcome in ("no_matches", "cancelled", "unknown", "running"):
        return MUTED
    return TEXT


def _line(result: Text, number: int | None, width: int, text: str, spans, *,
          context: bool, accent: str, ascii_only: bool) -> None:
    bar = "|" if ascii_only else "│"
    if number is None:
        result.append("  " + " " * width + " " + (":" if ascii_only else "┆") + "\n", style=MUTED)
        return
    result.append("  " + str(number).rjust(width) + " " + bar + " ", style=MUTED)
    body_style = MUTED if context else TEXT
    cursor = 0
    for start, end in spans:
        if start < cursor or end > len(text):
            continue
        result.append(text[cursor:start], style=body_style)
        result.append(text[start:end], style=f"bold {accent}")
        cursor = end
    result.append(text[cursor:] + "\n", style=body_style)


def _row(result: Text, bullet: str, text: str, *, accent: str) -> None:
    """A list row (no line number): optional bullet in the accent, then the text."""
    result.append("  ")
    if bullet:
        result.append(bullet, style=f"bold {accent}")
        result.append(" ")
    result.append(text + "\n", style=TEXT)


def render_summary(presentation: Presentation) -> Text:
    """The one-line result: outcome in words, never colour alone."""
    return Text(presentation.summary, style=_outcome_style(presentation))


def render_collapsed(presentation: Presentation, *, ascii_only: bool) -> Text:
    """Two rows: the summary, then the first match (or the first diagnostic)."""
    result = render_summary(presentation)
    accent = presentation.identification.identity.accent
    first = next(((group, line) for group in presentation.groups for line in group.lines
                  if (line.number is not None or line.bullet is not None) and not line.context), None)
    if first is not None and first[1].number is None:
        _, line = first
        result.append("\n")
        if line.bullet:
            result.append(line.bullet + " ", style=f"bold {accent}")
        result.append(line.text, style=TEXT)
    elif first is not None:
        group, line = first
        result.append("\n" + group.path + ":" + str(line.number) + "  ", style=MUTED)
        cursor = 0
        for start, end in line.spans:
            if start < cursor or end > len(line.text):
                continue
            result.append(line.text[cursor:start], style=TEXT)
            result.append(line.text[start:end], style=f"bold {accent}")
            cursor = end
        result.append(line.text[cursor:], style=TEXT)
    elif presentation.groups:
        result.append("\n" + presentation.groups[0].path, style=TEXT)
    elif presentation.diagnostics:
        result.append("\n" + presentation.diagnostics[0], style=YELLOW)
    elif presentation.notes:
        result.append("\n" + presentation.notes[0], style=MUTED)
    return result


def render_expanded(presentation: Presentation, *, ascii_only: bool) -> Text:
    """Grouped by file: path and count, then numbered lines with the match marked."""
    accent = presentation.identification.identity.accent
    result = render_summary(presentation)
    result.append("\n")
    for group in presentation.groups:
        if group.path:
            result.append("\n" + group.path, style=f"bold {TEXT}")
            if group.count:
                result.append("  " + str(group.count), style=MUTED)
        result.append("\n")
        numbers = [line.number for line in group.lines if line.number is not None]
        width = len(str(max(numbers))) if numbers else 1
        for line in group.lines:
            if line.number is None and line.bullet is not None:
                _row(result, line.bullet, line.text, accent=accent)
                continue
            _line(result, line.number, width, line.text, line.spans,
                  context=line.context, accent=accent, ascii_only=ascii_only)
        if group.hidden_lines:
            result.append("  " + tr("…and {count} more", count=group.hidden_lines) + "\n", style=MUTED)
    if presentation.hidden_groups:
        result.append("\n" + tr("…and {count} more", count=presentation.hidden_groups) + "\n", style=MUTED)
    if presentation.diagnostics:
        result.append("\n")
        for diagnostic in presentation.diagnostics:
            result.append(diagnostic + "\n", style=YELLOW)
    for note in presentation.notes:
        result.append("\n" + note + "\n", style=MUTED)
    result.rstrip()
    return result
