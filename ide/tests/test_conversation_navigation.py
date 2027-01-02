"""The sidebar is a stable view of saved sessions plus the active draft."""
import sqlite3

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QPushButton

from core.conversations import ConversationStore
from tests.test_turnos_paralelos import make_window
from ui.app import AppController
from ui.effects import BeamWipe
from ui.motion import motion
from ui.main_window import MainWindow
from ui.side_panel import RAIL_WIDTH


def titles(panel):
    return [button.text() for button in panel.findChildren(QPushButton, "conversationBranchTitle")]


def headers(panel):
    return panel.findChildren(QPushButton, "repoBranchHeader")


@pytest.fixture
def menu(qtbot, tmp_path):
    first, second = tmp_path / "Zeta", tmp_path / "Beta"
    first.mkdir()
    second.mkdir()
    store = ConversationStore(first)
    sid = store.create(title="Revisa el PR\n\n   Busca errores <api> & casos", branch="feat/" + "x" * 90)
    store.create(title="Pruebas")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE sessions SET created='2025-01-01',updated='2025-02-01'")
        db.execute("UPDATE sessions SET updated='2025-02-02' WHERE id=?", (sid,))
    ConversationStore(second).create(title="Otro", branch="fix/sesion", pr_number=24)
    window = MainWindow(AppController(first))
    qtbot.addWidget(window)
    window.github_panel.service.links.list = lambda: [{"folder": str(second)}]
    window._refresh_project_selector()
    window.conversations_panel.refresh()
    window.show()
    qtbot.wait(30)
    yield window, window.conversations_panel, first, second
    window.close()


def test_chronology_is_independent_of_activity_and_titles_fit(menu, qtbot):
    win, panel, first, second = menu
    assert win.panel_bar.conversation_title.text() == "Revisa el PR Busca errores <api> & casos"
    assert not win.panel_bar.conversation_title.wordWrap()
    assert titles(panel) == [win.panel_bar.conversation_title.text(), "Pruebas", "Otro"]
    button = panel.findChild(QPushButton, "conversationBranchTitle")
    assert "&lt;api&gt;" in button.toolTip() and "feat/" in button.toolTip()
    assert button.width() > 120
    assert panel.scroll.horizontalScrollBar().maximum() == 0
    stable = headers(panel)[0]
    other = ConversationStore(second)
    other.rename(other.list()[0]["id"], "Renombrada")
    panel.refresh()
    assert headers(panel)[0] is stable
    win._duplicate_conversation(str(first), win._session_id)
    qtbot.wait(30)
    assert titles(panel)[2].endswith("(copia)")
    assert titles(panel)[-1] == "Renombrada"
    assert headers(panel)[0].mapTo(panel, headers(panel)[0].rect().center()).y() < headers(panel)[1].mapTo(
        panel, headers(panel)[1].rect().center()).y()


