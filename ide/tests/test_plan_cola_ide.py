"""Plan/tareas + cola steer/queue: store, gate del agente, panel, despacho."""
import asyncio, os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from core.plan_queue import PlanQueueStore, execute_plan
from core.mincmd import root_schemas, translate


def test_plan_draft_approve_and_agent_update_gate(tmp_path):
    store = PlanQueueStore(tmp_path)
    plan = store.propose_plan("s1", "Frente", ["inspeccionar", "implementar"], actor="agent")
    assert plan["status"] == "draft"
    task_id = plan["tasks"][0]["id"]
    with pytest.raises(ValueError, match="PLAN_NOT_APPROVED"):
        store.update_task("s1", task_id, status="in_progress", actor="agent")
    # humano edita/reordena en borrador y aprueba
    store.update_task("s1", task_id, text="inspeccionar a fondo")
    store.move_task("s1", task_id, 1)
    store.approve_plan("s1")
    updated = store.update_task("s1", task_id, status="done", note="evidencia", actor="agent")
    assert updated["status"] == "done"
    with pytest.raises(ValueError, match="no reescribe"):
        store.update_task("s1", task_id, text="otra", actor="agent")
    # persiste y se separa por conversación
    again = PlanQueueStore(tmp_path).snapshot("s1")
    assert again["plan"]["status"] == "approved"
    assert PlanQueueStore(tmp_path).snapshot("s2")["plan"]["tasks"] == []


def test_queue_steer_vs_queue_edit_move_cancel_claim(tmp_path):
    store = PlanQueueStore(tmp_path)
    a = store.enqueue("s1", "primero", kind="queue")
    b = store.enqueue("s1", "segundo", kind="queue")
    s = store.enqueue("s1", "ojo con esto", kind="steer")
    store.update_queue("s1", b["id"], text="segundo editado")
    store.move_queue("s1", b["id"], -1)
    assert [q["text"] for q in store.pending("s1", "queue")] == ["segundo editado", "primero"]
    # steer se reclama una sola vez, en orden; queue no se toca
    assert [q["text"] for q in store.claim_steers("s1")] == ["ojo con esto"]
    assert store.claim_steers("s1") == []
    claimed = store.claim_next_queue("s1")
    assert claimed["text"] == "segundo editado"
    store.restore_queue("s1", claimed["id"])
    assert store.pending("s1", "queue")[0]["id"] == claimed["id"]
    store.cancel_queue("s1", a["id"])
    assert [q["text"] for q in store.pending("s1")] == ["segundo editado"]
    with pytest.raises(ValueError):
        store.enqueue("", "sin sesión", kind="queue")


def test_plan_root_and_execute_plan(tmp_path):
    schemas = {s["function"]["name"] for s in root_schemas(
        {"isycode_plan_view", "isycode_plan_propose", "isycode_plan_update"})}
    assert schemas == {"plan"}
    assert translate("plan", {"accion": "proponer", "args": {"titulo": "T", "tareas": ["a"]}}) == (
        "isycode_plan_propose", {"titulo": "T", "tareas": ["a"]})
    class Svc:
        plan_queue_store = PlanQueueStore(tmp_path)
        conversation = "s1"
    svc = Svc()
    out = asyncio.run(execute_plan(svc, "isycode_plan_propose",
                                   {"titulo": "T", "tareas": ["a", "b"]}, "c1", None))
    assert out.success and "borrador" in out.stdout
    task_id = svc.plan_queue_store.snapshot("s1")["plan"]["tasks"][0]["id"]
    denied = asyncio.run(execute_plan(svc, "isycode_plan_update",
                                      {"id": task_id, "estado": "done"}, "c2", None))
    assert not denied.success and denied.error_code == "PLAN_NOT_APPROVED"
    svc.plan_queue_store.approve_plan("s1")
    ok = asyncio.run(execute_plan(svc, "isycode_plan_update",
                                  {"id": task_id, "estado": "done"}, "c3", None))
    assert ok.success and "[x]" in ok.stdout


def test_agent_steer_uses_persistent_queue(tmp_path):
    from core.agent.run import Agent, AgentContext
    from core.policy import PolicyEngine
    from core.runtime import RuntimeRegistry
    from core.secret_broker import SecretBroker
    from core.agent import ProviderRegistry
    ctx = AgentContext(provider_name="x", model="m", system_prompt="",
                       working_dir=str(tmp_path), session_id="s1")
    broker = SecretBroker()
    agent = Agent(ctx, ProviderRegistry(broker), PolicyEngine(),
                  RuntimeRegistry(tmp_path), broker)
    assert agent.queue_steer("desde composer")
    store = PlanQueueStore(tmp_path)
    item = store.pending("s1", "steer")[0]
    store.update_queue("s1", item["id"], text="editado en panel")
    assert agent.waiting_steers() == ["editado en panel"]
    assert agent._apply_steers() == ["editado en panel"]
    assert store.pending("s1", "steer") == []
    # leftover store-backed no se duplica: queda pendiente visible
    assert agent.queue_steer("llega al cerrar")
    assert agent.drain_steers() == []
    assert [q["text"] for q in store.pending("s1", "steer")] == ["llega al cerrar"]


