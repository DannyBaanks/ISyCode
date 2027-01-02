"""GUS es la conversación persistente principal, no primero la página de tareas."""
from PySide6.QtWidgets import QApplication
import pytest
from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow
from ui.shell import NAVIGATION, PRIMARY_TITLES, SECTION_TITLES

@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])

def wait(app, ms=40):
    import time
    end=time.time()+ms/1000
    while time.time()<end:
        app.processEvents()

@pytest.fixture
def window(qapp, tmp_path):
    theme.apply_theme(qapp)
    win = MainWindow(AppController(tmp_path))
    win.resize(1366, 768)
    win.show()
    wait(qapp)
    yield win
    win.close()
    wait(qapp, 20)

def test_gus_arriba_de_conversaciones_con_cerebro():
    assert PRIMARY_TITLES[0] == "GUS"
    assert PRIMARY_TITLES[1] == "Conversaciones"
    assert "GUS" not in SECTION_TITLES
    assert dict((t, s) for t, _l, s in NAVIGATION)["GUS"] == "brain"

def test_clic_gus_abre_chat_persistente_con_tareas_derecha(window, qapp):
    shell = window.panel_bar
    shell.nav_buttons["GUS"].click()
    wait(qapp, 40)
    assert shell.pages.currentWidget() is shell.work_page
    assert shell.side_open() and shell.side.current == "Tareas"
    assert window.gus_switch.isChecked()
    assert shell.nav_buttons["GUS"].isChecked()
    first = window._session_id
    assert first
    rows = [r for r in window.controller.conversations.list() if r["title"] == "GUS"]
    assert [r["id"] for r in rows] == [first]
    other = window.controller.conversations.create(title="Otra ficticia")
    window._resume_session(other)
    wait(qapp, 20)
    shell.nav_buttons["GUS"].click()
    wait(qapp, 40)
    assert window._session_id == first
    assert len([r for r in window.controller.conversations.list() if r["title"] == "GUS"]) == 1
    assert shell.side_open() and shell.side.current == "Tareas"

def test_nueva_tarea_gus_no_crea_conversacion(window, qapp):
    window.panel_bar.nav_buttons["GUS"].click()
    wait(qapp, 40)
    first = window._session_id
    window.gus_tasks.create()
    wait(qapp, 40)
    assert window._session_id == first


def test_gus_adopta_historial_y_conserva_id_tras_renombrar(tmp_path):
    from core.conversations import ConversationStore
    store = ConversationStore(tmp_path)
    original = store.create("GUS")
    assert store.gus_session() == original
    store.rename(original, "GUS diario")
    another = store.create("GUS")
    assert ConversationStore(tmp_path).gus_session() == original
    assert len(store.list()) == 2
    store.delete(original)
    assert store.gus_session() == another
