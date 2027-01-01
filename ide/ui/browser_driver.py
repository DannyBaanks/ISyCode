"""El puntero del agente: se ve moverse sobre la página y entra como ratón y teclado reales.

Los eventos van a la misma vista que mira la persona, así que lo que ve es lo que pasa. El dibujo
del puntero es un widget encima de la vista: la página no lo nota y no sale en las capturas.
"""
from __future__ import annotations

import time

from PySide6.QtCore import (QCoreApplication, QEasingCurve, QEvent, QObject, QPoint, QPointF, Qt, QTimer,
                            QVariantAnimation)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QInputMethodEvent, QKeyEvent, QMouseEvent, QPainter,
                           QPainterPath, QPen, QWheelEvent)
from PySide6.QtWidgets import QWidget

_ACCENT = QColor("#8b5cf6")


class AgentPointer(QWidget):
    """Flecha con halo y una etiqueta de lo que está haciendo. No recibe el ratón."""

    def __init__(self, view):
        super().__init__(view)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.at = QPointF(-1, -1)
        self.label = ""
        self._ripple = 0.0
        self._press = QVariantAnimation(self)
        self._press.setDuration(420)
        self._press.setStartValue(0.0)
        self._press.setEndValue(1.0)
        self._press.valueChanged.connect(self._grow)
        self._press.finished.connect(lambda: self._grow(0.0))
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.setInterval(6000)
        self._rest.timeout.connect(self.hide)
        self.hide()

    def _grow(self, value):
        self._ripple = float(value)
        self.update()

    def put(self, point, label=None):
        self.resize(self.parentWidget().size())
        self.at = QPointF(point)
        if label is not None:
            self.label = label
        self.show()
        self.raise_()
        self._rest.start()
        self.update()

    def press(self):
        self._press.stop()
        self._press.start()

    def paintEvent(self, _event):
        if self.at.x() < 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._ripple:
            ring = QColor(_ACCENT)
            ring.setAlphaF(max(0.0, 1 - self._ripple))
            p.setPen(QPen(ring, 3))
            radius = 8 + 26 * self._ripple
            p.drawEllipse(self.at, radius, radius)
        halo = QColor(_ACCENT)
        halo.setAlpha(56)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(self.at, 15, 15)
        arrow = QPainterPath(self.at)
        for dx, dy in ((0, 18), (4.6, 14), (7.8, 21), (10.8, 19.6), (7.7, 12.8), (13.4, 12.6)):
            arrow.lineTo(self.at + QPointF(dx, dy))
        arrow.closeSubpath()
        p.setPen(QPen(QColor("white"), 1.6))
        p.setBrush(_ACCENT)
        p.drawPath(arrow)
        if self.label:
            font = QFont(self.font())
            font.setPixelSize(12)
            p.setFont(font)
            metrics = QFontMetrics(font)
            text = metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, max(60, min(260, self.width() - 24)))
            w, h = metrics.horizontalAdvance(text) + 16, 22
            x = min(max(4.0, self.at.x() + 16), max(4.0, self.width() - w - 4.0))
            y = self.at.y() + 24 if self.at.y() + 24 + h < self.height() else self.at.y() - h - 10
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_ACCENT)
            p.drawRoundedRect(int(x), int(y), w, h, 7, 7)
            p.setPen(QColor("white"))
            p.drawText(int(x) + 8, int(y), w - 16, h, Qt.AlignmentFlag.AlignVCenter, text)


