"""One-shot effects: code that lands where it was applied and the beam that changes project.

Each one lives for less than a second in a transparent layer over the window and
frees its pictures when it ends.
"""

from __future__ import annotations

import math
import random

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap, QRegion
from PySide6.QtWidgets import QWidget

from . import theme
from .motion import FAST, ease, motion

MAX_LINES = 12


class _Layer(QWidget):
    brief = True

    def __init__(self, window: QWidget):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(window.rect())
        window.installEventFilter(self)
        self.done = False
        self.clock = 0.0

    def begin(self) -> None:
        if not motion().moves() or not self.parentWidget().isVisible():
            self.finish()
            return
        self.show()
        self.raise_()
        motion().start(self, FAST)

    def eventFilter(self, _window, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.Resize:
            self.finish()  # its pictures no longer match what is under them
        return False

    def finish(self) -> None:
        if self.done:
            return
        self.done = True
        motion().stop(self)
        self.hide()
        self.deleteLater()


def changed_lines(diff: str) -> list[tuple[str, str]]:
    """The added and removed lines of a diff, without its headers."""
    lines = []
    for line in (diff or "").splitlines():
        if line[:1] in "+-" and line[:1] and not line.startswith(("+++", "---")) and line[1:].strip():
            lines.append((line[0], line[1:].expandtabs(4)))
    return lines[:MAX_LINES]


class LandingLines(_Layer):
    """Approved lines fly to the place that changed. Refused ones fall and fade."""

    TIME = 0.72
    GAP = 0.045

    def __init__(self, window: QWidget, diff: str, start: QRect, target: QPoint | None, on_land=None):
        super().__init__(window)
        self.target = QPointF(target) if target is not None else None
        self.on_land = on_land
        self._landed = False
        ratio = self.devicePixelRatioF()
        font = QFont("JetBrains Mono")
        font.setPixelSize(12)
        self.items = []
        lines = changed_lines(diff)
        for i, (sign, text) in enumerate(lines):
            text = text[:64]
            width = min(520, QFontMetrics(font).horizontalAdvance("+ " + text) + 14)
            pixmap = QPixmap(round(width * ratio), round(18 * ratio))
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(QColor(theme.DIFF_ADD_BG if sign == "+" else theme.DIFF_DEL_BG))
            p = QPainter(pixmap)
            p.setFont(font)
            p.setPen(QColor(theme.DIFF_ADD_FG if sign == "+" else theme.DIFF_DEL_FG))
            p.drawText(QRectF(6, 0, width - 8, 18), Qt.AlignmentFlag.AlignVCenter, f"{sign} {text}")
            p.end()
            origin = QPointF(start.x() + 10, start.y() + 8 + i * min(18, max(6, (start.height() - 20) / max(1, len(lines)))))
            self.items.append((pixmap, origin, width, random.uniform(-1, 1)))
        self.total = self.TIME + self.GAP * max(0, len(self.items) - 1)
        self._dirty = QRegion()

    def _place(self, index: int):
        """Where a line is now: top left, scale, opacity and turn."""
        _pixmap, origin, width, drift = self.items[index]
        t = (self.clock - index * self.GAP) / self.TIME
        if self.target is None:
            t = max(0.0, min(1.0, t))
            return origin + QPointF(drift * 26 * t, 170 * t * t), 1.0, 1 - ease(t), drift * 16 * t
        t = max(0.0, min(1.0, t))
        e = t * t * (3 - 2 * t)
        middle = QPointF((origin.x() + self.target.x()) / 2 + drift * 60, min(origin.y(), self.target.y()) - 70)
        a, b = origin * (1 - e) + middle * e, middle * (1 - e) + self.target * e
        scale = 1 - 0.86 * e
        return a * (1 - e) + b * e, scale, 1 - max(0.0, (t - 0.86) / 0.14), drift * 10 * math.sin(math.pi * t)

    def _region(self) -> QRegion:
        region = QRegion()
        for index, (_pixmap, _origin, width, _drift) in enumerate(self.items):
            place, scale, opacity, turn = self._place(index)
            if opacity > 0:
                reach = abs(turn) * width * 0.02 + 6
                region += QRectF(place.x() - 4, place.y() - reach, width * scale + 8, 18 * scale + reach * 2).toAlignedRect()
        return region

    def _land(self) -> None:
        if self.on_land and not self._landed:
            self._landed = True
            self.on_land()

    def finish(self) -> None:
        self._land()  # cut short or not, the place it was going to must know
        super().finish()

    def advance(self, dt: float) -> None:
        self.clock += dt
        if self.clock >= self.TIME * 0.9:
            self._land()
        if self.clock >= self.total:
            self.finish()
            return
        now = self._region()
        self.update(self._dirty + now)
        self._dirty = now

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for index, (pixmap, *_rest) in enumerate(self.items):
            place, scale, opacity, turn = self._place(index)
            if opacity <= 0:
                continue
            p.save()
            p.setOpacity(opacity)
            p.translate(place)
            p.rotate(turn)
            p.scale(scale, scale)
            p.drawPixmap(0, 0, pixmap)
            p.restore()
        p.end()


class BeamWipe(_Layer):
    """The beam sweeps the window: the old project stays in the dark, the new one is lit."""

    TIME = 0.85

    def __init__(self, window: QWidget, before: QPixmap, lamp: QPoint):
        super().__init__(window)
        self.before = before
        self.lamp = QPointF(lamp)

    def advance(self, dt: float) -> None:
        self.clock += dt
        if self.clock >= self.TIME:
            self.finish()
        else:
            self.update()

    def finish(self) -> None:
        self.before = QPixmap()
        super().finish()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        t = ease(self.clock / self.TIME)
        w, h = self.width(), self.height()
        reach = math.hypot(w, h) * 1.2
        # Angle of the edge, from straight right (0) to straight down (90).
        edge = math.radians(-6 + 104 * t)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        old = QPainterPath(self.lamp)
        for step in range(9):
            a = edge + (math.radians(100) - edge) * step / 8
            old.lineTo(self.lamp + QPointF(math.cos(a) * reach, math.sin(a) * reach))
        old.closeSubpath()
        corner = QPainterPath()
        if self.lamp.x() > 0:
            corner.addRect(QRectF(0, self.lamp.y(), self.lamp.x(), h))
        p.save()
        p.setClipPath(old.united(corner) if t < 0.97 else old)
        p.setOpacity(1 - t)  # the old window fades; no full-strength ghost composer
        p.drawPixmap(0, 0, self.before)
        p.setOpacity(1)
        p.fillRect(self.rect(), QColor(6, 9, 18, round(150 * ease(min(1, t * 3)))))
        p.restore()
        p.setPen(Qt.PenStyle.NoPen)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        fade = 1 - max(0.0, (t - 0.85) / 0.15)
        for half, alpha in ((11, 13), (7, 18), (4, 24), (1.6, 34), (0.5, 60)):
            wedge = QPainterPath(self.lamp)
            for step in (-1, 1):
                a = edge + math.radians(half) * step
                wedge.lineTo(self.lamp + QPointF(math.cos(a) * reach, math.sin(a) * reach))
            wedge.closeSubpath()
            p.fillPath(wedge, QColor(255, 207, 107, round(alpha * fade)))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.end()
