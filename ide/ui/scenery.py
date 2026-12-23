"""The Faro Azul inside the IDE: a living cover and a small bay that shows the project.

The pictures come from ISyCode's own vector scene (scripts/faro_azul.py and
faro_navidad.py). Only the parts that move are drawn on every frame.
"""

from __future__ import annotations

import math
import random
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF, QRadialGradient)
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import theme
from .motion import AMBIENT, FAST, STEADY, ease, motion, season

ASSETS = Path(__file__).with_name("assets") / "escena"
SCENE_W, SCENE_H = 1200, 480
LAMP = QPointF(563, 75)
GOLD = QColor("#ffcf6b")
SKIP = {"venv", "node_modules", "__pycache__", "dist", "build", "target"}  # and every hidden folder
STYLES = ("tavern", "chalet", "shop", "cabin")
HOUSE = 82     # height of a house picture in the bay, with its air above


def picture(name: str, size=None) -> QPixmap:
    """Decode straight at the size on screen: nothing larger ever stays in memory."""
    reader = QImageReader(str(ASSETS / f"{name}.webp"))
    if size is not None:
        reader.setScaledSize(size)
    return QPixmap.fromImage(reader.read())


@lru_cache(maxsize=32)
def sprite(name: str, height: int, ratio: float) -> QPixmap:
    image = QImage(str(ASSETS / f"{name}.webp")).scaledToHeight(
        round(height * ratio), Qt.TransformationMode.SmoothTransformation)
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def draw_beam(painter: QPainter, lamp: QPointF, tip: QPointF, spread: float, strength: float) -> None:
    """A cone of light from the lantern to ``tip``."""
    dx, dy = tip.x() - lamp.x(), tip.y() - lamp.y()
    length = math.hypot(dx, dy) or 1
    nx, ny = -dy / length, dx / length
    painter.setPen(Qt.PenStyle.NoPen)
    for width, alpha in ((1.0, 64), (0.55, 70), (0.2, 80)):
        gradient = QLinearGradient(lamp, tip)
        near, far = QColor("#ffc65c"), QColor("#ff9f2e")
        near.setAlpha(round(alpha * strength))
        far.setAlpha(0)
        middle = QColor("#ffb03c")
        middle.setAlpha(round(alpha * 0.55 * strength))
        gradient.setColorAt(0, near)
        gradient.setColorAt(0.55, middle)
        gradient.setColorAt(1, far)
        painter.setBrush(gradient)
        half = spread * width / 2
        painter.drawPolygon(QPolygonF([
            QPointF(lamp.x() - nx * 2, lamp.y() - ny * 2), QPointF(tip.x() - nx * half, tip.y() - ny * half),
            QPointF(tip.x() + nx * half, tip.y() + ny * half), QPointF(lamp.x() + nx * 2, lamp.y() + ny * 2)]))


