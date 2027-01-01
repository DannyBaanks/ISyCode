"""The service that the phone talks to, over real HTTP and real Git, with a small double of the window."""
import base64
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4

import pytest

from core import mobile_tailscale as tailscale
from core.conversations import ConversationStore
from core.mobile_api import MobileApi, chat_id, clean, folder_id
from core.mobile_link import IDLE_SECONDS, Devices, LinkError, MobileLink

OWNER = "danny@example.com"


class Phone:
    def __init__(self, link, token="", login=OWNER):
        self.link, self.token, self.login = link, token, login

    def call(self, method, path, body=None, **headers):
        sent = {"Tailscale-User-Login": self.login, "Authorization": "Bearer " + self.token, **headers}
        data = None
        if method == "POST":
            data = json.dumps({"request_id": str(uuid4()), **(body or {})}).encode()
            sent["Content-Type"] = "application/json"
        request = urllib.request.Request(f"http://127.0.0.1:{self.link.port}/v2/{path}", data, sent, method=method)
        try:
            with urllib.request.urlopen(request, timeout=35) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as answer:
            with answer:
                return answer.code, json.load(answer)

    def get(self, path):
        status, body = self.call("GET", path)
        assert status == 200, body
        return body

    def post(self, path, body=None):
        status, answer = self.call("POST", path, body)
        assert status == 200, answer
        return answer


def pair(link, scope="todo", folder="", session=""):
    code = link.offer(scope, folder, session)
    phone = Phone(link)
    status, body = phone.call("POST", "pair", {"code": code, "device_name": "iPhone"})
    assert status == 201, body
    return Phone(link, body["token"])


class Desk:
    def __init__(self, *folders):
        self.paths, self.sent, self.asks, self.running, self.why = [str(f) for f in folders], [], [], {}, ""
        self.changed = []

    def folders(self):
        return [{"path": p, "label": p.rsplit("/", 1)[-1], "repo": "", "current": p == self.paths[0], "mode": "plan",
                 "sessions": ConversationStore(p).list(), "running": {s for f, s in self.running if f == p}} for p in self.paths]

    def mode(self, _folder):
        return "plan"

    def live(self, folder, session):
        return self.running.get((folder, session))

    def present(self, name, _arguments, _result):
        return {"title": name, "summary": name}

    def approvals(self):
        return self.asks

    def answer(self, identifier, approve):
        self.asks = [item for item in self.asks if item["id"] != identifier]
        self.sent.append((identifier, approve))
        return True

    def send(self, folder, session, text, provider, model, files):
        time.sleep(0.05)
        self.sent.append((folder, session, text, provider, model, *files))
        return session or ConversationStore(folder).create(title=text)

    def busy(self, _folder):
        return self.why

    def git_changed(self, folder):
        self.changed.append(folder)


@pytest.fixture
def place(tmp_path):
    one, two = tmp_path / "uno", tmp_path / "dos"
    one.mkdir()
    two.mkdir()
    desk = Desk(one, two)
    link = MobileLink(MobileApi(desk), owner=OWNER)
    link.start(port=0)
    yield desk, link, one, two
    link.stop()


def test_a_code_works_once_and_only_its_digest_is_kept(place):
    _desk, link, *_ = place
    phone = pair(link)
    assert link.offer_left() == 0
    assert phone.token not in link.devices.path.read_text()
    assert link.devices.path.stat().st_mode & 0o077 == 0
    assert phone.get("home")["scope"] == "todo"
    again = MobileLink(link.api, owner=OWNER)           # the IDE was closed and opened
    assert again.devices.find(phone.token)["name"] == "iPhone"


def test_five_wrong_codes_end_the_code(place):
    _desk, link, *_ = place
    code = link.offer("todo")
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    answers = [Phone(link).call("POST", "pair", {"code": wrong})[0] for _ in range(5)]
    assert answers == [401] * 4 + [410]
    assert Phone(link).call("POST", "pair", {"code": code})[0] == 410
    link.offer("todo")
    link._offer["until"] = 0
    assert Phone(link).call("POST", "pair", {"code": code})[0] == 410


