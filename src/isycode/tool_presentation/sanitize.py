"""Bounds and sanitization for untrusted tool output before it reaches a renderer."""
from __future__ import annotations

import re

from rich.cells import cell_len

from isycode.terminal_safety import strip_terminal_controls

MAX_PARSE_BYTES = 512 * 1024      # parse at most this much output
MAX_PARSE_LINES = 20_000
MAX_LINE_CELLS = 400              # a shown line is clipped beyond this
MAX_PATH_CHARS = 512

# Bidirectional overrides/isolates and zero-width joiners can reorder or hide
# what a line appears to say (trojan-source); they are shown as visible marks.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")


def clean(text: str) -> str:
    """One display line: no ANSI/OSC, no controls, no bidi tricks, tabs expanded."""
    text = strip_terminal_controls(text).replace("\n", " ")
    text = _INVISIBLE.sub("�", text)
    return text.expandtabs(4)


def clip(text: str, limit: int = MAX_LINE_CELLS) -> tuple[str, bool]:
    """``text`` cut to ``limit`` cells, and whether it was cut."""
    if cell_len(text) <= limit:
        return text, False
    out, used = [], 0
    for char in text:
        width = cell_len(char)
        if used + width > limit - 1:
            break
        out.append(char)
        used += width
    return "".join(out) + "…", True


def bounded_lines(output: str) -> tuple[list[str], bool]:
    """Raw lines within the parse budget, and whether the budget cut anything."""
    cut = False
    if len(output) > MAX_PARSE_BYTES:
        output, cut = output[:MAX_PARSE_BYTES], True
        output = output.rsplit("\n", 1)[0]
    lines = output.splitlines()
    if len(lines) > MAX_PARSE_LINES:
        lines, cut = lines[:MAX_PARSE_LINES], True
    return lines, cut
