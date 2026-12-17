"""Side-by-side diff rendering in the ISyCode theme.

Parses unified diffs into aligned old/new columns with real line numbers
and tinted rows (removed: red tint left, added: green tint right) — the
structure of the OpenCode diff view with our palette. Presentation only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import zip_longest

from rich.table import Table
from rich.text import Text

REMOVED_BG = "#3a1d24"
ADDED_BG = "#1d3324"
NUMBER_STYLE = "#6c757d"
CONTEXT_STYLE = "#e0e0e0"
PATH_STYLE = "bold #bb8cff"
HUNK_STYLE = "#9aa3ad"


@dataclass
class DiffRow:
    kind: str
    old_no: int | None
    new_no: int | None
    text: str
    note: str = ""


@dataclass
class Hunk:
    old_start: int
    new_start: int
    rows: list[DiffRow]
    header: str = ""
    metadata: tuple[str, ...] = ()
    complete: bool = True


_HEADER = re.compile(r"@@ -(\d{1,12})(?:,(\d{1,12}))? \+(\d{1,12})(?:,(\d{1,12}))? @@.*")


def parse_unified_diff(diff: str) -> list[Hunk]:
    """Consume hunk lengths so source starting with --- or +++ remains code."""
    hunks: list[Hunk] = []
    meta: list[str] = []
    current = None
    left = right = 0
    for raw in diff.splitlines():
        match = _HEADER.fullmatch(raw)
        if match:
            if current and (left or right):
                current.complete = False
            old_no, left, new_no, right = (int(x or "1") for x in match.groups())
            current = Hunk(old_no, new_no, [], raw, tuple(meta))
            hunks.append(current)
            meta.clear()
        elif current and raw.startswith("\\ ") and current.rows:
            current.rows[-1].note = raw
        elif not current or not (left or right):
            meta.append(raw)
        elif raw.startswith("-") and left:
            current.rows.append(DiffRow("del", old_no, None, raw[1:]))
            old_no += 1
            left -= 1
        elif raw.startswith("+") and right:
            current.rows.append(DiffRow("add", None, new_no, raw[1:]))
            new_no += 1
            right -= 1
        elif raw.startswith(" ") and left and right:
            current.rows.append(DiffRow("context", old_no, new_no, raw[1:]))
            old_no += 1
            new_no += 1
            left -= 1
            right -= 1
        else:
            current.complete = False
    if current and (left or right or meta):
        current.complete = False
    return hunks


def aligned_rows(hunk: Hunk):
    """Zip each replacement run locally, never across a context line."""
    removed, added = [], []
    for row in hunk.rows:
        if row.kind == "context":
            yield from zip_longest(removed, added)
            removed.clear()
            added.clear()
            yield row, row
        elif row.kind == "del":
            removed.append(row)
        else:
            added.append(row)
    yield from zip_longest(removed, added)


def change_counts(diff: str) -> tuple[int, int]:
    rows = [row for hunk in parse_unified_diff(diff) for row in hunk.rows]
    return sum(row.kind == "add" for row in rows), sum(row.kind == "del" for row in rows)


def _number_cell(number: int | None) -> Text:
    return Text(f"{number:>4} " if number is not None else " " * 5, style=NUMBER_STYLE)


def _line_cell(number: int | None, text: str, background: str | None) -> Text:
    cell = _number_cell(number)
    style = f"{CONTEXT_STYLE} on {background}" if background else CONTEXT_STYLE
    cell.append(text or " ", style=style)
    return cell


def hunk_rows(hunk: Hunk) -> list[tuple[Text, Text]]:
    """Aligned (old, new) cell pairs; change rows padded on the other side."""
    return [
        (
            _line_cell(old.old_no, old.text, REMOVED_BG if old.kind == "del" else None)
            if old
            else Text(""),
            _line_cell(new.new_no, new.text, ADDED_BG if new.kind == "add" else None)
            if new
            else Text(""),
        )
        for old, new in aligned_rows(hunk)
    ]


def side_by_side_table(diff: str, path: str, *, width: int = 100) -> Table:
    """One table per diff: header row with the path, then aligned hunks."""
    table = Table.grid(expand=True)
    table.width = width
    table.add_column(ratio=1, no_wrap=False, overflow="fold")
    table.add_column(ratio=1, no_wrap=False, overflow="fold")
    table.add_row(Text(f"← {path}", style=PATH_STYLE), Text(""))
    for hunk in parse_unified_diff(diff):
        table.add_row(
            Text(f"@@ -{hunk.old_start} +{hunk.new_start} @@", style=HUNK_STYLE),
            Text("", style=HUNK_STYLE),
        )
        for old_cell, new_cell in hunk_rows(hunk):
            table.add_row(old_cell, new_cell)
    return table


__all__ = [
    "ADDED_BG",
    "REMOVED_BG",
    "hunk_rows",
    "parse_unified_diff",
    "side_by_side_table",
]
