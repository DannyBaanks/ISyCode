"""Panel iPhone MVP: raíz, gate fail-closed, recibos y coordenadas."""
import asyncio
import base64
import json

from core.iphone_host import (IPhoneHost, image_dimensions, is_sensitive_app,
                              letterbox_to_points, parse_status)
from core.iphone_receipts import append_receipt, receipts_path, verify_chain
from core.mincmd import root_schemas, translate
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.tool_execution import ToolExecutionService

# JPEG 2x3 mínimo válido para image_dimensions (SOF0) y QImage en smoke.
JPEG_1X1 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////"
    "2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAACf/"
    "EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AvwH/2Q==")


def test_raiz_iphone_traduce_y_solo_se_ofrece_habilitada():
    assert translate("iphone", {"accion": "estado"}) == ("isycode_iphone_status", {})
    assert translate("iphone", {"accion": "tap", "args": {"x": 195, "y": 450}}) == (
        "isycode_iphone_tap", {"x": 195, "y": 450})
    assert translate("iphone", {"accion": "abrir_app", "args": {"app": "Fotos"}})[0] == "isycode_iphone_launch"
    sin = {r["function"]["name"] for r in root_schemas({"read"})}
    assert "iphone" not in sin
    con = {r["function"]["name"]: r for r in root_schemas(
        {"isycode_iphone_status", "isycode_iphone_elements"})}
    assert con["iphone"]["function"]["parameters"]["properties"]["accion"]["enum"] == [
        "elementos", "estado"]


def test_parse_status_y_denylist():
    status = parse_status("WDA ready: True\nLocked: unlocked\n"
                          "Foreground app: com.apple.springboard\n"
                          "Screen: 390x844 points\nDaemon: Ready")
    assert status == {"wda_ready": True, "locked": False,
                      "foreground": "com.apple.springboard", "daemon": "Ready",
                      "screen_width": 390, "screen_height": 844,
                      "sensitive": False}
    for bundle in ("com.google.Gmail", "com.apple.Preferences",
                   "com.bbva.bancomer", "Gmail", "Ajustes", "Mi Banco"):
        assert is_sensitive_app(bundle), bundle
    assert not is_sensitive_app("com.apple.springboard")
    assert not is_sensitive_app("com.apple.mobilesafari")
    for bundle in ("com.nu.production", "Nu", "mx.klar.app", "com.stori.card", "com.mercadopago.wallet", "Mercado Pago",
                   "com.bitso.app", "mx.hey.banco", "com.apple.mobilemail", "com.microsoft.Office.Outlook",
                   "com.apple.MobileSMS", "Mensajes", "net.whatsapp.WhatsApp", "ph.telegra.Telegraph",
                   "com.authy", "com.google.Authenticator"):
        assert is_sensitive_app(bundle), bundle
    for bundle in ("com.apple.camera", "com.spotify.client", "Menu", "com.x.history", "com.apple.Maps"):
        assert not is_sensitive_app(bundle), bundle


def test_sin_saber_la_app_no_lee_ni_actua(tmp_path):
    hub = FakeHub()
    service, _host = make_service(tmp_path, hub)
    assert run(service, "isycode_iphone_status", {}, approve=approver([])).success
    for unknown in ("", "unknown"):
        hub.foreground = unknown
        hub.calls.clear()
        for name, args in (("isycode_iphone_elements", {}), ("isycode_iphone_screenshot", {}),
                           ("isycode_iphone_tap", {"x": 1, "y": 1})):
            assert run(service, name, args, approve=approver([])).error_code == "IPHONE_APP_UNKNOWN"
        assert {tool for tool, _args in hub.calls} == {"iphone_status"}
        assert run(service, "isycode_iphone_button", {"boton": "home"}, approve=approver([])).success


