"""Seasonal touches: the snowy village and a string of lights on a few frames.

The lights replace some of the dashes a frame already draws along its top, so
they take no rows, no columns and no room from the text. Approval dialogs
never wear them.
"""

from __future__ import annotations

import os
from datetime import date

from rich.segment import Segment
from rich.style import Style

BULB = "•"
_WIRE = "─"
BULB_STEP = 8
_BULB_OFFSET = 4
BLINK_SECONDS = 0.8
_COLOURS = ("#ff5d6c", "#ffd166", "#6fdc8c", "#6cc4ff")
_DIMMED = ("#7a333b", "#79643a", "#3b6a48", "#38607a")
_LIT_STYLES = tuple(Style(color=colour) for colour in _COLOURS)
_DIM_STYLES = tuple(Style(color=colour) for colour in _DIMMED)

_allowed = True


def in_season(day: date) -> bool:
    """1 December to 6 January, both included."""
    return day.month == 12 or (day.month == 1 and day.day <= 6)


def allow(value: bool) -> None:
    """Apply the saved preference for this process."""
    global _allowed
    _allowed = bool(value)


def active() -> bool:
    """``ISYCODE_SEASON=on|off`` wins over the preference and the calendar."""
    forced = os.environ.get("ISYCODE_SEASON", "").strip().lower()
    if forced in {"on", "off"}:
        return forced == "on"
    return _allowed and in_season(date.today())


def string_lights(segments, start: int, width: int, phase: int | None) -> list[Segment]:
    """Hang bulbs on the wire of one border row whose first cell is column ``start``.

    Only dashes are replaced, so corners and border titles stay readable. A
    third of the bulbs rest at each ``phase``; None keeps them all lit.
    """
    result: list[Segment] = []
    x = start
    for segment in segments:
        text, style, control = segment
        if control or _WIRE not in text:
            result.append(segment)
            x += segment.cell_length
            continue
        kept = 0
        for index, char in enumerate(text):
            column = x + index
            if char != _WIRE or column % BULB_STEP != _BULB_OFFSET or column >= width - 2:
                continue
            if index > kept:
                result.append(Segment(text[kept:index], style))
            bulb = column // BULB_STEP
            resting = phase is not None and (bulb + phase) % 3 == 0
            paint = (_DIM_STYLES if resting else _LIT_STYLES)[bulb % len(_COLOURS)]
            result.append(Segment(BULB, (style or Style.null()) + paint))
            kept = index + 1
        if kept < len(text):
            result.append(Segment(text[kept:], style))
        x += segment.cell_length
    return result


class Garland:
    """Widget mixin that lights the top border while the season is on."""

    _garland_phase = 0
    _garland_timer = None

    def on_mount(self) -> None:
        self.sync_garland()

    def _garland_lit(self) -> bool:
        return active() and not getattr(self.app, "_ascii_only", False)

    def sync_garland(self) -> None:
        """Start or stop the blink after a mount or a settings change."""
        blinking = (self._garland_lit() and not self.app.is_headless
                    and not getattr(self.app, "_reduced_motion", False))
        if blinking and self._garland_timer is None:
            self._garland_timer = self.set_interval(BLINK_SECONDS, self._blink_garland)
        elif not blinking and self._garland_timer is not None:
            self._garland_timer.stop()
            self._garland_timer = None
        self._refresh_garland()

    def _refresh_garland(self) -> None:
        from textual.geometry import Region

        # refresh() counts from the content box; the border sits above it.
        left, top = self.content_offset
        self.refresh(Region(-left, -top, self.outer_size.width, 1))

    def _blink_garland(self) -> None:
        if self.display and self.app.screen is self.screen:
            self._garland_phase = (self._garland_phase + 1) % 3
            self._refresh_garland()

    def render_lines(self, crop):
        from textual.strip import Strip

        strips = super().render_lines(crop)
        if crop.y != 0 or not strips or not self._garland_lit():
            return strips
        phase = None if getattr(self.app, "_reduced_motion", False) else self._garland_phase
        row = string_lights(strips[0], crop.x, self.outer_size.width, phase)
        return [Strip(row, strips[0].cell_length), *strips[1:]]


__all__ = ["BLINK_SECONDS", "BULB", "BULB_STEP", "Garland", "active", "allow", "in_season", "string_lights"]
