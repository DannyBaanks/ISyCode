"""Subagentes de punta a punta: agente real, hijo real, servidor HTTP local y ningún runner simulado.

Las pruebas de test_subagentes_ide.py cambian al hijo por una función de una línea, y por eso no
vieron que el hijo de verdad fallaba al arrancar ni que se quedaba colgado al acabar el turno.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.subagent_receipts import receipts_path, verify_chain
from ui.app import AppController
from ui.thread import AgentWorker

LAUNCH = ("subagentes", {"accion": "lanzar", "args": {"tarea": "di hola", "modo": "coder"}})
WRITE = ("editar", {"accion": "escribir", "args": {"path": "nuevo.txt", "content": "hola\n"}})


class FakeProvider:
    """Contesta como un proveedor compatible con OpenAI. `script(is_child, step)` decide qué."""

    def __init__(self, script):
        self.children = 0
        self.model_ids = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.model_ids.append(body["model"])
                messages = body["messages"]
                child = "SUBAGENTE acotado" in json.dumps(messages[0], ensure_ascii=False)
                outer.children += child
                wait, answer = script(child, sum(m["role"] == "tool" for m in messages))
                time.sleep(wait)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                delta = ({"content": answer} if isinstance(answer, str) else {"tool_calls": [{
                    "index": 0, "id": f"c{time.time_ns()}", "type": "function",
                    "function": {"name": answer[0], "arguments": json.dumps(answer[1])}}]})
                finish = "stop" if isinstance(answer, str) else "tool_calls"
                for d, f in ((delta, None), ({}, finish)):
                    chunk = {"id": "x", "object": "chat.completion.chunk", "model": body["model"],
                             "choices": [{"index": 0, "delta": d, "finish_reason": f}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def start(qtbot, tmp_path):
    servers = []

    def _start(script, approve=lambda tool: True):
        provider = FakeProvider(script)
        servers.append(provider)
        folder = tmp_path / "proyecto"
        folder.mkdir()
        controller = AppController(folder)
        controller.add_provider("local", "openai-compatible", "demo-1", endpoint=provider.url, auth="none")
        controller.set_mode("coder")
        session = controller.conversations.create("prueba")
        worker = AgentWorker(controller, "hazlo", "local", "demo-1", session_id=session)
        asked = []

        def answer(call_id, tool, _args, _diff):
            asked.append(tool)
            worker.resolve_approval(call_id, approve(tool))
        worker.approval_requested.connect(answer)
        worker.start()
        return controller, worker, asked, provider
    yield _start
    for provider in servers:
        provider.server.shutdown()


def only_child(controller, qtbot, timeout=15000):
    qtbot.waitUntil(lambda: bool(controller.subagent_manager.list()), timeout=timeout)
    return controller.subagent_manager.get(controller.subagent_manager.list()[0]["id"])


def test_a_real_child_finishes_after_the_turn_that_launched_it(start, qtbot):
    controller, worker, asked, provider = start(
        lambda child, step: (1.5, "hola desde el hijo") if child else (0, LAUNCH if step == 0 else "lanzado"))
    record = only_child(controller, qtbot)
    qtbot.waitUntil(worker.isFinished, timeout=15000)
    assert record.status == "running"                       # el turno acabó y el hijo sigue
    qtbot.waitUntil(lambda: record.status != "running", timeout=15000)
    assert (record.status, record.error, record.result) == ("done", "", "hola desde el hijo")
    assert provider.children == 1 and asked == ["isycode_subagent_launch"]
    assert verify_chain(receipts_path(controller.working_dir))[0]


def test_the_child_asks_through_the_parent_while_the_turn_lives(start, qtbot):
    controller, worker, asked, _provider = start(
        lambda child, step: ((0, WRITE) if step == 0 else (0, "escrito")) if child
        else ((0, LAUNCH) if step == 0 else (3, "espero")))
    record = only_child(controller, qtbot)
    qtbot.waitUntil(lambda: record.status not in {"queued", "running"}, timeout=15000)
    assert record.status == "done", record.error
    assert len(asked) == 2 and asked[0] == "isycode_subagent_launch"
    assert (controller.working_dir / "nuevo.txt").read_text() == "hola\n"
    qtbot.waitUntil(worker.isFinished, timeout=15000)


def test_without_a_parent_turn_the_child_is_denied_and_still_ends(start, qtbot):
    controller, worker, asked, _provider = start(
        lambda child, step: ((1.5, WRITE) if step == 0 else (0, "no pude escribir")) if child
        else (0, LAUNCH if step == 0 else "lanzado"))
    record = only_child(controller, qtbot)
    qtbot.waitUntil(worker.isFinished, timeout=15000)
    qtbot.waitUntil(lambda: record.status not in {"queued", "running"}, timeout=15000)
    assert (record.status, record.result) == ("done", "no pude escribir")
    assert asked == ["isycode_subagent_launch"] and not (controller.working_dir / "nuevo.txt").exists()


def test_stopping_the_turn_stops_its_children(start, qtbot):
    controller, worker, _asked, _provider = start(
        lambda child, step: (4, "tarde") if child else ((0, LAUNCH) if step == 0 else (4, "tarde")))
    record = only_child(controller, qtbot)
    qtbot.waitUntil(lambda: record.status == "running", timeout=15000)
    worker.cancel()
    qtbot.waitUntil(lambda: record.status == "cancelled", timeout=15000)
    qtbot.waitUntil(worker.isFinished, timeout=15000)


def test_the_panel_launches_a_real_child(start, qtbot):
    from ui.panels.subagentes import SubagentesPanel
    controller, worker, _asked, _provider = start(lambda child, step: (0, "hola" if child else "nada que hacer"))
    qtbot.waitUntil(worker.isFinished, timeout=15000)
    panel = SubagentesPanel(controller)
    qtbot.addWidget(panel)
    panel.task_input.setPlainText("di hola")
    record = panel.launch_manual()
    qtbot.waitUntil(lambda: record.status not in {"queued", "running"}, timeout=15000)
    assert (record.status, record.error, record.result) == ("done", "", "hola")
