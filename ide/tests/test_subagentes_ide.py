"""Subagentes IDE: raíz, gate fail-closed, límites, recibos, panel."""
import asyncio
import json
import os

import pytest

from core.mincmd import root_schemas, translate
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.subagent_receipts import append_receipt, receipts_path, verify_chain
from core.subagents import SubagentHost, SubagentManager
from core.tool_execution import ToolExecutionService


def test_raiz_subagentes_traduce_y_solo_se_ofrece_habilitada():
    assert translate("subagentes", {"accion": "lanzar", "args": {"tarea": "x"}}) == (
        "isycode_subagent_launch", {"tarea": "x"})
    assert translate("subagentes", {"accion": "resultado", "args": {"id": "sa1"}}) == (
        "isycode_subagent_result", {"id": "sa1"})
    sin = {r["function"]["name"] for r in root_schemas({"read"})}
    assert "subagentes" not in sin
    con = {r["function"]["name"]: r for r in root_schemas(
        {"isycode_subagent_launch", "isycode_subagent_list"})}
    assert con["subagentes"]["function"]["parameters"]["properties"]["accion"]["enum"] == [
        "lanzar", "listar"]


def test_recibos_hash_chain_sin_tarea_ni_resultado(tmp_path):
    append_receipt(tmp_path, action="lanzar", child="sa1", parent="conv",
                   provider="SPUR", model="glm", task="tarea secreta",
                   result_text="resultado secreto", approval="aprobada")
    append_receipt(tmp_path, action="fin", child="sa1", result="done")
    path = receipts_path(tmp_path)
    assert verify_chain(path) == (True, 2, "")
    raw = path.read_text(encoding="utf-8")
    assert "tarea secreta" not in raw and "resultado secreto" not in raw
    lines = raw.splitlines()
    record = json.loads(lines[0]); record["result"] = "editado"
    path.write_text(json.dumps(record) + "\n" + lines[1] + "\n", encoding="utf-8")
    ok, _n, error = verify_chain(path)
    assert not ok and "hash" in error


