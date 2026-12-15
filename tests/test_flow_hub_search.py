"""Exercise discovery with a real Flow dispatcher and a synthetic local MCP session."""
import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from isycode.mcp_local import MCPSession, ServerConfig
from isycode.tool_catalog import DESCRIBE, DISCOVER, EAGER_LIMIT, EXECUTE, SEARCH
from isycode.tui import TUIApp
from isycode.workspace_authority import WorkspaceAuthority
from test_daily_tui import configure


@pytest.mark.asyncio
async def test_flow_routes_discovery_through_mcp_owner_once(tmp_path, monkeypatch):
    project = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(project).set_mode("flow")
    config = ServerConfig("isymcp-hub", (sys.executable,))
    monkeypatch.setattr("isycode.mcp_local.load_config", lambda: {config.name: config})
    # More tools than the eager limit, so the catalog stays lazy and offers search.
    names = ["hub_discover", "hub_execute", "hub_describe"] + [f"stub{i}" for i in range(EAGER_LIMIT)]
    session = MCPSession(config, SimpleNamespace(returncode=None), tools=[
        {"name": name, "description": "router", "inputSchema": {"type": "object"}}
        for name in names
    ])
    received, steps, results = [], [], []

    async def request(method, params, timeout):
        received.append((method, params))
        return {"structuredContent": {"matches": [
            {"server": "isymcp-disk", "tool": "disk_report", "score": 9}
        ]}}

    async def provider(provider, messages, **kwargs):
        steps.append([t["function"]["name"] for t in kwargs["tools"]])
        if len(steps) > 1:
            results.append(json.loads(messages[-1]["content"]))
        if len(steps) > 2:
            return {"text": "found", "tool_calls": []}
        return {"text": "", "tool_calls": [{
            "id": f"search-{len(steps)}",
            "function": {"name": SEARCH, "arguments": '{"query":"disk report"}'},
        }]}

    async def no_process():
        pass

    monkeypatch.setattr(session, "request", request)
    monkeypatch.setattr(session, "stop", no_process)
    monkeypatch.setattr("isycode.tui.provider_complete", provider)
    app = TUIApp()
    monkeypatch.setattr(app, "_ensure_flow_local_mcps", no_process)
    async with app.run_test(size=(120, 40)):
        await app.wait_for_ready(timeout=30)
        app._local_mcp_owner().sessions[config.name] = session
        await asyncio.wait_for(app._run_chat("Find disk report"), timeout=30)
    assert len(steps) == 3
    assert SEARCH in steps[0] and DISCOVER not in steps[0]
    assert received == [("tools/call", {"name": "hub_discover", "arguments": {"query": "disk report"}})]
    assert results[0] == results[1] and results[0]["untrusted"]
    assert results[0]["data"]["hub_matches"] == [
        {"server": "isymcp-disk", "tool": "disk_report", "via": EXECUTE}
    ]
    assert {DESCRIBE, EXECUTE} <= set(steps[1])
