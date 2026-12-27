"""The token counter inside the composer's box: the context that is full, the blue wave of
what the model writes, the speed, and the total, over the line that fills with the context.

Meter and composer are one box; the filled line is the only divider between them.
There are two waves on purpose: this one is the trace of the last seconds, and the box's
top border ripples with the speed of right now (see cat.py).

It is the IDE's version of the terminal's panel (context, rail, traffic trace, speed),
with a smooth drawing instead of Braille cells. Same rules of honesty: a figure the
provider reported is shown as it is, ``~`` is a local estimate, ``≥`` means some answers
reported no usage, and a price appears only when it is known.

The wave moves on the shared clock only while a turn runs. At rest nothing ticks: the
last trace stays drawn.
"""

from __future__ import annotations

import math
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from core.token_usage import UsageBook, UsageBucket, compact_tokens, estimated_cost_usd, prices

from . import theme
from .motion import FAST, motion

SPAN = 12.0         # seconds of traffic across the wave
BUCKET = 0.25       # seconds per sample
SPEED_WINDOW = 2.0  # seconds averaged by the live speed
SETTLE = 1.2        # seconds the wave takes to come to rest


def _money(usd: float) -> str:
    return f"${usd:.2f}" if usd >= 1 else f"${usd:.4f}" if usd else "$0"


def _bucket_line(label: str, bucket: UsageBucket) -> str:
    mark = "≥" if bucket.unknown_requests else ""
    parts = [f"{label}: {mark}{bucket.total:,} tokens",
             f"entrada {bucket.input_tokens:,}", f"salida {bucket.output_tokens:,}"]
    if bucket.reasoning_tokens:
        parts.append(f"razonamiento {bucket.reasoning_tokens:,}")
    cache = bucket.cache_read_tokens + bucket.cache_creation_tokens
    if cache:
        parts.append(f"en caché {cache:,}")
    parts.append(f"{bucket.requests} " + ("respuesta" if bucket.requests == 1 else "respuestas"))
    if bucket.unknown_requests:
        parts.append(f"{bucket.unknown_requests} sin conteo del proveedor")
    return " · ".join(parts)