def test_coordenadas_letterbox():
    # Vista 390x1000, imagen 390x844: bandas arriba/abajo de 78.
    assert letterbox_to_points(195, 78 + 450, 390, 1000, 390, 844, 390, 844) == (195.0, 450.0)
    assert letterbox_to_points(195, 10, 390, 1000, 390, 844, 390, 844) is None
    # Vista ancha: bandas laterales.
    x, y = letterbox_to_points(500, 422, 1000, 844, 390, 844, 390, 844)
    assert abs(x - 195) < 1 and y == 422.0
    assert image_dimensions(JPEG_1X1) == (1, 1, "image/jpeg")


def test_recibos_hash_chain_sin_texto_ni_imagen(tmp_path):
    append_receipt(tmp_path, action="escribir", result="ok", target="hola secreto")
    append_receipt(tmp_path, action="captura", result="ok",
                   image_hash="a" * 64, image_bytes=10, image_width=390,
                   image_height=844)
    path = receipts_path(tmp_path)
    assert verify_chain(path) == (True, 2, "")
    assert "hola secreto" not in path.read_text(encoding="utf-8")
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0]); record["result"] = "editado"
    path.write_text(json.dumps(record) + "\n" + lines[1] + "\n", encoding="utf-8")
    ok, _count, error = verify_chain(path)
    assert not ok and "hash" in error


class FakeHub:
    available = True

    def __init__(self):
        self.foreground = "com.apple.springboard"
        self.calls = []

    async def execute(self, server, tool, arguments=None, timeout=60.0):
        assert server == "iphone"
        self.calls.append((tool, dict(arguments or {})))
        if tool == "iphone_status":
            text = ("WDA ready: True\nLocked: unlocked\n"
                    f"Foreground app: {self.foreground}\n"
                    "Screen: 390x844 points\nDaemon: Ready")
            return {"ok": True, "text": text,
                    "raw": {"content": [{"type": "text", "text": text}]}}
        if tool == "iphone_screenshot":
            return {"ok": True, "text": "imagen",
                    "raw": {"content": [
                        {"type": "image", "mimeType": "image/jpeg",
                         "data": base64.b64encode(JPEG_1X1).decode()},
                        {"type": "text", "text": "390x844 points"}]}}
        if tool == "iphone_list_elements":
            text = 'Icon "Fotos" @(60,108) 60x60'
            return {"ok": True, "text": text,
                    "raw": {"content": [{"type": "text", "text": text}]}}
        if tool == "iphone_launch_app":
            self.foreground = "com.apple.mobilesafari"
        text = f"ok {tool}"
        return {"ok": True, "text": text,
                "raw": {"content": [{"type": "text", "text": text}]}}


def make_service(tmp_path, hub=None, enabled=True, start=True):
    host = IPhoneHost(workspace=tmp_path, client=hub or FakeHub())
    if start:
        host.start_session()
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    service.iphone_enabled = enabled
    service.iphone_host = host
    service.conversation = "conv-1"
    return service, host


def run(service, name, args, mode="coder", approve=None):
    return asyncio.run(service.execute(
        ToolCall(name, args, "call-1"), mode=mode, approve=approve))


def approver(kinds, answer=True):
    async def approve(preview):
        kinds.append((preview.approval_kind, preview.prepared_diff))
        return answer
    return approve


def test_gate_sin_sesion_ni_enabled_deniega(tmp_path):
    service, _host = make_service(tmp_path, enabled=False)
    assert run(service, "isycode_iphone_status", {}).error_code == "UNAVAILABLE_TOOL"
    service, _host = make_service(tmp_path, start=False)
    result = run(service, "isycode_iphone_status", {}, approve=approver([]))
    assert result.error_code == "IPHONE_NO_SESSION"


