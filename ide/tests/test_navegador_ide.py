"""Navegador embebido MVP: raíz, snapshot, recibos y gate fail-closed."""
import asyncio
import json
import threading
from types import SimpleNamespace

from core.browser_receipts import append_receipt, receipts_path, verify_chain
from core.browser_snapshot import (
    SNAPSHOT_LIMIT, origin_of, reduce_snapshot, snapshot_from_html,
)
from core.mincmd import root_schemas, translate
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.tool_execution import ToolExecutionService

HTML = """<html><head><title>Demo</title></head><body>
<h1>Portada</h1><a href="https://example.com/x?token=secreto">Entrar</a>
<input type="text" placeholder="Buscar" value="hola">
<input type="password" value="no-debe-salir">
<button>Enviar</button></body></html>"""


def test_raiz_navegador_traduce_y_solo_se_ofrece_habilitada():
    assert translate("navegador", {"accion": "abrir", "args": {"url": "https://x.dev"}}) == (
        "isycode_browser_open", {"url": "https://x.dev"})
    assert translate("navegador", {"accion": "click", "args": {"ref": "e2@g1"}})[0] == "isycode_browser_click"
    assert translate("navegador", {"accion": "escribir", "args": {"ref": "e1@g1", "texto": "a"}})[0] == "isycode_browser_type"
    sin = {r["function"]["name"] for r in root_schemas({"read"})}
    assert "navegador" not in sin
    con = {r["function"]["name"]: r for r in root_schemas(
        {"isycode_browser_read", "isycode_browser_state"})}
    assert con["navegador"]["function"]["parameters"]["properties"]["accion"]["enum"] == ["estado", "leer"]


def test_snapshot_html_refs_password_enmascarado_y_tope():
    raw = snapshot_from_html(HTML, "https://example.com/", generation=3)
    text = reduce_snapshot(raw, 3)
    assert "[e1@g3] heading" in text and "Portada" in text
    assert "no-debe-salir" not in text and "valor=***" in text
    assert "token=secreto" not in text  # href sin query
    assert "NO CONFIABLE" in text
    muchos = {"url": "https://example.com/", "title": "x", "text": "y" * 5000,
              "elements": [{"ref": f"e{i}", "role": "link", "name": "n" * 150}
                           for i in range(1, 301)]}
    assert len(reduce_snapshot(muchos, 1)) <= SNAPSHOT_LIMIT


def test_origen_exacto_y_denegaciones():
    assert origin_of("https://Example.com:443/a?b=1") == "https://example.com"
    assert origin_of("http://127.0.0.1:8815/x") == "http://127.0.0.1:8815"
    assert origin_of("http://localhost:3000") == "http://localhost:3000"
    assert origin_of("file:///etc/passwd") is None
    assert origin_of("https://user:pass@example.com/") is None
    assert origin_of("javascript:alert(1)") is None


def test_recibos_hash_chain_y_tamper(tmp_path):
    append_receipt(tmp_path, action="abrir", origin="https://example.com",
                   approval="approved", result="ok")
    append_receipt(tmp_path, action="click", origin="https://example.com",
                   ref="e2@g1", role="button", name="Enviar",
                   approval="approved", result="ok")
    path = receipts_path(tmp_path)
    assert verify_chain(path) == (True, 2, "")
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0]); record["result"] = "editado"
    path.write_text(json.dumps(record) + "\n" + lines[1] + "\n", encoding="utf-8")
    ok, _count, error = verify_chain(path)
    assert not ok and "hash" in error


class FakeHost:
    available = True

    def __init__(self):
        self.url = ""
        self.generation = 1
        self.grants = {}
        self.takeover = False
        self.stopped = False
        self.acts = []
        self.redirect_to = ""

    def state(self, conversation=""):
        return {"control": "HUMANO", "takeover": self.takeover,
                "stopped": self.stopped, "url": self.url, "title": "Demo",
                "generation": self.generation,
                "grants": sorted(self.grants.get(conversation, set()))}

    def has_grant(self, conversation, origin):
        return origin in self.grants.get(conversation, set())

    def add_grant(self, conversation, origin):
        self.grants.setdefault(conversation, set()).add(origin)

    async def open(self, url, conversation):
        self.url = self.redirect_to or url
        self.generation += 1
        return {"url": self.url, "title": "Demo"}

    async def snapshot(self, conversation):
        raw = snapshot_from_html(HTML, self.url, self.generation)
        raw["generation"] = self.generation
        return raw

    async def act(self, action, ref, generation, text, conversation):
        self.acts.append((action, ref, text))
        return {"url": self.url}


def make_service(tmp_path, host=None, enabled=True):
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    service.browser_enabled = enabled
    service.browser_host = host
    service.conversation = "conv-1"
    return service


def run(service, name, args, mode="coder", approve=None):
    return asyncio.run(service.execute(
        ToolCall(name, args, "call-1"), mode=mode, approve=approve))


def approver(kinds, answer=True):
    async def approve(preview):
        kinds.append((preview.approval_kind, preview.prepared_diff))
        return answer
    return approve


def test_gate_sin_browser_enabled_no_disponible(tmp_path):
    service = make_service(tmp_path, FakeHost(), enabled=False)
    result = run(service, "isycode_browser_state", {})
    assert not result.success and result.error_code == "UNAVAILABLE_TOOL"


