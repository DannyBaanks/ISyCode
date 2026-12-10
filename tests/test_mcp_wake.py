"""MCP wake: a server with "wake": true can push a message that starts a turn.

The session keeps one stdout reader, so a notification sent between calls is
read; servers without the opt-in are never heard; bursts coalesce instead of
being dropped; replies to concurrent calls are matched by id."""
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from isycode.approvals import ActionApprovalStore
from isycode.mcp_local import CALL_TIMEOUT_S, LocalMCPOwner, ServerConfig, load_config
from isycode.workspace_authority import WorkspaceAuthority

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")

WAKE_SERVER = r'''
import json, sys, threading, time
lock = threading.Lock()
def send(message):
    with lock:
        sys.stdout.write(json.dumps(message) + "\n"); sys.stdout.flush()
def push(texts):
    # one thread, in order: a thread per text could reorder on slow runners
    time.sleep(0.3)
    for i, text in enumerate(texts):
        if i:
            time.sleep(0.05)
        send({"jsonrpc": "2.0", "method": "notifications/claude/channel",
              "params": {"content": text, "meta": {"watch_id": "w1"}}})
for line in sys.stdin:
    message = json.loads(line)
    method, mid = message.get("method"), message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18",
              "capabilities": {"tools": {}, "experimental": {"claude/channel": {}}},
              "serverInfo": {"name": "wake"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "arm", "description": "push later", "inputSchema": {"type": "object"}},
            {"name": "slow", "description": "reply late", "inputSchema": {"type": "object"}}]}})
    elif method == "tools/call":
        args = message["params"]["arguments"]
        name = message["params"]["name"]
        if name == "arm":
            threading.Thread(target=push, args=(args.get("texts", ["changed"]),), daemon=True).start()
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "armed"}]}})
        else:
            def late(mid=mid, delay=args.get("delay", 0.5)):
                time.sleep(delay)
                send({"jsonrpc": "2.0", "id": mid, "result": {"content": [
                    {"type": "text", "text": f"slow {delay}"}]}})
            threading.Thread(target=late, daemon=True).start()
'''


@pytest.fixture
def owner_for(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    script = tmp_path / "wake_server.py"
    script.write_text(WAKE_SERVER)
    root = tmp_path / "project"
    root.mkdir()
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "state" / "authority")
    approvals = ActionApprovalStore()

    def make(wake: bool, timeout: float = CALL_TIMEOUT_S):
        owner = LocalMCPOwner(root, authority, approvals)
        config = ServerConfig("watch", (sys.executable, str(script)), (), wake, timeout)
        return owner, authority, approvals, {"watch": config}
    return make


async def _start(owner, authority, approvals, configs):
    preview = owner.prepare_start("watch", configs)
    authority.set_grant("mcp.local.start", enabled=True,
                        executables=[preview.request.parameters["executable"]])
    authority.set_grant("mcp.local.invoke", enabled=True, targets=["watch"])
    started = await owner.start(preview, approvals.issue(preview.request))
    assert started.decision == "ALLOW", started.reason
    return preview


async def _call(owner, approvals, tool, arguments):
    call = owner.prepare_call("watch", tool, arguments)
    return await owner.call(call, approvals.issue(call.request))


def test_wake_enabled_server_push_reaches_the_tui_after_the_call_returned(owner_for):
    owner, authority, approvals, configs = owner_for(True)
    received = []
    owner.on_wake = lambda server, content, meta: received.append((server, content, meta))

    async def scenario():
        preview = await _start(owner, authority, approvals, configs)
        assert preview.request.parameters["wake"] is True  # shown when approving the start
        assert (await _call(owner, approvals, "arm", {})).decision == "ALLOW"
        assert received == []  # the call returned before anything changed
        for _ in range(60):
            if received:
                break
            await asyncio.sleep(0.05)
        await owner.stop_all()

    asyncio.run(scenario())
    assert received == [("watch", "changed", {"watch_id": "w1"})]


def test_server_without_wake_opt_in_is_never_heard(owner_for):
    owner, authority, approvals, configs = owner_for(False)
    received = []
    owner.on_wake = lambda *event: received.append(event)

    async def scenario():
        preview = await _start(owner, authority, approvals, configs)
        assert "wake" not in preview.request.parameters
        await _call(owner, approvals, "arm", {})
        await asyncio.sleep(0.8)
        assert (await _call(owner, approvals, "arm", {})).decision == "ALLOW"  # session healthy
        await owner.stop_all()

    asyncio.run(scenario())
    assert received == []