def make_service(tmp_path, runner=None, parent_mode="coder"):
    manager = SubagentManager(tmp_path, max_concurrent=2)
    async def default_runner(record, emit):
        emit({"kind": "usage", "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
        return f"hecho: {record.task}"
    host = SubagentHost(
        manager=manager, parent="conv-1", parent_provider="SPUR",
        parent_model="spur-glm-5-3", parent_mode=parent_mode,
        runner_factory=lambda record, approve: runner or default_runner)
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    service.subagents_enabled = True
    service.subagent_host = host
    service.conversation = "conv-1"
    return service, manager


def run(service, name, args, mode="coder", approve=None):
    return asyncio.run(service.execute(ToolCall(name, args, "call-1"),
                                       mode=mode, approve=approve))


async def approve_yes(tool_call):
    assert tool_call.approval_kind == "subagent"
    return True


async def approve_no(tool_call):
    return False


def test_lanzar_aprobado_corre_y_resultado(tmp_path):
    service, manager = make_service(tmp_path)
    async def scenario():
        launched = await service.execute(
            ToolCall("isycode_subagent_launch", {"tarea": "revisa X"}, "c1"),
            mode="coder", approve=approve_yes)
        assert launched.success, launched.stderr
        child_id = json.loads(launched.stdout)["lanzado"]["id"]
        for _ in range(100):
            record = manager.get(child_id)
            if record.status in {"done", "failed"}:
                break
            await asyncio.sleep(0.02)
        result = await service.execute(
            ToolCall("isycode_subagent_result", {"id": child_id}, "c2"),
            mode="coder")
        return child_id, result
    child_id, result = asyncio.run(scenario())
    assert result.success, result.stderr
    data = json.loads(result.stdout)
    assert data["status"] == "done" and data["result"] == "hecho: revisa X"
    assert data["total_tokens"] == 15
    assert verify_chain(receipts_path(tmp_path))[0]
    assert "revisa X" not in receipts_path(tmp_path).read_text(encoding="utf-8")


def test_lanzar_rechazado_y_sin_aprobacion(tmp_path):
    service, manager = make_service(tmp_path)
    rejected = run(service, "isycode_subagent_launch", {"tarea": "x"},
                   approve=approve_no)
    assert not rejected.success and rejected.error_code == "USER_REJECTED"
    no_approve = run(service, "isycode_subagent_launch", {"tarea": "x"})
    assert not no_approve.success and no_approve.error_code == "APPROVAL_REQUIRED"
    assert all(r["status"] != "running" for r in manager.list())


def test_plan_no_escala_y_precio_desconocido_fail_closed(tmp_path):
    service, _manager = make_service(tmp_path, parent_mode="plan")
    escalate = run(service, "isycode_subagent_launch",
                   {"tarea": "x", "modo": "coder"}, mode="plan",
                   approve=approve_yes)
    assert not escalate.success
    assert escalate.error_code == "PLAN_MODE_WRITE_DENIED"
    price = run(service, "isycode_subagent_launch",
                {"tarea": "x", "proveedor": "Inventado", "modelo": "no-existe-xyz",
                 "presupuesto_usd": 1}, mode="plan", approve=approve_yes)
    assert not price.success and price.error_code == "PRICE_UNKNOWN"


def test_otro_padre_no_ve_ni_cancela(tmp_path):
    service, manager = make_service(tmp_path)
    record = manager.prepare(parent="otra", provider="SPUR", model="m",
                             mode="plan", task="x", max_steps=1,
                             timeout_s=10, token_budget=1000)
    status = run(service, "isycode_subagent_status", {"id": record.id})
    assert not status.success and status.error_code == "SUBAGENT_NOT_FOUND"


def test_concurrencia_timeout_presupuesto_y_cancelar(tmp_path):
    manager = SubagentManager(tmp_path, max_concurrent=1)
    async def scenario():
        started = []
        async def slow(record, emit):
            started.append(record.id)
            await asyncio.sleep(5)
            return "tarde"
        first = manager.prepare(parent="p", provider="SPUR", model="m",
                                mode="plan", task="a", max_steps=1,
                                timeout_s=1, token_budget=1000)
        second = manager.prepare(parent="p", provider="SPUR", model="m",
                                 mode="plan", task="b", max_steps=1,
                                 timeout_s=10, token_budget=1000)
        t1 = manager.start(first, slow)
        t2 = manager.start(second, slow)
        await asyncio.sleep(0.15)
        assert first.status == "running" and second.status == "queued"
        assert manager.cancel(second.id)
        await asyncio.gather(t1, t2)
        assert first.status == "timeout"
        assert second.status == "cancelled"
        assert started == [first.id]  # el segundo nunca ocupó slot
        # Presupuesto de tokens: usage que excede cancela.
        async def hungry(record, emit):
            emit({"kind": "usage", "usage": {"prompt_tokens": 900,
                                             "completion_tokens": 200}})
            await asyncio.sleep(5)
            return "nunca"
        third = manager.prepare(parent="p", provider="SPUR", model="m",
                                mode="plan", task="c", max_steps=1,
                                timeout_s=10, token_budget=1000)
        await manager.run(third, hungry)
        assert third.status == "budget"
    asyncio.run(scenario())
    assert verify_chain(receipts_path(tmp_path))[0]


@pytest.mark.skipif(os.environ.get("QT_QPA_PLATFORM") != "offscreen",
                    reason="panel Qt: correr con QT_QPA_PLATFORM=offscreen")
def test_panel_seleccion_y_tarjetas_offscreen(tmp_path):
    from PySide6.QtWidgets import QApplication
    from ui.app import AppController
    from ui.panels.subagentes import SubagentesPanel
    app = QApplication.instance() or QApplication([])
    controller = AppController(tmp_path)
    panel = SubagentesPanel(controller)
    assert panel.provider_list is not None
    assert panel.model_combo is not None
    record = controller.subagent_manager.prepare(
        parent="panel", provider="SPUR", model="spur-glm-5-3", mode="plan",
        task="tarea de tarjeta", max_steps=3, timeout_s=30, token_budget=5000)
    record.status = "done"
    record.result = "resultado visible"
    panel.refresh_cards(force=True)
    texts = [w.text() for w in panel.findChildren(type(panel.notice))]
    assert any("tarea de tarjeta" in t for t in texts)
    assert any("LISTO" in t for t in texts)
    panel.close()
    app.processEvents()


def test_arranque_fifo_aunque_el_segundo_hilo_se_adelante(tmp_path, monkeypatch):
    import threading

    manager = SubagentManager(tmp_path, max_concurrent=1)
    first, second = [manager.prepare(parent="p", provider="local", model="m", mode="plan",
                                     task=task, max_steps=1, timeout_s=5, token_budget=1000)
                     for task in ("uno", "dos")]
    original = manager._claim_slot
    second_attempted = threading.Event()
    order = []

    def reversed_arrival(record):
        if record is first:
            assert second_attempted.wait(5)
        claimed = original(record)
        if record is second:
            second_attempted.set()
        return claimed

    async def runner(record, emit):
        order.append(record.task)
        return "listo"

    async def scenario():
        monkeypatch.setattr(manager, "_claim_slot", reversed_arrival)
        await asyncio.wait_for(asyncio.gather(manager.start(first, runner),
                                              manager.start(second, runner)), 10)

    asyncio.run(scenario())
    assert order == ["uno", "dos"]
    assert first.status == second.status == "done"