class FaroCover(QWidget):
    """The village behind the first question. The beam turns, the stars twinkle and, in season, it snows."""

    TURN = 14.0
    REST = 45.0     # seconds without the person near it before the scene holds still

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.clock = 0.0
        self.awake = self.REST
        self._key = None
        self._back = self._front = self._veil = None
        rng = random.Random(366)
        self._stars = [(rng.uniform(20, 1180), rng.uniform(6, 105), rng.uniform(0, 6.28), rng.choice((1, 2, 3)))
                       for _ in range(26)]
        self._flakes = [(rng.uniform(0, 1), rng.uniform(0, 1), rng.uniform(14, 40), rng.uniform(0.8, 2.3),
                         rng.uniform(0, 6.28)) for _ in range(64)]
        motion().level_changed.connect(self.sync)

    def sync(self) -> None:
        self.setVisible(motion().shows())
        if self.isVisible() and motion().moves() and self.awake > 0:
            motion().start(self, AMBIENT)
        else:
            motion().stop(self)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self.stir()
        self.sync()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().hideEvent(event)
        motion().stop(self)
        self._back = self._front = self._veil = self._key = None  # the pictures only live while they are seen

    def stir(self) -> None:
        """Someone is here: keep moving for a while."""
        resting = self.awake <= 0
        self.awake = self.REST
        if resting and self.isVisible() and motion().moves():
            motion().start(self, AMBIENT)

    def advance(self, dt: float) -> None:
        self.awake -= dt
        if self.awake <= 0:
            motion().stop(self)
            return
        self.clock += dt * min(1.0, self.awake / 2 + 0.05)  # it slows down before it rests
        self.update()

    def _prepare(self) -> bool:
        """Pictures for this size. False when they could not be read."""
        ratio = self.devicePixelRatioF()
        key = (self.width(), self.height(), ratio, season())
        if key == self._key:
            return self._back is not None
        self._key = key
        self.scale = max(self.width() / SCENE_W, self.height() / (SCENE_H - 40))
        # Keep the lighthouse in view: crop the sides evenly around it and the foot of the forest.
        self.left = min(0.0, max(self.width() - SCENE_W * self.scale, self.width() / 2 - LAMP.x() * self.scale))
        width, height = round(SCENE_W * self.scale * ratio), round(SCENE_H * self.scale * ratio)
        name = f"bahia-{season()}"
        self._back = self._front = None
        whole = picture(name, QSize(width, height))
        if whole.isNull():
            return False
        crop = QRect(round(-self.left * ratio), 0, round(self.width() * ratio), round(self.height() * ratio))
        self._back = whole.copy(crop)
        front = picture(name + "-frente", QSize(width, round(height * 250 / SCENE_H)))
        self._front = front.copy(QRect(crop.x(), 0, crop.width(), front.height()))
        for pixmap in (self._back, self._front):
            pixmap.setDevicePixelRatio(ratio)
        # The scene melts into the chat background, so the page below stays as sober as before.
        fade = QLinearGradient(0, self.height() * 0.5, 0, self.height())
        for stop in range(9):
            tone = QColor(theme.BG)
            tone.setAlpha(round(255 * ease(stop / 8)))
            fade.setColorAt(stop / 8, tone)
        for pixmap in (self._back, self._front):
            painter = QPainter(pixmap)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            painter.fillRect(self.rect(), fade)
            painter.end()
        return True

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        if self.width() < 120 or self.height() < 60 or not self._prepare():
            painter.fillRect(self.rect(), QColor(theme.BG))
            return
        if not motion().running():
            motion().wake()
        painter.drawPixmap(0, 0, self._back)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.scale

        def at(x, y):
            return QPointF(self.left + x * s, y * s)

        painter.setPen(Qt.PenStyle.NoPen)
        for x, y, phase, speed in self._stars:
            shine = (0.5 + 0.5 * math.sin(self.clock * speed * 0.9 + phase)) ** 3
            if shine > 0.15:
                painter.setBrush(QColor(225, 240, 255, round(230 * shine)))
                painter.drawEllipse(at(x, y), (0.6 + shine) * s, (0.6 + shine) * s)
        # The lens seen in projection: long to the sides, a flare when it faces us.
        angle = math.tau * self.clock / self.TURN
        c, facing = math.cos(angle), math.sin(angle)
        reach = 520 * c
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        if abs(reach) > 30:
            draw_beam(painter, at(LAMP.x(), LAMP.y()), at(LAMP.x() + reach, LAMP.y() + 36 + 30 * facing),
                      (40 + 90 * abs(c)) * s, 0.55 + 0.45 * abs(c))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.drawPixmap(0, 0, self._front)
        glow = 34 + 46 * max(0.0, facing) ** 6
        lamp = at(LAMP.x(), LAMP.y())
        halo = QRadialGradient(lamp, glow * s)
        halo.setColorAt(0, QColor(255, 244, 205, 235))
        halo.setColorAt(0.25, QColor(255, 214, 120, 130))
        halo.setColorAt(1, QColor(255, 180, 70, 0))
        painter.setBrush(halo)
        painter.drawEllipse(lamp, glow * s, glow * s)
        if season() == "navidad":
            for x, y, speed, size, sway in self._flakes:
                px = (x * self.width() + math.sin(self.clock * 0.6 + sway) * 14) % self.width()
                py = (y * self.height() + self.clock * speed) % self.height()
                painter.setBrush(QColor(240, 246, 255, round(190 * (1 - py / self.height()) ** 0.7)))
                painter.drawEllipse(QPointF(px, py), size, size)
        painter.end()