def test_gate_plan_deniega_mutantes_y_lee_solo_con_grant(tmp_path):
    host = FakeHost(); host.url = "https://example.com/"
    service = make_service(tmp_path, host)
    denied = run(service, "isycode_browser_open",
                 {"url": "https://example.com/"}, mode="plan",
                 approve=approver([]))
    assert denied.error_code == "PLAN_MODE_WRITE_DENIED"
    sin_grant = run(service, "isycode_browser_read", {}, mode="plan")
    assert sin_grant.error_code == "BROWSER_ORIGIN_NOT_GRANTED"
    host.add_grant("conv-1", "https://example.com")
    ok = run(service, "isycode_browser_read", {}, mode="plan")
    assert ok.success and "NO CONFIABLE" in ok.stdout


def test_gate_abrir_pide_aprobacion_browser_y_concede_origen(tmp_path):
    host = FakeHost(); service = make_service(tmp_path, host); kinds = []
    sin_aprobar = run(service, "isycode_browser_open",
                      {"url": "https://example.com/x"}, approve=None)
    assert sin_aprobar.error_code == "APPROVAL_REQUIRED"
    ok = run(service, "isycode_browser_open", {"url": "https://example.com/x"},
             approve=approver(kinds))
    assert ok.success and kinds[0][0] == "browser"
    assert "https://example.com" in kinds[0][1]
    assert host.has_grant("conv-1", "https://example.com")
    # Segundo abrir al mismo origen: grant vigente, sin nueva aprobación.
    kinds.clear()
    ok2 = run(service, "isycode_browser_open",
              {"url": "https://example.com/y"}, approve=approver(kinds))
    assert ok2.success and kinds == []
    file_url = run(service, "isycode_browser_open", {"url": "file:///etc/passwd"},
                   approve=approver([]))
    assert file_url.error_code == "BROWSER_URL_DENIED"
    ok_chain, count, _ = verify_chain(receipts_path(tmp_path))
    assert ok_chain and count >= 3


def _open_and_read(tmp_path):
    host = FakeHost(); service = make_service(tmp_path, host)
    assert run(service, "isycode_browser_open",
               {"url": "https://example.com/"}, approve=approver([])).success
    snap = run(service, "isycode_browser_read", {})
    assert snap.success
    return host, service, snap.stdout


def test_gate_click_escribir_aprobacion_cada_vez_y_stale(tmp_path):
    host, service, snap = _open_and_read(tmp_path)
    gen = host.generation
    assert f"@g{gen}]" in snap
    kinds = []
    click = run(service, "isycode_browser_click", {"ref": f"e5@g{gen}"},
                approve=approver(kinds))
    assert click.success and kinds[0][0] == "browser" and "Enviar" in kinds[0][1]
    assert host.acts[-1][0] == "click"
    escribir = run(service, "isycode_browser_type",
                   {"ref": f"e3@g{gen}", "texto": "busca esto"},
                   approve=approver(kinds))
    assert escribir.success and host.acts[-1] == ("type", "e3", "busca esto")
    # El texto escrito no queda en recibos (solo hash).
    assert "busca esto" not in receipts_path(tmp_path).read_text(encoding="utf-8")
    stale = run(service, "isycode_browser_click", {"ref": f"e5@g{gen - 1}"},
                approve=approver([]))
    assert stale.error_code == "BROWSER_REF_STALE"
    rechazado = run(service, "isycode_browser_click", {"ref": f"e5@g{gen}"},
                    approve=approver([], answer=False))
    assert rechazado.error_code == "USER_REJECTED"


def test_gate_password_takeover_detenido_y_redirect(tmp_path):
    host, service, _snap = _open_and_read(tmp_path)
    gen = host.generation
    password = run(service, "isycode_browser_type",
                   {"ref": f"e4@g{gen}", "texto": "clave"}, approve=approver([]))
    assert password.error_code == "BROWSER_PASSWORD_DENIED"
    host.takeover = True
    assert run(service, "isycode_browser_read", {}).error_code == "BROWSER_TAKEOVER"
    host.takeover = False; host.stopped = True
    assert run(service, "isycode_browser_state", {}).error_code == "BROWSER_STOPPED"
    host.stopped = False
    host.redirect_to = "https://otro.example.net/"
    redirect = run(service, "isycode_browser_open",
                   {"url": "https://nuevo.example.com/"}, approve=approver([]))
    assert redirect.error_code == "BROWSER_REDIRECT_DENIED"
    assert not host.has_grant("conv-1", "https://otro.example.net")


def test_auto_no_aprueba_kind_browser():
    from ui.thread import AgentWorker
    worker = AgentWorker.__new__(AgentWorker)
    worker._approval_lock = threading.Lock()
    worker._cancelled = False
    worker.approval_mode = "auto"
    worker.allow_bash_session = False
    worker._pending_approvals = {}
    captured = {}
    worker.approval_requested = SimpleNamespace(
        emit=lambda aid, name, args, diff: captured.update(id=aid, kind=args["approval_kind"]))
    worker.progress = SimpleNamespace(emit=lambda event: None)
    call = ToolCall("isycode_browser_click", {"ref": "e1@g1"}, "c1")
    call.approval_kind = "browser"
    call.prepared_diff = "Click…"

    async def scenario():
        worker._loop = asyncio.get_running_loop()
        task = asyncio.create_task(worker._handle_approval(call))
        await asyncio.sleep(0.05)
        assert not task.done(), "auto aprobó browser sin preguntar"
        assert captured["kind"] == "browser"
        assert worker.resolve_approval(captured["id"], True)
        return await task
    assert asyncio.run(scenario()) is True
