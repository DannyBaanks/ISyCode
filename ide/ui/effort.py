"""How hard the model thinks, chosen with the moon.

The bay on the cover has a moon; here it rises with the effort. Each level that the
provider publishes is a stop on its way up: a thin crescent thinks little, answers soon
and costs little; a full golden moon over a rough sea thinks the most and costs the most.
Below the horizon nobody chose, and the provider decides.

The number of stops, their names and their notes come from :mod:`core.efforts`. With
nothing published there is no control at all. The dial is a real ``QSlider``: arrows,
Home, End, Page Up and Page Down work, and a screen reader sees a slider.
"""
from __future__ import annotations

import asyncio
import math
import random
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QRadialGradient)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QToolButton,
                               QToolTip, QVBoxLayout, QWidget)

from core.efforts import OFF, Efforts, Level, level_label, lookup
from core.model_profiles import ModelProfileStore
from core.provider_service import ProviderService

from . import theme
from .background import ask
from .icons import icon
from .motion import AMBIENT, FAST, ease, motion

PALE, MOON, GOLD = QColor("#aebfd6"), QColor("#e8f3ff"), QColor("#ffd78a")
NIGHT_TOP, NIGHT_LOW, SEA_TOP, SEA_LOW = "#0a0f26", "#22386e", "#17305c", "#0a1226"
AUTO = "Automático"
#: These answer about one model, or through a CLI, so their list never brings the levels.
ASKED_APART = {"ollama", "claude-subscription"}