class TokenMeter(QWidget):
    HEIGHT = 54

    def __init__(self, parent=None):
        super().__init__(parent)
        self.book = UsageBook()
        self._context_used: int | None = None
        self._context_estimated = True
        self._context_limit: int | None = None
        self._rate: float | None = None
        self._rate_estimated = True
        self._fed: deque[tuple[float, float]] = deque(maxlen=600)
        self._live = False
        self._phase = 0.0
        self._energy = 0.0      # 1 while a turn runs, falls to 0 when it ends
        self._still: list[float] = []  # the last trace, kept at rest
        self._note = ""
        self._uncounted = False  # characters arrived that no provider has counted yet
        self._flat = (150.0, 0.0)  # figure zones the border wave must not ripple
        self.setObjectName("tokenMeter")
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("Contador de tokens")
        # Without movement the trace is still redrawn, twice a second and only while a turn runs.
        self._slow = QTimer(self)
        self._slow.setInterval(500)
        self._slow.timeout.connect(self._redraw_still)
        self.refresh()

    # -- state -------------------------------------------------------------
    def set_context(self, used: int | None, limit: int | None, estimated: bool) -> None:
        self._context_used, self._context_limit, self._context_estimated = used, limit, estimated
        self.refresh()

    def set_live_rate(self, rate: float | None, estimated: bool = True) -> None:
        self._rate, self._rate_estimated = rate, estimated
        self.refresh()

    def begin_turn(self) -> None:
        self.book.begin_turn()
        self._fed.clear()
        self._live, self._energy, self._note, self._still = True, 1.0, "", []
        self._rate = None
        if motion().moves():
            motion().start(self, FAST)
        else:
            self._slow.start()
        self.refresh()

    def feed(self, chars: int) -> None:
        """Characters just received: text, reasoning or the arguments of a tool."""
        if not self._live or chars <= 0:
            return
        self._note, self._uncounted = "", True
        self._fed.append((time.monotonic(), chars / 4))

    def pause(self, note: str) -> None:
        """The turn waits for the provider; the wave rests and says why."""
        self._note = note
        self.update()

    def answered(self, event: dict) -> None:
        """A provider reported one answer."""
        self._uncounted = False
        usage = self.book.record(event.get("provider", ""), event.get("model", ""), event.get("usage"))
        seconds = event.get("seconds") or 0
        if usage is not None and usage.output_tokens and seconds >= 0.05:
            self._rate, self._rate_estimated = usage.output_tokens / seconds, False
        self.refresh()

    def end_turn(self) -> None:
        if not self._live:
            return
        if self._uncounted:  # stopped or cut: the provider charged something it never reported
            self.book.missing()
            self._uncounted = False
        self._still = self._samples(time.monotonic())
        self._live, self._note = False, ""
        self._slow.stop()
        if not motion().moves():
            self._energy = 0.0
            motion().stop(self)
        self.refresh()

    def reset(self) -> None:
        self.book.reset()
        self._fed.clear()
        self._still, self._live, self._energy, self._rate, self._note = [], False, 0.0, None, ""
        self._uncounted = False
        self._slow.stop()
        motion().stop(self)
        self.refresh()

    def advance(self, dt: float) -> None:
        self._phase += dt
        if not self._live:
            self._energy = max(0.0, self._energy - dt / SETTLE)
            if not self._energy:
                motion().stop(self)
        self.update()

    def _redraw_still(self) -> None:
        self.update()

    def flat_zones(self) -> tuple[float, float]:
        """(left figures end, right figures start) in this strip's coordinates.

        The composer box's top border ripples only between them, so the wave
        never fights the numbers; the cat sleeps over the right-hand zone.
        """
        left, right = self._flat
        if right <= left:  # not painted yet: reserve a generous margin each side
            return 150.0, max(150.0, self.width() - 150.0)
        return left, right

    def percent(self) -> int | None:
        if self._context_used is None or not self._context_limit:
            return None
        return min(100, round(self._context_used * 100 / self._context_limit))

    def speed(self) -> tuple[float | None, bool]:
        """(tokens per second, estimated). Live, it is what arrived in the last seconds.

        While a turn runs but nothing has arrived inside the window -- the
        provider is thinking silently, a tool is executing, the next step
        has not started -- there is no live speed to show, so the figure is
        a dash. Falling back to the previous answer's reported rate here
        presented that stale number, without "~", as the current speed:
        a short answer after a long silent span read as ~3 tok/s through
        the whole next wait, with every provider. The reported rate is
        shown again once the turn rests.
        """
        if self._live:
            since = time.monotonic() - SPEED_WINDOW
            recent = sum(tokens for at, tokens in self._fed if at >= since)
            return (recent / SPEED_WINDOW, True) if recent else (None, True)
        return self._rate, self._rate_estimated

    def cost(self) -> tuple[float | None, bool]:
        """(USD, whether every model of the conversation has a known price)."""
        costs = [estimated_cost_usd(provider, model, bucket) for (provider, model), bucket in self.book.by_model.items()]
        known = [value for value in costs if value is not None]
        return (sum(known) if known else None), len(known) == len(costs)

    # -- words ---------------------------------------------------------------
    def text(self) -> str:
        return self.summary_text()

    def _context_text(self) -> str:
        if self._context_used is None:
            return "0"
        mark = "~" if self._context_estimated else ""
        used = mark + compact_tokens(self._context_used)
        return f"{used}/{compact_tokens(self._context_limit)}" if self._context_limit else used

    def summary_text(self) -> str:
        conv, parts = self.book.conversation, []
        if self._context_used is not None:
            percent = self.percent()
            parts.append("ctx " + self._context_text() + (f" {percent}%" if percent is not None else ""))
        if conv.requests:
            parts.append(f"Σ {'≥' if conv.unknown_requests else ''}{compact_tokens(conv.total)} tokens")
        rate, estimated = self.speed()
        if rate is not None:
            parts.append(f"{'~' if estimated else ''}{rate:,.0f} tok/s")
        return " · ".join(parts) if parts else "~0 tokens"

    def breakdown_text(self) -> str:
        lines = [_bucket_line("Conversación", self.book.conversation),
                 _bucket_line("Turno actual", self.book.turn)]
        for (provider, model), bucket in sorted(self.book.by_model.items()):
            line = _bucket_line(f"{provider} · {model}", bucket)
            cost, known = estimated_cost_usd(provider, model, bucket), prices(provider, model)
            if cost is None:
                line += " · costo desconocido"
            else:
                line += f" · {'hasta ' if bucket.cache_read_tokens and known[2] is None else ''}{_money(cost)} según {known[3]}"
            lines.append(line)
        if self._context_used is not None:
            source = "estimado, caracteres / 4" if self._context_estimated else "contado por el proveedor"
            limit = f"de {self._context_limit:,}" if self._context_limit else "(este modelo no publica su ventana)"
            lines.append(f"Contexto: {self._context_used:,} {limit} tokens · {source}")
        if self.book.conversation.unknown_requests:
            lines.append("≥ es una cota inferior: algunas respuestas llegaron sin conteo del proveedor.")
        return "\n".join(lines)

    def refresh(self) -> None:
        self.setToolTip(self.summary_text() + "\nClic para ver el detalle por modelo.")
        self.setAccessibleDescription(self.breakdown_text())
        self.update()

    # -- drawing ---------------------------------------------------------------
    def _samples(self, now: float) -> list[float]:
        """Tokens per bucket over SPAN, oldest first."""
        count = int(SPAN / BUCKET)
        rows = [0.0] * count
        for at, tokens in self._fed:
            index = count - 1 - int((now - at) / BUCKET)
            if 0 <= index < count:
                rows[index] += tokens
        return rows

    def _heights(self) -> list[float]:
        now = time.monotonic()
        rows = self._samples(now) if self._live else self._still
        if not rows:
            return []
        # A soft bell over the neighbours turns bursts of chunks into swells.
        weights = (0.06, 0.24, 0.4, 0.24, 0.06)
        smooth = [sum(weight * rows[min(len(rows) - 1, max(0, i + k - 2))] for k, weight in enumerate(weights))
                  for i in range(len(rows))]
        peak = max(max(smooth), 4.0)  # a trickle must look like one
        return [(value / peak) ** 0.75 for value in smooth]

    def _wave(self, box: QRectF, heights: list[float], phase: float, lift: float) -> QPainterPath:
        steps = max(24, int(box.width() / 6))
        points = []
        for i in range(steps + 1):
            along = i / steps
            height = 0.0
            if heights:
                place = along * (len(heights) - 1)
                left = int(place)
                right = min(left + 1, len(heights) - 1)
                blend = place - left
                blend = blend * blend * (3 - 2 * blend)
                height = heights[left] * (1 - blend) + heights[right] * blend
            swell = math.sin(along * 15 + phase) * 0.6 + math.sin(along * 27 - phase * 1.4) * 0.4
            level = height * (0.80 + 0.16 * swell * self._energy) * lift + 0.06 * (1 + swell) * self._energy
            points.append(QPointF(box.left() + along * box.width(), box.bottom() - max(0.0, min(1.0, level)) * box.height()))
        path = QPainterPath(points[0])
        for before, after in zip(points, points[1:]):
            path.quadTo(before, QPointF((before.x() + after.x()) / 2, (before.y() + after.y()) / 2))
        path.lineTo(points[-1])
        return path

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        # No frame of its own: the composer box is the one box, and the rail
        # at the bottom of this strip is the divider above the writing area.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(self.rect())
        percent = self.percent()
        tone = QColor(theme.ERR if (percent or 0) >= 85 else theme.WARN if (percent or 0) >= 60 or self._note else theme.ACCENT)
        left, right = self._paint_words(painter, frame, percent, tone)
        self._flat = (left, right)
        self._paint_wave(painter, QRectF(left, frame.top() + 8, max(1.0, right - left), frame.height() - 12), tone)
        self._paint_note(painter, frame, left, right)
        self._paint_rail(painter, frame, percent, tone)
        painter.end()

    def _paint_wave(self, painter: QPainter, box: QRectF, tone: QColor) -> None:
        heights = self._heights()
        if not heights and not self._energy:
            return
        if box.width() < 60:
            return
        rest = 0.30 if self._note else 0.55 + 0.45 * self._energy
        for phase, lift, fill, stroke in ((self._phase * 1.1 + 1.7, 0.72, 34, 0), (self._phase * 2.2, 1.0, 96, 235)):
            path = self._wave(box, heights, phase, lift)
            body = QPainterPath(path)
            body.lineTo(box.right(), box.bottom() + 2)
            body.lineTo(box.left(), box.bottom() + 2)
            body.closeSubpath()
            shade = QLinearGradient(box.left(), 0, box.right(), 0)
            for at, alpha in ((0.0, 0.0), (0.25, 0.45), (1.0, 1.0)):
                color = QColor(tone)
                color.setAlpha(int(fill * rest * alpha))
                shade.setColorAt(at, color)
            painter.fillPath(body, shade)
            if stroke:
                # The oldest part fades out, the newest shines.
                line = QLinearGradient(box.left(), 0, box.right(), 0)
                for at, alpha in ((0.0, 0.0), (0.25, 0.35), (1.0, 1.0)):
                    color = QColor(tone)
                    color.setAlpha(int(stroke * rest * alpha))
                    line.setColorAt(at, color)
                painter.setPen(QPen(line, 1.8))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
                if self._energy and not self._note:  # the point being written now
                    tip = path.currentPosition()
                    glow = QRadialGradient(tip, 9)
                    halo = QColor(tone)
                    halo.setAlpha(int(150 * self._energy))
                    glow.setColorAt(0, halo)
                    halo.setAlpha(0)
                    glow.setColorAt(1, halo)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(glow)
                    painter.drawEllipse(tip, 9, 9)
                    painter.setBrush(QColor(theme.TEXT))
                    painter.drawEllipse(tip, 2.2, 2.2)

    def _paint_rail(self, painter: QPainter, frame: QRectF, percent: int | None, tone: QColor) -> None:
        """How full the context is: the blue line dividing meter from composer."""
        rail = QRectF(frame.left(), frame.bottom() - 3, frame.width(), 3)
        painter.fillRect(rail, QColor(theme.BORDER_SOFT))
        if percent is not None:
            painter.fillRect(QRectF(rail.left(), rail.top(), rail.width() * max(percent, 0.6) / 100, 3), tone)

    def _font(self, size: int, bold: bool = False) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return font

    def _paint_words(self, painter: QPainter, frame: QRectF, percent: int | None, tone: QColor) -> tuple[float, float]:
        """The figures at both ends; returns the stretch between them, which is the wave's."""
        big, small = self._font(17, True), self._font(theme.FONT_XS)
        top, low = frame.top() + 24, frame.top() + 42

        def put(x, y, text, font, color, right=False):
            width = QFontMetricsF(font).horizontalAdvance(text)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QPointF(x - width if right else x, y), text)
            return width

        left, right = frame.left() + 14, frame.right() - 14
        used = put(left, top, self._context_text(), big, theme.TEXT)
        word = "contexto" + (f" · {percent}%" if percent is not None else "" if not self._context_used else " · ventana sin dato")
        label = put(left, low, word, small, tone if (percent or 0) >= 60 else theme.TEXT_DIM)

        rate, estimated = self.speed()
        number = "–" if rate is None else f"{'~' if estimated else ''}{rate:,.0f}"
        unit = put(right, top, " tok/s", small, theme.TEXT_DIM, right=True)
        speed = put(right - unit, top, number, big, theme.TEXT if rate is not None else theme.TEXT_FAINT, right=True)
        conv = self.book.conversation
        total = f"Σ {'≥' if conv.unknown_requests else ''}{compact_tokens(conv.total)}" if conv.total else "sin conteo del proveedor"
        cost, complete = self.cost()
        if cost is not None:
            total += f" · {'' if complete else '≥'}{_money(cost)}"
        foot = put(right, low, total, small, theme.TEXT_DIM, right=True) if conv.requests or conv.unknown_requests else 0

        # Whole steps, so the wave does not shake when a figure gains a digit.
        return left + math.ceil(max(used, label) / 24) * 24 + 16, right - math.ceil(max(speed + unit, foot) / 24) * 24 - 16

    def _paint_note(self, painter: QPainter, frame: QRectF, left: float, right: float) -> None:
        """Why the turn is waiting, over the resting wave."""
        if self._note and right - left > 80:
            painter.setFont(self._font(theme.FONT_SM))
            painter.setPen(QColor(theme.WARN))
            note = painter.fontMetrics().elidedText(self._note, Qt.TextElideMode.ElideRight, int(right - left))
            painter.drawText(QRectF(left, frame.top(), right - left, frame.height() - 3), Qt.AlignmentFlag.AlignCenter, note)

    # -- interaction --------------------------------------------------------------
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.show_details()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space}:
            self.show_details()
        else:
            super().keyPressEvent(event)

    def show_details(self) -> None:
        UsageDialog(self, self.window()).exec()


