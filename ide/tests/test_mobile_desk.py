"""The phone and the real window at once: real HTTP, real turns, real approval cards, a scripted model."""
import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path

import pytest

from core.agent.providers import ProviderConfig
from core.conversations import ConversationStore
from core.mobile_api import MobileApi, chat_id, folder_id
from core.mobile_link import MobileLink
from core.mobile_tailscale import Tailnet, TailscaleError
from tests.test_mobile_link import OWNER, Phone, pair
from ui.app import AppController
from ui.main_window import MainWindow


class _Model(BaseHTTPRequestHandler):
    """Writes hola.txt when it is asked to, and otherwise says who it is talking to, slowly."""

    def log_message(self, *_arguments):
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        said = [m["content"] for m in body["messages"] if m["role"] == "user"][-1]
        said = said if isinstance(said, str) else json.dumps(said)
        answered = body["messages"][-1]["role"] == "tool"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def chunk(delta, finish=None):
            row = {"id": "x", "object": "chat.completion.chunk", "model": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(f"data: {json.dumps(row)}\n\n".encode())
            self.wfile.flush()
        if ("escribe" in said or said == "pide una prueba") and not answered:
            if said == "pide una prueba":
                name, arguments = "terminal", {"accion": "pedir", "args": {"comando": "sh -c 'exit 7'", "motivo": "Prueba de aviso"}}
            else:
                name, arguments = ("bash", {"command": "echo hola"}) if "bash" in said else ("write", {"path": "hola.txt", "content": "hola\n"})
            chunk({"tool_calls": [{"index": 0, "id": f"c{time.time_ns()}", "type": "function",
                                   "function": {"name": name, "arguments": json.dumps(arguments)}}]})
            chunk({}, "tool_calls")
        else:
            for word in ("Oí: ", said[:40], " fin"):
                chunk({"content": word})
                time.sleep(0.15 if "lento" not in said else 1)
            chunk({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def desk(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("ui.panels.navegador.WEBENGINE_AVAILABLE", False)
    one, two = tmp_path / "uno", tmp_path / "dos"
    one.mkdir()
    two.mkdir()
    controller = AppController(one)
    controller.set_mode("coder")
    session = controller.conversations.create(title="En la PC")
    window = MainWindow(controller)
    qtbot.addWidget(window)
    window._known_folders.append(str(two))
    for combo, name in ((window.provider_combo, "mock"), (window.model_combo, "mock-model")):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(name, name)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)
    window._provider_replacement_required = False
    window.show()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = ProviderConfig(name="mock", provider_type="openai-compatible", model="mock-model", auth="none",
                            endpoint=f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(controller.provider_registry, "get_config", lambda *_a, **_k: config)
    link = window.mobile.link = MobileLink(MobileApi(window.mobile), owner=OWNER, devices=window.mobile.devices)
    link.paired = lambda _device: window.mobile.changed.emit()
    link.start(port=0)
    pool = ThreadPoolExecutor(4)

    def ask(function, *arguments):
        """The phone asks from its own thread while the window goes on attending."""
        future = pool.submit(function, *arguments)
        qtbot.waitUntil(future.done, timeout=20000)
        return future.result()
    yield window, link, session, ask, one, two
    window.close()
    server.shutdown()
    pool.shutdown()


def until(ask, phone, path, good, seconds=45):
    """What an open screen of the phone does: wait for news and keep what arrived."""
    rev, blocks, order, limit, last = "", {}, [], time.monotonic() + seconds, {}
    while time.monotonic() < limit:
        answer = ask(phone.get, f"{path}?since={rev}&wait=2")
        rev = answer["rev"]
        if answer.get("same"):
            continue
        blocks.update({block["id"]: block for block in answer["blocks"]})
        order = answer["order"]
        answer["shown"] = [blocks[identifier] for identifier in order]
        if good(answer):
            return answer
        last = {key: answer[key] for key in ("status", "doing", "order")}
    raise AssertionError(f"no llegó a tiempo: {last}")


def test_a_message_from_the_phone_runs_in_the_open_conversation_without_touching_the_draft(desk):
    window, link, session, ask, one, _two = desk
    window.chat.input.setPlainText("lo que Daniel iba escribiendo")
    window.chat.attach_image_bytes(b"imagen", "foto.png")
    phone = pair(link)
    path = "chat/" + chat_id(one, session)
    ask(phone.post, path + "/send", {"text": "hola desde el cel"})
    writing = until(ask, phone, path, lambda a: any(b["kind"] == "text" for b in a["shown"]))
    answer = until(ask, phone, path, lambda a: a["status"] == "completed")
    assert answer["order"] == writing["order"]          # the answer does not jump when the turn ends
    assert [(b["kind"], b["text"]) for b in answer["shown"]] == [("user", "hola desde el cel"), ("text", "Oí: hola desde el cel fin")]
    assert window.chat.input.toPlainText() == "lo que Daniel iba escribiendo"
    assert [item["name"] for item in window.chat._pending_attachments] == ["foto.png"]
    assert [m["content"] for m in ConversationStore(one).transcript(session)] == ["hola desde el cel", "Oí: hola desde el cel fin"]


def test_a_new_conversation_in_another_folder_leaves_the_window_where_it_was(desk):
    window, link, session, ask, one, two = desk
    phone = pair(link)
    made = ask(phone.post, "chats", {"folder": folder_id(two), "text": "lento en la otra carpeta", "provider": "mock", "model": "mock-model"})
    answer = until(ask, phone, "chat/" + made["id"], lambda a: a["status"] == "running" and a["doing"])
    assert answer["shown"][0]["text"] == "lento en la otra carpeta"
    assert window._session_id == session and window.controller.working_dir == one
    home = ask(phone.get, "home")
    assert next(c for c in home["chats"] if c["id"] == made["id"])["status"] == "running"
    ask(phone.post, f"chat/{made['id']}/send", {"text": "y además esto"})      # it is working: it hears it in its next step
    until(ask, phone, "chat/" + made["id"], lambda a: [b["text"] for b in a["shown"] if b["kind"] == "queued"] == ["y además esto"])
    ask(phone.post, f"chat/{made['id']}/stop")
    until(ask, phone, "chat/" + made["id"], lambda a: a["status"] == "cancelled")
    assert ConversationStore(one).transcript(session) == []


PHOTO = b"\xff\xd8\xff" + b"del cel"


def test_a_photo_that_is_not_one_is_refused_and_leaves_no_empty_conversation(desk):
    _window, link, _session, ask, _one, two = desk
    phone = pair(link)
    sent = {"folder": folder_id(two), "text": "mira", "provider": "mock", "model": "mock-model",
            "files": [{"name": "playa.jpg", "data": base64.b64encode(b"no soy una foto").decode()}]}
    status, answer = ask(phone.call, "POST", "chats", sent)
    assert status == 422 and ".jpg" in answer["error"]
    assert ConversationStore(two).list() == []


def test_photos_of_the_phone_reach_the_agent_and_not_the_draft(desk):
    window, link, session, ask, one, two = desk
    window.chat.attach_image_bytes(b"de la PC", "foto.png")
    phone = pair(link)
    sent = {"text": "mira", "files": [{"name": "playa.jpg", "data": base64.b64encode(PHOTO).decode()}]}
    made = ask(phone.post, "chats", dict(sent, folder=folder_id(two), provider="mock", model="mock-model"))["id"]
    for path, folder in (("chat/" + chat_id(one, session), one), ("chat/" + made, two)):
        if folder == one:
            ask(phone.post, path + "/send", sent)
        answer = until(ask, phone, path, lambda a: a["status"] == "completed")
        assert answer["shown"][0]["files"] == ["playa.jpg"]
        kept = [event["payload"]["paths"] for event in ConversationStore(folder).events(path.partition(".")[2])
                if event["payload"]["type"] == "user_attachments"]
        assert len(kept) == 1 and len(kept[0]) == 1 and Path(kept[0][0]).read_bytes() == PHOTO
    assert [item["name"] for item in window.chat._pending_attachments] == ["foto.png"]


@pytest.mark.skipif(not Path("/bin/bash").exists(), reason="Requiere una terminal bash")
def test_phone_turn_opens_terminal_and_gets_the_result_after_the_worker_stops(desk, qtbot, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from core.terminal_watch import NOTICE_HEAD

    monkeypatch.setenv("SHELL", "/bin/bash")
    window, link, session, ask, one, _two = desk
    window.panel_bar.close_side(by_person=True)
    phone = pair(link, "chat", str(one), session)
    path = "chat/" + chat_id(one, session)
    ask(phone.post, path + "/send", {"text": "pide una prueba"})
    until(ask, phone, path, lambda a: a["status"] == "completed")
    qtbot.waitUntil(lambda: not window._workers, timeout=5000)
    terminal = window.terminal_panel
    assert window.panel_bar.side.current == "Terminal" and terminal.request_strip.isVisible()
    qtbot.waitUntil(lambda: bool(terminal._tracker and terminal._tracker.at_prompt), timeout=15000)
    terminal.request_strip.place_button.click()
    assert terminal.input.text() == "sh -c 'exit 7'"
    QTest.keyClick(terminal.input, Qt.Key.Key_Return)
    answer = until(ask, phone, path, lambda a: a["status"] == "completed" and
                   any(b.get("text", "").startswith("Oí: " + NOTICE_HEAD[:20]) for b in a["shown"]), seconds=20)
    notices = [b["text"] for b in answer["shown"] if b["kind"] == "user" and b["text"].startswith(NOTICE_HEAD)]
    assert len(notices) == 1 and "código de salida: 7" in notices[0]


def test_the_phone_answers_the_same_card_that_the_window_shows(desk, qtbot):
    window, link, session, ask, one, _two = desk
    phone = pair(link, "chat", str(one), session)
    path = "chat/" + chat_id(one, session)
    for approve in (False, True):
        ask(phone.post, path + "/send", {"text": "escribe el archivo"})
        question = until(ask, phone, path, lambda a: a["approvals"])["approvals"][0]
        assert question["title"] == "Editar hola.txt" and "+hola" in question["detail"]
        assert not (one / "hola.txt").exists()
        card = window._waiting_approvals[question["id"]][4]
        ask(phone.post, "approval/" + question["id"], {"approve": approve})
        assert card._decided and card.property("decision") == ("approved" if approve else "rejected")
        answer = until(ask, phone, path, lambda a: a["status"] == "completed")
        assert [b["state"] for b in answer["shown"] if b["kind"] == "tool"][-1] == ("ok" if approve else "error")
        qtbot.waitUntil(lambda: not window._workers, timeout=5000)
    assert (one / "hola.txt").read_text() == "hola\n"


def test_bash_is_allowed_once_and_never_for_the_conversation(desk, qtbot):
    window, link, session, ask, one, _two = desk
    window._set_permissions("auto")
    phone = pair(link)
    path = "chat/" + chat_id(one, session)

    def flow():
        """All of it from the phone's thread: meanwhile the window is inside the dialog that asks."""
        def now(function, *arguments):
            return function(*arguments)
        phone.post(path + "/send", {"text": "escribe con bash"})
        question = until(now, phone, path, lambda a: a["approvals"])["approvals"][0]
        phone.post("approval/" + question["id"], {"approve": False})
        until(now, phone, path, lambda a: a["status"] == "completed")
        return question
    # At the desk "auto" lets files pass, and Bash still opens its window: the phone closes that same window.
    question = ask(flow)
    assert question["kind"] == "bash" and "echo hola" in question["detail"]
    assert not window._asking and not window._bash_allow_sessions


def test_rename_delete_mode_and_models(desk):
    window, link, session, ask, one, two = desk
    phone = pair(link)
    path = "chat/" + chat_id(one, session)
    ask(phone.post, path + "/rename", {"title": "Con otro nombre"})
    assert window.panel_bar.conversation_title.text() == "Con otro nombre"
    ask(phone.post, f"folder/{folder_id(two)}/mode", {"mode": "coder"})
    assert window.mobile.mode(str(two)) == "coder" and window.controller.mode() == "coder"
    assert ask(phone.get, "models")["model"] == "mock-model"
    ask(phone.post, path + "/delete")
    assert window._session_id is None and ConversationStore(one).list() == []
    assert ask(phone.call, "GET", path)[0] == 404


@pytest.fixture
def tailnet(monkeypatch):
    state = {"net": Tailnet("ready", "pc.tail1.ts.net", OWNER)}
    monkeypatch.setattr("ui.mobile_dialog.tailscale.look", lambda: state["net"])
    monkeypatch.setattr("ui.mobile_dialog.tailscale.publish", lambda _net, port: "https://pc.tail1.ts.net:10446")
    monkeypatch.setattr("ui.mobile_dialog.tailscale.withdraw", lambda port: state.setdefault("off", port))
    return state


def dialog_of(window):
    from ui.mobile_dialog import MobileDialog
    return window.findChildren(MobileDialog)[-1]


def test_movil_in_an_empty_chat_never_grants_the_whole_ide(desk, tailnet, qtbot):
    window, link, previous, ask, one, _two = desk
    window._new_session()
    window._command_mobile()
    dialog = dialog_of(window)
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    assert dialog.only_chat.isChecked() and not dialog.all_of_it.isChecked()
    assert window._session_id and window._session_id != previous
    code = dialog.code.text().replace(" ", "")
    status, body = ask(Phone(link).call, "POST", "pair", {"code": code, "device_name": "Móvil"})
    assert status == 201 and body["scope"] == "chat"
    assert link.devices.all()[-1]["session"] == window._session_id
    dialog.close()


def test_movil_gives_the_code_and_nothing_else_is_needed(desk, tailnet, qtbot):
    window, link, session, ask, one, _two = desk
    window.chat.input.setPlainText("/movil")
    window.chat.send_button.click()
    dialog = dialog_of(window)
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    code = dialog.code.text().replace(" ", "")
    assert len(code) == 6 and code.isdigit() and dialog.only_chat.isChecked()
    status, body = ask(Phone(link).call, "POST", "pair", {"code": code, "device_name": "iPhone de Daniel"})
    assert status == 201 and body["scope"] == "chat"
    qtbot.waitUntil(lambda: dialog.code.text() == "Listo", timeout=3000)
    assert "iPhone de Daniel" in dialog.left.text()
    dialog.again.click()
    dialog.all_of_it.click()
    status, body = ask(Phone(link).call, "POST", "pair", {"code": dialog.code.text().replace(" ", ""), "device_name": "b"})
    assert status == 201 and body["scope"] == "todo"
    dialog.close()
    assert window.mobile.link is link                   # somebody is connected: it goes on
    window._command_mobile("apagar")
    assert window.mobile.link is None and window.mobile.devices.all() == []
    qtbot.waitUntil(lambda: "off" in tailnet, timeout=2000)


def test_movil_guides_when_tailscale_is_not_connected(desk, tailnet, qtbot, monkeypatch):
    window, _link, *_ = desk
    tailnet["net"] = Tailnet("login")
    opened = []
    monkeypatch.setattr("ui.mobile_dialog.QDesktopServices.openUrl", lambda url: opened.append(url.toString()))

    def sign_in(show):
        show("https://login.tailscale.com/a/abc")
        tailnet["net"] = Tailnet("ready", "pc.tail1.ts.net", OWNER)
    monkeypatch.setattr("ui.mobile_dialog.tailscale.sign_in", sign_in)
    window._command_mobile("todo")
    dialog = dialog_of(window)
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 2, timeout=5000)
    assert dialog.fix.text() == "Iniciar sesión en Tailscale" and dialog.all_of_it.isChecked()
    dialog.fix.click()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    assert opened == ["https://login.tailscale.com/a/abc"]

    def refuse():
        raise TailscaleError("Tailscale no contestó.")
    monkeypatch.setattr("ui.mobile_dialog.tailscale.look", refuse)
    dialog._open()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 2, timeout=5000)
    assert dialog.trouble.text() == "Tailscale no contestó." and not dialog.fix.isVisible()
    dialog.close()
    assert window.mobile.link is None                   # nobody came: nothing stays listening