def test_another_account_of_the_network_and_a_web_page_get_nothing(place):
    _desk, link, *_ = place
    phone = pair(link)
    for login in ("vecino@example.com", ""):
        assert Phone(link, phone.token, login).call("GET", "home")[0] == 403
        assert Phone(link, login=login).call("GET", "hello")[0] == 403
    assert phone.call("GET", "home", Origin="https://malo.example")[0] == 403
    assert Phone(link).call("GET", "home")[0] == 401
    assert phone.call("GET", "../v1/health")[0] == 404


def test_a_phone_with_one_chat_sees_nothing_else(place):
    desk, link, one, two = place
    mine, other = ConversationStore(one).create(title="mía"), ConversationStore(one).create(title="otra")
    far = ConversationStore(two).create(title="lejos")
    phone = pair(link, "chat", str(one), mine)
    home = phone.get("home")
    assert [chat["title"] for chat in home["chats"]] == ["mía"] and len(home["folders"]) == 1
    for identifier in (chat_id(one, other), chat_id(two, far)):
        assert phone.call("GET", "chat/" + identifier)[0] == 404
        assert phone.call("POST", f"chat/{identifier}/send", {"text": "hola"})[0] == 404
    where = folder_id(one)
    for path in ("git", "files", "file?path=a", "diff?path=a", "pulls"):
        assert phone.call("GET", f"folder/{where}/{path}")[0] == 403
    for action in ("commit", "push", "branch", "mode", "review"):
        assert phone.call("POST", f"folder/{where}/{action}", {"mode": "coder"})[0] == 403
    assert phone.call("POST", "chats", {"folder": where, "text": "x"})[0] == 403
    assert phone.call("POST", f"chat/{chat_id(one, mine)}/delete")[0] == 403
    desk.asks = [{"id": "ajena", "folder": str(one), "session": other, "kind": "bash", "tool": "bash", "title": "", "detail": "ls", "path": ""}]
    assert phone.call("POST", "approval/ajena", {"approve": True})[0] == 410
    assert desk.sent == []
    assert phone.post(f"chat/{chat_id(one, mine)}/send", {"text": "hola"}) == {}
    assert desk.sent == [(str(one), mine, "hola", "", "")]


def test_a_repeated_send_is_sent_once(place):
    desk, link, one, _two = place
    phone = pair(link)
    session = ConversationStore(one).create()
    body = {"request_id": str(uuid4()), "text": "una vez"}
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(phone.call("POST", f"chat/{chat_id(one, session)}/send", body)))
               for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == [(200, {})] * 4 and len(desk.sent) == 1
    assert phone.call("POST", f"chat/{chat_id(one, session)}/send", dict(body, text="otra"))[0] == 409
    assert phone.call("POST", f"chat/{chat_id(one, session)}/send", {"request_id": "x", "text": "a"})[0] == 422


def test_a_streamed_answer_arrives_in_pieces_and_ends_equal_to_what_was_saved(place):
    desk, link, one, _two = place
    store, phone = ConversationStore(one), pair(link)
    session = store.create()
    path = "chat/" + chat_id(one, session)
    turn = store.begin(session, "pregunta", "p", "m", "protocol")
    text = ["Hola "]
    desk.running[(str(one), session)] = live = {
        "turn": turn, "prompt": "pregunta", "doing": "Escribiendo", "stopping": False,
        "items": [("reasoning", ["pienso"]), ("tool_call", {"id": "c1", "tool": "edit", "arguments": {"path": "a.py", "old": "x = 1", "new": "x = 2"}}),
                  ("text", text)]}
    first = phone.get(path)
    assert [block["kind"] for block in first["blocks"]] == ["user", "reasoning", "tool", "text"]
    assert first["status"] == "running" and first["doing"] == "Escribiendo"
    assert first["blocks"][2]["state"] == "running" and "+x = 2" in first["blocks"][2]["diff"]
    assert phone.get(f"{path}?since={first['rev']}") == {"rev": first["rev"], "same": True}

    def later():
        time.sleep(0.4)
        text.append("Daniel <!--isycode-next")
        live["items"].insert(2, ("tool_result", {"id": "c1", "tool": "edit", "success": True, "stdout": "listo", "stderr": ""}))
        link.touch()
    threading.Thread(target=later).start()
    began = time.monotonic()
    second = phone.get(f"{path}?since={first['rev']}&wait=20")
    assert time.monotonic() - began < 5
    changed = {block["kind"]: block for block in second["blocks"]}
    assert set(changed) == {"tool", "text"}             # what did not change does not travel again
    assert changed["text"]["text"].startswith("Hola Daniel") and "isycode-next" not in changed["text"]["text"]
    assert changed["tool"]["state"] == "ok"

    store.append_response(session, turn, "Hola Daniel")
    store.finish(turn, "completed", [{"role": "user", "content": "pregunta"}, {"role": "assistant", "content": "Hola Daniel"}])
    desk.running.clear()
    link.touch()
    third = phone.get(f"{path}?since={second['rev']}&wait=20")
    assert third["status"] == "completed"
    known = {block["id"]: block for answer in (first, second, third) for block in answer["blocks"]}
    assert third["order"][0] == first["order"][0]
    assert [known[identifier].get("text") for identifier in third["order"]] == ["pregunta", "Hola Daniel"]
    fresh = phone.get(path + "?since=otra-9")           # the IDE was restarted: everything again
    assert [block["text"] for block in fresh["blocks"]] == ["pregunta", "Hola Daniel"]


