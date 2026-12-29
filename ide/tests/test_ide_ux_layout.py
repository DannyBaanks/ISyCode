"""Keyboard and geometry regressions at laptop widths."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow


@pytest.fixture
def win(qtbot, tmp_path):
    theme.apply_theme(QApplication.instance())
    (tmp_path / "app.py").write_text("print(123)")
    window = MainWindow(AppController(tmp_path))
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(50)
    return window


def test_search_actions_and_files(win, qtbot):
    dialog = win.open_command_palette()
    assert dialog is not None
    qtbot.waitUntil(lambda: not dialog._scan_timer.isActive())
    for label, panel in [("pruebas", "Tests"), ("evidencia", "Evidence"),
                         ("herramientas", "Tool calls"), ("tests", "Tests")]:
        dialog.input.setText(label)
        assert dialog.results.item(0).data(Qt.ItemDataRole.UserRole) == "panel:" + panel
    dialog.input.setText("app.py")
    qtbot.keyClick(dialog.input, Qt.Key.Key_Return)
    assert win.editor_panel.current_path == win.controller.working_dir / "app.py"
    dialog = win.open_command_palette()
    dialog.input.setText("pruebas")
    qtbot.keyClick(dialog.input, Qt.Key.Key_Return)
    assert win.tests_panel.isVisible() and not win.panel_windows


def test_narrow_controls_and_remembered_split(win, qtbot):
    shell = win.panel_bar
    win._open_file(str(win.controller.working_dir / "app.py"))
    for width in (1366, 1024, 1672, 1366):
        win.resize(width, 768)
        qtbot.wait(80)
        assert win.width() == width
        assert shell.inspector.width() >= 420
        if width == 1024:
            assert shell.tree_button.isVisible() and not shell.project_rail.isVisible()
            assert shell.conversation_title.x() - shell.tree_button.geometry().right() >= 8
            shell.tree_button.click()
            assert shell.project_rail.isVisible()
            win._toggle_workspace()
            assert not shell.project_rail.isVisible()
        for button in (*win.mode_buttons.values(), win.permissions, win.chat.send_button):
            assert button.isVisible() and button.width() >= button.minimumSizeHint().width()
        assert all(not chip.isVisible() or chip.width() >= chip.sizeHint().width()
                   for chip in win.chat.empty_state.suggestion_buttons)
    win.chat.empty_state.ideas.menu().actions()[0].trigger()
    assert win.chat.input.toPlainText() == win.chat.empty_state.SUGGESTIONS[0][1]
    shell.work_split.setSizes([650, 470])
    qtbot.wait(80)
    before = shell.work_split.sizes()
    shell.set_view("conversation")
    qtbot.wait(80)
    shell.set_view("code")
    qtbot.wait(80)
    assert abs(shell.work_split.sizes()[1] - before[1]) <= 2


def test_memory_width_and_workspace(win, tmp_path, qtbot):
    bank = tmp_path / "docs" / "agent" / "memory"
    bank.mkdir(parents=True)
    (bank / "item.md").write_text("# Ejemplo")
    page = win.resident_panel
    page.refresh_isymem()
    win.panel_bar.show_title("Resident")
    win.resize(1366, 768)
    qtbot.wait(80)
    assert win.width() == 1366 and "proyecto" in page.graph_summary.text().lower()
    page.node_content.setPlainText("información previa")
    other = tmp_path / "agenda"
    other.mkdir()
    win._switch_workspace(str(other), animate=False)
    assert not page.node_content.toPlainText()
    assert str(bank) not in page.graph_summary.toolTip()
