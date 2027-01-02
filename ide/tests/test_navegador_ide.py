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
    assert translate("navegador", {"accion": "captura", "args": {"pestana": "t2"}}) == (
        "isycode_browser_screenshot", {"pestana": "t2"})
    assert translate("navegador", {"accion": "cerrar", "args": {"pestana": "t2"}}) == (
        "isycode_browser_close", {"pestana": "t2"})
    assert translate("navegador", {"accion": "abrir", "args": {"url": "https://x.dev", "nueva": True}}) == (
        "isycode_browser_open", {"url": "https://x.dev", "nueva": True})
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
    """Host por pestaña: grants (conversación, pestaña, origen)."""
    available = True
    PNG = __import__("base64").b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")

    def __init__(self):
        self.tabs = {"t1": {"id": "t1", "url": "", "title": "Demo",
                            "generation": 1, "takeover": False}}
        self.active = "t1"
        self._next = 2
        self.grants = {}
        self.stopped = False
        self.acts = []
        self.redirect_to = ""

    @property
    def url(self):
        return self.tabs[self.active]["url"] if self.active in self.tabs else ""

    @url.setter
    def url(self, value):
        self.tabs[self.active]["url"] = value

    @property
    def generation(self):
        return self.tabs[self.active]["generation"]

    @property
    def takeover(self):
        return self.tabs[self.active]["takeover"] if self.active in self.tabs else False

    @takeover.setter
    def takeover(self, value):
        self.tabs[self.active]["takeover"] = value

    def add_tab(self, url=""):
        tab_id = f"t{self._next}"; self._next += 1
        self.tabs[tab_id] = {"id": tab_id, "url": url, "title": "Demo",
                             "generation": 1, "takeover": False}
        return tab_id

    def state(self, conversation=""):
        tabs = [{**t, "control": "HUMANO", "active": t["id"] == self.active,
                 "grants": sorted(self.grants.get((conversation, t["id"]), set()))}
                for t in self.tabs.values()]
        selected = next((t for t in tabs if t["active"]), {})
        return {"control": "HUMANO", "takeover": bool(selected.get("takeover")),
                "stopped": self.stopped, "url": selected.get("url", ""),
                "title": selected.get("title", ""),
                "generation": selected.get("generation", 0),
                "active_tab": self.active if self.active in self.tabs else "",
                "tabs": tabs, "grants": selected.get("grants", [])}

    def has_grant(self, conversation, tab, origin):
        return origin in self.grants.get((conversation, tab), set())

    def add_grant(self, conversation, tab, origin):
        self.grants.setdefault((conversation, tab), set()).add(origin)

    def set_waiting(self, waiting, tab=""):
        pass

    async def open(self, url, conversation, tab="", new=False):
        if new or not tab:
            tab = self.add_tab()
        self.active = tab
        self.tabs[tab]["url"] = self.redirect_to or url
        self.tabs[tab]["generation"] += 1
        return {"tab": tab, "url": self.tabs[tab]["url"], "title": "Demo",
                "generation": self.tabs[tab]["generation"]}

    async def snapshot(self, conversation, tab):
        info = self.tabs[tab]
        raw = snapshot_from_html(HTML, info["url"], info["generation"])
        raw["generation"] = info["generation"]
        raw["tab"] = tab
        return raw

    async def act(self, action, ref, generation, text, conversation, tab):
        self.acts.append((action, ref, text))
        return {"tab": tab, "url": self.tabs[tab]["url"]}

    async def screenshot(self, conversation, tab):
        return {"tab": tab, "url": self.tabs[tab]["url"], "title": "Demo",
                "png": self.PNG, "width": 1, "height": 1, "masked": 1}

    async def close_tab(self, conversation, tab):
        info = self.tabs.pop(tab)
        for key in [k for k in self.grants if k[1] == tab]:
            del self.grants[key]
        if self.active == tab:
            self.active = next(iter(self.tabs), "")
        return {"tab": tab, "url": info["url"], "closed": True}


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
    host.add_grant("conv-1", "t1", "https://example.com")
    ok = run(service, "isycode_browser_read", {}, mode="plan")
    assert ok.success and "NO CONFIABLE" in ok.stdout
    # Captura expone imagen al provider: consecuente, denegada en PLAN
    # aunque haya grant. Cerrar también muta.
    assert run(service, "isycode_browser_screenshot", {}, mode="plan",
               approve=approver([])).error_code == "PLAN_MODE_WRITE_DENIED"
    assert run(service, "isycode_browser_close", {}, mode="plan",
               approve=approver([])).error_code == "PLAN_MODE_WRITE_DENIED"


