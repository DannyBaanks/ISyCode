"""The integration tools: discovery is offered, every call is gated."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from isycode.action_runtime import GatewayMCPInvocationOwner
from isycode.integration_tools import (
    GATEWAY_TOOL_PREFIX, gateway_chat_tool_name, gateway_chat_tools,
    gateway_tool_target, l1_state_rows,
)


def _catalog() -> list[dict]:
    return [
        {"name": "drive_list_files",
         "description": "Lista archivos de Google Drive.",
         "inputSchema": {"type": "object",
                         "properties": {"folder_id": {"type": "string"}}}},
        {"name": "email_send", "description": "Envia un correo via Gmail.",
         "inputSchema": {"type": "object",
                         "properties": {"to": {"type": "string"},
                                         "body": {"type": "string"}},
                         "required": ["to", "body"]}},
    ]


def test_discovered_tools_become_namespaced_chat_tools():
    tools = gateway_chat_tools(_catalog())
    assert [tool["function"]["name"] for tool in tools] == [
        "gateway__drive_list_files", "gateway__email_send"]
    # The Gateway schema is preserved: the model must see the same contract.
    assert tools[1]["function"]["parameters"]["required"] == ["to", "body"]
    assert "mcp.invoke" in tools[0]["function"]["description"]


def test_chat_tool_name_round_trips_through_the_target():
    for tool in _catalog():
        chatted = gateway_chat_tool_name(tool["name"])
        assert chatted.startswith(GATEWAY_TOOL_PREFIX)
        assert gateway_tool_target(chatted) == tool["name"]


def test_unsafe_tool_names_are_namespaced_safely():
    assert gateway_chat_tool_name("drive list/files") == "gateway__drive_list_files"
    assert gateway_tool_target("gateway__drive_list_files") == "drive_list_files"


def test_target_rejects_a_name_outside_the_namespace():
    with pytest.raises(ValueError):
        gateway_tool_target("bridge_send")


@pytest.mark.parametrize("requested", ["isycode_catalog", "openisy_catalog"])
def test_chat_offers_one_isycode_catalog_and_relabels_legacy_cards(tmp_path, monkeypatch, requested):
    import asyncio
    from isycode.tui import TUIApp
    from isycode.tui_app_sessions import _tool_note_line
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    calls = []

    async def complete(provider, messages, **kwargs):
        names = [tool["function"]["name"] for tool in kwargs["tools"]]
        assert names.count("isycode_catalog") == 1 and "openisy_catalog" not in names
        calls.append(True)
        if len(calls) == 1:
            return {"text": "", "tool_calls": [{"id": "catalog", "type": "function",
                    "function": {"name": requested, "arguments": "{}"}}]}
        result = next(m for m in messages if m.get("tool_call_id") == "catalog")
        reply = json.loads(result["content"])
        assert reply["ok"] and reply["tool"] == "isycode_catalog"
        assert {"mcp", "skills", "openisy", "gateway_tools"} == set(reply["data"])
        return {"text": "Done", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)):
            await app.wait_for_ready()
            await app._run_chat("List integrations")
            assert len(calls) == 2 and app._history[-1]["content"] == "Done"
            label = next(row[1] for row in app._active_lane().lines if row[0] == "tool")
            assert "isycode_catalog" in label and "openisy_catalog" not in label
            saved = app._tool_history[-1]
            assert "isycode_catalog" in _tool_note_line(1, saved)
            assert saved["name"] == requested

    asyncio.run(scenario())


def test_l1_state_reports_registered_and_granted_separately(tmp_path, monkeypatch):
    root = tmp_path / "l1"
    root.mkdir()
    (root / "registry.json").write_text(json.dumps({"tools": {
        "demo_one": {"version": "0.1.0", "capability": "read",
                     "effect_class": "READ", "gates_passed": ["validate"],
                     "registered": True, "granted": False},
        "demo_two": {"version": "0.2.0", "capability": "write",
                     "effect_class": "WRITE", "gates_passed": ["validate", "test"],
                     "registered": True, "granted": True},
    }}), encoding="utf-8")
    monkeypatch.setenv("ISYCODE_L1_ROOT", str(root))
    rows = {row["id"]: row for row in l1_state_rows()}
    assert rows["demo_one"]["usable"] is False
    assert rows["demo_two"]["usable"] is True
    # A stage is a fact, not a capability: the state never says "callable".
    assert "usable" in rows["demo_one"] and "callable" not in rows["demo_one"]


def test_l1_state_is_empty_without_a_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_L1_ROOT", str(tmp_path / "missing"))
    assert l1_state_rows() == []


def test_gateway_target_is_the_gateway_service():
    assert GatewayMCPInvocationOwner.target_for("http://127.0.0.1:8787") == (
        "isyco-gateway@127.0.0.1:8787")


def test_gateway_call_for_an_undiscovered_tool_is_refused_without_invoking(tmp_path, monkeypatch):
    from isycode.tui import TUIApp, plain_text
    from isycode.contracts import CatalogSnapshot
    from isycode.tui_app_tools import ToolMixin
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._gateway_mcp_snapshot = CatalogSnapshot(True, [], "ready", "")
            call = {"id": "call_1", "function": {
                "name": "gateway__email_send",
                "arguments": json.dumps({"to": "a@example.com", "body": "hi"})}}
            task = asyncio.create_task(app._dispatch_chat_tool(call))
            result = await asyncio.wait_for(task, 10)
            assert json.loads(result[1])["error"] == (
                "tool is absent from the discovered Gateway catalog")

    import asyncio
    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_live_catalog_and_mcp_error_card(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from isycode.tui import TUIApp
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(120, 40)):
        await app.wait_for_ready()
        owner = app._local_mcp_owner()
        owner.sessions["hub"] = SimpleNamespace(
            process=SimpleNamespace(returncode=None),
            tools=[{"name": "hub_discover", "description": "", "inputSchema": {}}])
        try:
            catalog = json.loads(await app._call_integration_read_tool("isycode_catalog"))
        finally:
            owner.sessions.pop("hub")
        assert catalog["mcp"]["items"] == 1
        assert catalog["mcp"]["hub_discovery_tools"] == ["mcp__hub__hub_discover"]

        async def dispatch(call):
            return call["id"], json.dumps({"server": "hub", "tool": "hub_discover", "is_error": True,
                "structuredContent": {"error": {"code": "server_unavailable"}}})

        monkeypatch.setattr(app, "_dispatch_chat_tool_impl", dispatch)
        await app._dispatch_chat_tool({"id": "a", "function": {"name": "mcp__hub__hub_discover", "arguments": "{}"}})
        event = next(row[2] for row in app._active_lane().lines if row[0] == "tool")
        assert event["state"] == "Error"
        assert event["presentation"].outcome == "error"