def test_gate_grant_plan_y_aprobacion_por_accion(tmp_path):
    hub = FakeHub()
    service, host = make_service(tmp_path, hub)
    # PLAN sin grant: deniega sin tocar el hub.
    denied = run(service, "isycode_iphone_status", {}, mode="plan",
                 approve=approver([]))
    assert denied.error_code == "IPHONE_NOT_GRANTED" and hub.calls == []
    # Primera vez en CODER: aprobación iphone concede grant de conversación.
    kinds = []
    ok = run(service, "isycode_iphone_status", {}, approve=approver(kinds))
    assert ok.success and json.loads(ok.stdout)["foreground"] == "com.apple.springboard"
    assert kinds and kinds[0][0] == "iphone"
    # Con grant, estado/elementos en PLAN sin aprobación.
    assert run(service, "isycode_iphone_status", {}, mode="plan").success
    elementos = run(service, "isycode_iphone_elements", {}, mode="plan")
    assert elementos.success and "NO CONFIABLE" in elementos.stdout
    # Captura mutante: PLAN deniega; CODER pide aprobación cada vez.
    assert run(service, "isycode_iphone_screenshot", {}, mode="plan",
               approve=approver([])).error_code == "PLAN_MODE_WRITE_DENIED"
    assert run(service, "isycode_iphone_screenshot", {}).error_code == "APPROVAL_REQUIRED"
    kinds = []
    captura = run(service, "isycode_iphone_screenshot", {}, approve=approver(kinds))
    assert captura.success and captura.images[0]["media_type"] == "image/jpeg"
    assert kinds[0][0] == "iphone"
    # Tap con aprobación; rechazo no toca el teléfono.
    antes = len([c for c in hub.calls if c[0] == "iphone_tap"])
    rechazado = run(service, "isycode_iphone_tap", {"x": 195, "y": 450},
                    approve=approver([], answer=False))
    assert rechazado.error_code == "USER_REJECTED"
    assert len([c for c in hub.calls if c[0] == "iphone_tap"]) == antes
    assert run(service, "isycode_iphone_tap", {"x": 195, "y": 450},
               approve=approver([])).success
    assert ("iphone_tap", {"x": 195.0, "y": 450.0, "then": "none"}) in hub.calls
    # Recibos encadenados, sin base64.
    path = receipts_path(tmp_path)
    ok_chain, count, _err = verify_chain(path)
    assert ok_chain and count >= 6
    assert base64.b64encode(JPEG_1X1).decode()[:40] not in path.read_text()


def test_gate_takeover_detener_y_sensible(tmp_path):
    hub = FakeHub()
    service, host = make_service(tmp_path, hub)
    assert run(service, "isycode_iphone_status", {}, approve=approver([])).success
    host.set_takeover(True)
    ciego = run(service, "isycode_iphone_status", {})
    assert ciego.success and "springboard" not in ciego.stdout
    assert run(service, "isycode_iphone_elements", {}).error_code == "IPHONE_TAKEOVER"
    assert run(service, "isycode_iphone_tap", {"x": 1, "y": 1},
               approve=approver([])).error_code == "IPHONE_TAKEOVER"
    host.set_takeover(False)
    hub.foreground = "com.google.Gmail"
    assert run(service, "isycode_iphone_elements", {}).error_code == "IPHONE_SENSITIVE_APP"
    assert run(service, "isycode_iphone_screenshot", {},
               approve=approver([])).error_code == "IPHONE_SENSITIVE_APP"
    # Home sí puede salir de la app sensible, con aprobación.
    assert run(service, "isycode_iphone_button", {"boton": "home"},
               approve=approver([])).success
    hub.foreground = "com.apple.springboard"
    host.stop_all()
    assert run(service, "isycode_iphone_status", {}).error_code == "IPHONE_STOPPED"
    assert not host.has_grant("conv-1")