def test_panel_plan_cola_offscreen(tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.panels.plan_cola import PlanColaPanel
    controller = AppController(tmp_path)
    session = controller.conversations.create(title="Frente")
    controller.plan_queue_store.propose_plan(session, "Frente", ["uno", "dos"], actor="agent")
    controller.plan_queue_store.enqueue(session, "siguiente prompt", kind="queue")
    controller.plan_queue_store.enqueue(session, "ojo", kind="steer")
    panel = PlanColaPanel(controller)
    panel.session_provider = lambda: session
    panel.refresh(force=True)
    assert "borrador sin aprobar" in panel.plan_status.text()
    assert panel.queue_status.text() == "Siguiente paso: 1 · Siguiente turno: 1"
    panel.approve_plan()
    assert controller.plan_queue_store.snapshot(session)["plan"]["status"] == "approved"
    panel.new_task.setText("tres"); panel.add_task()
    panel.new_prompt.setText("otro encolado"); panel.enqueue_prompt()
    snap = controller.plan_queue_store.snapshot(session)
    assert len(snap["plan"]["tasks"]) == 3
    assert len([q for q in snap["queue"] if q["status"] == "pending"]) == 3
    panel.show(); app.processEvents()


def test_mainwindow_plan_cola_queue_y_dispatch_restaura(tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.main_window import MainWindow
    from ui.shell import PRIMARY_TITLES
    assert "Plan y cola" in PRIMARY_TITLES
    controller = AppController(tmp_path)
    session = controller.conversations.create(title="Frente")
    win = MainWindow(controller)
    win._session_id = session
    assert win.plan_cola_panel is not None
    assert "Plan y cola" in [p.title() for p in win.panel_bar.panels()]
    win._command_queue("prompt del siguiente turno")
    pending = controller.plan_queue_store.pending(session, "queue")
    assert [q["text"] for q in pending] == ["prompt del siguiente turno"]
    assert win.panel_bar._nav_badges.get("Plan y cola") == 1
    # Sin modelo conectado el despacho no arranca y el prompt vuelve a la cola.
    win.provider_combo.setCurrentIndex(-1); win.model_combo.clear()
    assert win._dispatch_queued_prompt() is False
    assert [q["text"] for q in controller.plan_queue_store.pending(session, "queue")] == [
        "prompt del siguiente turno"]
    win.show(); app.processEvents(); win.close()


def test_panel_acordeon_por_repo_compacto(tmp_path):
    from PySide6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    from core.plan_queue import PlanQueueStore
    from ui.app import AppController
    from ui.panels.plan_cola import PlanColaPanel
    repo_a = tmp_path / "ISyCode"; repo_a.mkdir()
    repo_b = tmp_path / "ISyMusic"; repo_b.mkdir()
    controller = AppController(repo_a)
    s1 = controller.conversations.create(title="Day1")
    s2 = controller.conversations.create(title="Otro frente")
    controller.plan_queue_store.propose_plan(s1, "Mitigar probe", ["discovery", "verificar"], actor="agent")
    controller.plan_queue_store.approve_plan(s1)
    controller.plan_queue_store.propose_plan(s2, "Segundo plan", ["tarea b"], actor="agent")
    controller.plan_queue_store.enqueue(s1, "encolado", kind="queue")
    store_b = PlanQueueStore(repo_b)
    store_b.propose_plan("sb1", "Plan musica", ["mezclar"], actor="agent")
    store_b.approve_plan("sb1")
    panel = PlanColaPanel(controller)
    panel.session_provider = lambda: s1
    panel.groups_provider = lambda: [
        {"folder": str(repo_a), "label": "ISyCode", "repo": "", "current": True,
         "sessions": controller.conversations.list()},
        {"folder": str(repo_b), "label": "ISyMusic", "repo": "", "current": False,
         "sessions": [{"id": "sb1", "title": "Musica"}]},
    ]
    panel.resize(1366, 768); panel.show(); panel.refresh(force=True); app.processEvents()
    headers = {b.property("repo_folder"): b for b in panel.findChildren(QPushButton)
               if b.property("repo_folder")}
    assert set(headers) == {str(repo_a), str(repo_b)}
    # Aprobado = compacto: ni tareas ni detalle visibles sin desplegar.
    assert not panel.plan_detail.isVisible()
    assert "[+]" in headers[str(repo_a)].text() and "ISyCode" in headers[str(repo_a)].text()
    headers[str(repo_a)].click(); app.processEvents()
    plan_buttons = [b for b in panel.findChildren(QPushButton) if b.property("plan_session")]
    assert {b.property("plan_session") for b in plan_buttons} == {s1, s2}
    assert not panel.plan_detail.isVisible()
    next(b for b in plan_buttons if b.property("plan_session") == s1).click()
    app.processEvents()
    assert panel.plan_detail.isVisible()
    assert "Mitigar probe" in panel.plan_title.text()
    assert "aprobado" in panel.plan_status.text()
    assert "Siguiente turno: 1" in panel.queue_status.text()
    panel.new_task.setText("tercera"); panel.add_task(); app.processEvents()
    assert len(controller.plan_queue_store.snapshot(s1)["plan"]["tasks"]) == 3
    panel.close()
