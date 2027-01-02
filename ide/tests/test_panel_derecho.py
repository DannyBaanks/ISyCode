"""Navegador, iPhone y Terminal viven a la derecha, junto al chat."""
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow
from ui.shell import SIDE_TITLES


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    theme.apply_theme(QApplication.instance())
    from ui.panels.terminal import TerminalPanel
    monkeypatch.setattr(TerminalPanel, "ensure_started", lambda self: None)     # sin shell real
    win = MainWindow(AppController(tmp_path))
    qtbot.addWidget(win)
    win.resize(1366, 768)
    win.show()
    qtbot.wait(40)
    return win


def _inside(window, widget):
    left = widget.mapTo(window, widget.rect().topLeft()).x()
    return 0 <= left and left + widget.width() <= window.width()


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1040)])
def test_the_panel_fits_beside_the_chat(window, qtbot, size):
    shell = window.panel_bar
    window.resize(*size)
    for view in ("conversation", "code"):
        shell.set_view(view)
        for title in SIDE_TITLES:
            shell.open_side(title)
            qtbot.wait(20)
            assert (window.width(), window.height()) == size, (view, title)
            assert shell.side.current == title and shell.side.contents[title].isVisible()
            assert window.chat.isVisible() and _inside(window, window.chat.send_button)


def test_the_controls_of_the_person_are_whole_at_1366(window, qtbot):
    shell, nav = window.panel_bar, window.navegador_panel
    shell.open_side("Navegador")
    qtbot.wait(40)
    for button in (nav.takeover_button, nav.stop_button, nav.revoke_button, nav.free_button):
        assert button.isVisible() and _inside(window, button)
        assert button.width() >= button.sizeHint().width(), button.text()


def test_it_opens_when_the_agent_uses_it_and_respects_the_x(window, qtbot):
    shell = window.panel_bar
    window.navegador_panel.agent_activity.emit("Clic en «Buscar»")
    assert shell.side_open() and shell.side.current == "Navegador"
    assert "Clic en «Buscar»" in shell.side.activity.text()
    shell.side.close_button.click()
    window.navegador_panel.agent_activity.emit("Escribe en «Producto»")
    assert not shell.side_open()
    shell.turn_started()
    window.navegador_panel.agent_activity.emit("Lee la página")
    assert shell.side_open()


def test_it_does_not_cover_the_terminal_in_use(window, monkeypatch):
    shell = window.panel_bar
    shell.open_side("Terminal")
    monkeypatch.setattr(window.terminal_panel, "in_use", lambda: True)
    window.iphone_panel.agent_activity.emit("Toca la pantalla")
    assert shell.side.current == "Terminal"


def test_the_panel_comes_back_as_it_was_left(window, qtbot, tmp_path):
    shell = window.panel_bar
    shell.open_side("iPhone")
    shell.set_side_width(520)
    shell._side_moved()
    window._save_side()
    values = window.ui_preferences.load()
    assert (values["side_open"], values["side_tab"], values["side_width"]) == (True, "iPhone", 520)


def test_shortcuts_reach_each_tool_and_the_composer_keeps_its_own(window, qtbot):
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=3000)
    shell, box, ctrl = window.panel_bar, window.chat.input, Qt.KeyboardModifier.ControlModifier
    box.setFocus()
    for key, title in ((Qt.Key.Key_3, "Navegador"), (Qt.Key.Key_4, "iPhone"), (Qt.Key.Key_5, "Terminal")):
        QTest.keyClick(box, key, ctrl)
        assert shell.side_open() and shell.side.current == title
    both = ctrl | Qt.KeyboardModifier.ShiftModifier
    QTest.keyClick(box, Qt.Key.Key_B, both)
    assert not shell.side_open()
    QTest.keyClick(box, Qt.Key.Key_B, both)
    assert shell.side.current == "Terminal" and shell.side_open()
    QTest.keyClick(box, Qt.Key.Key_J, ctrl)     # en la caja sigue siendo «otra línea»
    assert shell.side_open() and "\n" in box.toPlainText()


# --- el aviso de la terminal llega al agente ------------------------------------

def _notice(window, session, text="[Aviso automático de la terminal de la persona; lo manda la IDE]\ncomando: true"):
    return {"session": session, "workspace": str(window.controller.working_dir), "text": text, "asked": True}


def test_idle_agent_is_woken(window, monkeypatch):
    sent = []
    window._session_id = window.controller.conversations.create(title="una") if hasattr(window.controller, "conversations") else "s1"
    monkeypatch.setattr(window, "_dispatch_queued_prompt", lambda item="": sent.append(item) or True)
    window._tell_agent_command(_notice(window, window._session_id))
    assert len(sent) == 1


def test_working_agent_gets_it_as_a_steer(window, monkeypatch):
    sent = []
    window._session_id = "s1"
    monkeypatch.setattr(window, "_running_worker", lambda *a: object())
    monkeypatch.setattr(window, "_dispatch_queued_prompt", lambda item="": sent.append(item) or True)
    window._tell_agent_command(_notice(window, "s1"))
    assert sent == []
    assert [item["kind"] for item in window.controller.plan_queue_store.pending("s1")] == ["steer"]


def test_notice_for_another_chat_waits_and_goes_out_on_return(window, monkeypatch, qtbot):
    sent = []
    window._session_id = "s1"
    monkeypatch.setattr(window, "_dispatch_queued_prompt", lambda item="": sent.append((window._session_id, item)) or True)
    window._tell_agent_command(_notice(window, "s2"))
    window._send_waiting_notices()
    assert sent == []
    window._session_id = "s2"
    window._send_waiting_notices()
    window._send_waiting_notices()
    assert [session for session, _item in sent] == ["s2"]


def test_opening_a_conversation_sends_what_waited(window, monkeypatch, qtbot):
    from core.conversations import ConversationStore
    calls = []
    session = ConversationStore(Path(window.controller.working_dir)).create(title="vieja")
    monkeypatch.setattr(window, "_send_waiting_notices", lambda: calls.append(window._session_id))
    window._resume_session(session)
    qtbot.waitUntil(lambda: bool(calls), timeout=3000)
    assert calls == [session]