def test_old_turns_wait_until_they_are_asked_for(place):
    _desk, link, one, _two = place
    store, phone = ConversationStore(one), pair(link)
    session = store.create()
    for number in range(35):
        turn = store.begin(session, f"p{number}", "p", "m", "protocol")
        store.append_response(session, turn, f"r{number}")
        store.finish(turn, "completed")
    path = "chat/" + chat_id(one, session)
    near, all_of_it = phone.get(path), phone.get(path + "?turns=100")
    assert near["older"] and len(near["order"]) == 60 and near["blocks"][0]["text"] == "p5"
    assert not all_of_it["older"] and len(all_of_it["order"]) == 70


def test_a_phone_removed_while_it_waits_is_cut(place):
    _desk, link, *_ = place
    phone = pair(link)
    mark, answers = phone.get("home")["rev"], []
    waiting = threading.Thread(target=lambda: answers.append(phone.call("GET", f"home?since={mark}&wait=20")))
    waiting.start()
    time.sleep(0.3)
    assert link.revoke(link.devices.all()[0]["id"])
    waiting.join(5)
    assert answers and answers[0][0] == 401
    assert phone.call("GET", "home")[0] == 401


def test_an_idle_phone_is_forgotten(tmp_path):
    now = [1000.0]
    devices = Devices(tmp_path / "d.json", clock=lambda: now[0])
    _row, short = devices.add("a", "chat", "/x", "s")
    _row, long = devices.add("b", "todo")
    now[0] += IDLE_SECONDS["chat"] + 1
    assert devices.find(short) is None and devices.find(long)
    now[0] += IDLE_SECONDS["todo"] - 10
    assert devices.find(long)                           # using it keeps it
    now[0] += IDLE_SECONDS["todo"] + 1
    assert devices.find(long) is None
    with pytest.raises(LinkError):
        for _ in range(9):
            devices.add("c", "todo")


def test_questions_are_answered_once_and_never_half_seen(place):
    desk, link, one, _two = place
    phone = pair(link)
    session = ConversationStore(one).create()
    ask = {"folder": str(one), "session": session, "kind": "files", "tool": "edit", "title": "Editar a.py", "path": "a.py"}
    desk.asks = [dict(ask, id="corta", detail="+uno"), dict(ask, id="larga", detail="+" * 300_000)]
    shown = {item["id"]: item for item in phone.get("chat/" + chat_id(one, session))["approvals"]}
    assert shown["corta"]["whole"] and not shown["larga"]["whole"]
    assert phone.get("home")["chats"][0]["status"] == "waiting"
    assert phone.call("POST", "approval/larga", {"approve": True})[0] == 409
    assert phone.call("POST", "approval/corta", {"approve": "conversation"})[0] == 422
    phone.post("approval/corta", {"approve": True})
    phone.post("approval/larga", {"approve": False})
    assert desk.sent == [("corta", True), ("larga", False)]
    assert phone.call("POST", "approval/corta", {"approve": True})[0] == 410


