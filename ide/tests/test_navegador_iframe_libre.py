"""Iframes (same y cross-origin) y «Dar permisos» / AGENTE LIBRE.

Panel, gate y motor reales en proceso aparte contra paginas locales
ficticias en dos puertos (dos origenes). Nada de cuentas reales.
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core.browser_snapshot import frame_of_ref, local_ref, parse_ref, reduce_snapshot

IDE = Path(__file__).resolve().parents[1]
INNER = """<!doctype html><meta charset=utf-8><title>Interior</title>
<nav role=tablist><button role=tab onclick="o.textContent='tab real='+event.isTrusted">Pestana Alfa</button>
<button role=tab onclick="o.textContent='tab beta real='+event.isTrusted">Pestana Beta</button></nav>
<input aria-label="Mensaje interior" onkeydown="if(event.key==='Enter')o.textContent='enter '+this.value">
<input type=password aria-label="Clave interior">
<select aria-label="Talla interior" onchange="o.textContent='talla '+this.value"><option>CH<option>M</select>
<iframe src="/anidado" title="Anidado marco" style="width:400px;height:110px"></iframe><p id=o>sin tocar</p><div style="height:1400px"></div>
<button onclick="o.textContent='fondo interior'">Fondo interior</button>"""
SCRIPT = '''
import asyncio, json, os, re, sys, threading, time
from pathlib import Path
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ui.theme import apply_theme
from ui.panels.navegador import NavegadorPanel
from core.browser_gate import execute_browser
from core.browser_receipts import receipts_path, verify_chain
from core.runtime.base import ExecutionResult
app = QApplication([]); apply_theme(app)
panel = NavegadorPanel(); panel.resize(1366, 768); panel.show()
panel.session_provider = lambda: "c"
cards, out = [], {}
class Service:
    browser_host, conversation, workspace = panel, "c", Path(sys.argv[3])
    def _deny(self, code, message, **_):
        return ExecutionResult(False, stderr=message, error_code=code)
class Otra(Service):
    conversation = "otra"
async def approve(proposal):
    cards.append(1); return True
loop = asyncio.new_event_loop(); threading.Thread(target=loop.run_forever, daemon=True).start()
def go(name, service=None, **args):
    future = asyncio.run_coroutine_threadsafe(
        execute_browser(service or Service(), "isycode_browser_" + name, args, "x", approve), loop)
    wait, tick = QEventLoop(), QTimer()
    tick.timeout.connect(lambda: future.done() and wait.quit()); tick.start(20); wait.exec()
    result = future.result()
    return result.stdout if result.success else "NO " + str(result.error_code)
def inner():
    box = []
    kids = panel._tabs["t1"]["view"].page().mainFrame().children()
    if not kids: return "sin iframe"
    kids[0].runJavaScript("document.getElementById('o').textContent + '|' + Math.round(scrollY)", 1, box.append)
    wait, tick = QEventLoop(), QTimer()
    tick.timeout.connect(lambda: box and wait.quit()); tick.start(20)
    QTimer.singleShot(3000, wait.quit); wait.exec()
    return box[0] if box else "?"
def refs(snap):
    return {m[2]: m[1] for m in re.finditer(r'\\[(f?\\d*e\\d+@g\\d+)\\] \\S+ "([^"]*)"', snap)}
def step(label, name, service=None, **args):
    before = len(cards); result = go(name, service, **args)
    out[label] = [result if result.startswith("NO ") or len(result) < 400 else "si", inner(), len(cards) - before]
    return result
# --- iframe same-origin primero ---
go("open", url=sys.argv[1].replace("/cross", "/"))
snap_same = go("read"); out["snapshot same"] = [snap_same]
step("clic same", "click", ref=refs(snap_same)["Pestana Alfa"])
# --- iframe cross-origin: leer y actuar dentro, con tarjeta por accion ---
go("open", url=sys.argv[1])
snap = go("read"); out["snapshot"] = [snap]
r = refs(snap)
step("clic alfa", "click", ref=r["Pestana Alfa"])
step("escribir", "type", ref=r["Mensaje interior"], texto="hola iframe")
step("enter", "keys", ref=r["Mensaje interior"], teclas="Enter")
step("clave", "type", ref=r["Clave interior"], texto="x")
step("elegir", "select", ref=r["Talla interior"], opcion="m")
step("bajar", "scroll", direccion="fin")
out["scroll interior"] = [inner()]
step("fondo", "click", ref=refs(go("read"))["Fondo interior"])
step("esperar", "wait", texto="fondo interior")
step("clic anidado", "click", ref=refs(go("read"))["Boton anidado"])
# --- Dar permisos: clic real en el boton, luego sin tarjetas ---
QTest.mouseClick(panel.free_button, Qt.MouseButton.LeftButton)
app.processEvents()
out["libre visible"] = [panel.state_label.text(), panel.free_button.isChecked(),
                         panel.has_free("c", "t1"), panel.grants_label.text()]
r = refs(go("read"))
step("libre clic", "click", ref=r["Pestana Beta"])
step("libre escribir", "type", ref=r["Mensaje interior"], texto="sin tarjeta")
step("libre captura", "screenshot")
fut = asyncio.run_coroutine_threadsafe(panel.screenshot("c", "t1"), loop)
wait, tick = QEventLoop(), QTimer()
tick.timeout.connect(lambda: fut.done() and wait.quit()); tick.start(20); wait.exec()
shot = fut.result()
out["captura panel"] = [len(shot["png"]), shot["masked"], shot["width"]]
step("libre origen nuevo", "click", ref=r["Ir a otro origen"])
out["libre leer destino"] = [go("read")[:900]]
step("libre atras", "history", sentido="atras")
# otra conversacion no hereda el modo libre
step("otra abrir", "open", service=Otra(), url=sys.argv[1])
r2 = refs(go("read", Otra()))
step("otra clic", "click", service=Otra(), ref=r2["Pestana Alfa"])
receipts = receipts_path(Path(sys.argv[3]))
out["recibos"] = [verify_chain(receipts), receipts.read_text() if receipts.exists() else ""]
# --- Revocar vuelve a pedir ---
old_epoch = panel.grant_epoch
QTest.mouseClick(panel.revoke_button, Qt.MouseButton.LeftButton); app.processEvents()
out["permiso tardio"] = panel.grant_if_current(old_epoch, "c", "t1", "https://otro.example", False)
out["tras revocar"] = [panel.has_free("c", "t1"), panel.free_button.isChecked(), go("read")]
step("reabrir con tarjeta", "open", url=sys.argv[1])
r = refs(go("read"))
step("clic con tarjeta otra vez", "click", ref=r["Pestana Alfa"])
# --- takeover y Detener apagan el modo libre ---
QTest.mouseClick(panel.free_button, Qt.MouseButton.LeftButton); app.processEvents()
out["libre otra vez"] = [panel.has_free("c", "t1")]
QTest.mouseClick(panel.takeover_button, Qt.MouseButton.LeftButton); app.processEvents()
out["tras takeover"] = [panel.has_free("c", "t1")]
step("con takeover", "scroll", direccion="abajo")
QTest.mouseClick(panel.takeover_button, Qt.MouseButton.LeftButton); app.processEvents()
QTest.mouseClick(panel.free_button, Qt.MouseButton.LeftButton); app.processEvents()
QTest.mouseClick(panel.stop_button, Qt.MouseButton.LeftButton); app.processEvents()
out["tras detener"] = [panel.has_free("c", "t1")]
step("detenido", "scroll", direccion="abajo")
QTest.mouseClick(panel.stop_button, Qt.MouseButton.LeftButton); app.processEvents()
step("sin permiso", "scroll", direccion="abajo")
# expiracion
panel._free[("c", "t1")] = time.monotonic() - 1
out["expirado"] = [panel.has_free("c", "t1")]
print("RESULTADO" + json.dumps({"out": out}), flush=True)
os._exit(0)
'''


def _server(body_fn):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = body_fn(self.path).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    home = tmp_path_factory.mktemp("casa")
    inner = _server(lambda p: '<button onclick=\'this.textContent="anidado real="+event.isTrusted\'>Boton anidado</button>' if p.startswith('/anidado') else "<title>Destino</title><h1>Otro origen</h1>" if p.startswith("/destino") else INNER)
    inner_url = f"http://127.0.0.1:{inner.server_port}/inner"

    def outer(path):
        if path.startswith("/inner"):
            return INNER
        if path.startswith("/anidado"):
            return '<button onclick=\'this.textContent="anidado real="+event.isTrusted\'>Boton anidado</button>'
        if path.startswith("/destino"):
            return "<title>Destino</title><h1>Otro origen</h1><p id=o>destino</p>"
        src = inner_url if path.startswith("/cross") else "/inner"
        return ("<!doctype html><meta charset=utf-8><title>Exterior</title><h1>Fuera</h1>"
                f'<a href="http://127.0.0.1:{inner.server_port}/destino">Ir a otro origen</a>'
                f'<iframe name=marco title="Marco chat" src="{src}" '
                'style="width:900px;height:520px;border:2px solid #333"></iframe>')

    outer_srv = _server(outer)
    env = {**os.environ, "HOME": str(home), "ISYCODE_IDE_HOME": str(home / "ide"),
           "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(IDE),
           "QTWEBENGINE_DISABLE_SANDBOX": "1", "LIBGL_ALWAYS_SOFTWARE": "1",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", "NO_PROXY": "127.0.0.1"}
    try:
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, f"http://127.0.0.1:{outer_srv.server_port}/cross",
             inner_url, str(home)],
            env=env, cwd=IDE, capture_output=True, text=True, timeout=180)
    finally:
        inner.shutdown(); outer_srv.shutdown()
    line = next((x for x in done.stdout.splitlines() if x.startswith("RESULTADO")), "")
    assert line, f"el panel se cerro (codigo {done.returncode}): {done.stderr[-1200:]}"
    return json.loads(line[len("RESULTADO"):])["out"]


def test_refs_de_iframe_llevan_su_marco():
    assert parse_ref("f1e3@g2") == ("f1e3", 2)
    assert parse_ref("e3@g2") == ("e3", 2)
    assert frame_of_ref("f12e3@g1") == "f12" and local_ref("f12e3@g1") == "e3"
    text = reduce_snapshot(
        {"url": "https://fuera.example/", "title": "Fuera",
         "frames_detail": [{"frame": "f1", "origin": "https://dentro.example", "elements": 1}],
         "elements": [{"ref": "f1e1", "role": "tab", "name": "Chat",
                       "frame": "f1", "frame_origin": "https://dentro.example"}],
         "text": ""}, 4)
    assert "[f1e1@g4] tab" in text and "https://dentro.example" in text


def test_snapshot_ve_la_barra_dentro_del_iframe_cross_origin(run):
    snap, = run["snapshot"]
    assert "Pestana Alfa" in snap and "f1e" in snap and "iframe f1" in snap
    assert "Pestana Alfa" in run["snapshot same"][0]
    assert run["clic same"][1].startswith("tab real=true") and run["clic same"][2] == 1
    assert "Boton anidado" in snap  # iframe dentro del iframe tambien se lee
    assert run["clic anidado"][2] == 1 and '"ok": true' in run["clic anidado"][0]


@pytest.mark.parametrize("step,inside", [
    ("clic alfa", "tab real=true"), ("enter", "enter hola iframe"),
    ("elegir", "talla M"), ("fondo", "fondo interior")])
def test_actuar_dentro_del_iframe_con_raton_y_teclado(run, step, inside):
    assert run[step][1].startswith(inside)
    assert run[step][2] == 1  # sin Dar permisos, tarjeta por accion


def test_password_en_iframe_sigue_denegado(run):
    assert run["clave"][0] == "NO BROWSER_PASSWORD_DENIED" and run["clave"][2] == 0


def test_scroll_desplaza_el_iframe_bajo_el_centro(run):
    assert int(run["scroll interior"][0].split("|")[1]) > 0


def test_dar_permisos_libre_visible_y_sin_tarjetas(run):
    label, checked, free, grants = run["libre visible"]
    assert "AGENTE LIBRE" in label and checked and free and "AGENTE LIBRE" in grants
    assert run["libre clic"][1].startswith("tab beta real=true") and run["libre clic"][2] == 0
    assert run["libre escribir"][2] == 0
    assert run["libre captura"][2] == 0  # captura libre sin tarjeta; FlowSight igual
    assert run["captura panel"][0] > 0 and run["captura panel"][1] >= 1  # password del iframe enmascarado
    assert run["libre origen nuevo"][2] == 0
    assert "Otro origen" in run["libre leer destino"][0]


def test_libre_no_cruza_de_conversacion(run):
    assert run["otra clic"][2] == 1


def test_recibos_libre_hash_chain(run):
    (ok, count, _err), text = run["recibos"]
    assert ok and count > 5
    assert '"approval": "libre"' in text and "origen nuevo" in text


def test_revocar_takeover_detener_apagan_libre(run):
    assert run["permiso tardio"] is False
    assert run["tras revocar"][:2] == [False, False]
    assert run["tras revocar"][2].startswith("NO ")
    assert run["clic con tarjeta otra vez"][2] == 1
    assert run["libre otra vez"] == [True]
    assert run["tras takeover"] == [False] and run["con takeover"][0].startswith("NO ")
    assert run["tras detener"] == [False] and run["detenido"][0].startswith("NO ")
    assert run["sin permiso"][0].startswith("NO ")
    assert run["expirado"] == [False]


class _FakeHost:
    available = True
    agent_snapshots = {}

    def __init__(self):
        self.free = True
        self.grants = {("c", "t1"): {"https://example.com"}}
        self.acted = []

    def state(self, conversation=""):
        return {"stopped": False, "active_tab": "t1", "tabs": [
            {"id": "t1", "url": "https://example.com/", "title": "X",
             "generation": 1, "control": "HUMANO", "takeover": False,
             "active": True, "grants": sorted(self.grants.get((conversation, "t1"), []))}]}

    def has_grant(self, c, t, o):
        return o in self.grants.get((c, t), set())

    def add_grant(self, c, t, o):
        self.grants.setdefault((c, t), set()).add(o)

    def has_free(self, c, t):
        return self.free and c == "c" and t == "t1"

    async def open(self, url, conversation, tab="", new=False):
        self.acted.append(("open", url, new))
        return {"tab": "t2" if new else tab, "url": url, "title": "Y"}

    async def act(self, *args, **kwargs):
        self.acted.append(("act", args))
        return {"url": "https://example.com/"}


def _gate(tmp_path, host, name, args, approve):
    import asyncio

    from core.browser_gate import execute_browser
    from core.runtime.base import ExecutionResult

    class Service:
        browser_host, conversation, workspace = host, "c", tmp_path

        def _deny(self, code, message, **_):
            return ExecutionResult(False, stderr=message, error_code=code)

    return asyncio.run(execute_browser(Service(), name, args, "x", approve))


def test_libre_no_abre_pestana_nueva_sin_tarjeta(tmp_path):
    host = _FakeHost()
    cards = []

    async def approve(_p):
        cards.append(1)
        return True

    result = _gate(tmp_path, host, "isycode_browser_open",
                   {"url": "https://otro.example/", "nueva": True}, approve)
    assert result.success and cards == [1]  # la pestana nueva no nace libre


def test_revocar_durante_la_tarjeta_deniega_y_no_actua(tmp_path):
    host = _FakeHost()
    host.free = False
    host.agent_snapshots = {"c": {"t1": {"generation": 1, "origin": "https://example.com",
        "elements": {"f1e1": {"ref": "f1e1", "role": "tab", "name": "Chat",
                              "frame": "f1", "frame_origin": "https://dentro.example"}}}}}

    async def approve(_p):
        host.grants.clear()  # Danny revoca mientras la tarjeta espera
        return True

    result = _gate(tmp_path, host, "isycode_browser_click", {"ref": "f1e1@g1"}, approve)
    assert not result.success and host.acted == []


def test_revocar_mientras_carga_no_restituye_origen(tmp_path):
    class Revoked(_FakeHost):
        async def open(self, *args):
            self.free = False
            self.grants.clear()
            return await super().open(*args)

    host = Revoked()
    result = _gate(tmp_path, host, "isycode_browser_open",
                   {"url": "https://otro.example/", "pestana": "t1"}, None)
    assert result.error_code == "BROWSER_REVOKED"
    assert not host.grants
