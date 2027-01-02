"""Exercise the desktop context request, including targets that change while open."""

from operator import attrgetter
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QDialog, QLineEdit, QMenu,
    QPushButton, QTextBrowser, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ui.app import AppController
from ui.context_catalog import SCREENS
from ui.gh_widgets import RowList
from ui.main_window import MainWindow
from ui.panels.chat import NeonRecommendationBubble


@pytest.fixture
def window(qtbot, tmp_path):
    project = tmp_path / "Ejemplo"
    project.mkdir()
    win = MainWindow(AppController(project))
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(25)
    yield win
    if QApplication.activePopupWidget():
        QApplication.activePopupWidget().close()
    win.close_all_panel_windows()
    win.close()


def menu_for(widget, pos=None):
    pos = widget.rect().center() if pos is None else pos
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, widget.mapToGlobal(pos))
    QApplication.sendEvent(widget, event)
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, QMenu)
    return popup


def actions(menu):
    return {a.text().split("\t")[0]: a for a in menu.actions() if a.isVisible() and a.text()}


def choose(qtbot, menu, name):
    action = actions(menu)[name]
    assert action.isEnabled()
    qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
    qtbot.wait(10)


def test_catalog_covers_registered_panels_and_resolves_live_controls(window, monkeypatch):
    monkeypatch.setattr(window.terminal_panel, "ensure_started", lambda: None)
    monkeypatch.setattr(window.github_panel, "maybe_auto_verify", lambda: None)
    monkeypatch.setattr(window.systems_panel, "refresh", lambda: None)
    monkeypatch.setattr(window.spaces_panel, "refresh", lambda: None)
    router = window.context_menus
    inventory = Path(__file__).parents[1] / "docs/design/clic-derecho.md"
    documented = {s.split("|")[1].strip() for s in inventory.read_text().split("## Superficies")[0].splitlines()
                  if s.startswith("| ")} - {"Clave", "---"}
    assert documented == set(SCREENS) == set(router.roots.values())
    for title, panel in {**router.panels, "Chat": window.chat, "Workspace": window.workspace}.items():
        if title == "GUS":      # its navigation button opens the conversation; the page is still there
            window.panel_bar.show_panel(window.panel_bar._by_title[title])
        else:
            router.show_panel({"Chat": "Conversaciones", "Workspace": "Editor"}.get(title, title))
        if title == "Workspace":
            window.panel_bar.close_side()       # con el panel derecho abierto los archivos ceden su lugar
        assert panel.isVisible(), title
        menu = menu_for(panel)
        labels = actions(menu)
        assert labels.keys() & {a.label for a in SCREENS[title]}, title
        if title in router.panels:
            assert "Abrir en ventana aparte" in labels
        menu.close()
        for label, operation, name in SCREENS[title]:
            if operation == "page":
                assert name in router.panels
                continue
            obj = attrgetter(name)(router if name.startswith("window.") else panel)
            if operation == "click":
                assert isinstance(obj, QAbstractButton)
            elif operation == "focus":
                assert isinstance(obj, QWidget)
            else:
                assert callable(obj)