def mix(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor.fromRgbF(*(x + (y - x) * t for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def fade(color, alpha: float) -> QColor:
    color = QColor(color)
    color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color


def phases(levels) -> list[float]:
    """How much of the moon is lit at each stop: from a crescent to a full one, evenly.

    A level that turns thinking off is a new moon, whatever else the provider offers.
    """
    lit = [level for level in levels if level.lower() not in OFF]
    out, seen = [], 0
    for level in levels:
        if level.lower() in OFF:
            out.append(0.0)
        else:
            out.append(1.0 if len(lit) == 1 else 0.16 + 0.84 * seen / (len(lit) - 1))
            seen += 1
    return out


def draw_moon(painter: QPainter, centre: QPointF, radius: float, lit: float, *, strength: float = 1.0, halo: bool = True) -> None:
    """One moon. ``lit`` is how much of it shines, and also how warm it is."""
    tone = mix(PALE, MOON, lit / 0.55) if lit < 0.55 else mix(MOON, GOLD, (lit - 0.55) / 0.45)
    painter.setPen(Qt.PenStyle.NoPen)
    if halo and lit > 0:
        reach = radius * (1.7 + 1.5 * lit)
        glow = QRadialGradient(centre, reach)
        glow.setColorAt(0, fade(tone, (0.18 + 0.34 * lit) * strength))
        glow.setColorAt(radius / reach, fade(tone, (0.12 + 0.24 * lit) * strength))
        glow.setColorAt(1, fade(tone, 0))
        painter.setBrush(glow)
        painter.drawEllipse(centre, reach, reach)
    disc = QRectF(centre.x() - radius, centre.y() - radius, 2 * radius, 2 * radius)
    painter.setBrush(fade("#39435f", strength))
    painter.drawEllipse(disc)
    if lit > 0.02:
        bend = 1 - 2 * lit   # the edge between light and shade: 1 is a new moon, -1 a full one
        path = QPainterPath(QPointF(centre.x(), disc.top()))
        path.arcTo(disc, 90, -180)
        width = max(abs(bend) * radius, 0.01)
        path.arcTo(QRectF(centre.x() - width, disc.top(), 2 * width, 2 * radius), 270, 180 if bend > 0 else -180)
        painter.setBrush(fade(tone, strength))
        painter.drawPath(path)
        if radius > 11:
            painter.save()
            painter.setClipPath(path)
            painter.setBrush(fade(tone.darker(125), 0.42 * strength))
            for x, y, size in ((0.38, -0.34, 0.2), (0.12, 0.3, 0.26), (0.62, 0.22, 0.13), (-0.42, -0.1, 0.23), (-0.3, 0.55, 0.12)):
                painter.drawEllipse(QPointF(centre.x() + x * radius, centre.y() + y * radius), size * radius, size * radius)
            painter.restore()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(fade(tone, 0.55 * strength), max(1.0, radius / 14)))
    painter.drawEllipse(disc)


def moon_icon(position: float, lights: list[float], ratio: float, size: int = 18) -> QPixmap:
    """The same moon in the size of an icon. Below 1 it has not risen over the horizon yet."""
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    up = max(0.0, min(1.0, position))
    middle, radius = size / 2, size * 0.36
    horizon = size * 0.72
    if up < 1:
        painter.save()
        painter.setClipRect(QRectF(0, 0, size, horizon + (size - horizon) * up))
    if position < 1:
        painter.setPen(QPen(QColor(theme.TEXT_DIM), 1.3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(middle, horizon + (middle - horizon) * up), radius, radius)
    else:
        draw_moon(painter, QPointF(middle, middle), radius, light_at(position, lights), halo=False)
    if up < 1:
        painter.restore()
        painter.setPen(QPen(fade(theme.TEXT_DIM, 1 - up), 1.3))
        painter.drawLine(QPointF(size * 0.06, horizon), QPointF(size * 0.94, horizon))
    painter.end()
    return pixmap


def light_at(position: float, lights: list[float]) -> float:
    """Between two stops the moon grows little by little. ``position`` 1 is the first level."""
    if not lights:
        return 0.0
    at = max(0.0, min(len(lights) - 1.0, position - 1))
    low = int(at)
    high = min(low + 1, len(lights) - 1)
    return lights[low] + (lights[high] - lights[low]) * (at - low)


class MoonDial(QSlider):
    """0 is automatic, with the moon under the horizon; 1 to n are the provider's levels."""

    HEIGHT = 172

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.levels: tuple[Level, ...] = ()
        self.default = ""
        self._lights: list[float] = []
        self._position = self._from = 0.0
        self._travel = 1.0      # 0 to 1: how far the last move has gone
        self._wind = 0.0
        self._hover = -1
        self.setRange(0, 0)
        self.setPageStep(2)
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.valueChanged.connect(self._moved)

    def set_levels(self, levels, default: str, chosen: str) -> None:
        self.levels, self.default = tuple(levels), default
        ids = [level.id for level in self.levels]
        self._lights = phases(ids)
        self.blockSignals(True)
        self.setRange(0, len(ids))
        self.setValue(ids.index(chosen) + 1 if chosen in ids else 0)
        self.blockSignals(False)
        self._position, self._travel = float(self.value()), 1.0
        self._describe()
        self.update()

    def level(self) -> Level | None:
        return self.levels[self.value() - 1] if 0 < self.value() <= len(self.levels) else None

    def _describe(self) -> None:
        level = self.level()
        where = f"{level.label}, {self.value()} de {len(self.levels)}" if level else AUTO
        self.setAccessibleDescription(f"{where}. Con más effort el modelo piensa más, tarda más y gasta más.")

    # -- movement ------------------------------------------------------------
    def _moved(self, _value) -> None:
        self._describe()
        if motion().moves() and self.isVisible():
            self._from, self._travel = self._position, 0.0
            motion().start(self, FAST)
        else:
            self._position, self._travel = float(self.value()), 1.0
        self.update()

    def advance(self, dt: float) -> None:
        self._wind += dt
        if self._travel < 1:
            self._travel = min(1.0, self._travel + dt / 0.42)
            self._position = self._from + (self.value() - self._from) * ease(self._travel)
            if self._travel >= 1:
                motion().start(self, AMBIENT)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        if motion().moves():
            motion().start(self, AMBIENT)

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt API)
        motion().stop(self)
        super().hideEvent(event)

    # -- where things are ----------------------------------------------------
    def _horizon(self) -> float:
        return self.height() * 0.74

    def _along(self, t: float) -> QPointF:
        """The way up, ``t`` from 0 (first level) to 1 (last one)."""
        left, right = 38.0, self.width() - 44.0
        low, high = self._horizon() - 25, 38.0
        return QPointF(left + (right - left) * t, low + (high - low) * math.sin(t * math.pi / 2) ** 1.15)

    def spot(self, position: float) -> QPointF:
        if position >= 1:
            return self._along((position - 1) / (len(self.levels) - 1) if len(self.levels) > 1 else 0.5)
        first = self._along(0 if len(self.levels) > 1 else 0.5)
        return QPointF(first.x(), first.y() + (self._horizon() + 24 - first.y()) * (1 - position))

    def value_at(self, point: QPointF) -> int:
        """The nearest stop. Under the water line, on the left, is automatic."""
        if not self.levels:
            return 0
        if point.y() > self._horizon() and point.x() < self.spot(1).x() + 26:
            return 0
        return min(range(1, len(self.levels) + 1), key=lambda stop: abs(self.spot(stop).x() - point.x()))

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self.value_at(event.position()))
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        stop = self.value_at(event.position())
        if self.isSliderDown():
            self.setValue(stop)
        elif stop != self._hover:
            self._hover = stop
            QToolTip.showText(event.globalPosition().toPoint(), self.levels[stop - 1].label if stop else AUTO, self)
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.setSliderDown(False)
        event.accept()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        return QSize(332, self.HEIGHT)

    # -- the picture ---------------------------------------------------------
    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        shape = QPainterPath()
        shape.addRoundedRect(frame, 12, 12)
        painter.setClipPath(shape)
        up = max(0.0, min(1.0, self._position))
        light = light_at(self._position, self._lights) * up
        horizon = self._horizon()
        if motion().shows():
            self._paint_sky(painter, horizon, light)
        else:
            painter.fillRect(self.rect(), QColor(theme.SURFACE))
        self._paint_way(painter)
        moon = self.spot(self._position)
        painter.save()
        painter.setClipRect(QRectF(0, 0, self.width(), horizon), Qt.ClipOperation.IntersectClip)
        if up > 0:
            draw_moon(painter, moon, 17 + 5 * light, max(light, light_at(self._position, self._lights)), strength=0.4 + 0.6 * up)
        painter.restore()
        if motion().shows():
            self._paint_sea(painter, horizon, moon, light, up)
        painter.setClipping(False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(theme.ACCENT if self.hasFocus() else theme.BORDER), 1.6 if self.hasFocus() else 1))
        painter.drawPath(shape)
        painter.end()

    def _paint_sky(self, painter, horizon, light) -> None:
        sky = QLinearGradient(0, 0, 0, horizon)
        sky.setColorAt(0, mix(QColor(NIGHT_TOP), QColor("#101a44"), light))
        sky.setColorAt(1, mix(QColor("#16244a"), QColor(NIGHT_LOW), 0.35 + 0.65 * light))
        painter.fillRect(QRectF(0, 0, self.width(), horizon + 1), sky)
        dice = random.Random(7)
        painter.setPen(Qt.PenStyle.NoPen)
        # More effort, more stars: they appear one after another, never all at once.
        for number in range(46):
            x, y, size = dice.random() * self.width(), dice.random() ** 1.3 * horizon * 0.8, 0.5 + dice.random() * 0.9
            seen = max(0.0, min(1.0, (0.22 + 0.78 * light) * 46 - number))
            twinkle = 0.75 + 0.25 * math.sin(self._wind * (0.8 + dice.random()) + number)
            painter.setBrush(fade("#dfeaff", 0.75 * seen * twinkle))
            painter.drawEllipse(QPointF(x, y), size, size)
        for color, snow, peaks in (("#263c74", True, ((0.0, 8), (0.1, 17), (0.21, 9), (0.37, 40), (0.52, 14), (0.61, 22), (0.71, 10), (0.86, 34), (1.0, 11))),
                                   ("#111d3f", False, ((0.0, 17), (0.16, 7), (0.3, 13), (0.5, 4), (0.68, 9), (0.92, 18), (1.0, 12)))):
            tint = mix(QColor(color), QColor("#31539a"), 0.4 * light)
            ridge = QPainterPath(QPointF(0, horizon + 1))
            for at, height in peaks:
                ridge.lineTo(at * self.width(), horizon - height)
            ridge.lineTo(self.width(), horizon + 1)
            painter.setBrush(tint)
            painter.drawPath(ridge)
            for (before, low), (at, height), (after, low2) in zip(peaks, peaks[1:], peaks[2:]):
                if not snow or height < 25:
                    continue
                top, cap = QPointF(at * self.width(), horizon - height), 11
                left = top.x() - cap / (height - low) * (at - before) * self.width()
                right = top.x() + cap / (height - low2) * (after - at) * self.width()
                white = QPainterPath(top)
                for across, down in ((1, 1), (0.6, 0.72), (0.3, 1.08), (0, 0.74), (-0.35, 1.1), (-0.62, 0.7), (-1, 1)):
                    white.lineTo(top.x() + abs(across) * ((right if across > 0 else left) - top.x()), top.y() + cap * down)
                white.closeSubpath()
                painter.setBrush(mix(tint, QColor("#e6f0ff"), 0.25 + 0.4 * light))
                painter.drawPath(white)

    def _paint_way(self, painter) -> None:
        """The stops. The ones already passed are lit; the provider's own default wears a ring."""
        count = len(self.levels)
        if not count:
            return
        if count > 1:
            way = QPainterPath(self._along(0))
            for step in range(1, 41):
                way.lineTo(self._along(step / 40))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(fade("#c9d8f5", 0.28), 1.2, Qt.PenStyle.DotLine))
            painter.drawPath(way)
        for stop in range(1, count + 1):
            at, passed = self.spot(stop), stop <= self._position
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fade(GOLD if passed else "#c9d8f5", 0.95 if passed or stop == self._hover else 0.6))
            size = 4.4 if stop == self._hover else 3.2
            painter.drawEllipse(at, size, size)
            if self.levels[stop - 1].id == self.default:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(fade("#dfeaff", 0.8), 1.2))
                painter.drawEllipse(at, 7.5, 7.5)

    def _paint_sea(self, painter, horizon, moon, light, up) -> None:
        depth = self.height() - horizon
        water = QLinearGradient(0, horizon, 0, self.height())
        water.setColorAt(0, mix(QColor("#12244a"), QColor("#24477f"), light))
        water.setColorAt(1, QColor(SEA_LOW))
        painter.fillRect(QRectF(0, horizon, self.width(), depth), water)
        tone = mix(MOON, GOLD, (light - 0.55) / 0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        dice = random.Random(3)
        for row in range(9):  # the moon's path on the water
            y = horizon + 3 + row * depth / 9
            wide = (7 + row * 2.6) * (0.5 + 0.9 * light) * (0.75 + 0.5 * dice.random())
            sway = math.sin(self._wind * 1.6 + row * 1.1) * (1 + 3.5 * light)
            painter.setBrush(fade(tone, (0.10 + 0.55 * light) * up * (1 - row / 11)))
            painter.drawRoundedRect(QRectF(moon.x() - wide + sway, y, 2 * wide, 1.7), 0.8, 0.8)
        if up < 1:  # automatic: only the glow of a moon that has not come out
            first = self.spot(1).x()
            glow = QRadialGradient(QPointF(first, horizon), 46)
            glow.setColorAt(0, fade(PALE, 0.42 * (1 - up)))
            glow.setColorAt(1, fade(PALE, 0))
            painter.save()
            painter.setClipRect(QRectF(0, 0, self.width(), horizon), Qt.ClipOperation.IntersectClip)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(first, horizon), 46, 46)
            painter.restore()
        for layer, (offset, color) in enumerate(((0.30, "#2c5796"), (0.58, "#1b3a6d"))):
            swell = (0.8 + 5.2 * light) * (1 - 0.2 * layer)
            wave = QPainterPath(QPointF(0, self.height()))
            for x in range(0, self.width() + 7, 6):
                wave.lineTo(x, horizon + depth * offset
                            + math.sin(x / (34 - 9 * light) + self._wind * (1.1 + layer * 0.5) + layer * 2) * swell
                            + math.sin(x / 13 - self._wind * 1.7) * swell * 0.3)
            wave.lineTo(self.width(), self.height())
            painter.setBrush(fade(mix(QColor(color), QColor("#101b38"), 0.45 - 0.3 * light), 0.75))
            painter.drawPath(wave)
            if layer == 0:
                self._paint_boat(painter, horizon + depth * offset, light)

    def _paint_boat(self, painter, water, light) -> None:
        x = self.width() * 0.66
        swell = 0.8 + 5.2 * light
        y = water + math.sin(x / (34 - 9 * light) + self._wind * 1.1) * swell - 1
        painter.save()
        painter.translate(x, y)
        painter.rotate(math.cos(x / (34 - 9 * light) + self._wind * 1.1) * (2 + 11 * light))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e9e2cf"))
        sail = QPainterPath(QPointF(0, -17))
        sail.lineTo(9, -4)
        sail.lineTo(0, -4)
        sail.closeSubpath()
        sail.moveTo(-1.6, -14)
        sail.lineTo(-7, -4)
        sail.lineTo(-1.6, -4)
        sail.closeSubpath()
        painter.drawPath(sail)
        painter.setBrush(QColor("#c0504a"))
        hull = QPainterPath(QPointF(-10, -2.5))
        hull.lineTo(11, -2.5)
        hull.lineTo(7, 3)
        hull.lineTo(-7, 3)
        hull.closeSubpath()
        painter.drawPath(hull)
        painter.restore()


