"""La barra lateral no cambia el tamaño de la ventana y cada destino se distingue."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

import pytest

from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow
from ui.shell import ADVANCED_TITLES, NAVIGATION


@pytest.fixture
def window(qtbot, tmp_path):
    theme.apply_theme(QApplication.instance())
    win = MainWindow(AppController(tmp_path))
    qtbot.addWidget(win)
    win.resize(1366, 768)
    win.show()
    qtbot.wait(40)
    return win


def test_opening_advanced_keeps_the_height_of_the_window(window, qtbot):
    window.panel_bar.advanced_button.click()
    qtbot.wait(40)
    assert window.panel_bar.advanced_box.isVisible()
    assert (window.width(), window.height()) == (1366, 768)
    window.isymcp_panel.mcp_path_label.setText("Configuración MCP: /" + "carpeta/" * 24 + "mcp.json")
    for title in ADVANCED_TITLES:
        if title in {"Terminal", "Navegador", "iPhone"}:
            continue
        window.panel_bar.show_title(title)
        qtbot.wait(5)
        assert (window.width(), window.height()) == (1366, 768), title


def test_each_advanced_page_can_be_reached_and_seen(window, qtbot):
    shell = window.panel_bar
    for title in ("ISyMCP", "GUS", "Checkpoints"):
        shell.show_title(title)
        qtbot.wait(20)
        button = shell.nav_buttons[title]
        top = button.mapTo(shell.advanced_box.viewport(), QPoint(0, 0)).y()
        assert 0 <= top and top + button.height() <= shell.advanced_box.viewport().height(), title
        assert button.isChecked()
    bottom = shell.nav_buttons["Ajustes"].mapTo(window, QPoint(0, 0)).y() + shell.nav_buttons["Ajustes"].height()
    assert bottom <= window.height()


def test_every_destination_has_its_own_name_and_symbol():
    names, symbols = [row[1] for row in NAVIGATION], [row[2] for row in NAVIGATION]
    assert len(set(names)) == len(names)
    assert len(set(symbols)) == len(symbols)


def test_coder_fits_while_the_agent_works(window, qtbot):
    window._set_mode("coder")
    window.chat.set_status_working()
    qtbot.wait(60)
    button = window.mode_buttons["coder"]
    assert button.isVisible() and button.isChecked()
    assert button.width() >= button.fontMetrics().horizontalAdvance("Coder") + 12
    assert window.chat.stop_button.isVisible()
    window.chat.set_status_ready()
