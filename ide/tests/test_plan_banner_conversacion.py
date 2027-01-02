"""Banner 'Aprobaste el plan': solo en su conversación, cerrable y persistente."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from ui.app import AppController


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _window(tmp_path):
    from ui.main_window import MainWindow
    window = MainWindow(AppController(tmp_path))
    return window


def test_banner_solo_en_la_conversacion_del_plan_y_cierre_persistente(qapp, tmp_path):
    window = _window(tmp_path)
    store = window.controller.plan_queue_store
    a = window.controller.conversations.create(title="ISyCode")
    b = window.controller.conversations.create(title="ISyMusic")
    window._session_id = a
    window.plan_cola_panel.session_provider = lambda: window._session_id
    store.propose_plan(a, "Mitigar probe", ["uno"])
    window.plan_cola_panel.approve_plan()
    banner = window.chat._composer_notices["plan_approved"]
    assert "Mitigar probe" in banner.notice_label.text()
    # Cambiar a otra conversación: el banner no viaja.
    window._session_id = b
    window._sync_plan_queue_ui()
    assert "plan_approved" not in window.chat._composer_notices
    # Volver a la suya: reaparece (aún no se cerró ni se empezó).
    window._session_id = a
    window._sync_plan_queue_ui()
    banner = window.chat._composer_notices["plan_approved"]
    # [x] lo cierra y el cierre persiste por plan/conversación.
    banner.close_button.click()
    assert "plan_approved" not in window.chat._composer_notices
    window._sync_plan_queue_ui()
    assert "plan_approved" not in window.chat._composer_notices
    from core.plan_queue import PlanQueueStore
    assert PlanQueueStore(tmp_path).snapshot(a)["plan"].get("banner_dismissed_at")


def test_empezar_solo_en_su_conversacion_y_no_resucita(qapp, tmp_path, monkeypatch):
    window = _window(tmp_path)
    store = window.controller.plan_queue_store
    a = window.controller.conversations.create(title="A")
    b = window.controller.conversations.create(title="B")
    window._session_id = a
    window.plan_cola_panel.session_provider = lambda: window._session_id
    store.propose_plan(a, "Plan A", ["uno"])
    sent = []
    monkeypatch.setattr(window, "_handle_prompt_submitted",
                        lambda text, **_kw: sent.append((window._session_id, text)))
    window.plan_cola_panel.approve_plan()
    window._session_id = b
    window._sync_plan_queue_ui()
    assert "plan_approved" not in window.chat._composer_notices and not sent
    window._session_id = a
    window._sync_plan_queue_ui()
    window.chat._composer_notices["plan_approved"].action_button.click()
    assert len(sent) == 1 and sent[0][0] == a and "Plan A" in sent[0][1]
    window._sync_plan_queue_ui()
    assert "plan_approved" not in window.chat._composer_notices
