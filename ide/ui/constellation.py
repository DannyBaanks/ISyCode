"""Test results as a sky: a star for each test, a constellation for each file."""

from __future__ import annotations

import hashlib
import math
import re

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import theme
from .motion import FAST, ease, motion

MAX_STARS = 400
_VERBOSE = re.compile(r"^(\S+?)::(\S+(?: \S+)*?)\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
_FILE = re.compile(r"^(\S+\.py)\s+([.FEsxX]+)(?:\s+\[\s*\d+%\])?\s*$")
_DOTS = re.compile(r"^([.FEsxX]{1,})(?:\s+\[\s*\d+%\])?\s*$")
_UNITTEST = re.compile(r"^(\w+) \(([\w.]+)\)(?:.*?)\s\.\.\.\s(ok|FAIL|ERROR|skipped.*)$")
_STATES = {".": "ok", "F": "fail", "E": "fail", "s": "skip", "x": "skip", "X": "ok",
           "PASSED": "ok", "FAILED": "fail", "ERROR": "fail", "SKIPPED": "skip", "XFAIL": "skip", "XPASS": "ok",
           "ok": "ok", "FAIL": "fail"}


def parse_results(output: str) -> list[tuple[str, str, str]]:
    """(group, test, state) for each test the output names. Empty when it can't tell."""
    found: list[tuple[str, str, str]] = []
    for raw in (output or "").splitlines():
        line = raw.strip()
        if match := _VERBOSE.match(line):
            found.append((match[1], match[2], _STATES[match[3]]))
        elif match := _UNITTEST.match(line):
            found.append((match[2], match[1], _STATES.get(match[3].split()[0], "skip")))
        elif match := _FILE.match(line):
            start = sum(1 for group, _, _ in found if group == match[1])
            found += [(match[1], f"prueba {start + i + 1}", _STATES[c]) for i, c in enumerate(match[2])]
        elif match := _DOTS.match(line):
            start = sum(1 for group, _, _ in found if group == "")
            found += [("", f"prueba {start + i + 1}", _STATES[c]) for i, c in enumerate(match[1])]
    return found


class Constellation(QWidget):
    HEIGHT = 190

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Resultado de las pruebas, una estrella por prueba")
        self.stars: list[tuple[float, float, str, str, str]] = []
        self.links: list[tuple[int, int]] = []
        self.total = self.failed = 0
        self.clock = 0.0
        self.length = 0.0
        self.running = False
        self._sky: QPixmap | None = None
        self.hide()
        motion().level_changed.connect(self._settle)

    def begin(self) -> None:
        """The suite is running: an empty sky with a slow shimmer."""
        self.stars, self.links, self.clock, self.running = [], [], 0.0, True
        self.setVisible(motion().shows())
        if motion().moves():
            motion().start(self, 83)
        self.update()

    def show_results(self, output: str) -> bool:
        self.running = False
        results = parse_results(output)
        if not results:  # nothing to draw: the text below still has everything
            self.stars, self.links = [], []
            motion().stop(self)
            self.hide()
            return False
        failed = [r for r in results if r[2] == "fail"]
        self.total, self.failed = len(results), len(failed)
        if len(results) > MAX_STARS:  # every failure stays, the rest is a sample
            others = [r for r in results if r[2] != "fail"]
            step = max(1, math.ceil(len(others) / max(1, MAX_STARS - len(failed[:MAX_STARS]))))
            results = failed[:MAX_STARS] + others[::step]
            results.sort(key=lambda r: r[0])
        groups: dict[str, list] = {}
        for result in results:
            groups.setdefault(result[0], []).append(result)
        weights = [math.sqrt(len(items)) + 1 for items in groups.values()]
        self.stars, self.links, left = [], [], 0.0
        for (group, items), weight in zip(groups.items(), weights):
            span = weight / sum(weights)
            first = len(self.stars)
            digest = hashlib.sha256((group or "suite").encode()).digest()
            for i, (_, test, state) in enumerate(items):
                salt = hashlib.sha256(f"{group}:{test}".encode()).digest()
                u = (i + 0.5) / len(items)
                x = left + span * (0.08 + 0.84 * u) + span * 0.03 * (salt[0] / 255 - 0.5)
                bend = math.sin(u * math.pi * (1 + digest[0] % 3) + digest[1] / 40)
                y = 0.45 + 0.24 * bend + 0.22 * (salt[1] / 255 - 0.5)
                self.stars.append((x, max(0.1, min(0.8, y)), state, group, test))
            for i in range(first, len(self.stars) - 1):
                self.links.append((i, i + 1))
            left += span
        self.clock = 0.0
        self.length = min(2.2, 0.5 + 0.03 * len(self.stars))
        self.setVisible(motion().shows())
        if motion().moves():
            motion().start(self, FAST)
        else:
            self._settle()
        self.update()
        return True

    def _settle(self) -> None:
        """The final sky, without movement."""
        self.setVisible(motion().shows() and (self.running or bool(self.stars)))
        if motion().moves() and (self.running or self.clock < self.length + 3.2):
            return
        self.clock = self.length + 4
        motion().stop(self)
        self.update()

    def advance(self, dt: float) -> None:
        self.clock += dt
        if not self.running and self.clock > self.length + 3.2:
            self._settle()
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().hideEvent(event)
        self._sky = None

    def _point(self, star) -> QPointF:
        return QPointF(14 + star[0] * (self.width() - 28), star[1] * (self.HEIGHT - 26) + 4)

    def _prepare(self) -> None:
        ratio = self.devicePixelRatioF()
        if self._sky is not None and self._sky.width() == round(self.width() * ratio):
            return
        sky = QPixmap(round(self.width() * ratio), round(self.HEIGHT * ratio))
        sky.setDevicePixelRatio(ratio)
        sky.fill(Qt.GlobalColor.transparent)
        p = QPainter(sky)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.HEIGHT - 1), 12, 12)
        fill = QLinearGradient(0, 0, 0, self.HEIGHT)
        fill.setColorAt(0, QColor("#0a1022"))
        fill.setColorAt(1, QColor("#141b33"))
        p.fillPath(frame, fill)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawPath(frame)
        p.end()
        self._sky = sky

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        if not motion().running():
            motion().wake()
        self._prepare()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._sky)
        font = QFont(theme.UI_FONT)
        font.setPixelSize(12)
        p.setFont(font)
        if self.running:
            x = (0.5 + 0.5 * math.sin(self.clock * 0.9)) * self.width()
            glow = QLinearGradient(x - 160, 0, x + 160, 0)
            tone = QColor(theme.ACCENT)
            for stop, alpha in ((0, 0), (0.5, 34), (1, 0)):
                tone.setAlpha(alpha)
                glow.setColorAt(stop, tone)
            p.fillRect(self.rect().adjusted(1, 1, -1, -1), glow)
            p.setPen(QColor(theme.TEXT_DIM))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Las pruebas están corriendo…")
            p.end()
            return
        count = max(1, len(self.stars))
        front = self.clock / max(0.01, self.length) * count
        for a, b in self.links:
            grown = max(0.0, min(1.0, front - b))
            if grown <= 0 or self.stars[a][3] != self.stars[b][3]:
                continue
            start, end = self._point(self.stars[a]), self._point(self.stars[b])
            broken = "fail" in (self.stars[a][2], self.stars[b][2])
            pen = QPen(QColor(239, 122, 122, 90) if broken else QColor(140, 190, 255, 95), 1)
            if broken:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(start, start + (end - start) * grown)
        p.setPen(Qt.PenStyle.NoPen)
        for index, star in enumerate(self.stars):
            age = front - index
            if age <= 0:
                continue
            place = self._point(star)
            pop = 1 + 1.6 * math.exp(-max(0, age) / count * 9)
            size = 2.3 if count < 160 else 1.6
            if star[2] == "ok":
                color = QColor("#dff1ff")
            elif star[2] == "fail":
                color = QColor(theme.ERR)
                size *= 1.5
                pop *= 1 + 0.35 * math.sin(self.clock * 6) * ease((self.length + 3.2 - self.clock) / 1.5)
            else:
                color = QColor(theme.TEXT_FAINT)
            halo = QColor(color)
            halo.setAlpha(50)
            p.setBrush(halo)
            p.drawEllipse(place, size * 2.6 * pop, size * 2.6 * pop)
            p.setBrush(color)
            p.drawEllipse(place, size * pop, size * pop)
        shown = min(1.0, max(0.0, self.clock - self.length * 0.8))
        p.setOpacity(ease(shown))
        p.setPen(QColor(theme.ERR if self.failed else theme.OK))
        text = f"{self.failed} de {self.total} fallaron" if self.failed else f"{self.total} de {self.total} pasaron"
        p.drawText(QRectF(14, self.HEIGHT - 26, self.width() - 28, 20), Qt.AlignmentFlag.AlignLeft, text)
        p.end()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip and self.stars:
            spot = QPointF(event.pos())
            near = min(self.stars, key=lambda s: (self._point(s) - spot).manhattanLength())
            if (self._point(near) - spot).manhattanLength() < 16:
                state = {"ok": "pasó", "fail": "falló", "skip": "omitida"}[near[2]]
                QToolTip.showText(event.globalPos(), f"{near[3] or 'suite'} · {near[4]} · {state}", self)
                return True
        return super().event(event)