class EffortPopup(QFrame):
    """The dial and, in words, what the choice means. Every move is kept at once."""

    chosen = Signal(str)
    asked_again = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("effortPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._provider = self._by = ""
        self._known = Efforts()
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 12)
        box.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel()
        theme.set_role(self.title, "muted")
        head.addWidget(self.title, 1)
        self.again = QToolButton()
        self.again.setObjectName("composerChip")
        self.again.setIcon(icon("refresh"))
        self.again.setIconSize(QSize(14, 14))
        self.again.clicked.connect(self.asked_again.emit)
        head.addWidget(self.again)
        box.addLayout(head)
        self.dial = MoonDial()
        self.dial.valueChanged.connect(self._changed)
        box.addWidget(self.dial)
        ends = QHBoxLayout()
        for text, side in (("rápido y barato", Qt.AlignmentFlag.AlignLeft), ("lento y caro", Qt.AlignmentFlag.AlignRight)):
            end = QLabel(text)
            end.setObjectName("effortEnd")
            end.setAlignment(side)
            ends.addWidget(end, 1)
        box.addLayout(ends)
        name = QHBoxLayout()
        name.setSpacing(8)
        self.name = QLabel()
        self.name.setObjectName("effortName")
        self.word = QLabel()
        self.word.setObjectName("effortWord")
        name.addWidget(self.name)
        name.addWidget(self.word, 0, Qt.AlignmentFlag.AlignVCenter)
        name.addStretch(1)
        self.auto = QPushButton(AUTO)
        self.auto.setObjectName("effortAuto")
        self.auto.setAutoDefault(False)
        policy = self.auto.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.auto.setSizePolicy(policy)
        self.auto.setToolTip("Que decida el proveedor")
        self.auto.clicked.connect(lambda _checked=False: self._automatic())
        name.addWidget(self.auto)
        box.addLayout(name)
        self.meaning = QLabel()
        self.meaning.setObjectName("effortMeaning")
        self.meaning.setTextFormat(Qt.TextFormat.PlainText)
        self.meaning.setWordWrap(True)
        self.meaning.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.meaning.setMinimumHeight(2 * self.meaning.fontMetrics().lineSpacing() + 4)
        box.addWidget(self.meaning)
        self.source = QLabel()
        self.source.setObjectName("effortSource")
        self.source.setTextFormat(Qt.TextFormat.PlainText)
        self.source.setWordWrap(True)
        box.addWidget(self.source)
        self.setFocusProxy(self.dial)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        # A translucent window gets no background from the stylesheet, only its round corners.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.setBrush(QColor(theme.SURFACE_2))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        painter.end()

    def show_model(self, provider: str, model: str, known: Efforts, chosen: str, *, notice: str = "") -> None:
        self._provider, self._known = provider, known
        by_hand = known.state != "levels"
        levels = (Level(chosen),) if by_hand and chosen else known.levels
        short = model.rsplit("/", 1)[-1]
        self.title.setText(self.title.fontMetrics().elidedText(f"Effort de {short}", Qt.TextElideMode.ElideMiddle, 250))
        self.title.setToolTip(model)
        self.dial.setAccessibleName(f"Effort de {short}")
        self.dial.set_levels(levels, known.default, chosen)
        self.again.setToolTip(f"Preguntarle otra vez a {provider} qué niveles tiene")
        self.again.setAccessibleName(self.again.toolTip())
        if by_hand:
            text = f"Lo escribiste en la pestaña Modelo. {provider} no publica qué niveles acepta."
        else:
            text = f"Niveles según {provider}{_day(known.checked_at)}"
        self.say(notice or text, warn=bool(notice))
        self._tell()

    def say(self, text: str, *, warn: bool = False) -> None:
        self.source.setText(text)
        self.source.setProperty("tone", "warn" if warn else "")
        theme.repolish(self.source)

    def _automatic(self) -> None:
        self.dial.setFocus()
        self.dial.setValue(0)

    def _changed(self, _value) -> None:
        self._tell()
        level = self.dial.level()
        self.chosen.emit(level.id if level else "")

    def _tell(self) -> None:
        dial, level = self.dial, self.dial.level()
        self.auto.setVisible(level is not None)
        self.name.setText(level.label if level else AUTO)
        self.word.setText(level.id if level else "")
        self.word.setVisible(bool(level) and level.id not in {"true", "false"} and level.id.lower() != level.label.lower())
        self.meaning.setText(self._meaning(level, dial.value(), dial.levels))

    def _meaning(self, level, stop, levels) -> str:
        if level is None:
            if self._known.default:
                return f"Decide {self._provider}. Para este modelo dice que usa {level_label(self._known.default)}."
            return f"Decide {self._provider}. No dice qué nivel usa."
        if level.note:
            return f"{self._provider} lo describe así: “{level.note}”"
        if level.id.lower() in OFF:
            return "Contesta sin pensar antes. Es lo más rápido y lo que menos gasta."
        if len(levels) == 1:
            return "Con más effort el modelo piensa más, tarda más y gasta más."
        if stop == len(levels):
            return "Lo más que piensa este modelo. También lo que más tarda y más tokens gasta."
        if stop == 1:
            return "Lo que menos piensa este modelo. Contesta antes y gasta menos."
        return f"Piensa más que {levels[stop - 2].label} y menos que {levels[stop].label}. Lo mismo pasa con lo que tarda y gasta."


