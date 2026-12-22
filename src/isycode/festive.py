"""Seasonal touches: the snowy village and strings of lights on the frames.

The lights replace some of the dashes a frame already draws, so they take no
rows, no columns and no room from the text. Screens that ask for a decision
never wear them.
"""

from __future__ import annotations

import os
from datetime import date
from weakref import WeakSet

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


# Modal screens that only show or pick things. Any other modal stays unlit, so a
# new consent dialog is plain unless somebody lists it here.
LIT_SCREENS = frozenset({
    "BridgePresenceScreen", "CaseScreen", "ChatCopyScreen", "ChatSessionsScreen",
    "ConsoleSearchScreen", "CopyMenuScreen", "FilePreviewScreen", "GusScreen",
    "IdeaBacklogScreen", "IdeaNoteScreen", "IdentityDialog", "InboxDialog",
    "LiveShellOutputScreen", "MessagePreview", "ModelsScreen", "MultiHarnessScreen",
    "PastedTextScreen", "QueuedMessagesScreen", "QuickHelpScreen", "RTKRawOutputScreen",
    "RTKSettingsScreen", "SessionMessageScreen", "SessionSearchScreen", "SessionTitleScreen",
    "ShellProcessesScreen",
})
MIN_WIDTH = 24
_WIRED = frozenset({"round", "solid"})


def wired_row(widget) -> int | None:
    """The row of ``widget`` that carries lights: its top line, or else its bottom one."""
    from textual.widgets import Button

    width, height = widget.outer_size
    if width < MIN_WIDTH or not height or isinstance(widget, Button):
        return None
    if widget.styles.border_top[0] in _WIRED:
        return 0
    return height - 1 if widget.styles.border_bottom[0] in _WIRED else None


class Lights:
    """Every string of lights of one app, on a single clock.

    Frames sign up when they are painted. Each beat repaints one row of those
    that signed up since the last one, so frames scrolled away cost nothing.
    """

    def __init__(self, app) -> None:
        self.app = app
        self.phase = 0
        self.timer = None
        self._painted: WeakSet = WeakSet()

    def lit(self) -> bool:
        return active() and not getattr(self.app, "_ascii_only", False)

    def _still(self) -> bool:
        return bool(getattr(self.app, "_reduced_motion", False))

    def sync(self) -> None:
        """Start or stop the blink and repaint after a settings change."""
        blinking = self.lit() and not self.app.is_headless and not self._still()
        if blinking and self.timer is None:
            self.timer = self.app.set_interval(BLINK_SECONDS, self.beat)
        elif not blinking and self.timer is not None:
            self.timer.stop()
            self.timer = None
        for screen in self.app.screen_stack:
            for widget in screen.query("*"):
                self._repaint(widget)

    def beat(self) -> None:
        if not self.app.app_focus:
            return  # nobody is looking: hold the lights as they are
        self.phase = (self.phase + 1) % 3
        screen = self.app.screen
        for widget in list(self._painted):
            if not widget.is_attached:
                self._painted.discard(widget)
            elif widget.screen is screen:
                self._painted.discard(widget)  # it signs up again if it is still in view
                self._repaint(widget)

    @staticmethod
    def _repaint(widget) -> None:
        from textual.geometry import Region

        row = wired_row(widget)
        if row is not None:
            # refresh() counts from the content box; the border sits outside it.
            left, top = widget.content_offset
            widget.refresh(Region(-left, row - top, widget.outer_size.width, 1))

    def decorate(self, widget, crop, strips):
        """Hang the lights on the wired row of a freshly rendered widget."""
        from textual.strip import Strip

        if not self.lit():
            return strips
        row = wired_row(widget)
        if row is None or not 0 <= row - crop.y < len(strips):
            return strips
        screen = widget.screen
        if screen.is_modal and type(screen).__name__ not in LIT_SCREENS:
            return strips
        self._painted.add(widget)
        index = row - crop.y
        strip = strips[index]
        segments = string_lights(strip, crop.x, widget.outer_size.width,
                                 None if self._still() else self.phase)
        return [*strips[:index], Strip(segments, strip.cell_length), *strips[index + 1:]]


def install(app) -> Lights:
    """Give ``app`` its lights. Other Textual apps in the process are untouched."""
    from textual.widget import Widget

    if not getattr(Widget.render_lines, "_isycode_lights", False):
        plain = Widget.render_lines

        def render_lines(self, crop):
            strips = plain(self, crop)
            lights = getattr(self.app, "_lights", None)
            return strips if lights is None else lights.decorate(self, crop, strips)

        render_lines._isycode_lights = True
        Widget.render_lines = render_lines
    app._lights = Lights(app)
    app._lights.sync()
    return app._lights


__all__ = ["BLINK_SECONDS", "BULB", "BULB_STEP", "LIT_SCREENS", "Lights", "active", "allow", "in_season",
           "install", "string_lights", "wired_row"]
