"""El agente maneja el navegador con mouse y teclado de verdad, en la vista que la persona mira.

Corre el panel, el permiso por pestaña y el motor reales en un proceso aparte, contra una página local.
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core.browser_actions import parse_keys

IDE = Path(__file__).resolve().parents[1]
PAGE = """<!doctype html><meta charset=utf-8><title>Prueba</title>
<input id=q aria-label=Producto><button onclick="o.textContent='real='+event.isTrusted+' '+q.value" ondblclick="o.textContent='doble'">Buscar</button><p id=o>nada</p>
<select aria-label=Talla onchange="o.textContent='talla '+this.value"><option>CH<option>M</select>
<div draggable=true role=button aria-label=Caja ondragstart="event.dataTransfer.setData('text','x')">caja</div>
<div role=button aria-label=Zona ondragover="event.preventDefault()" ondrop="event.preventDefault();o.textContent='soltado '+event.dataTransfer.getData('text')">zona</div>
<input aria-label=Buscador onkeydown="if(event.key==='Enter')o.textContent='enter '+event.isTrusted+' '+this.value">
<input type=password aria-label=Clave>
<button onclick="setTimeout(()=>o.textContent='llegó tarde',600)">Tardar</button>
<button onclick="tapa.style.display='block'">Abrir aviso</button>
<div id=tapa style="position:fixed;inset:0;background:#0008;display:none"><button onclick="tapa.style.display='none'">Cerrar aviso</button></div>
<div id=turnos></div><script>let orden=['9:00','12:15','16:45'];function pinta(){orden.push(orden.shift());turnos.innerHTML=orden.map(h=>`<button onclick="o.textContent='turno ${h}'">Apartar ${h}</button>`).join('')+'<button>Repetido</button><button>Repetido</button>'}pinta();setInterval(pinta,300)</script>
<div style="height:1500px"></div><button onclick="o.textContent='fondo'">Fondo</button>"""
SCRIPT = '''
import asyncio, json, os, re, sys, threading
from pathlib import Path
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from ui.theme import apply_theme
from ui.panels.navegador import NavegadorPanel
from core.browser_gate import execute_browser
from core.runtime.base import ExecutionResult
app = QApplication([]); apply_theme(app)
panel = NavegadorPanel(); panel.resize(520, 680); panel.show()
seen, cards, out = [], [], {}
panel.agent_activity.connect(seen.append)
class Service:
    browser_host, conversation, workspace = panel, "c", Path(sys.argv[2])
    def _deny(self, code, message, **_):
        return ExecutionResult(False, stderr=message, error_code=code)
async def approve(proposal):
    cards.append(1); return True
loop = asyncio.new_event_loop(); threading.Thread(target=loop.run_forever, daemon=True).start()
def go(name, **args):
    future = asyncio.run_coroutine_threadsafe(execute_browser(Service(), "isycode_browser_" + name, args, "x", approve), loop)
    wait, tick = QEventLoop(), QTimer()
    tick.timeout.connect(lambda: future.done() and wait.quit()); tick.start(20); wait.exec()
    result = future.result()
    return result.stdout if result.success else "NO " + str(result.error_code)
def page():
    box = []; panel._tabs["t1"]["view"].page().runJavaScript("document.getElementById('o').textContent", box.append)
    while not box: app.processEvents()
    return box[0]
def refs():
    return {m[2]: m[1] for m in re.finditer(r'\\[(e\\d+@g\\d+)\\] \\S+ "([^"]*)"', go("read"))}
def step(label, name, **args):
    before = len(cards); result = go(name, **args)
    out[label] = [result if result.startswith("NO ") else "si", page(), len(cards) - before]
go("open", url=sys.argv[1]); r = refs()
step("escribir", "type", ref=r["Producto"], texto="tenis Ñandú 27")
step("clic", "click", ref=r["Buscar"])
step("elegir", "select", ref=r["Talla"], opcion="m")
for turn in range(2):       # dos clics con calma en el mismo sitio no son un doble clic
    pause = QEventLoop(); QTimer.singleShot(700, pause.quit); pause.exec()
    step("otro clic %d" % turn, "click", ref=r["Buscar"])
pause = QEventLoop(); QTimer.singleShot(700, pause.quit); pause.exec()
step("doble", "click", ref=r["Buscar"], doble=True)
step("elegir mal", "select", ref=r["Talla"], opcion="XXL")
step("arrastrar", "drag", ref=r["Caja"], hasta=r["Zona"])
step("clave", "type", ref=r["Clave"], texto="x")
step("buscador", "type", ref=r["Buscador"], texto="gorra")
step("enter", "keys", teclas="Enter")
step("pegar", "keys", teclas="Ctrl+V")
step("tardar", "click", ref=r["Tardar"])
step("esperar", "wait", texto="llegó tarde")
step("esperar en vano", "wait", texto="nunca", segundos=1)
step("repintado", "click", ref=r["Apartar 12:15"])
step("dos iguales", "click", ref=r["Repetido"])
step("aviso", "click", ref=r["Abrir aviso"])
step("tapado", "click", ref=r["Buscar"])
step("cerrar", "click", ref=refs()["Cerrar aviso"])
step("bajar", "scroll", direccion="fin")
step("fondo", "click", ref=refs()["Fondo"])
go("open", url=sys.argv[1] + "larga")
out["inicio largo"] = [go("read")]
before = len(cards)
go("scroll", direccion="fin")
out["fin largo"] = [go("read"), len(cards) - before]
out["no existe"] = [go("open", url=sys.argv[1] + "nada-404"), "", 0]
out["leer 404"] = [go("read"), "", 0]
go("open", url=sys.argv[1])
panel._toggle_takeover(); step("con mi control", "scroll", direccion="abajo"); panel._toggle_takeover()
panel._toggle_stop(); step("detenido", "scroll", direccion="abajo"); panel._toggle_stop()
step("sin permiso", "scroll", direccion="abajo")
print("RESULTADO" + json.dumps({"out": out, "seen": seen}), flush=True)
os._exit(0)
'''


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        missing = "404" in self.path
        body = ("<title>Uy</title><h1>Esa página no existe</h1><p id=o></p>" if missing else PAGE).encode()
        if self.path == "/larga":
            body = ("<main><p>Inicio del listado</p>" +
                    '<p><a href="/ficha">Otra ficha con un nombre largo</a></p>' * 260 +
                    '<p data-sensitive>Privado456</p><p>Precio final 23.21</p></main>').encode()
        self.send_response(404 if missing else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    home = tmp_path_factory.mktemp("casa")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**os.environ, "HOME": str(home), "ISYCODE_IDE_HOME": str(home / "ide"), "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(IDE), "QTWEBENGINE_DISABLE_SANDBOX": "1", "LIBGL_ALWAYS_SOFTWARE": "1",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", "NO_PROXY": "127.0.0.1"}
    try:
        done = subprocess.run([sys.executable, "-c", SCRIPT, f"http://127.0.0.1:{server.server_port}/", str(home)],
                              env=env, cwd=IDE, capture_output=True, text=True, timeout=120)
    finally:
        server.shutdown()
    line = next((x for x in done.stdout.splitlines() if x.startswith("RESULTADO")), "")
    assert line, f"el panel se cerró (código {done.returncode}): {done.stderr[-800:]}"
    return json.loads(line[len("RESULTADO"):])


@pytest.mark.parametrize("step,page", [
    ("clic", "real=true tenis Ñandú 27"), ("doble", "doble"), ("elegir", "talla M"), ("arrastrar", "soltado x"),
    ("enter", "enter true gorra"), ("esperar", "llegó tarde"), ("fondo", "fondo")])
def test_what_the_page_receives(run, step, page):
    assert run["out"][step][:2] == ["si", page]


@pytest.mark.parametrize("step,code", [
    ("clave", "BROWSER_PASSWORD_DENIED"), ("elegir mal", "BROWSER_NO_OPTION"), ("tapado", "BROWSER_COVERED")])
def test_what_it_refuses(run, step, code):
    assert run["out"][step][0] == f"NO {code}"


@pytest.mark.parametrize("step", ["pegar", "con mi control", "detenido", "sin permiso"])
def test_the_person_stays_in_charge(run, step):
    assert run["out"][step][0].startswith("NO ")


@pytest.mark.parametrize("step", ["escribir", "clic", "doble", "elegir", "arrastrar", "enter"])
def test_each_act_on_the_page_asks_with_a_card(run, step):
    assert run["out"][step][2] == 1


@pytest.mark.parametrize("step", ["bajar", "esperar"])
def test_looking_around_asks_nothing_more(run, step):
    assert run["out"][step][2] == 0


def test_a_button_painted_again_is_found_by_its_name(run):
    assert run["out"]["repintado"][:2] == ["si", "turno 12:15"]


def test_it_does_not_guess_between_two_equal_buttons(run):
    assert run["out"]["dos iguales"][0] == "NO BROWSER_REF_STALE"


def test_a_page_that_does_not_exist_says_so_and_can_be_read(run):
    assert '"http": 404' in run["out"]["no existe"][0]
    assert "Esa página no existe" in run["out"]["leer 404"][0]


def test_reading_after_scrolling_reaches_the_last_price_even_when_links_fill_the_budget(run):
    start, = run["out"]["inicio largo"]
    end, extra_cards = run["out"]["fin largo"]
    assert "Inicio del listado" in start and "Precio final" not in start
    assert "Precio final 23.21" in end and "Privado456" not in end
    assert end.endswith("[/CONTENIDO DE PÁGINA NO CONFIABLE]") and len(end) <= 11020
    assert extra_cards == 0


def test_two_calm_clicks_are_not_a_double_click(run):
    assert run["out"]["otro clic 1"][1].startswith("real=true")


def test_the_person_reads_what_it_is_doing(run):
    assert "Clic en «Buscar»" in run["seen"] and "Escribe en «Producto»" in run["seen"]


@pytest.mark.parametrize("keys", ["Ctrl+V", "Ctrl+C", "a", "Alt+F4", "", "Tab " * 21])
def test_keys_outside_the_list_are_refused(keys):
    assert parse_keys(keys) is None
