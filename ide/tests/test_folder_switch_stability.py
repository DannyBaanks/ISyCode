"""Cambiar de carpeta abre su conversación sin desestabilizar el sidebar."""
import os, sqlite3
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QFrame, QPushButton

from core.conversations import ConversationStore
from ui.app import AppController
from ui.main_window import MainWindow


def _folder(tmp_path, name, updated, title):
    folder = tmp_path / name
    folder.mkdir()
    store = ConversationStore(folder)
    session = store.create(title=title)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE sessions SET updated=? WHERE id=?", (updated, session))
    return folder, session


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "private-state"))
    alpha, alpha_session = _folder(tmp_path, "alpha", "2026-12-24T20:00:00", "Chat alpha")
    beta, beta_session = _folder(tmp_path, "beta", "2026-12-24T19:00:00", "Chat beta")
    gamma, gamma_session = _folder(tmp_path, "gamma", "2026-12-24T18:00:00", "Chat gamma")
    widget = MainWindow(AppController(alpha))
    qtbot.addWidget(widget)
    widget.github_panel.service.links.list = lambda: [
        {"folder": str(beta), "repo": ""}, {"folder": str(gamma), "repo": ""}]
    widget.conversations_panel.refresh()
    widget.show()
    qtbot.wait(30)
    widget._test_folders = {"alpha": (alpha, alpha_session),
                            "beta": (beta, beta_session),
                            "gamma": (gamma, gamma_session)}
    yield widget
    widget.close()


def _group_order(window):
    headers = [b.text() for b in window.conversations_panel.findChildren(QPushButton)
               if b.objectName() == "repoBranchHeader"]
    return [name for text in headers for name in ("alpha", "beta", "gamma") if name in text]


def test_switching_folder_keeps_sidebar_group_order(window, qtbot):
    assert _group_order(window) == ["alpha", "beta", "gamma"]
    gamma, _ = window._test_folders["gamma"]
    window._switch_workspace(str(gamma))
    qtbot.wait(30)
    assert window.controller.working_dir.resolve() == gamma.resolve()
    # La carpeta nueva no salta hasta arriba: el orden no se mueve.
    assert _group_order(window) == ["alpha", "beta", "gamma"]


def test_opening_conversation_in_other_folder_keeps_order(window, qtbot):
    beta, beta_session = window._test_folders["beta"]
    window._resume_session(beta_session, str(beta))
    qtbot.wait(30)
    assert window.controller.working_dir.resolve() == beta.resolve()
    assert window._session_id == beta_session
    assert window.panel_bar.conversation_title.text() == "Chat beta"
    assert _group_order(window) == ["alpha", "beta", "gamma"]


def _many_groups():
    """Bastantes grupos para que el sidebar tenga scroll real."""
    return [{"folder": f"/repos/r{i}", "label": f"r{i}", "current": i == 0,
             "running": set(),
             "sessions": [{"id": f"s{i}-{j}", "title": f"Chat {i}-{j}",
                           "updated": "2026-12-24T18:00", "provider": "", "model": "",
                           "branch": "", "pr_number": None, "pr_state": ""}
                          for j in range(4)]}
            for i in range(8)]


def _settle(panel, qtbot):
    """Espera a que el panel coloque la lista: una pausa fija falla en equipos lentos."""
    qtbot.waitUntil(lambda: not panel._restore.isActive())


def test_refresh_keeps_sidebar_scroll_and_collapsed(window, qtbot):
    panel = window.conversations_panel
    groups = _many_groups()
    panel.groups_provider = lambda: groups
    panel.resize(300, 360)
    panel.refresh()
    _settle(panel, qtbot)
    bar = panel.scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    qtbot.wait(10)
    before = bar.value()
    assert before > 0
    panel._collapsed.add("/repos/r1")
    panel.set_current("s0-0", "/repos/r0")
    _settle(panel, qtbot)
    assert panel.scroll.verticalScrollBar().value() == before
    headers = [b.text() for b in panel.findChildren(QPushButton)
               if b.objectName() == "repoBranchHeader"]
    assert any(t.startswith("▸") and "r1" in t for t in headers)


def test_new_draft_at_the_end_scrolls_into_view(window, qtbot):
    panel = window.conversations_panel
    groups = _many_groups()
    panel.groups_provider = lambda: groups
    panel.set_current("s0-0", "/repos/r0")
    _settle(panel, qtbot)
    qtbot.waitUntil(lambda: panel.scroll.verticalScrollBar().maximum() > 0)
    panel.set_current(None, "/repos/r7", draft=True, reveal=True)
    _settle(panel, qtbot)
    qtbot.wait(30)
    draft = panel.findChild(QFrame, "conversationBranchActive")
    viewport = panel.scroll.viewport()
    assert viewport.rect().contains(draft.mapTo(viewport, draft.rect().center()))