def _day(stamp: str) -> str:
    try:
        when = datetime.fromisoformat(stamp).astimezone()
    except ValueError:
        return ""
    months = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
    return f" · {when.day} {months[when.month - 1]}"


class EffortChip(QToolButton):
    """The moon in the message box. It is there only when the model has something to choose."""

    changed = Signal(str, str)   # provider, model
    announced = Signal(str)      # one line for the status bar

    def __init__(self, registry, parent=None, *, store: ModelProfileStore | None = None, ask_alone: bool = True):
        super().__init__(parent)
        self.registry, self.store = registry, store or ModelProfileStore()
        self.ask_alone = ask_alone
        self.provider = self.model = self.chosen = ""
        self.known = Efforts()
        self.popup: EffortPopup | None = None
        self._asked: set[tuple[str, str]] = set()
        self._notices: dict[tuple[str, str], str] = {}
        self._compact = False
        self._position = self._from = 0.0
        self._travel = 1.0
        self.brief = True
        self.setObjectName("composerChip")
        self.setProperty("iconWhenCompact", True)
        self.setIconSize(QSize(18, 18))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.clicked.connect(self.open)
        self.hide()

    # -- what applies --------------------------------------------------------
    def set_model(self, provider: str, model: str) -> None:
        self.provider, self.model = provider, model
        self.refresh()
        if self.ask_alone and provider and model:
            self._ask_apart()

    def refresh(self) -> None:
        """Read again what the provider said and what was chosen for this model."""
        self.known = lookup(self.provider, self.model) if self.provider and self.model else Efforts()
        saved = self.store.value(self.provider, self.model, "reasoning_effort") or "" if self.model else ""
        if saved and self.known.state in {"levels", "none"} and saved not in self.known.ids():
            self._drop(saved)
            saved = ""
        self.chosen = saved
        self._go(self._stop(), animate=False)
        self._show()
        if self.popup is not None and self.popup.isVisible():
            self._fill_popup()

    def _drop(self, level: str) -> None:
        """The provider took the level away: back to its default, and say so."""
        text = f"{self.model.rsplit('/', 1)[-1]} ya no tiene el effort «{level_label(level)}». Quedó en {AUTO}."
        self._notices[(self.provider, self.model)] = text
        try:
            self.store.clear_field(self.provider, self.model, "reasoning_effort")
        except OSError:
            pass  # It is not sent either way: core.efforts.to_send checks again.
        self.announced.emit(text)
        self.changed.emit(self.provider, self.model)

    def _levels(self) -> tuple[Level, ...]:
        if self.known.state == "levels":
            return self.known.levels
        return (Level(self.chosen),) if self.chosen else ()

    def available(self) -> bool:
        return bool(self._levels()) or (self.provider, self.model) in self._notices

    def _stop(self) -> int:
        ids = [level.id for level in self._levels()]
        return ids.index(self.chosen) + 1 if self.chosen in ids else 0

    def choose(self, level: str) -> None:
        if level == self.chosen:
            return
        try:
            if level:
                self.store.set_field(self.provider, self.model, "reasoning_effort", level, origin="manual")
            else:
                self.store.clear_field(self.provider, self.model, "reasoning_effort")
        except (OSError, ValueError):
            self.announced.emit("No se pudo guardar el effort. Sigue el de antes.")
            return
        self.chosen = level
        self._notices.pop((self.provider, self.model), None)
        self._go(self._stop(), animate=True)
        self._show()
        self.changed.emit(self.provider, self.model)

    def step(self, direction: int) -> None:
        """One level up or down, from the keyboard and without opening anything."""
        levels = self._levels()
        if not levels:
            self.announced.emit("Este modelo no tiene effort para elegir.")
            return
        stop = max(0, min(len(levels), self._stop() + direction))
        self.choose(levels[stop - 1].id if stop else "")
        self.announced.emit(f"Effort: {levels[stop - 1].label if stop else AUTO}")

    # -- how it looks --------------------------------------------------------
    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        self._show()

    def _show(self) -> None:
        label = level_label(self.chosen) if self.chosen else "Auto"
        notice = self._notices.get((self.provider, self.model), "")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if self._compact else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setText(label)
        self.setProperty("tone", "warn" if notice else "")
        theme.repolish(self)
        spoken = level_label(self.chosen) if self.chosen else AUTO
        self.setToolTip(notice or f"Effort del siguiente turno: {spoken}\nMás effort piensa más, tarda más y gasta más · Alt+. sube, Alt+, baja")
        self.setAccessibleName(f"Effort: {spoken}")
        self.setAccessibleDescription(notice or "Abre el selector. Más effort tarda más y gasta más.")
        self._draw()
        self.setVisible(self.available())

    def _draw(self) -> None:
        self.setIcon(QIcon(moon_icon(self._position, phases([level.id for level in self._levels()]), self.devicePixelRatioF())))

    def _go(self, stop: int, *, animate: bool) -> None:
        if animate and motion().moves() and self.isVisible():
            self._from, self._travel = self._position, 0.0
            motion().start(self, FAST)
        else:
            self._position, self._travel = float(stop), 1.0

    def advance(self, dt: float) -> None:
        self._travel = min(1.0, self._travel + dt / 0.42)
        self._position = self._from + (self._stop() - self._from) * ease(self._travel)
        if self._travel >= 1:
            motion().stop(self)
        self._draw()

    def finish(self) -> None:
        motion().stop(self)
        self._position, self._travel = float(self._stop()), 1.0
        self._draw()

    # -- the popup -----------------------------------------------------------
    def _fill_popup(self) -> None:
        self.popup.blockSignals(True)
        self.popup.show_model(self.provider, self.model, self.known, self.chosen,
                              notice=self._notices.get((self.provider, self.model), ""))
        self.popup.blockSignals(False)

    def open(self) -> None:
        if not self.available():
            return
        if self.popup is None:
            self.popup = EffortPopup(self)
            self.popup.chosen.connect(self.choose)
            self.popup.asked_again.connect(self.ask_again)
        self._fill_popup()
        window = self.window()
        self.popup.setFixedWidth(max(256, min(356, window.width() - 24)))
        self.popup.adjustSize()
        self.popup.move(self._place(self.popup.size(), window))
        self.popup.show()
        self.popup.dial.setFocus(Qt.FocusReason.PopupFocusReason)

    def _place(self, size: QSize, window: QWidget):
        """Over the chip, inside the window, and under it only when there is no room above."""
        corner = self.mapToGlobal(self.rect().topLeft())
        area = window.frameGeometry()
        x = max(area.left() + 8, min(corner.x() - 12, area.right() - size.width() - 8))
        y = corner.y() - size.height() - 8
        if y < area.top() + 8:
            y = min(corner.y() + self.height() + 8, max(area.top() + 8, area.bottom() - size.height() - 8))
        corner.setX(x)
        corner.setY(y)
        return corner

    # -- asking the provider ---------------------------------------------------
    def _ask_apart(self) -> None:
        kind = (self.registry.list().get(self.provider) or {}).get("provider", "")
        key = (self.provider, self.model if kind == "ollama" else "")
        if kind in ASKED_APART and key not in self._asked:
            self._asked.add(key)
            self._ask(quiet=True)

    def ask_again(self) -> None:
        if self.popup is not None:
            self.popup.again.setEnabled(False)
            self.popup.say(f"Preguntándole a {self.provider}…")
        self._ask(quiet=False)

    def _ask(self, *, quiet: bool) -> None:
        provider, model, registry = self.provider, self.model, self.registry
        ask(self, lambda: asyncio.run(ProviderService(registry).load_efforts(provider, model)),
            lambda _known, error: self._answered(provider, model, error, quiet))

    def _answered(self, provider: str, model: str, error, quiet: bool) -> None:
        if self.popup is not None:
            self.popup.again.setEnabled(True)
        if (provider, model) != (self.provider, self.model):
            return
        self.refresh()
        if error and not quiet and self.popup is not None:
            kept = f" Sigo con lo que dijo{_day(self.known.checked_at).replace(' ·', ' el')}." if self.known.state == "levels" else ""
            self.popup.say(f"No se pudo preguntar a {provider}.{kept}", warn=True)


__all__ = ["EffortChip", "EffortPopup", "MoonDial", "draw_moon", "phases"]