def test_project_notice_right_button_and_keyboard(window, qtbot):
    previous = window.panel_bar.current_panel()
    qtbot.mouseClick(window.git_notice, Qt.MouseButton.RightButton)
    assert window.panel_bar.current_panel() is previous
    choose(qtbot, menu_for(window.git_notice), "Copiar ruta del proyecto")
    assert QApplication.clipboard().text() == str(window.controller.working_dir)
    qtbot.keyClick(window.chat.input, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
    popup = QApplication.activePopupWidget()
    assert "Adjuntar archivos…" in actions(popup)
    popup.close()


def test_existing_folder_and_conversation_menus_win(window, qtbot):
    panel = window.conversations_panel
    sid = window.controller.conversations.create("Ejemplo")
    panel.set_current(sid, str(window.controller.working_dir))
    qtbot.wait(20)
    header = panel.findChild(QPushButton, "repoBranchHeader")
    popup = menu_for(header)
    assert "Nueva conversación aquí" in actions(popup)
    assert "Abrir en ventana aparte" not in actions(popup)
    popup.close()
    chat = panel.findChild(QPushButton, "conversationBranchTitle")
    qtbot.keyClick(chat, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
    popup = QApplication.activePopupWidget()
    assert "Renombrar…" in actions(popup)
    popup.close()


def test_message_selection_and_suggestion_do_not_send(window, qtbot):
    chat = window.chat
    chat.add_user_message("Mensaje completo")
    chat.input.setPlainText("Inicio ")
    chat.input.moveCursor(chat.input.textCursor().MoveOperation.End)
    qtbot.wait(20)
    body = chat.findChild(QTextBrowser, "userBubble")
    body.selectAll()
    popup = menu_for(body.viewport())
    assert {"Copiar", "Copiar mensaje", "Continuar en un chat nuevo"} <= actions(popup).keys()
    choose(qtbot, popup, "Insertar en el borrador")
    assert chat.input.toPlainText() == "Inicio Mensaje completo"
    bubble = NeonRecommendationBubble("Sugerencia", chat)
    bubble.show()
    choose(qtbot, menu_for(bubble), "Insertar en el borrador")
    assert chat.input.toPlainText() == "Inicio Mensaje completoSugerencia"
    assert window.controller.conversations.list() == []


def test_disabled_button_and_floating_panel_keep_their_guards(window, qtbot):
    panel = window.tests_panel
    window.panel_bar.show_title("Tests")
    panel.run_button.setEnabled(False)
    popup = menu_for(panel.command)
    assert not actions(popup)["Revisar y ejecutar…"].isEnabled()
    choose(qtbot, popup, "Abrir en ventana aparte")
    assert window.panel_windows["Tests"].isAncestorOf(panel)
    choose(qtbot, menu_for(panel), "Devolver al IDE")
    assert "Tests" not in window.panel_windows
    assert panel.isVisible() and window.isAncestorOf(panel)


def test_hit_test_empty_area_and_stale_rows(window, qtbot):
    tree = window.changes_panel.tree
    window.panel_bar.show_title("Cambios")
    tree.clear()
    for name in ("primera", "segunda"):
        row = QTreeWidgetItem([name + ".py", "pendiente"])
        row.setData(0, Qt.ItemDataRole.UserRole, name)
        tree.addTopLevelItem(row)
    tree.setCurrentItem(tree.topLevelItem(0))
    qtbot.wait(20)
    target = tree.visualItemRect(tree.topLevelItem(1)).center()
    qtbot.mouseClick(tree.viewport(), Qt.MouseButton.RightButton, pos=target)
    assert tree.currentItem() == tree.topLevelItem(0)
    choose(qtbot, menu_for(tree.viewport(), target), "Copiar ID del cambio")
    assert QApplication.clipboard().text() == "segunda"
    popup = menu_for(tree.viewport(), QPoint(5, tree.viewport().height() - 3))
    assert "Copiar ID del cambio" not in actions(popup)
    popup.close()
    popup = menu_for(tree.viewport(), target)
    tree.clear()
    tree.addTopLevelItem(QTreeWidgetItem(["otra"]))
    choose(qtbot, popup, "Seleccionar elemento")
    assert tree.currentItem() is None


def test_editor_tab_targets_clicked_file_and_preserves_dirty_buffer(window, qtbot, monkeypatch):
    editor = window.editor_panel
    window.panel_bar.show_title("Editor")
    for name in ("uno.py", "dos.py"):
        path = window.controller.working_dir / name
        path.write_text("print(1)")
        assert editor.open_file(path)
        editor.editor.insertPlainText("# pendiente")
    qtbot.wait(20)
    tabs = editor.file_tabs
    pos = tabs.tabRect(0).center()
    choose(qtbot, menu_for(tabs, pos), "Copiar ruta relativa")
    assert QApplication.clipboard().text() == "uno.py"
    assert tabs.currentIndex() == 1
    monkeypatch.setattr(editor, "_confirm_discard", lambda *args: False)
    choose(qtbot, menu_for(tabs, pos), "Cerrar pestaña")
    assert tabs.count() == 2 and editor.current_path.name == "dos.py"
    popup = menu_for(editor.editor.viewport())
    assert {"Deshacer", "Pegar", "Guardar", "Buscar y reemplazar"} <= actions(popup).keys()
    choose(qtbot, popup, "Buscar y reemplazar")
    assert editor.find_input.isVisible()
    monkeypatch.setattr(editor, "_confirm_discard", lambda *args: True)
    editor.close_current_tab(force=True)
    editor.close_current_tab(force=True)


def test_dialog_keeps_text_local_and_password_private(window, qtbot):
    dialog = QDialog(window)
    layout = QVBoxLayout(dialog)
    field = QLineEdit()
    layout.addWidget(field)
    dialog.show()
    qtbot.wait(10)
    popup = menu_for(dialog)
    assert "Siguiente control" in actions(popup)
    assert "Abrir otra carpeta…" not in actions(popup)
    popup.close()
    popup = menu_for(field)
    assert "Pegar" in actions(popup) and "Nueva conversación" not in actions(popup)
    popup.close()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    assert window.context_menus.build(field, field.mapToGlobal(QPoint())) is None
    dialog.close()


def test_git_row_uses_the_original_object_and_never_opens_on_right_press(window, qtbot):
    rows = RowList("Repositorios", parent=window.github_panel)
    rows.set_rows([("a", {"title": "Primer repo"}), ("b", {"title": "Segundo repo"})])
    rows.resize(320, 240)
    rows.show()
    opened = []
    rows.opened.connect(opened.append)
    pos = rows.visualItemRect(rows.item(1)).center()
    qtbot.mouseClick(rows.viewport(), Qt.MouseButton.RightButton, pos=pos)
    popup = menu_for(rows.viewport(), pos)
    assert not opened
    choose(qtbot, popup, "Abrir detalle")
    assert opened == ["b"]


def test_empty_git_ancestor_does_not_hide_space_rows(window, qtbot):
    project = window.controller.working_dir
    (project.parent / ".git").mkdir()
    (project / "datos").mkdir()
    (project / "datos" / "uno.txt").write_text("ejemplo")
    panel = window.spaces_panel
    window.worktrees_panel.set_repo(project)
    assert not window.worktrees_panel.create_btn.isEnabled()
    window.panel_bar.show_title("Espacios")
    qtbot.waitUntil(lambda: not panel._worker and bool(panel.rows), timeout=8000)
    tree = panel.contents
    item = next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount())
                if tree.topLevelItem(i).text(0) == "datos")
    target = tree.visualItemRect(item).center()
    choose(qtbot, menu_for(tree.viewport(), target), "Copiar ruta")
    assert QApplication.clipboard().text() == str(project / "datos")
    choose(qtbot, menu_for(tree.viewport(), target), "Explorar carpeta")
    qtbot.waitUntil(lambda: panel._worker is None)
    assert panel.level.path == project / "datos"
    assert window.controller.working_dir == project


