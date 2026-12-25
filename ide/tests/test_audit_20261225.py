"""Auditoría del 25 dic 2026: lo que falló al juntar los PR 196 a 210."""
import asyncio, json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import ui.main_window as mw
from core import isycompact
from core.conversations import ConversationService, ConversationStore
from core.processes import redact
from tests.test_turnos_paralelos import FakeWorker, make_window, qapp, system_texts  # noqa: F401
from ui.tool_details import highlighted_lines, side_by_side_html

DIFF = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"


@pytest.fixture
def two(qapp, monkeypatch, tmp_path):  # noqa: F811
    first, second = tmp_path / "A", tmp_path / "B"
    first.mkdir(); second.mkdir()
    window = make_window(qapp, monkeypatch, first)
    window._start_agent("turno en A")
    yield window, first, second, FakeWorker.instances[-1], window._session_id
    window.close()


def ask(worker, identifier="uno"):
    worker.approval_requested.emit(identifier, "write", {"path": "a.py"}, DIFF)


def test_a_waiting_approval_survives_leaving_and_coming_back(two):
    window, first, second, worker, session = two
    ask(worker)
    window._switch_workspace(str(second))
    assert window.chat.active_approval_card() is not None  # still visible, with its origin
    window._resume_session(session, str(first))
    window.chat.active_approval_card().approve_button.click()
    assert worker.resolved == [("uno", True)]
    window._resume_session(session, str(first))
    assert window.chat.active_approval_card() is None  # answered once, not asked again


def test_another_turn_ending_does_not_kill_a_waiting_approval(two):
    window, first, second, worker, _session = two
    window._switch_workspace(str(second))
    window._start_agent("turno en B")
    other = FakeWorker.instances[-1]
    ask(worker)
    card = window.chat.active_approval_card()
    other.finish()
    assert card.approve_button.isEnabled()
    card.approve_button.click()
    assert worker.resolved == [("uno", True)]


def test_the_card_of_a_turn_that_ended_behind_expires(two):
    window, _first, second, worker, _session = two
    window._switch_workspace(str(second))
    ask(worker)
    card = window.chat.active_approval_card()
    worker.finish()
    assert not card.approve_button.isEnabled()


def test_clearing_the_chat_keeps_the_question(two):
    window, *_rest, worker, _session = two
    ask(worker)
    window._clear_chat()
    assert window.chat.active_approval_card() is not None


def test_the_permission_switch_belongs_to_the_visible_conversation(two):
    window, first, _second, worker, session = two
    worker.approval_mode = "auto"
    assert not window.permissions.isEnabled()
    window._new_session()
    assert window.permissions.isEnabled() and window._permissions == "normal"
    window._resume_session(session, str(first))
    assert not window.permissions.isEnabled() and window._permissions == "auto"
    window._new_session()
    worker.finish()
    assert window.permissions.isEnabled()


def test_a_late_goodbye_does_not_drop_the_next_turn(two):
    window, first, _second, worker, session = two
    worker._running = False
    window._start_agent("otro turno")
    following = FakeWorker.instances[-1]
    worker.finished.emit()
    assert window._running_worker(first, session) is following


def test_the_meter_goes_on_when_coming_back_to_a_running_turn(two):
    window, first, second, worker, session = two
    window._switch_workspace(str(second))
    window._resume_session(session, str(first))
    worker.traffic.emit(400)
    assert window.context_meter.speed()[0]


def test_a_removed_folder_leaves_the_sidebar(two, monkeypatch):
    window, first, second, worker, _session = two
    monkeypatch.setattr(mw.QMessageBox, "question",
                        staticmethod(lambda *a, **k: mw.QMessageBox.StandardButton.Yes))
    window._switch_workspace(str(second))
    shown = lambda: [group["folder"] for group in window._conversation_groups()]  # noqa: E731
    window._remove_folder_from_sidebar(str(first))
    assert str(first.resolve()) in shown()  # its turn is running: refused, and said
    assert any("turno corriendo en esa carpeta" in text for text in system_texts(window))
    worker.finish()
    window._remove_folder_from_sidebar(str(first))
    assert str(first.resolve()) not in shown() and first.is_dir()


def test_retry_sends_the_real_message_when_the_failed_turn_saved_nothing(two):
    window, *_rest, worker, _session = two
    worker.finish()
    window._retry_last_prompt("arregla el login", resume=True)
    assert FakeWorker.instances[-1].prompt == "arregla el login"