def test_gate_abrir_pide_aprobacion_browser_y_concede_origen(tmp_path):
    host = FakeHost(); service = make_service(tmp_path, host); kinds = []
    sin_aprobar = run(service, "isycode_browser_open",
                      {"url": "https://example.com/x"}, approve=None)
    assert sin_aprobar.error_code == "APPROVAL_REQUIRED"
    ok = run(service, "isycode_browser_open", {"url": "https://example.com/x"},
             approve=approver(kinds))
    assert ok.success and kinds[0][0] == "browser"
    assert "https://example.com" in kinds[0][1]
    assert host.has_grant("conv-1", "t1", "https://example.com")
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
    assert not host.has_grant("conv-1", "t1", "https://otro.example.net")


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


def test_grants_aislados_por_pestana_y_estado_lista(tmp_path):
    host, service, _snap = _open_and_read(tmp_path)  # t1 con grant example.com
    t2 = host.add_tab("https://example.com/otra")  # mismo origen, sin grant
    assert host.has_grant("conv-1", "t1", "https://example.com")
    assert not host.has_grant("conv-1", t2, "https://example.com")
    assert run(service, "isycode_browser_read",
               {"pestana": t2}).error_code == "BROWSER_ORIGIN_NOT_GRANTED"
    assert run(service, "isycode_browser_screenshot", {"pestana": t2},
               approve=approver([])).error_code == "BROWSER_ORIGIN_NOT_GRANTED"
    estado = json.loads(run(service, "isycode_browser_state", {}).stdout)
    by_id = {t["id"]: t for t in estado["tabs"]}
    assert by_id["t1"]["origin_granted"] is True
    assert by_id[t2]["origin_granted"] is False
    assert by_id[t2]["url"] == "https://example.com/otra"
    # Abrir nueva al mismo origen pide aprobación otra vez (grant por pestaña).
    kinds = []
    nueva = run(service, "isycode_browser_open",
                {"url": "https://example.com/nueva", "nueva": True},
                approve=approver(kinds))
    assert nueva.success and kinds and kinds[0][0] == "browser"
    t3 = json.loads(nueva.stdout)["tab"]
    assert t3 not in {"t1", t2}
    assert host.has_grant("conv-1", t3, "https://example.com")
    # Snapshot/refs de t1 no valen en t3 aunque compartan origen.
    gen_t1 = host.tabs["t1"]["generation"]
    stale = run(service, "isycode_browser_click",
                {"ref": f"e5@g{gen_t1}", "pestana": t3}, approve=approver([]))
    assert stale.error_code == "BROWSER_REF_STALE"


def test_cerrar_pestana_revoca_grants_y_recibo(tmp_path):
    host, service, _snap = _open_and_read(tmp_path)
    sin_aprobar = run(service, "isycode_browser_close", {"pestana": "t1"})
    assert sin_aprobar.error_code == "APPROVAL_REQUIRED"
    kinds = []
    ok = run(service, "isycode_browser_close", {"pestana": "t1"},
             approve=approver(kinds))
    assert ok.success and kinds[0][0] == "browser"
    assert "t1" not in host.tabs
    assert not host.has_grant("conv-1", "t1", "https://example.com")
    assert run(service, "isycode_browser_read",
               {"pestana": "t1"}).error_code == "BROWSER_TAB_NOT_FOUND"
    records = [json.loads(x) for x in
               receipts_path(tmp_path).read_text(encoding="utf-8").splitlines()]
    cerrar = [r for r in records if r["action"] == "cerrar" and r["result"] == "ok"]
    assert cerrar and cerrar[-1]["tab"] == "t1"
    assert verify_chain(receipts_path(tmp_path))[0]