class UsageDialog(QDialog):
    """The conversation by model: a bar for its share and the exact figures."""

    def __init__(self, meter: TokenMeter, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tokens de esta conversación")
        self.setMinimumWidth(520)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(12)
        conv = meter.book.conversation
        heading = QLabel(f"{'≥' if conv.unknown_requests else ''}{conv.total:,} tokens")
        theme.set_role(heading, "pageTitle")
        box.addWidget(heading)
        whole = max(1, conv.total)
        for (provider, model), bucket in sorted(meter.book.by_model.items(), key=lambda row: -row[1].total):
            card = QFrame()
            card.setObjectName("statusCard")
            grid = QGridLayout(card)
            grid.setContentsMargins(12, 10, 12, 10)
            grid.addWidget(QLabel(f"{provider} · {model}"), 0, 0)
            cost = estimated_cost_usd(provider, model, bucket)
            grid.addWidget(QLabel(_money(cost) if cost is not None else "sin precio"), 0, 1, Qt.AlignmentFlag.AlignRight)
            bar = QFrame()
            bar.setFixedHeight(5)
            share = bucket.total / whole
            bar.setStyleSheet(f"border: none; border-radius: 2px; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                              f"stop:0 {theme.ACCENT}, stop:{max(0.004, share):.4f} {theme.ACCENT}, "
                              f"stop:{min(1.0, max(0.004, share) + 0.001):.4f} {theme.BORDER}, stop:1 {theme.BORDER});")
            grid.addWidget(bar, 1, 0, 1, 2)
            box.addWidget(card)
        body = QLabel(meter.breakdown_text())
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        theme.set_role(body, "muted")
        box.addWidget(body)


__all__ = ["TokenMeter", "UsageDialog"]