def test_file_tree_context_keeps_relative_paths(window, qtbot):
    win = window
    path = win.controller.working_dir / "ejemplo.py"
    path.write_text("print(1)")
    win.panel_bar.show_title("Editor")
    tree = win.workspace.tree
    proxy = tree.model()

    def index():
        return proxy.mapFromSource(proxy.sourceModel().index(str(path)))
    qtbot.waitUntil(lambda: index().isValid() and not tree.visualRect(index()).isEmpty())
    pos = tree.visualRect(index()).center()
    choose(qtbot, menu_for(tree.viewport(), pos), "Copiar ruta relativa")
    assert QApplication.clipboard().text() == path.name
    choose(qtbot, menu_for(tree.viewport(), pos), "Abrir en editor")
    assert win.editor_panel.current_path == path


def test_receipt_uses_clicked_payload_and_tab_menu(window, qtbot):
    page = window.evidence_panel
    window.panel_bar.show_title("Evidence")
    tree = page.receipts_tree
    tree.clear()
    for name in ("uno", "dos"):
        item = QTreeWidgetItem(["", "prueba", "OK", name])
        item.setData(0, Qt.ItemDataRole.UserRole, {"target": name})
        tree.addTopLevelItem(item)
    tree.setCurrentItem(tree.topLevelItem(0))
    qtbot.wait(20)
    target = tree.visualItemRect(tree.topLevelItem(1)).center()
    popup = menu_for(tree.viewport(), target)
    assert "Opciones del panel" in actions(popup)
    choose(qtbot, popup, "Ver recibo en JSON")
    assert page.receipt_detail.isVisible() and "dos" in page.receipt_detail.toPlainText()
    bar = page.tabs.tabBar()
    choose(qtbot, menu_for(bar, bar.tabRect(1).center()), "Ir a Contratos")
    assert page.tabs.currentIndex() == 1


def test_real_project_and_git_file_are_still_markers(tmp_path):
    from ui.space_usage import has_git_marker
    sub = tmp_path / "raíz" / "hijo"
    sub.mkdir(parents=True)
    marker = sub.parent / ".git"
    marker.mkdir()
    assert has_git_marker(sub.parent)
    (marker / "HEAD").write_text("ref: refs/heads/main")
    assert has_git_marker(sub)
    linked = tmp_path / "enlazado"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: ../raíz/.git/worktrees/a")
    assert has_git_marker(linked / "sub")