def test_captura_exige_grant_aprobacion_y_sin_takeover(tmp_path, monkeypatch):
    # Este caso verifica bytes de la ruta opcional, no el OCR predeterminado.
    monkeypatch.setenv("ISYCODE_BROWSER_CAPTURE_VIA", "provider")
    import base64
    import hashlib
    host = FakeHost(); host.url = "https://example.com/"
    service = make_service(tmp_path, host)
    sin_grant = run(service, "isycode_browser_screenshot", {}, approve=approver([]))
    assert sin_grant.error_code == "BROWSER_ORIGIN_NOT_GRANTED"
    host.add_grant("conv-1", "t1", "https://example.com")
    sin_aprobar = run(service, "isycode_browser_screenshot", {})
    assert sin_aprobar.error_code == "APPROVAL_REQUIRED"
    kinds = []
    ok = run(service, "isycode_browser_screenshot", {"pestana": "t1"},
             approve=approver(kinds))
    assert ok.success and kinds[0][0] == "browser" and "Captura" in kinds[0][1]
    assert ok.images and ok.images[0]["media_type"] == "image/png"
    png = base64.b64decode(ok.images[0]["data"])
    assert png.startswith(b"\x89PNG")
    digest = hashlib.sha256(png).hexdigest()
    assert ok.images[0]["sha256"] == digest
    # Ni stdout ni recibos llevan el base64; el recibo lleva hash/dimensiones.
    assert ok.images[0]["data"] not in ok.stdout
    receipts = receipts_path(tmp_path).read_text(encoding="utf-8")
    assert ok.images[0]["data"] not in receipts
    record = [json.loads(x) for x in receipts.splitlines()
              if json.loads(x)["action"] == "captura"][-1]
    assert record["tab"] == "t1" and record["image_hash"] == digest
    assert record["image_bytes"] == len(png)
    assert record["image_width"] == 1 and record["approval"] == "approved"
    host.takeover = True
    assert run(service, "isycode_browser_screenshot", {},
               approve=approver([])).error_code == "BROWSER_TAKEOVER"
    # Estado con takeover: pestaña ciega, sin título/url/grants.
    estado = json.loads(run(service, "isycode_browser_state", {}).stdout)
    assert estado["tabs"][0]["url"] == "" and estado["tabs"][0]["grants"] == []


def test_providers_forman_imagen_y_scrub_efimero():
    import base64
    from core.agent.providers.anthropic import AnthropicProvider
    from core.agent.providers.base import BaseProvider, ToolCall as ProviderCall
    from core.agent.providers.google import GoogleProvider
    from core.agent.providers.ollama import OllamaProvider
    from core.mincmd import (compact_history, estimate_tokens,
                             scrub_ephemeral_images)
    data = base64.b64encode(FakeHost.PNG).decode()
    image = {"media_type": "image/png", "data": data, "sha256": "a" * 64,
             "width": 1, "height": 1, "bytes": len(FakeHost.PNG)}
    response = SimpleNamespace(content="", tool_calls=[
        ProviderCall("c1", "navegador", {"accion": "captura"})], wire=None)
    results = [{"tool_call_id": "c1", "name": "navegador",
                "content": "{\"ok\": true}", "images": [image]}]

    class _Base(BaseProvider):
        async def complete(self, messages, tools=None):
            raise NotImplementedError
        async def stream(self, messages, tools=None):
            yield ""
    openai_msgs = _Base.__new__(_Base).build_tool_messages(response, results)
    assert openai_msgs[1]["role"] == "tool"
    assert openai_msgs[2]["content"][1]["image_url"]["url"] == \
        f"data:image/png;base64,{data}"

    anthropic_msgs = AnthropicProvider.__new__(
        AnthropicProvider).build_tool_messages(response, results)
    block = anthropic_msgs[1]["content"][0]["content"][1]
    assert block == {"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": data}}

    google = GoogleProvider.__new__(GoogleProvider)
    google.config = SimpleNamespace(temperature=0.0, max_tokens=100,
                                    reasoning_effort="")
    google_msgs = google.build_tool_messages(response, results)
    payload = google._payload(google_msgs, None)
    parts = payload["contents"][-1]["parts"]
    assert {"inlineData": {"mimeType": "image/png", "data": data}} in parts

    ollama_msgs = OllamaProvider.__new__(OllamaProvider).build_tool_messages(
        response, results)
    assert ollama_msgs[-1]["images"] == [data]

    for messages in (openai_msgs, anthropic_msgs, google_msgs, ollama_msgs):
        # La imagen no infla la estimación como texto base64.
        assert estimate_tokens(messages) < 5000
        scrubbed = scrub_ephemeral_images(messages)
        assert data not in json.dumps(scrubbed)
        assert "sha256:" in json.dumps(scrubbed)
    # Bajo presupuesto no se compacta ni se pierde antes del primer envío;
    # al compactar de verdad, el placeholder sustituye al base64.
    kept, report = compact_history(openai_msgs, budget_tokens=100000)
    assert report is None and data in json.dumps(kept)
    big = [{"role": "system", "content": "s"},
           *[{"role": "tool", "tool_call_id": str(i), "content": "x" * 4000}
             for i in range(20)], *openai_msgs]
    compacted, report = compact_history(big, budget_tokens=2000)
    assert report is not None and data not in json.dumps(compacted)
