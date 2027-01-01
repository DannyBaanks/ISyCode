"""La barra lateral no cambia el tamaño de la ventana y cada destino se distingue."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QPushButton

import pytest

from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow
from ui.shell import FOOTER_TITLES, NAVIGATION, PRIMARY_TITLES, SECTION_TITLES, SIDE_TITLES


@pytest.fixture
def window(qtbot, tmp_path):
    theme.apply_theme(QApplication.instance())
    win = MainWindow(AppController(tmp_path))
    qtbot.addWidget(win)
    win.resize(1366, 768)
    win.show()
    qtbot.wait(40)
    return win


def test_nothing_hides_behind_a_drawer(window):
    """Las secciones de la casa están a la vista desde que abre, sin tocar nada."""
    shell = window.panel_bar
    for title in (*PRIMARY_TITLES, *SECTION_TITLES, *FOOTER_TITLES):
        assert shell.nav_buttons[title].isVisible(), title
        assert shell.nav_buttons[title].toolTip(), title
    texts = [button.text() for button in shell.findChildren(QPushButton)]
    assert not any("Avanzado" in text for text in texts)
    for title in SIDE_TITLES:
        assert shell.side_rail.buttons[title].isVisible(), title


def test_every_page_has_one_entry():
    places = (*PRIMARY_TITLES, *SECTION_TITLES, *FOOTER_TITLES, *SIDE_TITLES)
    assert sorted(places) == sorted(row[0] for row in NAVIGATION)


def test_opening_every_section_keeps_the_size_of_the_window(window, qtbot):
    assert (window.width(), window.height()) == (1366, 768)
    window.isymcp_panel.mcp_path_label.setText("Configuración MCP: /" + "carpeta/" * 24 + "mcp.json")
    for title in SECTION_TITLES:
        window.panel_bar.show_title(title)
        qtbot.wait(5)
        assert (window.width(), window.height()) == (1366, 768), title


def test_each_section_can_be_reached_and_seen(window, qtbot):
    shell = window.panel_bar
    for title in ("ISyMCP", "GUS", "Checkpoints"):
        shell.show_title(title)
        qtbot.wait(20)
        button = shell.nav_buttons[title]
        top = button.mapTo(shell.section_box.viewport(), QPoint(0, 0)).y()
        assert 0 <= top and top + button.height() <= shell.section_box.viewport().height(), title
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


def test_no_button_is_cut_while_it_reconnects(window, qtbot):
    window._set_mode("coder")
    window.chat.set_status_working()
    window.chat.set_agent_progress({"phase": "retrying", "can_retry_now": True, "note": "Reintento 1 de 15"})
    qtbot.wait(60)
    assert window.chat.retry_now_button.isVisible()
    button = window.mode_buttons["coder"]
    assert button.width() >= button.fontMetrics().horizontalAdvance("Coder") + 12
    window.chat.set_status_ready()
    qtbot.wait(30)
    assert not window.chat.retry_now_button.isVisible()