class BrowserDriver(QObject):
    """Mueve el puntero, toca y teclea en una vista. Cada paso avisa al terminar."""

    TRAVEL_MS = 320

    def __init__(self, view, *, animated=None):
        super().__init__(view)
        self.view = view
        self.pointer = AgentPointer(view)
        self.animated = animated or (lambda: True)
        self._move = QVariantAnimation(self)
        self._move.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._arrived = None
        self._move.valueChanged.connect(self._step)
        self._move.finished.connect(self._done)

    # -- puntero -----------------------------------------------------------
    def travel(self, point, label, then):
        """Lleva el puntero hasta ahí a la vista de la persona y sigue."""
        self._arrived = None
        self._move.stop()
        start = self.pointer.at
        if start.x() < 0:
            start = QPointF(self.view.width() / 2, self.view.height() / 2)
        self.pointer.put(start, label)
        self._arrived = then
        self._move.setDuration(self.TRAVEL_MS if self.animated() else 1)
        self._move.setStartValue(QPointF(start))
        self._move.setEndValue(QPointF(point))
        self._move.start()

    def _step(self, value):
        self.pointer.put(value)
        self._mouse(QEvent.Type.MouseMove, value, Qt.MouseButton.NoButton, self._held)

    def _done(self):
        then, self._arrived = self._arrived, None
        if then is not None:
            then()

    def say(self, label):
        if self.pointer.isVisible():
            self.pointer.put(self.pointer.at, label)

    def hide(self):
        self._arrived = None
        self._move.stop()
        self.pointer.hide()

    # -- eventos -----------------------------------------------------------
    _held = Qt.MouseButton.NoButton

    def _target(self):
        return self.view.focusProxy()

    def _mouse(self, kind, point, button, buttons, modifiers=Qt.KeyboardModifier.NoModifier):
        target = self._target()
        if target is None:
            return
        local = QPointF(point)
        event = QMouseEvent(kind, local, QPointF(target.mapToGlobal(QPoint(int(local.x()), int(local.y())))),
                            button, buttons, modifiers)
        # Sin hora, el motor junta dos clics separados y los toma por un doble clic.
        event.setTimestamp(time.monotonic_ns() // 1_000_000)
        QCoreApplication.sendEvent(target, event)

    def press(self, point):
        self._held = Qt.MouseButton.LeftButton
        self.pointer.press()
        self._mouse(QEvent.Type.MouseButtonPress, point, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)

    def release(self, point):
        self._held = Qt.MouseButton.NoButton
        self._mouse(QEvent.Type.MouseButtonRelease, point, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)

    def click(self, point, double=False):
        self.press(point)
        self.release(point)
        if double:
            # El motor cuenta los clics él solo: el evento de doble clic de Qt lo ignora.
            self.press(point)
            self.release(point)

    def wheel(self, pixels, at=None):
        target = self._target()
        if target is None:
            return
        # at: punto bajo el puntero; la rueda cae en el marco que haya ahí
        # (dentro de un iframe desplaza el iframe, no la página de fuera).
        at = QPointF(at) if at is not None else QPointF(self.view.width() / 2, self.view.height() / 2)
        everywhere = QPointF(target.mapToGlobal(QPoint(int(at.x()), int(at.y()))))
        size = max(60, abs(int(pixels)) // 12)      # a pasos, como una rueda: de golpe el motor los junta
        rest = [int(pixels)]

        def turn():
            if not rest[0]:
                return
            step = max(-size, min(size, rest[0]))
            rest[0] -= step
            QCoreApplication.sendEvent(target, QWheelEvent(
                at, everywhere, QPoint(0, 0), QPoint(0, -2 * step), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
            QTimer.singleShot(16, self, turn)
        turn()

    def key(self, name, modifiers=()):
        target = self._target()
        if target is None:
            return
        code, mods = getattr(Qt.Key, name), Qt.KeyboardModifier.NoModifier
        for mod in modifiers:
            mods |= getattr(Qt.KeyboardModifier, mod)
        text = {"Key_Return": "\r", "Key_Tab": "\t", "Key_Space": " ", "Key_Backspace": "\b"}.get(name, "")
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            text = ""
        if name == "Key_Tab" and mods & Qt.KeyboardModifier.ShiftModifier:
            code = Qt.Key.Key_Backtab
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QCoreApplication.sendEvent(target, QKeyEvent(kind, code, mods, text))

    def type(self, text, then, alive=lambda: True):
        """Letra por letra si es corto, para que se vea; de un golpe si es largo o trae saltos."""
        target = self._target()
        if target is None:
            then()
            return
        if len(text) > 160 or "\n" in text:
            event = QInputMethodEvent()
            event.setCommitString(text)
            QCoreApplication.sendEvent(target, event)
            QTimer.singleShot(30, self, then)
            return
        rest = list(text)

        def one():
            if not alive():
                return
            if not rest:
                then()
                return
            for char in [rest.pop(0) for _ in range(min(len(rest), 1 if self.animated() else 40))]:
                code = ord(char.upper())
                known = code if 0x20 <= code < 0x7f else 0
                for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                    QCoreApplication.sendEvent(target, QKeyEvent(
                        kind, known, Qt.KeyboardModifier.ShiftModifier if char.isupper() else Qt.KeyboardModifier.NoModifier, char))
            QTimer.singleShot(14, self, one)
        one()
