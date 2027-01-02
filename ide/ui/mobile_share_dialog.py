"""Local consent for one pinned conversation and one iPhone."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from core.composer_commands import find_mentions
from core.mobile_share import MobileShare
from . import theme


class MobileShareDialog(QDialog):
    def __init__(self, window, session: str, title: str):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Compartir chat con iPhone")
        self.setMinimumWidth(480)
        self.session = session
        self._window = window
        self._store = window.controller.conversations
        self._proposal = None
        self._shown_key = None
        self._notice = "El iPhone puede leer este chat y proponer un mensaje."
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 18)
        box.setSpacing(12)

        def label(text="", role=""):
            item = QLabel()
            item.setTextFormat(Qt.TextFormat.PlainText)
            item.setText(text)
            item.setWordWrap(True)
            if role:
                theme.set_role(item, role)
            box.addWidget(item)
            return item

        label(f"{' '.join(title.split())[:100]} · {session[:8]}", "cardTitle")
        self.identity = label(role="pageTitle")
        self.status = label()
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Mensaje propuesto desde el iPhone")
        box.addWidget(self.preview)
        label("Al cerrar esta ventana se revoca el acceso.", "muted")

        buttons = QHBoxLayout()
        box.addLayout(buttons)

        def button(text, callback, primary=False):
            action = QPushButton(text)
            action.setAutoDefault(False)
            if primary:
                action.setProperty("variant", "primary")
            action.clicked.connect(callback)
            buttons.addWidget(action)
            return action

        self.stop_button = button("Cancelar", self.reject)
        buttons.addStretch()
        self.authorize_button = button("Compartir este chat", self._authorize, True)
        self.decline_button = button("Rechazar", lambda: self._decide(False))
        self.copy_button = button("Copiar al borrador", lambda: self._decide(True), True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.share = MobileShare(self._store, session)
        try:
            self.share.start()
        except Exception:
            self.share.close()
            self.deleteLater()
            raise
        self.finished.connect(self._stop)
        QApplication.instance().aboutToQuit.connect(self.reject)
        self.timer.start(350)
        self._refresh()

    def _stop(self):
        if self.timer.isActive():
            self.timer.stop()
            self.share.close()
            self.identity.clear()
            self.preview.clear()
            self._proposal = None

    def _same_chat(self):
        return (self._window.controller.conversations is self._store
                and self._window._session_id == self.session)

    def _authorize(self):
        if (self._same_chat() and self.timer.isActive() and not self.share.expired
                and self._shown_key and self._shown_key == self.share.key_id and not self.share.authorized):
            self.share.authorize()
        self._refresh()

    def _blocked(self, text):
        if not self._same_chat():
            return "Vuelve a la conversación indicada para copiar el mensaje."
        chat = self._window.chat
        if chat.input.toPlainText() or chat._pending_attachments:
            return "El borrador ya contiene texto o adjuntos. Vacíalo para copiar el mensaje."
        if not text.strip() or text.lstrip().startswith(("!", "/")) or find_mentions(text):
            return "Solo se admite texto sin comandos ni menciones de archivos."
        return ""

    def _decide(self, accepted):
        # Recheck the exact preview and destination, even between timer ticks.
        proposal = self._proposal
        if (self.timer.isActive() and self.share.authorized and not self.share.expired
                and proposal and proposal == self.share.inbox.pending()
                and (not accepted or not self._blocked(proposal[1]))
                and self.share.inbox.decide(proposal[0], accepted)):
            if accepted:
                self._window._restore_draft(proposal[1])
                self._notice = "Mensaje copiado. Revísalo en el chat antes de enviarlo."
            else:
                self._notice = "Mensaje rechazado."
        self._refresh()

    def _refresh(self):
        if not self.timer.isActive():
            return
        if self.share.expired:
            self._stop()
            self.identity.hide()
            self.status.setText("El enlace caducó. Cierra esta ventana y vuelve a abrirla para generar otro PIN.")
            for widget in (self.preview, self.copy_button, self.decline_button, self.authorize_button):
                widget.hide()
            self.stop_button.setText("Cerrar")
            return

        self._shown_key = self.share.key_id
        authorized = self.share.authorized
        self.authorize_button.setVisible(bool(self._shown_key) and not authorized)
        self.authorize_button.setEnabled(self._same_chat())
        self.stop_button.setText("Dejar de compartir" if authorized else "Cancelar")
        proposal = self.share.inbox.pending() if authorized else None
        if proposal != self._proposal:
            self._proposal = proposal
            self.preview.setPlainText(proposal[1] if proposal else "")
        for widget in (self.preview, self.copy_button, self.decline_button):
            widget.setVisible(proposal is not None)

        if not self._shown_key:
            self.identity.setText(f"PIN  {self.share.pin}")
            self.status.setText("Necesitas un proxy HTTPS privado hacia 127.0.0.1:8766. En el iPhone, "
                                "introduce la dirección HTTPS del proxy y este PIN de 5 minutos. "
                                "Después confirma aquí para compartir el chat.")
            return
        name = " ".join((self.share.device_name or "iPhone").split())[:64]
        self.identity.setText(f"{name}\nID  {self._shown_key}")
        if not authorized:
            self.status.setText(
                "Comprueba que el ID coincida con el de tu iPhone. Podrá leer los mensajes recientes "
                "y nuevos de este chat y proponer borradores. El vínculo dura hasta una hora."
                if self._same_chat() else "Vuelve a esta conversación para autorizar el acceso.")
        elif proposal:
            reason = self._blocked(proposal[1])
            self.copy_button.setEnabled(not reason)
            self.status.setText(reason or "Propuesta del iPhone. Copiarla al borrador no la envía.")
        else:
            self.status.setText(self._notice)
