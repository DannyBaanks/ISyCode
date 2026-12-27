"""The cat from the logo, walking on the composer box, whose top border ripples
with the model's token speed; at rest it sleeps over the tok/s counter."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from core.malbolgato_states import state_for
from core.system_pulse import SystemPulse

from . import theme
from .motion import FAST, motion

READ = {"read", "list", "glob", "grep", "search", "tree", "find", "query", "scan", "git", "recall"}
WRITE = {"write", "edit", "patch", "multi_edit", "apply_patch"}


def border_amplitude(rate: float | None) -> float:
    """How high the box's top border ripples, in pixels, for a live tok/s.

    Nothing at rest, a swell for a trickle, capped so a fast model cannot
    throw the border into the status line. Log-shaped: 10 tok/s already
    shows, 150 tok/s is nearly the cap.
    """
    if not rate or rate <= 0:
        return 0.0
    return min(9.0, 4.5 * math.log10(1 + rate / 4.0))


def wave_envelope(x: float, width: float, left_flat: float, right_flat: float) -> float:
    """0 over the figure zones at both ends, 1 in the middle stretch.

    The border stays flat where the numbers live (context left, tok/s
    right) and ripples only between them, easing in over 70 px.
    """
    def ramp(distance: float) -> float:
        t = max(0.0, min(1.0, distance / 70.0))
        return t * t * (3 - 2 * t)
    return ramp(x - left_flat) * ramp(right_flat - x)


def pose_for(phase: str, tool: str = "") -> str:
    if tool or phase in {"retrying", "compacting"}:
        pose, _system, label = state_for(phase, tool)
        if label != "en reposo":
            return pose
    if phase == "approval":
        return "ask"
    if phase in {"error", "failed"}:
        return "error"
    if phase in {"provider_wait", "provider_activity", "tool_arguments", "reasoning", "finalizing"}:
        return "think"
    if phase == "project":
        return "sniff"
    if phase == "tool":
        base = tool.lower()
        if any(word in base for word in WRITE):
            return "type"
        if any(word in base for word in READ):
            return "sniff"
        return "run"
    if phase == "text":
        return "type"
    if phase in {"stopping", ""}:
        return "sit"
    return "walk"


def _path(*points) -> QPainterPath:
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        if len(point) == 2:
            path.lineTo(*point)
        else:
            path.cubicTo(*point)
    return path


def draw_cat(p: QPainter, x: float, y: float, facing: int, pose: str, t: float, height: float = 30) -> None:
    """``x, y`` is the ground under the middle of the cat. Drawn facing right on a 60 x 40 grid."""
    p.save()
    p.translate(x, y)
    k = height / 40
    p.scale(k * facing, k)
    p.translate(-30, -40)
    ink = QLinearGradient(2, 0, 58, 0)
    ink.setColorAt(0, QColor("#2aa7ff"))
    ink.setColorAt(0.5, QColor("#4cc9f0"))
    ink.setColorAt(0.8, QColor("#dff6ff"))
    ink.setColorAt(1, QColor("#ffffff"))
    line = QPen(ink, 2.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    body_fill = QColor("#0a1420")

    if pose == "sleep":
        breath = 0.6 * math.sin(t * 1.6)
        p.setPen(line)
        p.setBrush(body_fill)
        p.drawPath(_path((9, 38), (4, 24 - breath, 22, 19 - breath, 34, 24 - breath), (46, 27, 48, 36, 44, 38), (9, 38)))
        p.drawPath(_path((34, 38), (30, 27, 34, 26, 36, 25), (36, 19), (41, 23), (48, 23), (53, 19), (53, 26),
                         (58, 30, 56, 38, 50, 38), (34, 38)))
        p.setPen(QPen(ink, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for u in (41, 49):
            p.drawPath(_path((u - 2, 30), (u - 1, 32, u + 1, 32, u + 2, 30)))
        p.restore()
        return

    moving = pose in {"walk", "run", "sniff"}
    speed = {"walk": 7.5, "run": 15, "sniff": 5}.get(pose, 0)
    stride = {"walk": 6, "run": 10, "sniff": 3.5}.get(pose, 0)
    beat = t * speed
    bounce = abs(math.sin(beat)) * (2.4 if pose == "run" else 0.9) if moving else 0
    sitting = pose in {"sit", "ask", "type"}
    joy = pose == "joy"
    if joy:
        jump = abs(math.sin(t * 5.2)) * 15
        p.translate(0, -jump)
        bounce = 0

    # Tail
    wag = math.sin(t * (9 if joy else 3.4 if sitting else speed * 0.5)) * (5 if sitting or joy else 3)
    p.setPen(line)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if sitting:
        p.drawPath(_path((15, 37), (4, 38, 2, 28, 5 + wag * 0.5, 21), (7 + wag, 15, 2 + wag, 14, 1 + wag, 17)))
    else:
        p.drawPath(_path((12, 24 - bounce), (3, 24, 3, 14, 6 + wag * 0.4, 9), (8 + wag, 4, 1 + wag, 4, 1 + wag, 8)))

    # Legs
    if sitting:
        p.setBrush(body_fill)
        p.drawPath(_path((15, 38), (10, 24, 22, 16, 36, 18), (40, 24, 38, 34, 38, 38), (15, 38)))
        p.drawPath(_path((15, 38), (25, 38)))
        if pose == "ask":
            lift = 2.4 * math.sin(t * 5)
            p.drawPath(_path((36, 27), (43, 27, 47, 24, 49, 18 + lift)))
            p.drawPath(_path((33, 28), (33, 38), (37, 38)))
        elif pose == "type":
            for u, phase in ((34, 0), (39, math.pi)):
                tap = 3.6 * max(0, math.sin(t * 15 + phase))
                p.drawPath(_path((u - 3, 27), (u + 2, 38 - tap), (u + 6, 38 - tap)))
        else:
            p.drawPath(_path((34, 27), (35, 38), (39, 38)))
    else:
        for u, phase in ((15, 0), (20, math.pi), (35, math.pi * 0.9), (40, 0.1)):
            swing = math.sin(beat + phase) * stride
            lift = max(0, math.cos(beat + phase)) * (stride * 0.6)
            if joy:
                swing, lift = (-6 if u < 25 else 7), 5
            hip = (u, 27 - bounce)
            foot = (u + swing, 38.5 - lift)
            p.drawPath(_path(hip, ((hip[0] + foot[0]) / 2 - 1.2, 33 - bounce, foot[0], 36 - lift, *foot)))
        p.setBrush(body_fill)
        p.drawPath(_path((12, 24 - bounce), (12, 15 - bounce, 20, 15 - bounce, 38, 16 - bounce),
                         (44, 22 - bounce, 42, 30 - bounce, 38, 29 - bounce), (18, 29 - bounce),
                         (13, 29 - bounce, 12, 27 - bounce, 12, 24 - bounce)))

    # >_ on the side, like the logo
    p.setPen(QPen(QColor("#35c8ff"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    sx, sy = (20, 24) if sitting else (19, 19 - bounce)
    p.drawPath(_path((sx, sy), (sx + 3.6, sy + 3.2), (sx, sy + 6.4)))
    if int(t * 2) % 2 == 0 or not sitting:
        p.drawPath(_path((sx + 6.4, sy + 6.6), (sx + 11, sy + 6.6)))

    # Head
    hx, hy = 37, 4 - bounce
    if pose == "sniff":
        hx, hy = 41, 13 + math.sin(t * 6)
    elif sitting:
        hx, hy = 32, 2 + (0.8 * math.sin(t * 15) if pose == "type" else 0)
    p.translate(hx, hy)
    p.setPen(line)
    p.setBrush(body_fill)
    p.drawPath(_path((1, 8), (0.5, 0), (6, 4), (14, 4), (19.5, 0), (19, 8), (21, 13, 19, 19, 13, 19), (7, 19),
                     (1, 19, -1, 13, 1, 8)))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#6fd6ff"))
    blink = (t % 3.7) < 0.12
    for u in (5.6, 12.4):
        p.drawRoundedRect(QRectF(u, 8.4 + (2 if blink else 0), 2.4, 0.9 if blink else 5), 1.1, 1.1)
    p.restore()


# Companion's MIT-licensed Malbolgato atlas, packed as 8 × 11 frames.
_MALBOLGATO_SHEET = QImage(str(Path(__file__).parent / "assets" / "malbolgato" / "spritesheet.webp"))
_CELL_W, _CELL_H, _FLOOR = 192, 208, 203
CAT_HEIGHT = 50
#: pose: (row, frames, frames per second). Frames repeat to hold a gesture: a cat that blinks
#: sits still most of the time, it does not switch drawings at a constant beat.
_ANIMATIONS = {
    "sit": (0, (0,) * 9 + (1,) + (0,) * 5 + (2, 3, 3, 2) + (0,) * 4 + (1,), 5.0),
    "think": (9, (0, 0, 0, 1, 2, 3, 3, 3, 2, 1), 3.2),
    "sniff": (9, (4, 5, 6, 7, 7, 6, 5, 4), 6.0),
    "type": (7, (0, 1, 0, 3, 2, 1, 4, 3), 9.0),
    "ask": (3, (0, 1, 2, 1), 4.0),
    "joy": (6, tuple(range(6)), 8.0),
    "error": (5, (0, 1, 1, 2, 1, 0, 0, 0), 4.0),
}
_FALL_ASLEEP = ((5, 0), (5, 1), (5, 2), (5, 3), (5, 4))
#: Pixels of ground that one drawing of the walk covers, so the paws do not slide.
_STRIDE = 5.5
_FRAMES: dict[tuple, QImage] = {}


def malbolgato_frame(row: int, column: int, height: int, ratio: float = 1.0) -> QImage:
    """One drawing at its final size, with a thin light edge.

    The cat is black and the window is almost black: without the edge only its yellow marks
    could be seen. Shrinking once and well, here, also keeps those marks from sparkling.
    """
    key = (row, column, height, round(ratio, 2))
    found = _FRAMES.get(key)
    if found is not None:
        return found
    size = max(1, round(height * ratio))
    small = _MALBOLGATO_SHEET.copy(QRect(column * _CELL_W, row * _CELL_H, _CELL_W, _CELL_H)).scaled(
        round(size * _CELL_W / _CELL_H), size, Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    shape = QImage(small.size(), QImage.Format.Format_ARGB32_Premultiplied)
    shape.fill(QColor("#7f93c4"))
    p = QPainter(shape)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.drawImage(0, 0, small)
    p.end()
    made = QImage(small.size(), QImage.Format.Format_ARGB32_Premultiplied)
    made.fill(Qt.GlobalColor.transparent)
    p = QPainter(made)
    p.setOpacity(0.5)
    edge = max(1.0, ratio)
    for dx, dy in ((-edge, 0), (edge, 0), (0, -edge), (0, edge)):
        p.drawImage(QPointF(dx, dy), shape)
    p.setOpacity(1.0)
    p.drawImage(0, 0, small)
    p.end()
    if len(_FRAMES) > 400:  # another screen, another scale: start again
        _FRAMES.clear()
    _FRAMES[key] = made
    return made


def malbolgato_pose(pose: str, facing: int, t: float, since: float, walked: float,
                    jump_progress: float | None = None) -> tuple[int, int]:
    """(row, column) of the drawing. ``since``: seconds in this pose; ``walked``: pixels of ground."""
    if jump_progress is not None:
        return 4, min(4, int(max(0.0, min(1.0, jump_progress)) * 5))
    if pose in {"walk", "run", "home"}:
        return (1 if facing >= 0 else 2), int(abs(walked) / (_STRIDE * (1.7 if pose == "run" else 1.0))) % 8
    if pose == "sleep":  # it lies down once and stays asleep; waking up is another pose
        return _FALL_ASLEEP[min(len(_FALL_ASLEEP) - 1, int(since * 5))]
    row, frames, fps = _ANIMATIONS.get(pose, _ANIMATIONS["sit"])
    return row, frames[int(since * fps) % len(frames)]


def draw_malbolgato(p: QPainter, x: float, y: float, facing: int, pose: str, t: float,
                    height: float = CAT_HEIGHT, jump_progress: float | None = None, *, since: float | None = None,
                    walked: float = 0.0, wide: float = 1.0, tall: float = 1.0, wobble: float = 0.0) -> None:
    """Paint one drawing with its paws on ``y``.

    ``wide`` and ``tall`` squash it (a landing, a turn). ``wobble`` is how many pixels the body
    waves from side to side: it moves in slices, more at the ears than at the paws.
    """
    if _MALBOLGATO_SHEET.isNull():
        draw_cat(p, x, y, facing, "run" if jump_progress is not None else pose, t, height * 0.75)
        return
    row, column = malbolgato_pose(pose, facing, t, t if since is None else since, walked, jump_progress)
    device = p.device()
    ratio = device.devicePixelRatioF() if device is not None else 1.0
    image = malbolgato_frame(row, column, round(height), ratio)
    if pose == "sleep":  # breathing
        tall *= 1 + 0.025 * math.sin(t * 1.7)
    w, h = height * _CELL_W / _CELL_H * wide, height * tall
    top = y - h * _FLOOR / _CELL_H
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    if wobble < 0.05:
        p.drawImage(QRectF(x - w / 2, top, w, h), image, QRectF(image.rect()))
    else:
        slices = max(12, round(h / 2))
        for i in range(slices):
            part = i / slices
            grip = 1 - part ** 2.2           # the paws hold on, the head goes with the wave
            shift = wobble * grip * math.sin(part * 7.5 - t * 9)
            swell = 1 + wobble * 0.012 * grip * math.sin(part * 7.5 - t * 9 + 1.6)
            p.drawImage(QRectF(x - w * swell / 2 + shift, top + part * h, w * swell, h / slices + 0.6), image,
                        QRectF(0, part * image.height(), image.width(), image.height() / slices))
    p.restore()


class ComposerLife(QWidget):
    """A transparent strip over the composer box's top edge: the cat, and the
    border rippling under its paws with the live token speed.

    The ripple only rises while tokens really arrive, so a flat border
    means the model has sent nothing. It stays flat over the figure zones;
    the cat's home is the flat stretch over the tok/s counter, where it sleeps.

    When the memory jumps or the processor is at its limit, the cat itself waves like jelly
    and says which one it was.
    """

    RISE = 86       # keeps the full jump arc inside the transparent overlay
    DEPTH = 22      # how far below the top edge the overlay may paint
    JUMP_HEIGHT = 32
    WOBBLE = 6.5    # pixels the cat waves when the computer is at its worst
    SOFT = 0.22     # seconds of a turn or of a landing
    GESTURE = 0.6   # seconds each gesture lasts at least: real tools finish in milliseconds

    def __init__(self, box: QWidget, parent: QWidget, status: QWidget | None = None, shelves=()):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.box = box
        self.status = status
        self.shelves = list(shelves)
        self.step = 0           # height of a notice above the box, when there is one
        self.pose = "sleep"
        self.queue: list[str] = []
        self.hold = 0.0
        self.clock = 0.0
        self.x = -1.0
        self.facing = -1
        self.energy = 0.0       # letters received lately
        self.level = 0.0        # fallback ripple height, 0 to 1, without a meter
        self.meter = None       # TokenMeter inside the box, set by ChatPanel.set_meter
        self._amp = 0.0         # border ripple amplitude in px, smoothed
        self.phase = 0.0
        self._jumping = False
        self._jump_elapsed = 0.0
        self._jump_duration = 0.6
        self._jump_start = 0.0
        self._jump_target = 0.0
        self._last_text_end: float | None = None
        self.busy = False
        self.since = 0.0        # seconds in this pose
        self.walked = 0.0       # ground covered: it sets the step, so the paws never slide
        self._turning = 0.0     # seconds left of a turn or of a landing
        self._landing = 0.0
        self.wobble = 0.0       # 0 to 1, smoothed
        self._strain, self.strain_label = 0.0, ""
        self.pulse = SystemPulse()
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(1000)
        self._pulse_timer.timeout.connect(self._feel)
        self._pulse_timer.start()
        watched = box
        while watched is not None and watched is not parent:  # any of them moving moves the edge
            watched.installEventFilter(self)
            watched = watched.parentWidget()
        parent.installEventFilter(self)
        for shelf in self.shelves:
            shelf.installEventFilter(self)
        motion().level_changed.connect(self.sync)

    def eventFilter(self, _obj, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() in {QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide}:
            self.place()
        return False

    def place(self) -> None:
        corner = self.box.mapTo(self.parentWidget(), QPoint(0, 0))
        # A notice above the box is higher ground: the cat walks there, never over its buttons.
        self.step = 0
        for shelf in self.shelves:
            if shelf.isVisible():
                self.step = max(self.step, corner.y() - shelf.mapTo(self.parentWidget(), QPoint(0, 0)).y())
        self.setGeometry(corner.x(), corner.y() - self.RISE - self.step, self.box.width(),
                         self.RISE + self.step + self.DEPTH)
        self.raise_()

    def _repaint(self, rect: QRect) -> None:
        """Repaint the strip through its owner.

        A child widget cannot erase itself on an opaque window: the alpha-0
        fill would flush as a black band. Asking the parent to repaint the
        same region clears it with real pixels, and Qt then repaints this
        widget on top, so the cat never leaves ghosts behind.
        """
        owner = self.parentWidget()
        if owner is None:
            self.update(rect)
            return
        owner.update(rect.translated(self.pos()))

    def _feel(self) -> None:
        """Once a second, only while somebody can see it: how is the computer doing?"""
        if not motion().moves() or not self.isVisible() or self.window().isMinimized():
            self._strain = 0.0
            return
        self._strain, label = self.pulse.read()
        self.strain_label = label or self.strain_label
        if self._strain:
            self.sync()

    # --- events -----------------------------------------------------------
    def set_phase(self, phase: str, tool: str = "") -> None:
        self.busy = True
        self._notice_text_growth()
        pose = pose_for(phase, tool)
        if pose == "ask" or not motion().running():
            self.queue.clear()
            self._turn_to(pose)
        elif self.hold > 0 or self.queue:
            if pose != (self.queue[-1] if self.queue else self.pose):
                self.queue = [p for p in self.queue if p != "walk"][-1:] + [pose]
        elif pose != self.pose:
            self._turn_to(pose)
        self.sync()

    def fed(self, characters: int) -> None:
        """Text arrived from the model."""
        self.energy = min(260.0, self.energy + characters)
        self.sync()

    def finish(self, happy: bool = True) -> None:
        self.busy = False
        self.queue.clear()
        if not motion().running():
            self._turn_to("sleep")
        elif happy:
            self._turn_to("joy", 1.25)
            self.queue.append("home")
        else:
            self._turn_to("error", 0.95)
            self.queue.append("home")
        self.sync()

    def _turn_to(self, pose: str, seconds: float | None = None) -> None:
        if pose != self.pose:
            self.since = 0.0
            if pose not in {"walk", "run", "home"}:
                self._landing = self.SOFT * 0.6  # a small dip hides the change of drawing
        self.pose = pose
        self.hold = 0.0 if pose in {"walk", "sleep", "home"} else self.GESTURE if seconds is None else seconds

    # --- clock ------------------------------------------------------------
    def sync(self) -> None:
        self.setVisible(motion().shows())
        alive = (
            self.busy or self.queue or self._jumping or self.pose in {"joy", "home"}
            or self.level > 0.02 or self.energy > 1 or self._amp > 0.05
            or self._strain > 0 or self.wobble > 0.02 or self._landing > 0 or self._turning > 0
            or (self.pose == "sleep" and self.since < 1.2)
        )
        if alive and motion().moves():
            motion().start(self, FAST)
        else:
            motion().stop(self)
        self._repaint(self.rect())

    def advance(self, dt: float) -> None:
        self._notice_text_growth()
        self.clock += dt
        self.since += dt
        self._turning, self._landing = max(0.0, self._turning - dt), max(0.0, self._landing - dt)
        # Up fast, down slowly: a peak of one second is seen for about three.
        self.wobble += (self._strain - self.wobble) * (1 - math.exp(-dt * (5 if self._strain > self.wobble else 1.1)))
        self.hold = max(0.0, self.hold - dt)
        if self.hold == 0 and self.queue:
            self._turn_to(self.queue.pop(0))
        # Letters received lately become the fallback ripple; with a meter,
        # the border is guided by its live tok/s, estimated or reported.
        self.energy *= math.exp(-dt * 2.2)
        self.level += (min(1.0, self.energy / 70) - self.level) * (1 - math.exp(-dt * 5))
        rate = self.meter.speed()[0] if self.meter is not None else None
        target = border_amplitude(rate) if self.meter is not None else self.level * 9.0
        self._amp += (target - self._amp) * (1 - math.exp(-dt * 4))
        if self._amp < 0.02:
            self._amp = 0.0
        self.phase += dt * (1.6 + 0.55 * self._amp)
        before, facing, x = self._cat_rect(), self.facing, self.x
        if self._jumping:
            self._jump_elapsed += dt
            progress = min(1.0, self._jump_elapsed / self._jump_duration)
            eased = progress * progress * (3 - 2 * progress)
            self.x = self._jump_start + (self._jump_target - self._jump_start) * eased
            self.facing = 1
            if progress >= 1.0:
                self._jumping = False
                self.x = self._jump_target
                self._landing = self.SOFT
        else:
            pace = {"walk": 34, "run": 92, "sniff": 16, "home": 70}.get(self.pose, 0)
            if pace:
                left, right = self._track()
                if self.pose == "home":
                    self.facing = 1
                self.x += pace * dt * self.facing
                if self.x < left:
                    self.x, self.facing = left, 1
                elif self.x >= right:
                    self.x, self.facing = right, -1
                    if self.pose == "home":
                        self._turn_to("sleep")
        self.walked += abs(self.x - x)
        if self.facing != facing and self.pose in {"walk", "run", "sniff"}:
            self._turning = self.SOFT
        if self._amp > 0.02:
            self._repaint(self.rect())
        else:  # only the cat moved
            self.level = 0.0
            self._repaint(before.united(self._cat_rect()).adjusted(-2, 0, 2, 0))
        if not self.busy:
            self.sync()

    def _cat_rect(self):
        return QRectF(self.x - 46, 0, 92, self.RISE + 10).toAlignedRect()

    def _text_end(self) -> float:
        """Where the status text over the box ends."""
        if self.status is None or not self.status.isVisible():
            return 0.0
        return self.status.fontMetrics().horizontalAdvance(self.status.text()) + 12.0

    def _notice_text_growth(self) -> None:
        end = self._text_end()
        previous, self._last_text_end = self._last_text_end, end
        if previous is None or end <= previous + 1.0 or not self.busy or self.x < 0 or self.step:
            return
        if end + 40.0 < self.x:
            return
        right = self.home_x()
        target = min(right, max(self.x + 45.0, end + 48.0))
        if not motion().moves():
            self.x = target
            self.facing = 1
            self._repaint(self.rect())
            return
        if self._jumping:
            self._jump_target = max(self._jump_target, target)
            return
        self._jumping = True
        self._jump_elapsed = 0.0
        self._jump_start = self.x
        self._jump_target = target
        self._jump_duration = 0.48 + min(0.36, abs(target - self.x) / 700.0)
        self.facing = 1
        self._repaint(self.rect())

    def _jump_progress(self) -> float | None:
        if not self._jumping:
            return None
        return max(0.0, min(1.0, self._jump_elapsed / self._jump_duration))

    def home_x(self) -> float:
        """Over the tok/s counter at the right end: where the cat sleeps."""
        return max(38.0, self.width() - 64.0)

    def _track(self) -> tuple[float, float]:
        right = self.home_x()
        return min(right, 34.0 if self.step else max(34.0, self._text_end() + 40)), right

    def _flat_zones(self) -> tuple[float, float]:
        if self.meter is not None and self.meter.isVisible():
            left, right = self.meter.flat_zones()
            return left + 1, right + 1  # the strip sits inside the box border
        return max(150.0, self._text_end() + 40), max(150.0, self.width() - 150.0)

    def _border_lift(self, x: float) -> float:
        """How far the top border rises at ``x``; flat over the figures."""
        if self._amp <= 0.02:
            return 0.0
        left_flat, right_flat = self._flat_zones()
        swell = 0.62 + 0.38 * math.sin(x * 0.045 - self.phase * 2.2) * math.sin(x * 0.013 + self.phase)
        return self._amp * wave_envelope(x, self.width(), left_flat, right_flat) * swell

    def _paint_border_wave(self, p: QPainter) -> None:
        """The box's top border, rippling between the figure zones.

        Filled with the box's own colour down to the straight border, so the
        edge itself seems to swell; the crest carries the accent line.
        """
        width = self.width()
        ground = self.RISE + 0.5
        crest = QPainterPath(QPointF(14, ground - self._border_lift(14)))
        x = 14.0
        while x < width - 14:
            x = min(width - 14.0, x + 8)
            crest.lineTo(x, ground - self._border_lift(x))
        body = QPainterPath(crest)
        body.lineTo(width - 14, ground + 2)
        body.lineTo(14, ground + 2)
        body.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.SURFACE_2))
        p.fillPath(body, QColor(theme.SURFACE_2))
        line = QLinearGradient(0, 0, width, 0)
        for stop, shade, opacity in ((0, theme.ACCENT, 0), (0.12, theme.ACCENT, 255), (0.5, "#b7c2ff", 255),
                                     (0.88, theme.ACCENT, 255), (1, theme.ACCENT, 0)):
            tone = QColor(shade)
            tone.setAlpha(round(opacity * min(1.0, self._amp / 3.0)))
            line.setColorAt(stop, tone)
        p.setPen(QPen(line, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(crest)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if not motion().running():
            motion().wake()
        left, right = self._track()
        if self.x < 0 or self.pose == "sleep":
            self.x, self.facing = right, -1
        if not self._jumping:
            self.x = max(left, min(right, self.x))
        # Never erase here: on an opaque window a child widget's alpha-0 fill
        # flushes as a black band over the chat. The owner repaints the strip
        # first (see _repaint), so the cat lands on fresh background pixels.
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._amp > 0.02 and motion().moves():
            p.save()
            p.translate(0, self.step)
            self._paint_border_wave(p)
            p.restore()
        y = self.RISE + 0.5 - (0 if self.step else self._border_lift(self.x))
        if self.pose != "sleep" and self._amp > 0.02 and not self.step:
            y -= abs(math.sin(self.phase * 1.7)) * min(2.0, self._amp * 0.25)  # rocked by the ripple
        if not self.step and self._text_end() > right - 26 and not self._jumping:
            p.end()
            return
        jump_progress = self._jump_progress()
        if jump_progress is not None:
            y -= math.sin(jump_progress * math.pi) * self.JUMP_HEIGHT
        # A turn narrows it for a moment; a landing makes it short and wide.
        dip = math.sin(self._landing / self.SOFT * math.pi) if self._landing else 0.0
        turn = math.sin(self._turning / self.SOFT * math.pi) if self._turning else 0.0
        stretch = 0.08 * math.sin(jump_progress * math.pi) if jump_progress is not None else 0.0
        draw_malbolgato(p, self.x, y, self.facing, "walk" if self.pose == "home" else self.pose,
                        self.clock, jump_progress=jump_progress, since=self.since, walked=self.walked,
                        wide=1 + 0.10 * dip - 0.45 * turn - stretch, tall=1 - 0.12 * dip + stretch,
                        wobble=self.wobble * self.WOBBLE)
        if self.wobble > 0.25 and self.strain_label and self.pose != "ask":
            font = QFont(theme.UI_FONT)
            font.setPixelSize(10)
            p.setFont(font)
            tone = QColor(theme.ERR if self.wobble > 0.75 else theme.WARN)
            tone.setAlphaF(min(1.0, (self.wobble - 0.25) * 4))
            p.setPen(tone)
            p.drawText(QRectF(self.x - 45, y - CAT_HEIGHT - 13, 90, 13), Qt.AlignmentFlag.AlignCenter, self.strain_label)
        if self.pose in {"sleep", "ask"}:
            font = QFont(theme.UI_FONT)
            font.setPixelSize(10 if self.pose == "sleep" else 11)
            p.setFont(font)
            if self.pose == "sleep":
                if self.since > 1.0:  # not while it is still lying down
                    p.setPen(QColor(theme.TEXT_FAINT))
                    p.drawText(QPointF(self.x - 34, y - 26), "z z")
            else:
                side = self.x - 26 * self.facing
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.WARN))
                p.drawEllipse(QPointF(side, y - 34), 6.5, 6.5)
                p.setPen(QColor(theme.BG))
                p.drawText(QRectF(side - 7, y - 42, 14, 16), Qt.AlignmentFlag.AlignCenter, "?")
        p.end()