def git(folder, *arguments):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@example.com", *arguments],
                          check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repository(place):
    _desk, _link, one, _two = place
    git(one, "init", "-q", "-b", "main")
    git(one, "config", "user.name", "T")
    git(one, "config", "user.email", "t@example.com")
    (one / "a.txt").write_text("uno\n")
    git(one, "add", ".")
    git(one, "commit", "-qm", "inicio")
    (one / "a.txt").write_text("dos\n")
    (one / "nuevo.txt").write_text("hola\n")
    (one / ".env").write_text("CLAVE=1\n")
    return one


def test_git_from_the_phone_commits_only_what_was_reviewed(place, repository):
    desk, link, *_ = place
    phone, where = pair(link), f"folder/{folder_id(repository)}"
    seen = phone.get(where + "/git")
    assert seen["branch"] == "main" and [c["title"] for c in seen["commits"]] == ["inicio"]
    assert {(c["path"], c["state"]) for c in seen["changes"]} == {("a.txt", "cambió"), ("nuevo.txt", "nuevo")}
    assert any(item["path"] == ".env" for item in seen["left"])
    assert "+dos" in phone.get(where + "/diff?path=a.txt")["diff"]
    review = phone.post(where + "/review", {"paths": ["a.txt"]})
    (repository / "a.txt").write_text("tres\n")
    commit = {"paths": ["a.txt"], "message": "Cambiar a", "seen": review["seen"]}
    status, body = phone.call("POST", where + "/commit", commit)
    assert status == 409 and "cambiaron" in body["error"]
    commit["seen"] = phone.post(where + "/review", {"paths": ["a.txt"]})["seen"]
    desk.why = "El agente está trabajando"
    assert phone.call("POST", where + "/commit", commit)[0] == 409
    desk.why = ""
    sha = phone.post(where + "/commit", commit)["sha"]
    assert git(repository, "show", "--name-only", "--format=%H", sha).split() == [sha, "a.txt"]
    assert "nuevo.txt" in git(repository, "status", "--porcelain")
    assert "+tres" in phone.get(f"{where}/commit?sha={sha}")["diff"]
    assert desk.changed == [str(repository)]
    assert phone.call("POST", where + "/review", {"paths": [".env"]})[0] == 409
    assert phone.post(where + "/branch", {"name": "Arreglar el faro", "create": True}) == {"branch": "arreglar-el-faro"}
    assert git(repository, "branch", "--show-current").strip() == "arreglar-el-faro"
    phone.post(where + "/branch", {"name": "main"})
    status, body = phone.call("POST", where + "/push", {"branch": "main", "head": sha})
    assert status == 409 and "GitHub" in body["error"]


def test_files_stay_inside_the_project(place, repository, tmp_path):
    _desk, link, *_ = place
    phone, where = pair(link), f"folder/{folder_id(repository)}"
    (tmp_path / "fuera.txt").write_text("secreto")
    (repository / "enlace").symlink_to(tmp_path)
    (repository / "sub").mkdir()
    (repository / "sub" / "b.bin").write_bytes(b"\0\1")
    names = [entry["name"] for entry in phone.get(where + "/files")["entries"]]
    assert names == ["sub", "a.txt", "nuevo.txt"]
    assert phone.get(where + "/file?path=a.txt")["text"] == "dos\n"
    for path in ("../fuera.txt", "enlace/fuera.txt", "/etc/passwd", ".env", ".git/config", ".isycode-ide/mode.json"):
        assert phone.call("GET", f"{where}/file?path={path}")[0] == 403, path
    assert phone.call("GET", f"{where}/file?path=sub/b.bin")[0] == 409


def test_keys_do_not_travel():
    text = clean("a\n-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\nAuthorization: Bearer abcdefghijkl1234")
    assert "abc\n" not in text and "abcdefghijkl" not in text and text.startswith("a\n")
    assert clean("x" * 50, 10) == "x" * 10 + "…" and clean("abcdef", 3, tail=True) == "…def"


