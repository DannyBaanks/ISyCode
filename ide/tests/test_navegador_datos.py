"""Lo que el agente recibe de una página, con el motor real, una página real y el panel sin mostrar."""
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from core.browser_snapshot import reduce_snapshot

pytest.importorskip("PySide6.QtWebEngineWidgets")

IDE = Path(__file__).resolve().parents[1]
CARD, CODE = "4111 1111 1111 1111", "778899"
SCRIPT = textwrap.dedent('''
    import asyncio, base64, json, os, sys, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from ui.app import AppController
    from ui.main_window import MainWindow

    PAGE = """<title>Pago</title><body style='background:#ff8800'><main><h1>Pagar</h1>
      <label>Nombre <input name=nombre value='Ana'></label>
      <input autocomplete='cc-number' value='4111 1111 1111 1111'>
      <label>Numero de tarjeta <input id=campo7 value='4111111111111111'></label>
      <input name=cvv2 value='737'>
      <label>Codigo de verificacion <input id=x9 value='778899'></label>
      <input type=password value='hunter2'>
      <input name=pinCode value='4455'>
      <label>Buscar producto <input name=q value='zapatos'></label>
      <p>Tarjeta guardada 4111-1111-1111-1111, pedido 1234567890123.</p>
      <p>Saldo <span data-sensitive>9,876.54 MXN</span></p>
      <a href='http://localhost:%d/otro'>Ir a otro sitio</a></main></body>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            self.wfile.write((PAGE % self.server.server_port).encode())
        def log_message(self, *a): pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    app = QApplication([])
    window = MainWindow(AppController(Path(sys.argv[1])))
    window.resize(1200, 760)
    window.show()                       # the browser panel is never opened
    panel = window.navegador_panel
    window.panel_bar._side_quiet = True  # as when the person closed the right panel
    from core.policy import PolicyEngine
    from core.runtime.base import ToolCall
    from core.runtime import RuntimeRegistry
    from core.tool_execution import ToolExecutionService
    url = f"http://127.0.0.1:{server.server_port}/"

    def service():
        made = ToolExecutionService(Path(sys.argv[1]), PolicyEngine(), RuntimeRegistry(Path(sys.argv[1])))
        made.browser_enabled, made.browser_host, made.conversation = True, panel, "c1"
        return made

    async def yes(_call): return True
    out = {}
    async def talk():
        first = service()
        async def use(one, action, **args):
            return await one.execute(ToolCall("isycode_browser_" + action, args, "x"), mode="coder", approve=yes)
        out["open"] = (await use(first, "open", url=url)).success
        read = await use(first, "read"); out["read"] = read.stdout
        shot = await use(first, "screenshot"); out["shot_ok"], out["shot_err"] = shot.success, shot.stderr
        if shot.success:
            image = QImage.fromData(base64.b64decode(shot.images[0]["data"]))
            out["color"] = image.pixelColor(image.width() - 40, image.height() - 40).name()
            out["size"] = [image.width(), image.height()]
        ref = next(line for line in read.stdout.splitlines() if "Ir a otro" in line)[1:].split("]")[0]
        second = service()              # the next turn of the same conversation
        click = await use(second, "click", ref=ref); out["click_ok"], out["click"] = click.success, click.stdout + click.stderr
    thread = threading.Thread(target=lambda: asyncio.run(talk()), daemon=True)
    QTimer.singleShot(300, thread.start)
    loop = QEventLoop()
    timer = QTimer(); timer.setInterval(100)
    timer.timeout.connect(lambda: loop.quit() if thread.ident and not thread.is_alive() else None); timer.start()
    QTimer.singleShot(60000, loop.quit)
    loop.exec()
    out["tab_back"] = panel.tabs_widget.count() == len(panel._tabs)
    print("SALIDA" + json.dumps(out), flush=True)
    os._exit(0)
''')


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    base = tmp_path_factory.mktemp("navegador")
    folder = base / "proyecto"
    folder.mkdir()
    # Para inspeccionar píxeles se solicita explícitamente la ruta PNG.
    env = {**os.environ, "ISYCODE_BROWSER_CAPTURE_VIA": "provider", "HOME": str(base), "ISYCODE_IDE_HOME": str(base / "ide"), "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(IDE), "QTWEBENGINE_DISABLE_SANDBOX": "1", "LIBGL_ALWAYS_SOFTWARE": "1",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", "NO_PROXY": "127.0.0.1,localhost"}
    run = subprocess.run([sys.executable, "-c", SCRIPT, str(folder)], env=env, cwd=IDE, capture_output=True,
                         text=True, timeout=90)
    line = next((x for x in run.stdout.splitlines() if x.startswith("SALIDA")), None)
    assert line, run.stdout[-2000:] + run.stderr[-2000:]
    return json.loads(line[6:])


def test_private_fields_never_reach_the_model(seen):
    assert seen["open"]
    # El puerto efímero puede contener el CVV de prueba (por ejemplo, 39737).
    text = re.sub(r"(http://(?:127\.0\.0\.1|localhost):)\d+/", r"\1PORT/", seen["read"])
    for secret in (CARD, CARD.replace(" ", ""), CARD.replace(" ", "-"), CODE, "737", "hunter2", "4455", "9,876.54"):
        assert secret not in text, secret
    # What is not private is still useful.
    for plain in ("Ana", "zapatos", "Pagar", "1234567890123", "Saldo ***"):
        assert plain in text, plain


def test_the_picture_is_the_page_even_if_the_panel_was_never_opened(seen):
    assert seen["shot_ok"], seen.get("shot_err")
    assert seen["color"] == "#ff8800" and seen["size"][0] >= 1000
    assert seen["tab_back"]


def test_the_next_turn_can_use_what_was_read_and_hears_about_a_blocked_link(seen):
    assert seen["click_ok"], seen["click"]
    assert "lo detuvo" in seen["click"] and "http://localhost" in seen["click"]
    assert "Sin navegación" not in seen["click"]


def test_only_real_card_numbers_are_hidden():
    text = reduce_snapshot({"url": "http://x.test/", "text": "folio 1234567890123456 y 4111111111111111"}, 1)
    assert "1234567890123456" in text and "4111111111111111" not in text
