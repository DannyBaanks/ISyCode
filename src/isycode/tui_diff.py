"""Responsive comparison for transcript and review screens."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import zip_longest
from os.path import commonprefix

from rich.cells import chop_cells
from rich.text import Text
from textual.widgets import Static

from isycode.diff_view import DiffRow, aligned_rows, parse_unified_diff
from isycode.localization import ascii_only, tr

MIN_SPLIT = 88
RED, GREEN = "#ff9caa", "#7ce8ae"
MUTED = "#a3b3c3"
DIVIDER = "#53697b on #10161c"


@dataclass
class Fragment:
    """A visual slice with its original line, for copying across soft wraps."""

    source: str
    start: int
    end: int
    x: int


def unified(diff: str, *, show_paths: bool = True) -> Text:
    text = Text(overflow="fold")
    lines = diff.splitlines(keepends=True)
    if not show_paths:
        # The card already names the file: drop the leading file header only.
        first_hunk = next((i for i, line in enumerate(lines) if line.startswith("@@")), 0)
        if all(line.startswith(("diff --git ", "--- ", "+++ ", "index ")) for line in lines[:first_hunk]):
            lines = lines[first_hunk:]
    for line in lines:
        if line.startswith(("@@", "--- ", "+++ ", "diff --git ")):
            style = MUTED
        elif line.startswith("-"):
            style = "#ffe5ea on #351920"
        elif line.startswith("+"):
            style = "#e3fff0 on #103124"
        else:
            style = "#e0e6eb"
        text.append(line, style=style)
    return text


def _emphasis(before: str, after: str):
    """A linear-time changed span, keeping shared indentation and suffix quiet."""
    start = len(commonprefix([before, after]))
    tail = len(commonprefix([before[start:][::-1], after[start:][::-1]]))
    return (start, len(before) - tail), (start, len(after) - tail)


def _column(row: DiffRow | None, right, width, digits, emphasis, x):
    if row is None:
        return []
    number = row.new_no if right else row.old_no
    changed = row.kind != "context"
    background = ("#0c3023" if right else "#361b23") if changed else "#0b1015"
    tint = (GREEN if right else RED) if changed else MUTED
    sign = ("+" if right else "-") if changed else " "
    source = row.text.expandtabs(4)
    gutter = digits + 4
    lines = []
    start = 0
    for index, chunk in enumerate(chop_cells(source, width - gutter - 1) or [""]):
        prefix = f" {number:>{digits}} {sign} " if not index else " " * gutter
        line = Text(prefix, style=f"{tint} on {background}")
        code = Text(chunk, style=f"#eff5fb on {background}")
        if emphasis:
            a, b = emphasis
            lo, hi = max(0, a - start), min(len(chunk), b - start)
            if lo < hi:
                code.stylize("bold #ffffff on " + ("#17633f" if right else "#812f41"), lo, hi)
        line.append_text(code)
        line.pad_right(width - line.cell_len)
        end = start + len(chunk)
        lines.append((line, Fragment(row.text, start, end, x + gutter)))
        start = end
    if row.note:
        for part in chop_cells(row.note, width - 2):
            note = Text(" " + part, style=f"italic {MUTED} on {background}")
            note.pad_right(width - note.cell_len)
            lines.append((note, None))
    return lines


def comparison(diff: str, width: int, *, show_paths=True, narrow_header=True):
    """Return the display plus a row map. Unsupported patches stay readable verbatim."""
    # Bound the extra work on enormous generated files, even when mostly blank.
    if width < MIN_SPLIT or len(diff) > 256_000 or diff.count("\n") > 2500:
        return unified(diff, show_paths=narrow_header), []
    hunks = parse_unified_diff(diff)
    if not hunks or any(not h.complete or not h.rows for h in hunks):
        return unified(diff, show_paths=narrow_header), []
    digits = max(2, max(len(str(max(r.old_no or 0, r.new_no or 0))) for h in hunks for r in h.rows))
    left = (width - 1) // 2
    right = width - left - 1
    divider = Text("|" if ascii_only() else "│", style=DIVIDER)
    lines, mapping = [], []

    def full(text):
        for chunk in chop_cells(text.expandtabs(4), width) or [""]:
            lines.append(Text(chunk, style=MUTED))
            mapping.append((None, None))

    for index, hunk in enumerate(hunks):
        meta = hunk.metadata
        file_header = len(meta) >= 2 and meta[-2].startswith("--- ") and meta[-1].startswith("+++ ")
        if file_header and not show_paths and not index:
            meta = meta[:-2]
        for raw in meta:
            full(raw)
        if not index or file_header:
            before = Text(" - " + tr("Before"), style=f"bold {RED} on #24151c")
            after = Text(" + " + tr("After"), style=f"bold {GREEN} on #0e241e")
            before.pad_right(left - before.cell_len)
            after.pad_right(right - after.cell_len)
            lines.append(before + divider + after)
            mapping.append((None, None))
        if len(hunks) > 1 or not hunk.header.endswith("@@"):
            full(hunk.header)
        for old, new in aligned_rows(hunk):
            spans = (None, None)
            if old and new and old is not new:
                spans = _emphasis(old.text.expandtabs(4), new.text.expandtabs(4))
            a = _column(old, False, left, digits, spans[0], 0)
            b = _column(new, True, right, digits, spans[1], left + 1)
            for old_part, new_part in zip_longest(a, b):
                lhs, l_map = old_part or (Text(" " * left, style="on #11141a"), None)
                rhs, r_map = new_part or (Text(" " * right, style="on #11141a"), None)
                lines.append(lhs + divider + rhs)
                mapping.append((l_map, r_map))
    return Text("\n").join(lines), mapping


def _offset(fragment, cells, *, end=False):
    target = fragment.start + max(0, cells - fragment.x)
    expanded = 0
    for index, char in enumerate(fragment.source):
        size = 4 - expanded % 4 if char == "\t" else 1
        if target < expanded + size:
            return index + int(end and target > expanded)
        expanded += size
    return len(fragment.source)


class DiffView(Static):
    """Use the actual post-layout width, including indentation and scrollbars."""

    def __init__(self, diff: str, *, show_paths=True, narrow_header=True):
        # narrow_header=False also drops the file header from the one-column
        # view on narrow terminals (an approval card already names the file).
        self.diff = diff
        self.show_paths = show_paths
        self.narrow_header = narrow_header
        self._width = 0
        self._mapping = []
        super().__init__(unified(diff, show_paths=narrow_header), markup=False)

    def get_content_height(self, container, viewport, width):
        # Measure the new comparison before Textual positions the next card.
        # Waiting for Resize leaves the previous layout's height in the chat.
        if width > 0 and width != self._width:
            self._width = width
            text, self._mapping = comparison(self.diff, width, show_paths=self.show_paths,
                                             narrow_header=self.narrow_header)
            self.update(text, layout=False)
            self.clear_cached_dimensions()
        if self._mapping:
            return len(self._mapping)
        return super().get_content_height(container, viewport, width)

    def get_selection(self, selection):
        if not self._mapping:
            return super().get_selection(selection)
        if selection.start is None and selection.end is None:
            return self.diff, "\n"
        start, end = selection.start, selection.end
        middle = (self._width - 1) // 2
        side = int((start or end).x > middle)
        result = []
        for y in range(
            start.y if start else 0,
            min(len(self._mapping), end.y + 1 if end else len(self._mapping)),
        ):
            frag = self._mapping[y][side]
            if not frag:
                continue
            a = _offset(frag, start.x) if start and start.y == y else _offset(frag, frag.x)
            b = (
                _offset(frag, end.x, end=True)
                if end and end.y == y
                else _offset(frag, frag.x + frag.end - frag.start, end=True)
            )
            if result and frag.start == 0:
                result.append("\n")
            result.append(frag.source[a:b])
        return "".join(result), "\n"


def applied_diff_card(shown: dict):
    """One diff applied without a review screen, built the same way live and on repaint."""
    from isycode.tui_widgets import Collapsible

    return Collapsible(
        DiffView(shown["diff"], show_paths=False),
        title=shown["title"], collapsed=bool(shown.get("collapsed")), classes="applied-diff")