def test_deleting_a_conversation_takes_its_text_copies(tmp_path):
    store = ConversationStore(tmp_path)
    mine, other = store.create(), store.create()
    folder = store.path.parent / "isycompact"
    kept = isycompact.write_full_text(folder, other, "de otra")
    gone = [isycompact.write_full_text(folder, mine, "secreto"), isycompact.write_full_text(folder, mine, "tras compactar")]
    store.delete(mine)
    assert kept.exists() and not any(path.exists() for path in gone)


def test_a_failure_is_written_once(tmp_path):
    class Broken:
        session_id = ""
        ctx = type("C", (), {"provider_config": type("P", (), {"name": "p", "model": "m", "provider_type": "openai"})(),
                             "history": []})()
        tool_execution = type("T", (), {"on_event": None})()
        messages, on_reasoning, on_usage = [], None, None

        async def run(self, _prompt):
            raise RuntimeError("se cayó")
            yield

    store = ConversationStore(tmp_path)
    agent = Broken()
    agent.session_id = store.create()

    async def go():
        async for _ in ConversationService(store).run_agent(agent, "hola"):
            pass

    with pytest.raises(RuntimeError) as caught:
        asyncio.run(go())
    assert caught.value.isycode_recorded
    assert [event["kind"] for event in store.events(agent.session_id)].count("agent_failed") == 1


def test_the_model_can_open_the_text_its_checkpoint_cites(tmp_path):
    from core.policy import PolicyEngine
    from core.runtime import RuntimeRegistry
    from core.runtime.base import ToolCall
    from core.tool_execution import ToolExecutionService
    store = ConversationStore(tmp_path)
    mine, other = store.create(), store.create()
    folder = store.path.parent / "isycompact"
    text = isycompact.write_full_text(folder, mine, "uno\nel puerto es 8815\n")
    foreign = isycompact.write_full_text(folder, other, "de otra plática")
    tools = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    call = lambda name, **args: asyncio.run(tools.execute(ToolCall(name, args, "c")))  # noqa: E731
    assert call("read", path=str(text)).error_code == "HOST_STATE_PROTECTED"  # nobody's turn
    tools.conversation = mine
    assert "8815" in call("read", path=str(text)).stdout
    assert call("grep", pattern="PUERTO", path=str(text)).stdout == "2: el puerto es 8815"
    for closed in (str(foreign), str(store.path), str(folder / ".." / "conversations.sqlite3")):
        assert not call("read", path=closed).success
    assert not call("write", path=str(text), content="x").success
    hint = isycompact.point_to_tools([{"role": "user", "content":
        f'<conversation-checkpoint> busca lo que falte con `zigrep -n "texto" "{text}"`.'}])[0]["content"]
    assert "zigrep" not in hint and 'leer(accion="archivo"' in hint and str(text) in hint


def test_code_that_starts_with_a_blank_line_keeps_its_lines():
    import html, re
    plain = [html.unescape(re.sub("<[^>]+>", "", line)) for line in highlighted_lines("\n\nimport os\nx = 1\n", "a.py")]
    assert plain == ["", "", "import os", "x = 1"]
    assert ">10</td>" in side_by_side_html("\nimport os\n", "\nimport sys\n", 10, filename="a.py")


@pytest.mark.parametrize("text", ["Authorization: Bearer abcDEF123456789", '{"api_key": "abcDEF123456789"}',
                                  "X-API-Key: abcDEF123456789", "PASSWORD='abcDEF123456789 con espacio'"])
def test_the_process_log_hides_the_secret_and_not_only_its_label(text):
    assert "abcDEF" not in redact(text) and "espacio" not in redact(text)


def test_a_staged_deletion_is_pending(tmp_path):
    import subprocess
    from core.github_local import local_state
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)
    git("init", "-q"); (tmp_path / "a.txt").write_text("a"); git("add", ".")
    git("-c", "user.name=x", "-c", "user.email=x@example.com", "commit", "-qm", "x"); git("rm", "-q", "a.txt")
    assert asyncio.run(local_state(str(tmp_path))).pending == 1


