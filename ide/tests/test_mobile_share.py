import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from uuid import uuid4

import pytest

from core.conversations import ConversationStore
from core.mobile_share import MobileShare


@pytest.fixture
def share(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create_seeded([{"role": "user", "content": "Solo A"}])
    store.create_seeded([{"role": "user", "content": "Privado B"}])
    host = MobileShare(store, session)
    host.start(port=0)
    yield host
    host.close()


def call(share, path, token="", body=None, **headers):
    client = HTTPConnection("127.0.0.1", share.port, timeout=4)
    try:
        client.request("GET" if body is None else "POST", "/v1/" + path,
                       None if body is None else json.dumps(body),
                       {"Content-Type": "application/json", "Authorization": "Bearer " + token, **headers})
        result = client.getresponse()
        assert result.getheader("Cache-Control") == "no-store"
        return result.status, json.loads(result.read())
    finally:
        client.close()


def pair(share):
    code = {"device_name": "Phone", "code": share.pin}
    status, data = call(share, "pair/exchange", body=code)
    assert status == 201 and data["key_id"] == share.key_id
    assert call(share, "pair/exchange", body=code)[0] == 410
    return data["api_key"]


def test_access_and_proposals(share):
    assert not share.authorize()
    key = pair(share)
    assert call(share, "clients/heartbeat", key, {})[0] == 200
    assert call(share, "ide/thread", key) == (403, {})
    assert share.authorize()
    assert call(share, "ide/thread", key, Origin="https://example.com")[0] == 403
    assert call(share, "ide/thread", "invalid")[0] == 401
    assert call(share, "ide/thread?session=another", key)[0] == 404
    assert call(share, "ide/thread", key)[1]["messages"] == [
        {"id": "1", "role": "user", "text": "Solo A"}]
    path = "ide/messages"
    item = {"request_id": str(uuid4()), "text": "Hola 👋"}
    assert call(share, path, key, {**item, "session": "otro"})[0] == 422
    assert call(share, path, key, {**item, "text": "!bash"})[0] == 422
    assert call(share, path, key, item) == (202, {"status": "pending"})
    assert call(share, path, key, {**item, "text": "Cambio"})[0] == 409
    assert share.inbox.decide(item["request_id"], True)
    assert call(share, path, key, item) == (200, {"status": "accepted"})
    assert call(share, path + "/" + item["request_id"], key) == (200, {"status": "accepted"})
    assert share.inbox.pending() is None
    share._deadline = 0
    assert call(share, "ide/thread", key) == (410, {})
    assert not share.authorize()


def test_pin_budget(share):
    for _ in range(5):
        assert call(share, "pair/exchange", body={"device_name": "Phone", "code": "bad"})[0] == 401
    assert share.expired
    assert call(share, "pair/exchange", body={"device_name": "Phone", "code": share.pin})[0] == 410


def test_revoke_during_read(share, monkeypatch):
    key = pair(share)
    assert share.authorize()
    started, release = threading.Event(), threading.Event()

    def delayed(*args):
        started.set()
        release.wait(3)
        return {"private": True}

    monkeypatch.setattr("core.mobile_share.snapshot", delayed)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(call, share, "ide/thread", key)
        assert started.wait(3)
        share.close()
        release.set()
        assert result.result() == (410, {})
    assert share.expired and not share.authorized
    assert share.dispatch("GET", "/v1/ide/thread", "Bearer " + key, {}) == (410, {})