def test_bursts_are_coalesced_not_dropped(owner_for):
    owner, authority, approvals, configs = owner_for(True)
    received = []
    owner.on_wake = lambda server, content, meta: received.append((content, meta))

    async def scenario():
        await _start(owner, authority, approvals, configs)
        await _call(owner, approvals, "arm", {"texts": ["one", "two", "three"]})
        for _ in range(100):
            if len(received) == 2:
                break
            await asyncio.sleep(0.05)
        await owner.stop_all()

    asyncio.run(scenario())
    assert received[0][0] == "one"
    assert received[1][0] == "two\n\nthree" and received[1][1]["coalesced"] == "2"


def test_concurrent_calls_get_their_own_replies(owner_for):
    owner, authority, approvals, configs = owner_for(False)

    async def scenario():
        await _start(owner, authority, approvals, configs)
        slow, fast = await asyncio.gather(_call(owner, approvals, "slow", {"delay": 0.6}),
                                          _call(owner, approvals, "slow", {"delay": 0.1}))
        await owner.stop_all()
        return json.loads(slow.text)["text"], json.loads(fast.text)["text"]

    assert asyncio.run(scenario()) == ("slow 0.6", "slow 0.1")


def test_call_timeout_is_per_server(owner_for):
    owner, authority, approvals, configs = owner_for(False, timeout=1)

    async def scenario():
        await _start(owner, authority, approvals, configs)
        outcome = await _call(owner, approvals, "slow", {"delay": 2})
        await owner.stop_all()
        return outcome

    outcome = asyncio.run(scenario())
    assert outcome.decision == "ERROR" and "TimeoutError" in outcome.reason


def test_config_wake_and_timeout_are_validated_and_old_digests_unchanged(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"servers": {
        "plain": {"command": ["isywatch"]},
        "watch": {"command": ["isywatch"], "wake": True, "call_timeout_s": 1800}}}))
    path.chmod(0o600)
    configs = load_config(path)
    assert configs["plain"].wake is False and configs["plain"].call_timeout_s == CALL_TIMEOUT_S
    assert configs["watch"].wake is True and configs["watch"].call_timeout_s == 1800
    legacy = hashlib.sha256(json.dumps(["plain", ("isywatch",), ()]).encode()).hexdigest()
    assert configs["plain"].digest == legacy  # existing grants stay valid
    assert configs["watch"].digest != ServerConfig("watch", ("isywatch",)).digest
    for bad in ({"wake": "yes"}, {"call_timeout_s": 0}, {"call_timeout_s": 99999},
                {"call_timeout_s": True}):
        path.write_text(json.dumps({"servers": {"x": {"command": ["isywatch"], **bad}}}))
        with pytest.raises(ValueError):
            load_config(path)


def test_tui_wake_starts_a_turn_when_idle_and_queues_when_busy():
    from types import SimpleNamespace
    from isycode import tui_app_tools

    calls = []

    class Running:
        def done(self):
            return False

    def fake_app(busy):
        app = SimpleNamespace(
            _loop_task=Running() if busy else None, _queued_messages=[],
            _paint_queued_messages=lambda: calls.append("paint"),
            notify=lambda message, **_: calls.append(("notify", message)),
            _mount_user_turn=lambda text, sent_at: calls.append(("mount", text)),
            _run_chat=lambda text: ("chat", text),
            _start_operation=lambda coro, label: calls.append(("start", coro, label)))
        return app

    wake = tui_app_tools.ToolMixin._on_mcp_wake
    idle = fake_app(False)
    wake(idle, "isywatch", "changed state.json", {})
    framed = calls[0][1]
    assert framed.startswith("[MCP isywatch wake") and "untrusted data" in framed
    assert framed.endswith("changed state.json")
    assert calls[1] == ("start", ("chat", framed), "Wake · isywatch")

    calls.clear()
    busy = fake_app(True)
    for _ in range(9):
        wake(busy, "isywatch", "again", {})
    assert len(busy._queued_messages) == 8  # bounded like typed messages
    assert ("notify", "MCP isywatch wake not queued: the queue is full") in calls
    assert not any(call[0] == "start" for call in calls if isinstance(call, tuple))
