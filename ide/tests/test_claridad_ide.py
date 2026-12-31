"""Lo que se lee en pantalla: sin entidades HTML, sin tablas mudas, sin decir dos veces lo mismo."""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.managers import redact
from core.plan_queue import PlanQueueStore, execute_plan
from core.provider_service import human_provider_error
from ui.app import AppController
from ui.tool_presentation import present_tool

IDE = Path(__file__).resolve().parents[1]


def test_help_shows_the_signs_as_they_are(qtbot):
    from PySide6.QtWidgets import QLabel
    from ui.panels.chat import ChatPanel
    chat = ChatPanel()
    qtbot.addWidget(chat)
    chat.add_system_message("[>] /steer <texto> & más")
    label = next(x for x in chat.findChildren(QLabel) if x.objectName() == "systemMessage")
    assert label.text() == "[>] /steer <texto> & más"
    assert label.textFormat().name == "PlainText"


def test_an_error_is_explained_once():
    once = human_provider_error("ReadTimeout: 30 s")
    assert human_provider_error(once) == once and once.count("Detalle:") == 1


@pytest.mark.parametrize("key", ["sk-proj-abcdEFGH1234567890xyz", "ghp_abcdefghijklmnopqrst1234", "nvapi-ABCDEFGHIJKLMNOPQR12",
                                 "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc123"])
def test_a_loose_key_is_hidden(key):
    assert key not in redact(f"usa {key} para entrar")
    assert redact("el task-scheduler y sk-learn siguen igual") == "el task-scheduler y sk-learn siguen igual"


def test_plan_calls_have_a_name():
    for name in ("isycode_plan_view", "isycode_plan_propose", "isycode_plan_update"):
        title = present_tool(name, {})["title"]
        assert "OTHER" not in title and "isycode_" not in title


def test_only_the_person_replaces_an_approved_plan(tmp_path):
    controller = AppController(tmp_path)
    session = controller.conversations.create(title="x")
    store = controller.plan_queue_store
    service = SimpleNamespace(plan_queue_store=store, conversation=session)
    asked = []

    def propose(answer):
        async def approve(call):
            asked.append(call.prepared_diff)
            return answer
        return asyncio.run(execute_plan(service, "isycode_plan_propose", {"titulo": "Otro", "tareas": ["b"]}, "c", approve))
    store.propose_plan(session, "Mío", ["a"])
    assert propose(False).success and not asked        # a draft is still the agent's to redo
    store.approve_plan(session)
    result = propose(False)
    assert result.error_code == "PLAN_KEPT" and "Otro" in asked[0] and "- b" in asked[0]
    assert store.snapshot(session)["plan"]["title"] == "Otro" and store.snapshot(session)["plan"]["status"] == "approved"
    assert propose(True).success
    assert store.snapshot(session)["plan"]["status"] == "draft"


def test_approving_a_plan_reaches_the_agent(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow
    window = MainWindow(AppController(tmp_path))
    qtbot.addWidget(window)
    session = window.controller.conversations.create(title="x")
    window._session_id = session
    window.plan_cola_panel.session_provider = lambda: session
    window.controller.plan_queue_store.propose_plan(session, "Login", ["a"])
    sent = []
    monkeypatch.setattr(window, "_start_agent", lambda text, **_kw: sent.append(text))
    window.plan_cola_panel.approve_plan()
    assert not sent                 # nothing starts by itself
    window.chat._composer_notices["plan_approved"].action_button.click()
    assert len(sent) == 1 and "Login" in sent[0]
    heard = []
    monkeypatch.setattr(window, "_running_worker", lambda *_a: SimpleNamespace(queue_steer=lambda t: heard.append(t) or True))
    window._tell_plan_approved("Login")
    assert len(heard) == 1


def test_empty_tables_say_what_goes_in_them(qtbot, tmp_path):
    from ui.panels.isymcp import ISyMCPControlPanel
    panel = ISyMCPControlPanel(AppController(tmp_path))
    qtbot.addWidget(panel)
    for table in (panel.mcp_table, panel.skills_table, panel.hooks_table, panel.memory_table):
        assert len(table.empty_text) > 20
        table.resize(500, 200)
        table.setRowCount(0)
        blank = table.grab().toImage()
        table.empty_text = ""
        assert table.grab().toImage() != blank


def test_a_tested_connection_is_no_longer_unchecked(qtbot, tmp_path):
    from PySide6.QtCore import QPoint
    from ui.panels.config import ConfigPanel
    controller = AppController(tmp_path)
    names = {"uno": {"model": "m1", "endpoint": "http://127.0.0.1:1", "provider": "ollama"},
             "dos": {"model": "m2", "endpoint": "http://127.0.0.1:2", "provider": "ollama"}}
    controller.providers = lambda: names
    panel = ConfigPanel(controller)
    qtbot.addWidget(panel)
    panel.resize(1000, 560)
    panel.show()
    panel.refresh()
    assert panel.connections_pill.text() == "● 2 conexiones guardadas"
    panel._probe_scope = "x"
    panel.probe_card.setVisible(True)
    good = SimpleNamespace(ok=True, provider="uno", model="m1", latency_ms=12, error="", state="ok")
    bad = SimpleNamespace(ok=False, provider="dos", model="m2", latency_ms=0, error="Sin red", state="error")
    panel._probe_progress(1, 2, 1, good)
    panel._probe_progress(2, 2, 0, bad)
    panel._probe_finished([good, bad])
    qtbot.wait(60)
    rows = [panel.profiles.item(i).text() for i in range(panel.profiles.count())]
    assert rows[0].startswith("✓") and "12 ms" in rows[0] and rows[1].startswith("✗")
    view = panel._form_scroll.viewport()
    top = panel.probe_card.mapTo(view, QPoint(0, 0)).y()
    assert 0 <= top < view.height()


def test_the_panels_are_written_with_accents():
    words = r"\b(aprobacion|aqui|ultimo|ejecucion|preparacion|sesion|conexiónes|instrucciónes|configuracion|generacion)\b"
    for name in ("core/isyco_panels.py", "ui/panels/isyco_systems.py", "ui/panels/checkpoints.py", "ui/panels/config.py"):
        text = re.sub(r'"""[\s\S]*?"""|#.*', "", (IDE / name).read_text(encoding="utf-8"))
        assert not re.findall(words, text), name
