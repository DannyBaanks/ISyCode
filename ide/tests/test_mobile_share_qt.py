"""Only an explicit local decision can admit a phone or fill an empty draft."""
import os
from unittest.mock import Mock
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from core.mobile_share import MobileShare
from ui.app import AppController
from ui.main_window import MainWindow


@pytest.fixture
def desktop(qtbot, tmp_path, monkeypatch):
    # Keep this test independent of WebEngine and its Chromium subprocess.
    monkeypatch.setattr("ui.panels.navegador.WEBENGINE_AVAILABLE", False)
    ctrl = AppController(tmp_path)
    session = ctrl.conversations.create(title="Solo este chat")
    window = MainWindow(ctrl)
    qtbot.addWidget(window)
    window.show()
    phone = MobileShare(ctrl.conversations, session)
    phone.start = Mock()  # Exercise dispatch and decisions without reserving the real port.
    phone.close = Mock(wraps=phone.close)
    factory = Mock(return_value=phone)
    monkeypatch.setattr("ui.mobile_share_dialog.MobileShare", factory)
    action = next(a for a in window.menu.actions() if a.text() == "Compartir chat con iPhone…")
    action.trigger()
    factory.assert_called_once_with(ctrl.conversations, session)
    phone.start.assert_called_once()
    yield window, window._mobile_dialog, phone
    window.close()


def exchange(phone):
    status, credential = phone.dispatch("POST", "/v1/pair/exchange", "",
                                        {"code": phone.pin, "device_name": "<b>Teléfono</b>"})
    assert status == 201
    return "Bearer " + credential["api_key"]


def pair(dialog, phone):
    auth = exchange(phone)
    dialog._refresh()
    dialog.authorize_button.click()
    assert phone.authorized
    return auth


def test_pin_then_explicit_consent_for_pinned_chat(desktop, qtbot):
    window, dialog, phone = desktop
    pin = phone.pin
    assert pin in dialog.identity.text()
    assert "HTTPS" in dialog.status.text() and "127.0.0.1:8766" in dialog.status.text()
    assert not dialog.authorize_button.isVisible()
    assert not phone.authorized
    exchange(phone)
    qtbot.waitUntil(dialog.authorize_button.isVisible, timeout=2000)
    assert not dialog.identity.text().startswith("PIN")
    assert dialog.identity.textFormat() == Qt.TextFormat.PlainText
    assert phone.key_id in dialog.identity.text() and phone.device_name in dialog.identity.text()
    qtbot.keyClick(dialog, Qt.Key.Key_Return)
    assert not phone.authorized
    phone.key_id = "different-device"
    dialog.authorize_button.click()
    assert not phone.authorized
    window._new_session()
    window._share_mobile_chat()
    assert window._mobile_dialog is dialog
    dialog.authorize_button.click()
    assert not phone.authorized
    window._resume_session(dialog.session)
    dialog._refresh()
    dialog.authorize_button.click()
    assert phone.authorized
    dialog.close()
    phone.close.assert_called_once()
    assert window._mobile_dialog is None
    window._new_session()
    window._share_mobile_chat()
    assert window._mobile_dialog is None
    phone.start.assert_called_once()


def test_proposal_is_plain_and_never_sent(desktop, qtbot):
    window, dialog, phone = desktop
    auth = pair(dialog, phone)
    sent = []
    window.chat.prompt_submitted.connect(sent.append)
    text = "<b>texto</b>\nsegunda línea"
    one, two = str(uuid4()), str(uuid4())
    assert phone.dispatch("POST", "/v1/ide/messages", auth, {"request_id": one, "text": text})[0] == 202
    qtbot.waitUntil(dialog.preview.isVisible, timeout=2000)
    assert dialog.preview.isReadOnly() and dialog.preview.toPlainText() == text
    assert not window.chat.input.toPlainText()
    dialog.copy_button.click()
    assert phone.dispatch("GET", f"/v1/ide/messages/{one}", auth, {}) == (200, {"status": "accepted"})
    assert window.chat.input.toPlainText() == text
    assert not sent and not window.chat._pending_attachments
    phone.inbox.submit(two, "Otro mensaje")
    dialog._refresh()
    assert not dialog.copy_button.isEnabled()
    dialog.decline_button.click()
    assert phone.inbox.status(two) == "rejected"
    assert window.chat.input.toPlainText() == text and not sent


def test_recheck_destination_and_preview_at_click(desktop):
    window, dialog, phone = desktop
    pair(dialog, phone)
    inbox = phone.inbox = Mock()
    inbox.pending.return_value = ("one", "propuesta")
    inbox.decide.return_value = False
    dialog._refresh()
    other = window.controller.conversations.create(title="Otro chat")
    window._resume_session(other)
    dialog.copy_button.click()
    assert not window.chat.input.toPlainText()
    window._resume_session(dialog.session)
    dialog._refresh()
    window.chat.input.setPlainText(" ")
    dialog.copy_button.click()
    assert window.chat.input.toPlainText() == " "
    window.chat.input.clear()
    dialog._refresh()
    window.chat.attach_image_bytes(b"image")
    dialog.copy_button.click()
    assert window.chat._pending_attachments
    window.chat.take_pending_attachments()
    dialog._refresh()
    inbox.pending.return_value = ("two", "cambió")
    dialog.copy_button.click()
    assert not window.chat.input.toPlainText()
    inbox.decide.assert_not_called()
    dialog.copy_button.click()
    inbox.decide.assert_called_once_with("two", True)
    assert not window.chat.input.toPlainText()
    for text in (" !echo hola", "/queue algo", "lee @archivo.py"):
        inbox.pending.return_value = ("bad", text)
        dialog._refresh()
        assert not dialog.copy_button.isEnabled()
    assert not window.chat._pending_attachments


@pytest.mark.parametrize("event", ["expired", "workspace", "window", "delete"])
def test_revoke(desktop, tmp_path, monkeypatch, event):
    window, dialog, phone = desktop
    if event == "expired":
        phone._deadline = 0
        dialog._refresh()
        assert not dialog.identity.text()
        assert not dialog.timer.isActive()
        dialog.close()
    else:
        pair(dialog, phone)
        if event == "workspace":
            other = tmp_path / "other"
            other.mkdir()
            window.controller.set_workspace(other)
        elif event == "delete":
            window._new_session()
            monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
            window._delete_conversation(str(tmp_path), dialog.session)
        else:
            window.close()
    phone.close.assert_called_once()
    assert window._mobile_dialog is None


def test_busy_port_keeps_share_closed(desktop):
    window, dialog, phone = desktop
    dialog.reject()
    phone.start.side_effect = OSError("busy")
    window._share_mobile_chat()
    assert window._mobile_dialog is None
    assert phone.close.call_count == 2