class ProjectBay(QWidget):
    """The project as a row of houses: the beam points at the folder the agent is touching.

    Everything here comes from real events. A window is lit only after a change
    was applied in that folder.
    """

    HEIGHT = 112
    DWELL = 0.75    # seconds each place keeps the light: real tools finish in milliseconds

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setAccessibleName("Bahía del proyecto: carpetas y actividad del agente")
        self.root = Path(".")
        self.folders: list[str] = []
        self.lit: dict[str, float] = {}     # folder -> how lit its window is, 0 to 1
        self.target = ""                    # folder under the beam
        self.state = "idle"                 # idle, thinking, reading, editing, approval, done, failed
        self.clock = 0.0
        self.settle = 0.0                   # seconds left of movement after the last change
        self.dwell = 0.0
        self.pending: list[tuple[str, str]] = []
        self.beam = QPointF(0, 0)
        self._ground = None
        self._key = None
        rng = random.Random(8)
        self._stars = [(rng.random(), rng.uniform(4, 52), rng.uniform(0, 6.28)) for _ in range(34)]
        self._sparks: list[list[float]] = []
        motion().level_changed.connect(self.sync)

    # --- what it shows ----------------------------------------------------
    def set_project(self, root) -> None:
        root = Path(root)
        folders = []
        try:
            for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if self._is_house(item.name) and item.is_dir() and not item.is_symlink():
                    folders.append(item.name)
        except OSError:
            pass
        self.root = root
        self.folders = folders
        self.rest()

    def rest(self) -> None:
        """A new conversation: every window goes dark."""
        self.lit.clear()
        self.pending.clear()
        self._sparks.clear()
        self.target, self.state = "", "idle"
        self.dwell = self.settle = 0.0
        self.sync()

    def folder_of(self, path: str) -> str:
        """Top-level folder of a path the agent used; '' is the root of the project."""
        try:
            candidate = Path(path)
            if candidate.is_absolute():
                candidate = candidate.relative_to(self.root.resolve())
            parts = [p for p in candidate.parts if p not in {".", ""}]
        except (ValueError, OSError):
            return ""
        return parts[0] if parts and parts[0] in self.folders else ""

    def _welcome(self, path: str) -> None:
        """A folder created during the conversation gets its house."""
        parts = Path(path).parts
        name = parts[0] if len(parts) > 1 and not Path(path).is_absolute() else ""
        if self._is_house(name) and name not in self.folders and (self.root / name).is_dir():
            self.folders = sorted([*self.folders, name], key=str.lower)

    @staticmethod
    def _is_house(name: str) -> bool:
        return bool(name) and name not in SKIP and not name.startswith(".")

    def show_state(self, state: str, path: str | None = None) -> None:
        target = self.target if path is None else self.folder_of(path)
        if state in {"approval", "done", "failed"} or not motion().running():
            self.pending.clear()
            self._turn_to(state, target)
        elif state == "thinking":
            if not self.pending and self.dwell <= 0:
                self._turn_to(state, target)
            elif (state, target) not in self.pending[-1:]:
                self.pending.append((state, target))
        elif (state, target) != (self.state, self.target) or self.pending:
            # Thinking never delays the next real place.
            self.pending = [p for p in self.pending if p[0] != "thinking"][-3:] + [(state, target)]
            if self.dwell <= 0:
                self._turn_to(*self.pending.pop(0))
        self.sync()

    def _turn_to(self, state: str, target: str) -> None:
        self.state, self.target = state, target
        self.dwell = 0.0 if state == "thinking" else self.DWELL
        self.settle = 2.4

    def light_up(self, path: str) -> None:
        self._welcome(path)
        folder = self.folder_of(path)
        moving = motion().moves() and self.isVisible()
        self.lit[folder] = max(self.lit.get(folder, 0.0), 0.0 if moving else 1.0)
        self.pending.clear()
        # The last line can land after the turn ended: the light goes there, the work does not resume.
        self._turn_to(self.state if self.state in {"idle", "done", "failed"} else "editing", folder)
        if moving:
            x = self._house_x(folder)
            for _ in range(16):
                angle, speed = random.uniform(-2.6, -0.5), random.uniform(24, 74)
                self._sparks.append([x, self.HEIGHT - 46, math.cos(angle) * speed, math.sin(angle) * speed, 1.0])
            del self._sparks[:-64]
        self.sync()

    def door(self, path: str) -> QPoint:
        """Where the house of a path is, in this widget."""
        return QPoint(round(self._house_x(self.folder_of(path))), 62)

    def visible_folders(self) -> list[str]:
        room = max(1, int((self.width() - 122) // 82))
        shown = ["", *self.folders]
        if len(shown) <= room:
            return shown
        # Folders in use never fall out of the row.
        busy = [f for f in shown if f in self.lit or f == self.target]
        rest = [f for f in shown if f not in busy]
        keep = set(busy[:room] + rest[:max(0, room - len(busy))])
        return [f for f in shown if f in keep]

    def _house_x(self, folder: str) -> float:
        shown = self.visible_folders()
        index = shown.index(folder) if folder in shown else 0
        step = min(104.0, (self.width() - 122) / max(1, len(shown)))
        return 112 + step * (index + 0.5)

    # --- clock ------------------------------------------------------------
    def sync(self) -> None:
        busy = self.settle > 0 or self.pending or self._sparks or self.state in {"thinking", "reading", "editing"}
        if motion().moves() and self.isVisible() and busy:
            motion().start(self, FAST if self._sparks else STEADY)
        else:
            motion().stop(self)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self.sync()

    def advance(self, dt: float) -> None:
        self.clock += dt
        self.settle = max(0.0, self.settle - dt)
        self.dwell = max(0.0, self.dwell - dt)
        if self.dwell <= 0 and self.pending:
            self._turn_to(*self.pending.pop(0))
        for folder, value in self.lit.items():
            if value < 1:
                self.lit[folder] = min(1.0, value + dt * 1.6)
        for spark in self._sparks:
            spark[0] += spark[2] * dt
            spark[1] += spark[3] * dt
            spark[3] += 90 * dt
            spark[4] -= dt * 1.1
        self._sparks = [s for s in self._sparks if s[4] > 0]
        goal = self._beam_goal()
        blend = 1 - math.exp(-dt * 6)
        self.beam += (goal - self.beam) * blend
        self.sync()

    def _beam_goal(self) -> QPointF:
        if self.state == "thinking" or not self.isVisible():
            sweep = 0.5 + 0.5 * math.sin(self.clock * 0.9)
            return QPointF(150 + sweep * max(60, self.width() - 200), 26 + 16 * math.sin(self.clock * 0.9 + 1.2))
        if self.state in {"idle", "done", "failed"} and not self.target:
            return QPointF(self.width() * 0.8, 34)
        return QPointF(self._house_x(self.target), self.HEIGHT - 44)

    # --- painting ---------------------------------------------------------
    def _prepare(self) -> None:
        ratio = self.devicePixelRatioF()
        key = (self.width(), ratio, season())
        if key == self._key:
            return
        self._key = key
        ground = QPixmap(round(self.width() * ratio), round(self.HEIGHT * ratio))
        ground.setDevicePixelRatio(ratio)
        ground.fill(Qt.GlobalColor.transparent)
        w, h = self.width(), self.HEIGHT
        snow = season() == "navidad"
        p = QPainter(ground)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 12, 12)
        p.setClipPath(frame)
        sky = QLinearGradient(0, 0, 0, h)
        sky.setColorAt(0, QColor("#0b1226"))
        sky.setColorAt(0.7, QColor("#1a2a4e"))
        sky.setColorAt(1, QColor("#101a33"))
        p.fillRect(self.rect(), sky)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, phase in self._stars:
            p.setBrush(QColor(215, 232, 255, 70 + round(110 * abs(math.sin(phase)))))
            p.drawEllipse(QPointF(x * w, y), 0.9, 0.9)
        for color, base, rough, seed in (("#1c2c4f", 52, 13, 3), ("#16233f", 66, 9, 5)):
            hills = QPainterPath(QPointF(0, h))
            for i in range(0, w + 24, 24):
                hills.lineTo(i, base + rough * math.sin(i * 0.013 + seed) + rough * 0.5 * math.sin(i * 0.037 + seed * 2))
            hills.lineTo(w, h)
            p.setBrush(QColor(color))
            p.drawPath(hills)
        shore = QPainterPath(QPointF(0, h))
        shore.lineTo(0, 78)
        shore.cubicTo(60, 70, 90, 88, 130, 86)
        shore.lineTo(w, 84)
        shore.lineTo(w, h)
        rng = random.Random(21)
        for i in range(int(w / 26)):  # pines behind the houses
            x, tall = 120 + i * 26 + rng.uniform(-9, 9), rng.uniform(16, 34)
            for level in range(3):
                top = 90 - tall + level * tall * 0.24
                half = tall * (0.16 + 0.09 * level)
                foot = top + tall * 0.42
                p.setBrush(QColor(("#5f76ab", "#4c639a", "#3d5388")[level] if snow else ("#1c3a49", "#17313f", "#132a37")[level]))
                p.drawPolygon(QPolygonF([QPointF(x, top), QPointF(x + half, foot), QPointF(x - half, foot)]))
                if snow:  # moonlit side
                    p.setBrush(QColor("#a9bde6"))
                    p.drawPolygon(QPolygonF([QPointF(x, top), QPointF(x + half, foot), QPointF(x + half * 0.35, foot - 2)]))
        p.setBrush(QColor("#46598a" if snow else "#0f1e31"))
        p.drawPath(shore)
        p.setBrush(QColor(8, 13, 26, 200))
        p.drawRect(QRectF(0, h - 22, w, 22))
        p.drawPixmap(QPointF(19, 0), sprite(f"faro-{season()}", 86, ratio))
        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawPath(frame)
        p.end()
        self._ground = ground

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        if not motion().running():
            motion().wake()
        self._prepare()
        if self.beam.isNull() or not motion().running():
            self.beam = self._beam_goal()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._ground)
        w, h = self.width(), self.HEIGHT
        lamp = QPointF(19 + 60 * 86 / 196, 75 * 86 / 196)
        ratio = self.devicePixelRatioF()
        waiting = self.state == "approval"
        strength = {"idle": 0.25, "done": 0.5, "failed": 0.4, "approval": 1.0}.get(self.state, 0.9)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        reach = self.beam + (self.beam - lamp) * 0.22
        draw_beam(p, lamp, reach, 78, strength)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        shown = self.visible_folders()
        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        step = min(104.0, (w - 122) / max(1, len(shown)))
        for index, folder in enumerate(shown):
            x = 112 + step * (index + 0.5)
            style = "clock" if not folder else STYLES[self.folders.index(folder) % len(STYLES)]
            dark = sprite(f"casa-{style}-{season()}-apagada", HOUSE, ratio)
            place = QPointF(x - dark.width() / ratio / 2, self.HEIGHT - 24 - HOUSE * 0.94)
            level = ease(self.lit.get(folder, 0.0))
            if level < 1:
                p.setOpacity(0.62 if folder != self.target else 0.9)
                p.drawPixmap(place, dark)
                p.setOpacity(1)
            if level > 0:
                warm = QRadialGradient(QPointF(x, h - 38), 46)
                warm.setColorAt(0, QColor(255, 176, 74, round(135 * level)))
                warm.setColorAt(1, QColor(255, 150, 50, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(warm)
                p.drawEllipse(QPointF(x, h - 38), 46, 34)
                p.setOpacity(level)
                p.drawPixmap(place, sprite(f"casa-{style}-{season()}", HOUSE, ratio))
                p.setOpacity(1)
            here = folder == self.target and self.state not in {"idle", "thinking"}
            p.setPen(QColor(theme.TEXT if here or level else "#93a2c4"))
            name = p.fontMetrics().elidedText(folder or "raíz", Qt.TextElideMode.ElideMiddle, int(step - 8))
            p.drawText(QRectF(x - step / 2, h - 20, step, 16), Qt.AlignmentFlag.AlignCenter, name)
            if here and waiting:
                bob = 3 * math.sin(self.clock * 5) if motion().moves() else 0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.WARN))
                p.drawEllipse(QPointF(x + 24, 26 + bob), 7, 7)
                p.setPen(QColor(theme.BG))
                p.drawText(QRectF(x + 17, 18 + bob, 14, 16), Qt.AlignmentFlag.AlignCenter, "?")
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, _vx, _vy, life in self._sparks:
            p.setBrush(QColor(255, 207, 107, round(255 * min(1, life))))
            p.drawEllipse(QPointF(x, y), 1.6, 1.6)
        p.end()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            shown = self.visible_folders()
            step = min(104.0, (self.width() - 122) / max(1, len(shown)))
            index = int((event.pos().x() - 112) // step)
            if 0 <= index < len(shown):
                folder = shown[index]
                text = (folder + "/") if folder else "Archivos en la raíz del proyecto"
                if folder in self.lit:
                    text += " · con cambios aplicados en esta conversación"
                QToolTip.showText(event.globalPos(), text, self)
                return True
        return super().event(event)