# --- two real turns at once, against a local server that streams ------------------------------------------
class _Server(BaseHTTPRequestHandler):
    seen, lock = {"now": 0, "most": 0}, threading.Lock()

    def log_message(self, *_args):
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        said = json.dumps(body["messages"], ensure_ascii=False)
        who = "ALFA" if "soy ALFA" in said else "BETA"
        with self.lock:
            self.seen["now"] += 1
            self.seen["most"] = max(self.seen["most"], self.seen["now"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for index in range(12):
            self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": f"{who}{index} "}}]}) + "\n\n").encode())
            self.wfile.flush()
            time.sleep(0.08)
        tail = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 100, "completion_tokens": 12}}
        self.wfile.write(("data: " + json.dumps(tail) + "\n\ndata: [DONE]\n\n").encode())
        with self.lock:
            self.seen["now"] -= 1


def test_two_real_turns_at_once_do_not_mix(qapp, qtbot, monkeypatch, tmp_path):  # noqa: F811
    from core.agent.providers import ProviderConfig
    from ui.app import AppController
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    folders = [tmp_path / "A", tmp_path / "B"]
    for folder in folders:
        folder.mkdir()
    real = mw.AgentWorker
    window = make_window(qapp, monkeypatch, folders[0])
    monkeypatch.setattr(mw, "AgentWorker", real)
    config = ProviderConfig(name="mock", provider_type="openai-compatible", model="mock-model", auth="none",
                            endpoint=f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(window.controller.provider_registry, "get_config", lambda *_a, **_k: config)
    threads = set()
    chunk = window._on_chunk
    monkeypatch.setattr(window, "_on_chunk", lambda text: (threads.add(threading.get_ident()), chunk(text)))
    try:
        window._start_agent("soy ALFA")
        first, first_id = window._worker, window._session_id
        qtbot.waitUntil(lambda: bool(threads), timeout=8000)
        window._switch_workspace(str(folders[1]))
        window._start_agent("soy BETA")
        second, second_id = window._worker, window._session_id
        qtbot.waitUntil(lambda: not first.isRunning() and not second.isRunning(), timeout=15000)
        qtbot.waitUntil(lambda: not window._workers, timeout=3000)
        assert _Server.seen["most"] == 2
        assert threads == {threading.get_ident()}  # widgets are only touched from the window's thread
        for folder, session, own, other in ((folders[0], first_id, "ALFA", "BETA"), (folders[1], second_id, "BETA", "ALFA")):
            store = ConversationStore(folder)
            answer = store.transcript(session)[-1]["content"]
            assert f"{own}11" in answer and other not in answer
            assert store.turn_status(session) == "completed"
        assert window.context_meter.book.conversation.total == 112
        window._resume_session(first_id, str(folders[0]))  # it answered while nobody was looking
        assert window.context_meter.book.conversation.total == 112
    finally:
        window.close()
        server.shutdown()


def test_the_process_monitor_does_not_work_while_nobody_looks(qtbot):
    from core.processes import REGISTRY
    from ui.panels.processes import ProcessesPanel, _Card
    REGISTRY.clear_finished()
    record = REGISTRY.begin("Git", "git status", repo="/tmp/faro")
    REGISTRY.finish(record, "done", 0)
    panel = ProcessesPanel()
    qtbot.addWidget(panel)
    assert not panel._timer.isActive()
    panel.show()
    assert panel._timer.isActive()
    styled, plain_set = [], _Card.setStyleSheet
    card = panel._cards[record.id]
    card.setStyleSheet = lambda sheet: (styled.append(sheet), plain_set(card, sheet))
    panel.refresh()
    assert not styled  # a finished process is not painted again
    REGISTRY.update(record, state="failed")
    panel.refresh()
    assert len(styled) == 1
    panel.hide()
    assert not panel._timer.isActive()
    REGISTRY.clear_finished()


def test_the_checkpoint_names_tools_of_the_ide_in_both_wordings():
    from core.isycompact import point_to_tools
    for before in ("busca lo que falte con", "L123 es su línea 123: lee desde ahí, o busca lo que falte con"):
        text = f'<conversation-checkpoint>\n- {before} `zigrep -n "texto" "/x/s.txt"`.\n</conversation-checkpoint>'
        out = point_to_tools([{"role": "user", "content": text}])[0]["content"]
        assert "zigrep" not in out and "desde ahí" not in out and '"path": "/x/s.txt"' in out
