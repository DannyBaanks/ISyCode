"""``/movil``: the code for the phone. With Tailscale connected there is nothing else to do."""
from __future__ import annotations

import threading
from datetime import datetime
from urllib.parse import urlencode

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from core import mobile_tailscale as tailscale
from core.qr import matrix

from . import theme


class _Qr(QWidget):
    """Always black on white with its margin: a camera does not read it any other way."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[list[bool]] = []
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Código QR para conectar el iPhone")

    def show_text(self, text: str) -> None:
        self._rows = matrix(text) if text else []
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        side = (len(self._rows) + 8) * 4 if self._rows else 196
        return QSize(side, side)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        if not self._rows:
            return
        cell = min(self.width(), self.height()) // (len(self._rows) + 8)
        left = (self.width() - cell * len(self._rows)) // 2
        for y, row in enumerate(self._rows):
            for x, dark in enumerate(row):
                if dark:
                    painter.fillRect(left + x * cell, left + y * cell, cell, cell, QColor("black"))


class MobileDialog(QDialog):
    _opened = Signal(str)
    _failed = Signal(str, str)      # text, state (missing, login, stopped or "")
    _page = Signal(str)

    def __init__(self, window, desk, *, everything: bool, folder: str = "", session: str = "", title: str = ""):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Conectar iPhone")
        self.setMinimumWidth(560)
        self.desk = desk
        if not everything and not session:
            raise ValueError("Se necesita una conversación para conectar solo este chat.")
        self.everything = everything
        self._chat = (folder, session, title)
        self._known = {device["id"] for device in desk.devices.all()}
        self._alive = True

        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 18)
        box.setSpacing(14)
        box.addWidget(self._label("Conectar iPhone", "pageTitle"))

        scope = QHBoxLayout()
        scope.setSpacing(6)
        self.only_chat = self._choice("Solo este chat", bool(session))
        self.all_of_it = self._choice("Todo ISyCode", True)
        group = QButtonGroup(self)
        for button in (self.only_chat, self.all_of_it):
            group.addButton(button)
            scope.addWidget(button)
        scope.addStretch()
        (self.all_of_it if self.everything else self.only_chat).setChecked(True)
        group.buttonClicked.connect(self._choose)
        box.addLayout(scope)
        self.scope_text = self._label("", "secondary")
        box.addWidget(self.scope_text)

        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        box.addWidget(self.pages)
        self.pages.addWidget(self._wait_page())
        self.pages.addWidget(self._code_page())
        self.pages.addWidget(self._trouble_page())

        self.phones_title = self._label("Teléfonos conectados", "sectionLabel")
        box.addWidget(self.phones_title)
        self.phones = QVBoxLayout()
        self.phones.setSpacing(6)
        box.addLayout(self.phones)

        foot = QHBoxLayout()
        foot.addWidget(self._label("Solo funciona dentro de tu red de Tailscale.", "muted"), 1)
        self.close_button = QPushButton("Cerrar")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.reject)
        foot.addWidget(self.close_button)
        box.addLayout(foot)

        self._opened.connect(self._show_code)
        self._failed.connect(self._show_trouble)
        self._page.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        desk.changed.connect(self._phones_changed)
        self.finished.connect(self._finish)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self._tick)
        self._phones_changed()
        self._say_scope()
        self._open()

    # --- pieces -------------------------------------------------------------------------------------
    @staticmethod
    def _label(text, role) -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(text)
        label.setWordWrap(True)
        theme.set_role(label, role)
        return label

    @staticmethod
    def _choice(text, enabled) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("modeSwitch")
        button.setCheckable(True)
        button.setAutoDefault(False)
        button.setEnabled(enabled)
        return button

    def _wait_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 24, 0, 24)
        layout.addWidget(self._label("Preparando la conexión…", "secondary"), 0, Qt.AlignmentFlag.AlignHCenter)
        return page

    def _code_page(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(22)
        side = QVBoxLayout()
        side.setSpacing(6)
        side.addWidget(self._label("Tu código", "sectionLabel"))
        self.code = QLabel("")
        self.code.setObjectName("mobileCode")
        self.code.setStyleSheet(f"color: {theme.TEXT}; font-family: monospace; font-size: 40px; font-weight: 700;")
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        side.addWidget(self.code)
        self.left = self._label("", "muted")
        side.addWidget(self.left)
        side.addSpacing(8)
        self.how = self._label("En ISyCode Móvil toca Conectar mi PC y escribe el código, o escanea el QR.", "secondary")
        side.addWidget(self.how)
        self.address = self._label("", "muted")
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        side.addWidget(self.address)
        self.again = QPushButton("Sacar otro código")
        self.again.setAutoDefault(False)
        self.again.clicked.connect(self._new_code)
        self.again.hide()
        side.addWidget(self.again, 0, Qt.AlignmentFlag.AlignLeft)
        side.addStretch()
        row.addLayout(side, 1)
        self.qr = _Qr()
        row.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignTop)
        return page

    def _trouble_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 12, 0, 12)
        self.trouble = self._label("", "secondary")
        self.trouble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.trouble)
        row = QHBoxLayout()
        self.fix = QPushButton("")
        self.fix.setProperty("variant", "primary")
        self.fix.setAutoDefault(False)
        self.fix.clicked.connect(self._fix)
        row.addWidget(self.fix)
        retry = QPushButton("Volver a intentar")
        retry.setAutoDefault(False)
        retry.clicked.connect(self._open)
        row.addWidget(retry)
        row.addStretch()
        layout.addLayout(row)
        return page

    # --- what happens ---------------------------------------------------------------------------------
    def _work(self, action) -> None:
        threading.Thread(target=action, daemon=True, name="movil-dialogo").start()

    def _emit(self, signal, *values) -> None:
        try:
            if self._alive:
                signal.emit(*values)
        except RuntimeError:
            pass  # closed meanwhile

    def _open(self) -> None:
        self.clock.stop()
        self.pages.setCurrentIndex(0)

        def work():
            try:
                net = tailscale.look()
                if not net.ready:
                    self._emit(self._failed, "", net.state)
                    return
                self._emit(self._opened, self.desk.open())
            except (tailscale.TailscaleError, OSError) as exc:
                self._emit(self._failed, str(exc), "")
        self._work(work)

    def _show_code(self, address: str) -> None:
        self._address = address
        self.pages.setCurrentIndex(1)
        self._new_code()

    def _new_code(self) -> None:
        link = self.desk.link
        if link is None:
            self._open()
            return
        folder, session, _title = self._chat
        code = link.offer("todo") if self.everything else link.offer("chat", folder, session)
        self.code.setText(f"{code[:3]} {code[3:]}")
        self.qr.show_text("iyscodemovil://ide?" + urlencode({"server": self._address, "code": code}))
        self.address.setText(self._address.removeprefix("https://"))
        self.again.hide()
        self.qr.show()
        self._tick()
        self.clock.start()

    def _tick(self) -> None:
        link = self.desk.link
        left = link.offer_left() if link is not None else 0
        if left:
            self.left.setText(f"Sirve una vez, durante {left // 60}:{left % 60:02d}")
            return
        self.code.setText("··· ···")
        self.qr.show_text("")
        self.left.setText("Ese código ya no sirve.")
        self.again.setText("Sacar otro código")
        self.again.show()
        self.clock.stop()

    def _show_trouble(self, text: str, state: str) -> None:
        self._state = state
        known = {"missing": ("Para conectar tu iPhone hace falta Tailscale en esta computadora. Es gratis.", "Descargar Tailscale"),
                 "login": ("Tailscale está instalado, pero nadie ha iniciado sesión. Entra con la misma cuenta en la PC y en el iPhone.",
                           "Iniciar sesión en Tailscale"),
                 "stopped": ("Tailscale está apagado en esta computadora.", "Encender Tailscale")}
        words, action = known.get(state, (text, ""))
        self.trouble.setText(words)
        self.fix.setText(action)
        self.fix.setVisible(bool(action))
        self.fix.setEnabled(True)
        self.pages.setCurrentIndex(2)

    def _fix(self) -> None:
        if self._state == "missing":
            QDesktopServices.openUrl(QUrl("https://tailscale.com/download"))
            return
        self.fix.setEnabled(False)
        self.trouble.setText("Termina en la página de Tailscale que se abrió en tu navegador."
                             if self._state == "login" else "Encendiendo Tailscale…")

        def work():
            try:
                tailscale.sign_in(lambda url: self._emit(self._page, url))
                self._emit(self._opened, self.desk.open())
            except (tailscale.TailscaleError, OSError) as exc:
                self._emit(self._failed, str(exc), "")
        self._work(work)

    def _choose(self, button) -> None:
        self.everything = button is self.all_of_it
        self._say_scope()
        if self.pages.currentIndex() == 1:
            self._new_code()    # the code on screen always gives what is marked here

    def _say_scope(self) -> None:
        title = " ".join(self._chat[2].split())[:70]
        self.scope_text.setText(
            "El teléfono ve y usa todas tus conversaciones, carpetas y Git, igual que esta ventana. "
            "Los permisos del agente se siguen preguntando." if self.everything else
            f"El teléfono ve y continúa solo «{title}». Dura un día sin usarse.")

    def _phones_changed(self) -> None:
        while self.phones.count():
            widget = self.phones.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        rows = self.desk.devices.all()
        self.phones_title.setVisible(bool(rows))
        for device in rows:
            self.phones.addWidget(self._phone(device))
        new = [device for device in rows if device["id"] not in self._known]
        self._known = {device["id"] for device in rows}
        if new and self.pages.currentIndex() == 1:
            self.code.setText("Listo")
            for widget in (self.qr, self.how, self.address):
                widget.hide()
            self.left.setText(f"{new[0]['name']} ya está conectado. Puedes cerrar esta ventana.")
            self.again.show()
            self.again.setText("Conectar otro teléfono")
            self.clock.stop()
            self.close_button.setFocus()

    def _phone(self, device: dict) -> QFrame:
        frame = QFrame()
        frame.setProperty("role", "popover")
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 8, 8, 8)
        seen = datetime.fromtimestamp(device["seen"]).strftime("%d/%m %H:%M")
        what = "todo ISyCode" if device["scope"] == "todo" else "un chat"
        row.addWidget(self._label(f"{device['name']} · {what}", "secondary"), 1)
        row.addWidget(self._label(seen, "muted"))
        gone = QPushButton("Quitar")
        gone.setProperty("variant", "danger")
        gone.setAutoDefault(False)
        gone.setToolTip("Ese teléfono deja de ver el IDE en este momento")
        gone.clicked.connect(lambda _checked=False, identifier=device["id"]: self.desk.revoke(identifier))
        row.addWidget(gone)
        return frame

    def _finish(self) -> None:
        self._alive = False
        self.clock.stop()
        if self.desk.link is not None:
            self.desk.link.withdraw_offer()
            if not self.desk.devices.all():
                self.desk.close()   # nobody came: nothing stays listening
        try:
            self.desk.changed.disconnect(self._phones_changed)
        except (RuntimeError, TypeError):
            pass