def test_gate_validaciones_mvp(tmp_path):
    hub = FakeHub()
    service, _host = make_service(tmp_path, hub)
    assert run(service, "isycode_iphone_status", {}, approve=approver([])).success
    assert run(service, "isycode_iphone_button", {"boton": "lock"},
               approve=approver([])).error_code == "INVALID_ARGUMENTS"
    assert run(service, "isycode_iphone_launch", {"app": "Gmail"},
               approve=approver([])).error_code == "INVALID_ARGUMENTS"
    assert run(service, "isycode_iphone_launch", {"app": "com.apple.Preferences"},
               approve=approver([])).error_code == "INVALID_ARGUMENTS"
    secreto = run(service, "isycode_iphone_type", {"texto": "sk-1234567890abcdefghij"},
                  approve=approver([]))
    assert secreto.error_code == "INVALID_ARGUMENTS"
    fuera = run(service, "isycode_iphone_tap", {"x": 9999, "y": 1},
                approve=approver([]))
    assert fuera.error_code == "IPHONE_COORDS_OUT"
    assert not any(c[0] in {"iphone_terminate_app", "iphone_open_url", "iphone_batch"}
                   for c in hub.calls)


def test_sesion_expira_y_revoca():
    now = [1000.0]
    host = IPhoneHost(client=FakeHub(), clock=lambda: now[0])
    host.start_session(ttl=60)
    host.add_grant("conv-1")
    assert host.has_grant("conv-1") and host.control() == "HUMANO"
    now[0] += 61
    state = host.state("conv-1")
    assert state["expired"] and not state["mirroring"] and not state["grant"]
    assert host.control() == "DETENIDO"


def test_auto_no_aprueba_kind_iphone():
    import threading
    from types import SimpleNamespace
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
    call = ToolCall("isycode_iphone_tap", {"x": 1, "y": 1}, "c1")
    call.approval_kind = "iphone"
    call.prepared_diff = "Tap…"

    async def scenario():
        worker._loop = asyncio.get_running_loop()
        task = asyncio.create_task(worker._handle_approval(call))
        await asyncio.sleep(0.05)
        assert not task.done(), "auto aprobó iphone sin preguntar"
        assert captured["kind"] == "iphone"
        assert worker.resolve_approval(captured["id"], True)
        return await task
    assert asyncio.run(scenario()) is True


def test_panel_smoke_offscreen_fake_hub(tmp_path):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.panels.iphone import IPhonePanel
    app = QApplication.instance() or QApplication([])
    hub = FakeHub()
    host = IPhoneHost(workspace=tmp_path, client=hub)
    panel = IPhonePanel(host=host)
    panel.resize(420, 800)
    panel.show()
    assert "DETENIDO" in panel.state_label.text()
    panel._toggle_mirror()  # inicio explícito humano
    for _ in range(100):
        app.processEvents()
        if panel._metrics["width"]:
            break
        import time; time.sleep(0.05)
    assert panel._metrics["width"] == 1 and panel._metrics["height"] == 1
    assert "HUMANO" in panel.state_label.text()
    assert "springboard" in panel.foreground_label.text()
    # Click humano sin takeover: no toca el teléfono.
    panel._human_tap(195, 450)
    assert not any(c[0] == "iphone_tap" for c in hub.calls)
    panel._toggle_takeover()
    assert host.state()["takeover"]
    panel._human_tap(195, 450)
    for _ in range(100):
        app.processEvents()
        if any(c[0] == "iphone_tap" for c in hub.calls):
            break
        import time; time.sleep(0.05)
    assert ("iphone_tap", {"x": 195, "y": 450, "then": "none"}) in hub.calls
    panel._stop_all()
    assert "DETENIDO" in panel.state_label.text()
    assert not host.state()["mirroring"]
    panel.shutdown()
    panel.close()


def test_isymcp_usar_no_salta_gate_iphone(tmp_path):
    service, _host = make_service(tmp_path)
    for args in ({"server": "iphone", "tool": "iphone_tap",
                  "arguments": {"x": 1, "y": 1}},
                 {"server": "otro", "tool": "iphone_screenshot", "arguments": {}}):
        result = run(service, "isycode_mcp_execute", args, approve=approver([]))
        assert result.error_code == "IPHONE_GATE_REQUIRED"