# --- Tailscale ------------------------------------------------------------------------------------------
class Cli:
    """What the ``tailscale`` command answers."""

    def __init__(self, monkeypatch, state="Running", serve=None, login=OWNER):
        self.ran, self.serve = [], serve or {}
        self.status = {"BackendState": state, "Self": {"DNSName": "pc.tail1.ts.net.", "UserID": 7},
                       "User": {"7": {"LoginName": login}}}
        monkeypatch.setattr(tailscale.shutil, "which", lambda _name: "/usr/bin/tailscale")
        monkeypatch.setattr(tailscale, "_run", self.run)

    def run(self, *arguments, timeout=10):
        self.ran.append(arguments)
        out = self.status if arguments[0] == "status" else self.serve
        if arguments[:2] == ("serve", "--bg"):
            port = arguments[3].removeprefix("--https=")
            self.serve.setdefault("TCP", {})[port] = {"HTTPS": True}
            self.serve.setdefault("Web", {})["pc.tail1.ts.net:" + port] = {"Handlers": {"/": {"Proxy": arguments[4]}}}
        return subprocess.CompletedProcess(arguments, 0, json.dumps(out), "")


def test_the_address_is_private_and_reused(monkeypatch):
    cli = Cli(monkeypatch, serve={"TCP": {"10446": {"HTTPS": True}, "10447": {"HTTPS": True}},
                                  "Web": {"pc.tail1.ts.net:10446": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:1"}}},
                                          "pc.tail1.ts.net:10447": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8767"}}}},
                                  "AllowFunnel": {"pc.tail1.ts.net:10447": True}})
    net = tailscale.look()
    assert net == tailscale.Tailnet("ready", "pc.tail1.ts.net", OWNER)
    # 10446 is someone else's and 10447 is open to the internet: neither is used
    assert tailscale.publish(net, 8767) == "https://pc.tail1.ts.net:10448"
    assert tailscale.publish(net, 8767) == "https://pc.tail1.ts.net:10448"
    assert sum(call[:2] == ("serve", "--bg") for call in cli.ran) == 1
    assert not any("funnel" in part for call in cli.ran for part in call)
    tailscale.withdraw(8767)
    assert ("serve", "--https=10448", "off") in cli.ran and ("serve", "--https=10446", "off") not in cli.ran


@pytest.mark.parametrize(("state", "expected"), [("NeedsLogin", "login"), ("Stopped", "stopped"), ("Running", "ready")])
def test_each_state_of_tailscale(monkeypatch, state, expected):
    Cli(monkeypatch, state)
    assert tailscale.look().state == expected


def test_a_computer_without_a_person_is_refused(monkeypatch):
    Cli(monkeypatch, login="tagged-devices")
    with pytest.raises(tailscale.TailscaleError):
        tailscale.look()


def test_a_connection_that_was_open_gets_nothing_after_the_link_is_closed(place):
    import http.client
    _desk, link, *_ = place
    phone = pair(link)
    wire = http.client.HTTPConnection("127.0.0.1", link.port, timeout=10)
    sent = {"Tailscale-User-Login": OWNER, "Authorization": "Bearer " + phone.token}
    wire.request("GET", "/v2/home", headers=sent)
    first = wire.getresponse()
    assert first.status == 200 and first.read()
    link.stop()
    wire.request("GET", "/v2/home", headers=sent)
    assert wire.getresponse().status == 503
    wire.close()


def test_photos_travel_with_the_message_and_only_from_a_paired_phone(place):
    desk, link, one, _two = place
    phone = pair(link)
    photo = b"\xff\xd8" + bytes(range(256)) * 2000
    sent = {"folder": folder_id(one), "text": "mira", "files": [{"name": "../../etc/fo\\to.jpg", "data": base64.b64encode(photo).decode()}]}
    phone.post("chats", sent)
    assert desk.sent[-1][5:] == (("to.jpg", photo),)
    for wrong in ([{"name": "a", "data": "no es base64"}], [{"name": "a"}], "x", [{"name": "a", "data": ""}] * 5, [{"name": " ", "data": ""}]):
        assert phone.call("POST", "chats", dict(sent, files=wrong))[0] == 422
    heavy = [{"name": "a", "data": base64.b64encode(bytes(8_000_001)).decode()}]
    assert phone.call("POST", "chats", dict(sent, files=heavy))[0] == 413
    with pytest.raises((AssertionError, OSError)):          # a stranger is refused before its body is read
        status, _body = Phone(link).call("POST", "chats", dict(sent, files=heavy))
        assert status != 401
    assert len(desk.sent) == 1
