"""Un servidor bloqueado queda bloqueado por cualquier camino, y la tarjeta dice qué se va a leer."""
import asyncio
import json

import pytest

from core.managers import mcp_permission, set_mcp_permission
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.tool_execution import ToolExecutionService

STEP = {"id": "a", "server": "github", "tool": "list_issues", "arguments": {}}
OK = {"id": "b", "server": "isymcp", "tool": "process_top", "arguments": {"limit": 3}}
PHONE = {"id": "c", "server": "iphone", "tool": "iphone_list_elements", "arguments": {}}


@pytest.fixture
def hub(monkeypatch):
    """The hub answers here. Nothing leaves the test and every arrival is written down."""
    import core.isymcp_hub_client as client
    seen = []

    async def called(self, command, method, params=None, **_kw):
        seen.append(params)
        return {"ok": True, "text": "{}", "raw": {}}
    monkeypatch.setattr(client.ISyMCPHubClient, "_call_stdio_mcp", called)
    monkeypatch.setattr(client, "resolve_hub_command", lambda: ["hub"])
    monkeypatch.setattr(client, "load_local_mcp_servers", lambda: {})
    return seen


@pytest.fixture
def ask(tmp_path, hub):
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    shown = []

    def _ask(name, arguments, answer=True):
        async def approve(preview):
            shown.append(preview)
            return answer
        return asyncio.run(service.execute(ToolCall(name, arguments, "c1"), mode="coder", approve=approve))
    _ask.shown = shown
    _ask.folder = tmp_path
    return _ask


@pytest.mark.parametrize("name, arguments", [
    ("isycode_mcp_chain", {"steps": [STEP]}),
    ("isycode_mcp_chain", {"steps": [[OK, STEP]]}),
    ("isycode_mcp_chain", {"steps": [{**STEP, "server": "GitHub"}]}),
    ("isycode_mcp_chain", {"steps": [{**STEP, "server": " github "}]}),
    ("isycode_mcp_execute", {"server": "GITHUB", "tool": "list_issues", "arguments": {}}),
    ("isycode_mcp_execute", {"server": "isymcp", "tool": "hub_execute", "arguments": {"server": "github", "tool": "x"}}),
    ("isycode_mcp_execute", {"server": "isymcp", "tool": "agentspipeline", "arguments": {"plan": json.dumps([STEP])}}),
    ("isycode_mcp_discover", {"server": "github"}),
    ("isycode_mcp_describe", {"server": "Github", "tool": "x"}),
])
def test_a_blocked_server_is_blocked_by_every_road(ask, hub, name, arguments):
    set_mcp_permission(ask.folder, "github", "deny")
    result = ask(name, arguments)
    assert (result.success, result.error_code) == (False, "MCP_PERMISSION_DENIED")
    assert hub == [] and ask.shown == []


def test_a_chain_can_not_travel_inside_another_call(ask, hub):
    set_mcp_permission(ask.folder, "github", "deny")
    result = ask("isycode_mcp_execute", {"server": "isymcp", "tool": "executechain", "arguments": {"steps": [[STEP]]}})
    assert not result.success and hub == []
    result = ask("isycode_mcp_execute", {"server": "isymcp", "tool": "executechain", "arguments": {"steps": [OK]}})
    assert result.error_code == "CHAIN_REQUIRED" and hub == []


def test_the_target_of_a_step_can_not_be_a_reference(ask, hub):
    result = ask("isycode_mcp_chain", {"steps": [OK, {**STEP, "server": {"$ref": "b.name"}}]})
    assert result.error_code == "MCP_TARGET_INVALID" and hub == []


@pytest.mark.parametrize("steps", [[PHONE], [[OK, PHONE]], [{**PHONE, "server": "isymcp"}], [{**PHONE, "server": "iPhone", "tool": "x"}]])
def test_the_iphone_has_only_its_own_door(ask, hub, steps):
    result = ask("isycode_mcp_chain", {"steps": steps})
    assert result.error_code == "IPHONE_GATE_REQUIRED" and hub == [] and ask.shown == []


def test_other_servers_keep_working_and_the_card_shows_each_step(ask, hub):
    set_mcp_permission(ask.folder, "github", "deny")
    result = ask("isycode_mcp_chain", {"steps": [OK, [{**OK, "id": "d", "tool": "process_get", "arguments": {"pid": 7}}]]})
    assert result.success, result.stderr
    assert hub[0]["name"] == "executechain"
    card = ask.shown[0]
    assert card.approval_kind == "mcp"
    for text in ("2 lecturas", "1. isymcp · process_top", '"limit": 3', "2. isymcp · process_get  (en paralelo)", '"pid": 7'):
        assert text in card.prepared_diff


def test_blocking_while_the_card_waits_still_counts(tmp_path, hub):
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))

    async def approve(_preview):
        set_mcp_permission(tmp_path, "isymcp", "deny")
        return True
    result = asyncio.run(service.execute(ToolCall("isycode_mcp_chain", {"steps": [OK]}, "c1"), mode="coder", approve=approve))
    assert result.error_code == "MCP_PERMISSION_DENIED" and hub == []


def test_the_same_server_has_one_permission(tmp_path):
    set_mcp_permission(tmp_path, "GitHub", "deny")
    assert mcp_permission(tmp_path, "github") == "deny"
    set_mcp_permission(tmp_path, "github", "ask")
    assert mcp_permission(tmp_path, "GitHub") == "ask"


@pytest.mark.parametrize("kind, title", [("mcp", "Herramienta de ISyMCP"), ("subagent", "Subagente"), ("files", "Editar app.py")])
def test_the_card_says_what_it_asks(qtbot, kind, title):
    from ui.panels.chat import ApprovalCard
    card = ApprovalCard("1", "x", {"approval_kind": kind, "path": "app.py"}, "detalle")
    qtbot.addWidget(card)
    assert card._title_label.text() == title
    assert card.stats_label.isHidden() is (kind != "files")
