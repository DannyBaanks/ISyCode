"""One shared clock for every animation in the IDE.

Widgets never own a timer. They ask the clock for ticks while something moves
and give them back when it stops, so a quiet window costs no CPU at all. The
clock also stops by itself when the window is minimised, hidden or loses the focus.

A widget that uses the clock has ``advance(dt)``. One that lives for less than a second
sets ``brief = True`` and has ``finish()``: it does not wait for the focus, and it is
closed if it can no longer be seen.
"""

from __future__ import annotations

import os
import time
import weakref
from datetime import date

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication

FULL, STILL, OFF = "full", "still", "off"
LEVELS = ("auto", FULL, STILL, OFF)
FAST = 33       # ms: things that move because something just happened
STEADY = 50     # ms: movement that follows the work of the agent
AMBIENT = 83    # ms: scenery, about 12 frames per second


def system_prefers_stillness() -> bool:
    """The reduced-motion setting of the operating system, where Qt can read it."""
    try:
        style = QGuiApplication.styleHints()  # keep it: PySide drops the hints with their owner
        hints = style.accessibility()
        return hints.motionPreference() == Qt.MotionPreference.ReducedMotion
    except (AttributeError, RuntimeError):  # Qt older than 6.12
        return False


def season(day: date | None = None) -> str:
    """Same dates and same override as the terminal's village: 1 December to 6 January."""
    forced = os.environ.get("ISYCODE_SEASON", "").strip().lower()
    if forced in {"on", "off"}:
        return "navidad" if forced == "on" else "azul"
    day = day or date.today()
    return "navidad" if day.month == 12 or (day.month == 1 and day.day <= 6) else "azul"


class Motion(QObject):
    level_changed = Signal()

    def __init__(self):
        super().__init__()
        self._level = STILL if system_prefers_stillness() else FULL
        self._clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self._tick)
        self._last = 0.0
        self._late = 1.0
        self._good_since = 0.0
        self.slowdown = 1
        self.needs_focus = True     # recordings and tests run without a focused window
        app = QGuiApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._state_changed)

    # --- level -------------------------------------------------------------
    @property
    def level(self) -> str:
        return self._level

    def set_level(self, level: str) -> None:
        """``auto`` follows the operating system."""
        if level not in LEVELS:
            return
        if level == "auto":
            level = STILL if system_prefers_stillness() else FULL
        if level != self._level:
            self._level = level
            self.level_changed.emit()
            self.wake()

    def moves(self) -> bool:
        return self._level == FULL

    def shows(self) -> bool:
        """The pictures are there, moving or not."""
        return self._level != OFF

    # --- clients -----------------------------------------------------------
    def start(self, widget, every: int = FAST) -> None:
        entry = self._clients.get(widget)
        if entry is None:
            self._clients[widget] = [every, time.monotonic()]
        else:
            entry[0] = every
        self.wake()

    def stop(self, widget) -> None:
        self._clients.pop(widget, None)
        if not self._clients:
            try:
                self._timer.stop()
            except RuntimeError:  # the application is closing and took the timer first
                pass

    def running(self) -> bool:
        return self._timer.isActive()

    def _state_changed(self, _state) -> None:
        self.wake()

    def _live(self) -> list:
        """The clients that can be seen moving now. Brief ones that can't are closed."""
        focused = (not self.needs_focus
                   or QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive)
        live = []
        for widget, entry in list(self._clients.items()):
            brief = getattr(widget, "brief", False)
            try:
                seen = (widget.isVisible() and not widget.window().isMinimized()
                        and not widget.visibleRegion().isEmpty())
                if self._level == FULL and seen and (focused or brief):
                    live.append((widget, entry))
                elif brief:
                    widget.finish()
            except RuntimeError:  # the C++ side is already gone
                self._clients.pop(widget, None)
        return live

    def wake(self) -> None:
        live = self._live()
        if not live:
            self._timer.stop()
            return
        interval = min(entry[0] for _, entry in live) * self.slowdown
        if not self._timer.isActive():
            now = self._last = self._good_since = time.monotonic()
            for _, entry in live:
                entry[1] = now
            self._timer.start(interval)
        elif self._timer.interval() != interval:
            self._timer.setInterval(interval)

    def _pace(self, now: float) -> None:
        """A slow or busy machine gets fewer frames instead of a slow interface."""
        lateness = (now - self._last) * 1000 / max(1, self._timer.interval())
        self._last = now
        self._late += (min(lateness, 4.0) - self._late) * 0.05
        if self._late > 1.15:
            self._good_since = now
        if self._late > 1.6 and self.slowdown < 3:
            self.slowdown, self._late = self.slowdown + 1, 1.0
        elif self.slowdown > 1 and now - self._good_since > 10:
            self.slowdown, self._good_since = self.slowdown - 1, now

    def _tick(self) -> None:
        now = time.monotonic()
        self._pace(now)
        for widget, entry in self._live():
            dt = now - entry[1]
            if dt * 1000 >= entry[0] * self.slowdown * 0.8:
                entry[1] = now
                widget.advance(min(dt, 0.25))
        self.wake()


_MOTION: Motion | None = None


def motion() -> Motion:
    global _MOTION
    if _MOTION is None:
        _MOTION = Motion()
    return _MOTION


def ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)