def test_new_chat_shortcut_has_one_owner_and_returns_from_connections(menu, qtbot):
    win, panel, *_ = menu
    win.activateWindow()
    win.chat.input.setFocus()
    qtbot.waitUntil(win.isActiveWindow)
    ctrl = Qt.KeyboardModifier.ControlModifier
    qtbot.keyClick(win.chat.input, Qt.Key.Key_P, ctrl | Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(win.config_panel.isVisible)
    assert win._session_id is not None
    qtbot.keyClick(win, Qt.Key.Key_N, ctrl)
    qtbot.waitUntil(win.chat.input.hasFocus)
    assert win._session_id is None
    assert panel.isVisible() and titles(panel).count("Nueva conversación") == 1


def test_history_fits_small_laptop_with_wide_tools_hidden(menu, qtbot):
    win, panel, *_ = menu
    win.resize(1024, 768)
    qtbot.wait(30)
    assert win.width() == 1024
    assert panel.isVisible()
    assert panel.scroll.horizontalScrollBar().maximum() == 0
    assert win.chat.width() >= 760 - RAIL_WIDTH     # los tres iconos de la derecha siempre están
    win.resize(920, 768)
    qtbot.wait(30)
    assert not panel.isVisible()
    win.resize(1360, 850)
    qtbot.wait(30)
    assert panel.isVisible()


def test_local_filter_preserves_collapse_and_pr_link(menu, monkeypatch, qtbot):
    win, panel, first, second = menu
    headers(panel)[1].click()
    monkeypatch.setattr(panel, "_groups", lambda: pytest.fail("filter reopened databases"))
    panel.search.setText("FIX/SESION")
    qtbot.waitUntil(lambda: not panel._search_timer.isActive())
    assert titles(panel) == ["Otro"]
    panel.search.setText("PR #24")
    qtbot.waitUntil(lambda: not panel._search_timer.isActive())
    assert panel.findChild(QPushButton, "conversationPrChip").text() == "PR #24"
    panel.search.setText("nada parecido")
    qtbot.waitUntil(lambda: not panel._search_timer.isActive())
    assert not titles(panel) and not panel.hint.isHidden()
    panel.search.clear()
    qtbot.waitUntil(lambda: not panel._search_timer.isActive())
    assert "Otro" not in titles(panel)
    assert headers(panel)[1].text().startswith("▸")


def test_project_switches_skip_wipe_and_keep_projects_intact(menu, monkeypatch):
    win, panel, first, second = menu
    monkeypatch.setattr(motion(), "moves", lambda: True)
    monkeypatch.setattr(win, "grab", lambda: pytest.fail("navigation took a screenshot"))
    win._on_project_selected(win.project_combo.findData(str(second)))
    assert win.controller.working_dir == second
    panel.findChild(QPushButton, "conversationBranchTitle").click()
    assert win.controller.working_dir == first
    win.chat.input.setPlainText("borrador original")
    monkeypatch.setattr(win, "_resume_session", lambda *a, **kw: pytest.fail("replayed current chat"))
    panel.findChild(QPushButton, "conversationBranchTitle").click()
    assert win.chat.input.toPlainText() == "borrador original"
    assert not win.findChildren(BeamWipe)
    assert not any((p / "native").exists() for p in (first, second))


def test_refused_switch_keeps_selector_and_pr_in_correct_project(menu, monkeypatch):
    win, panel, first, second = menu
    monkeypatch.setattr(win.github_panel, "open_pull", lambda n: pytest.fail("wrong repo"), raising=False)
    with monkeypatch.context() as guard:
        guard.setattr(win.editor_panel, "unsaved", lambda: ["draft.txt"])
        win.project_combo.setCurrentIndex(win.project_combo.findData(str(second)))
        win._on_project_selected(win.project_combo.currentIndex())
        panel.findChild(QPushButton, "conversationPrChip").click()
    assert win.controller.working_dir == first
    assert win.project_combo.currentData() == str(first)


def test_new_draft_at_end_then_first_send(qapp, qtbot, tmp_path, monkeypatch):
    first, second = tmp_path / "Zeta", tmp_path / "Beta"
    first.mkdir()
    second.mkdir()
    store = ConversationStore(second)
    for i in range(24):
        store.create(title=f"Chat {i}")
    win = make_window(qapp, monkeypatch, first)
    qtbot.addWidget(win)
    win.github_panel.service.links.list = lambda: [{"folder": str(second)}]
    panel = win.conversations_panel
    panel.refresh()
    win.show()
    qtbot.wait(30)
    headers(panel)[1].click()
    panel.search.setText("Beta")
    qtbot.waitUntil(lambda: not panel._search_timer.isActive())
    panel.findChild(QPushButton, "newInFolder").click()
    assert win.controller.working_dir == second
    win.chat.input.setPlainText("pendiente")
    panel.new_button.click()
    assert win.chat.input.toPlainText() == "pendiente"
    assert panel.search.text() == ""
    assert titles(panel)[-2:] == ["Chat 23", "Nueva conversación"]
    assert len(store.list()) == 24
    active = panel.findChild(QFrame, "conversationBranchActive")
    qtbot.waitUntil(lambda: panel.scroll.viewport().rect().contains(
        active.mapTo(panel.scroll.viewport(), active.rect().center())), timeout=1000)
    win._start_agent("Hola\n\nseguimos")
    assert win._worker is not None
    assert titles(panel)[-1] == "Hola seguimos"
    turn = store.begin(win._session_id, "Hola\n\nseguimos", "mock", "mock-model", "openai")
    store.finish(turn, "completed")
    win._worker.finish()
    panel.refresh()
    assert len(store.list()) == 25
    assert titles(panel)[-2:] == ["Chat 23", "Hola seguimos"]
    assert win.panel_bar.conversation_title.text() == "Hola seguimos"
    win.close()
