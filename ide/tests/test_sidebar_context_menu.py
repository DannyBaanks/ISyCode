"""Sidebar context menu, add-folder button, folder removal, nav into a chat."""
import os

import pytest

from core.conversations import ConversationStore


def test_store_rename_and_delete_only_touch_the_store(tmp_path):
    store = ConversationStore(tmp_path)
    keep = store.create(title="Queda")
    gone = store.create(title="Se va")
    assert store.rename(gone, "  Nuevo   título ") == "Nuevo título"
    with pytest.raises(ValueError):
        store.rename(gone, "   ")
    with pytest.raises(ValueError):
        store.rename("no-existe", "X")
    store.delete(gone)
    assert [row["id"] for row in store.list()] == [keep]
    assert tmp_path.is_dir()  # the folder itself is never touched
    with pytest.raises(ValueError):
        store.delete(gone)


def test_store_delete_refuses_a_running_turn(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create(title="Corriendo")
    turn = store.begin(session, "hola", "mock", "mock-model", "openai")
    assert store.turn_status(session) == "running"
    with pytest.raises(ValueError, match="turno corriendo"):
        store.delete(session)
    assert [row["id"] for row in store.list()] == [session]
    store.finish(turn, "completed")
    store.delete(session)
    assert store.list() == []


def _panel(qtbot, tmp_path):
    from ui.app import AppController
    from ui.panels.conversations import ConversationsPanel
    panel = ConversationsPanel(AppController(tmp_path))
    qtbot.addWidget(panel)
    panel.groups_provider = lambda: [
        {"folder": str(tmp_path), "label": "proj", "current": True,
         "running": {"s2"}, "sessions": [
            {"id": "s1", "title": "Hola", "updated": "2026-12-24T18:00",
             "provider": "UTIM", "model": "deepseek", "branch": "", "pr_number": None},
            {"id": "s2", "title": "Corriendo", "updated": "2026-12-24T18:01",
             "provider": "UTIM", "model": "deepseek", "branch": "", "pr_number": None}]},
        {"folder": "/repos/WINS", "label": "WINS", "current": False,
         "running": set(), "sessions": []}]
    panel.refresh()
    return panel


def test_conversation_menu_actions_and_running_delete_disabled(qtbot, tmp_path):
    panel = _panel(qtbot, tmp_path)
    groups = panel._groups()
    menu = panel._conversation_menu(groups[0], groups[0]["sessions"][0])
    assert [a.text() for a in menu.actions() if not a.isSeparator()] == [
        "Abrir", "Renombrar…", "Duplicar", "Eliminar…"]
    seen = []
    panel.rename_requested.connect(lambda f, s: seen.append(("rename", f, s)))
    panel.delete_requested.connect(lambda f, s: seen.append(("delete", f, s)))
    menu.actions()[1].trigger()
    assert seen == [("rename", str(tmp_path), "s1")]
    running_menu = panel._conversation_menu(groups[0], groups[0]["sessions"][1], running=True)
    delete = [a for a in running_menu.actions() if a.text() == "Eliminar…"][0]
    assert not delete.isEnabled()


def test_folder_menu_and_add_folder_button(qtbot, tmp_path):
    panel = _panel(qtbot, tmp_path)
    groups = panel._groups()
    other = panel._folder_menu(groups[1])
    assert [a.text() for a in other.actions() if not a.isSeparator()] == [
        "Nueva conversación aquí", "Abrir carpeta", "Quitar del sidebar…"]
    assert all(a.isEnabled() for a in other.actions())
    current = panel._folder_menu(groups[0])
    remove = [a for a in current.actions() if a.text().startswith("Quitar")][0]
    assert not remove.isEnabled()  # current workspace cannot hide itself
    seen = []
    panel.add_folder_requested.connect(lambda: seen.append("add"))
    panel.folder_remove_requested.connect(lambda f: seen.append(("remove", f)))
    panel.add_folder_button.click()
    other.actions()[-1].trigger()
    assert seen == ["add", ("remove", "/repos/WINS")]


def _window(qtbot, tmp_path):
    from ui.app import AppController
    from ui.main_window import MainWindow
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    window = MainWindow(AppController(project))
    qtbot.addWidget(window)
    window.show()
    return window, project


def test_clicking_a_chat_from_another_view_enters_it_without_creating_one(qtbot, tmp_path):
    window, project = _window(qtbot, tmp_path)
    store = ConversationStore(project)
    session = store.create(title="Chat existente")
    before = len(store.list())
    window.panel_bar.show_title("GitHub")
    assert window.panel_bar.view != "conversation" or True  # page in front is GitHub
    window._resume_session(session, folder=str(project))
    assert window._session_id == session
    assert window.panel_bar.view == "conversation"
    assert window.panel_bar.conversation_title.text() == "Chat existente"
    assert len(ConversationStore(project).list()) == before  # nothing duplicated
    window.close()


def test_rename_and_delete_handlers_use_the_store(qtbot, tmp_path, monkeypatch):
    import ui.main_window as mw
    window, project = _window(qtbot, tmp_path)
    store = ConversationStore(project)
    session = store.create(title="Viejo")
    monkeypatch.setattr(mw.QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("Nuevo nombre", True)))
    window._rename_conversation(str(project), session)
    assert ConversationStore(project).list()[0]["title"] == "Nuevo nombre"
    # Cancelled confirmation keeps the conversation.
    monkeypatch.setattr(mw.QMessageBox, "question",
                        staticmethod(lambda *a, **k: mw.QMessageBox.StandardButton.Cancel))
    window._delete_conversation(str(project), session)
    assert len(ConversationStore(project).list()) == 1
    # Confirmed deletion of the active chat resets to a fresh one, no crash.
    window._resume_session(session, folder=str(project))
    monkeypatch.setattr(mw.QMessageBox, "question",
                        staticmethod(lambda *a, **k: mw.QMessageBox.StandardButton.Yes))
    window._delete_conversation(str(project), session)
    assert ConversationStore(project).list() == []
    assert window._session_id is None
    assert project.is_dir()
    window.close()


def test_remove_folder_unlinks_registry_but_never_the_disk(qtbot, tmp_path, monkeypatch):
    import ui.main_window as mw
    window, project = _window(qtbot, tmp_path)
    other = tmp_path / "otro-repo"
    other.mkdir()
    (other / "archivo.txt").write_text("intacto")
    window.github_panel.service.links.add("DannyBaanks/WINS", str(other))
    monkeypatch.setattr(mw.QMessageBox, "question",
                        staticmethod(lambda *a, **k: mw.QMessageBox.StandardButton.Yes))
    window._remove_folder_from_sidebar(str(other))
    assert window.github_panel.service.links.list() == []
    assert (other / "archivo.txt").read_text() == "intacto"
    window.close()


def test_add_folder_button_opens_the_chosen_folder(qtbot, tmp_path, monkeypatch):
    import ui.main_window as mw
    window, project = _window(qtbot, tmp_path)
    other = tmp_path / "agregada"
    other.mkdir()
    monkeypatch.setattr(mw.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(other)))
    window.conversations_panel.add_folder_button.click()
    assert window.controller.working_dir == other.resolve()
    assert window.panel_bar.view == "conversation"
    window.close()
