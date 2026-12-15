"""An undeclared tool request from Claude Code must not end the turn.

Audit 2026-12-12: a turn died with ``provider_error: Claude Code requested an
undeclared tool``. The request is now renamed ``undeclared.<name>`` (never a
registered ISyCode tool), so the dispatcher answers with a correctable error.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys

import pytest

from isycode.claude_connector import CLAUDE_MCP_PREFIX, UNDECLARED_TOOL_PREFIX, ClaudeConnector


class _Stream:
    def __init__(self, lines):
        self._lines = [json.dumps(line).encode() + b"\n" for line in lines]

    async def readline(self):
        return self._lines.pop(0) if self._lines else b""


class _Stdin:
    def write(self, data):
        pass

    async def drain(self):
        pass

    def close(self):
        pass


class _Process:
    def __init__(self, lines):
        self.stdin, self.stdout, self.returncode = _Stdin(), _Stream(lines), 0


def _tool(name):
    return {"type": "function", "function": {"name": name, "description": "d",
                                             "parameters": {"type": "object", "properties": {}}}}


def test_undeclared_tool_becomes_a_correctable_call(tmp_path, monkeypatch):
    read = CLAUDE_MCP_PREFIX + "workspace_read"
    first, second = _batch(tmp_path, monkeypatch,
                           [("Bash", {"command": "ignored"}), (read, {"path": "a.txt"})],
                           schemas=["workspace_read"], offered=[read])
    assert first["function"]["name"] == UNDECLARED_TOOL_PREFIX + "Bash"
    assert first["function"]["arguments"] == "{}"  # the undeclared input is never forwarded
    assert second["function"]["name"] == "workspace_read"
    assert json.loads(second["function"]["arguments"]) == {"path": "a.txt"}


def _frames(requests, offered):
    frames = [] if offered is None else [
        {"type": "system", "subtype": "init", "tools": offered}]
    frames.extend([
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": args}
            for i, (name, args) in enumerate(requests)
        ]}},
        {"type": "stream_event", "event": {"type": "message_stop"}},
    ])
    return frames


def _batch(tmp_path, monkeypatch, requests, *, schemas, offered):
    connector = ClaudeConnector(sys.executable, tmp_path / "home")

    async def fake_spawn(argv, stdin=False):
        return _Process(_frames(requests, offered))

    monkeypatch.setattr(connector, "_spawn", fake_spawn)
    response = asyncio.run(connector.complete(
        "auto", [{"role": "user", "content": "test"}], tools=[_tool(name) for name in schemas]))
    return response["tool_calls"]


def test_claude_short_native_names_match_the_offered_batch(tmp_path, monkeypatch):
    requests = [("update_tasks", {"tasks": []}), ("git_status", {"repository": "isycogit"}),
                ("git_status", {}), (CLAUDE_MCP_PREFIX + "git_status", {})]
    names = ["update_tasks", "git_status"]
    calls = _batch(tmp_path, monkeypatch, requests, schemas=names,
                   offered=[CLAUDE_MCP_PREFIX + name for name in names])
    assert [c["function"]["name"] for c in calls] == ["update_tasks"] + ["git_status"] * 3
    assert [c["id"] for c in calls] == [f"toolu_{i}" for i in range(4)]
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [v for _, v in requests]


def test_short_names_require_the_exact_current_offer(tmp_path, monkeypatch):
    from isycode.tool_history import normalize_tool_history, record_tool_result

    schemas = ["git_status", "update_tasks", "mcp__demo__read"]
    offered = [CLAUDE_MCP_PREFIX + name for name in schemas[1:]]
    names = ["git_status", "UPDATE_TASKS", "Bash", "mcp__foreign__update_tasks",
             "mcp__demo__read", " update_tasks", "update_tasks\n", "unknown", None]
    calls = _batch(tmp_path, monkeypatch, [(n, {"discard": True}) for n in names],
                   schemas=schemas, offered=offered)
    assert len(calls) == len(names)
    history = []
    for call in calls:
        assert call["function"]["name"].startswith(UNDECLARED_TOOL_PREFIX)
        assert call["function"]["arguments"] == "{}"
        history = record_tool_result(history, call, '{"error":"not registered"}')
    assert normalize_tool_history(history) == history
    assert "discard" not in json.dumps(history)


def test_no_init_cannot_enable_short_names(tmp_path, monkeypatch):
    calls = _batch(tmp_path, monkeypatch, [("git_status", {})],
                   schemas=["git_status"], offered=None)
    assert calls[0]["function"]["name"] == UNDECLARED_TOOL_PREFIX + "git_status"


@pytest.mark.parametrize("extra", ["git_status", "Bash", "mcp__isycode__not_declared", {}])
def test_invalid_init_cannot_add_tools(tmp_path, monkeypatch, extra):
    from isycode.claude_connector import ClaudeConnectorError

    with pytest.raises(ClaudeConnectorError, match="did not declare"):
        _batch(tmp_path, monkeypatch, [("git_status", {})], schemas=["git_status"],
               offered=[CLAUDE_MCP_PREFIX + "git_status", extra])


@pytest.mark.asyncio
async def test_flow_dispatches_short_batch_once_with_lazy_mcp_catalog(tmp_path, monkeypatch):
    from isycode.tool_catalog import EAGER_LIMIT, SEARCH
    from isycode.tui import TUIApp
    from isycode.workspace_authority import WorkspaceAuthority
    from test_daily_tui import configure

    project = configure(tmp_path, monkeypatch)
    sibling = tmp_path / "other repo"
    sibling.mkdir()
    for repo in (project, sibling):
        await asyncio.to_thread(subprocess.run, ["git", "init", "-q"], cwd=repo, check=True)
    (sibling / "sibling.txt").write_text("sample")
    WorkspaceAuthority(project).set_mode("flow")
    app = TUIApp()
    steps = []
    results = []
    requests = [
        ("update_tasks", {"tasks": [{"title": "Check Git", "status": "in_progress"}]}),
        ("git_status", {"repository": str(sibling)}),
        ("git_status", {}),
    ]

    async def fake_spawn(self, argv, stdin=False):
        return _Process(_frames(requests, [CLAUDE_MCP_PREFIX + name for name in self._tools]))

    async def provider(provider, messages, **kwargs):
        steps.append({t["function"]["name"] for t in kwargs["tools"]})
        if len(steps) == 1:
            async with ClaudeConnector(sys.executable, tmp_path / "home") as connector:
                return await connector.complete("auto", messages, tools=kwargs["tools"])
        results.extend(json.loads(m["content"]) for m in messages if m["role"] == "tool")
        return {"text": "done", "tool_calls": []}

    async def no_live_mcps():
        pass

    monkeypatch.setattr(ClaudeConnector, "_spawn", fake_spawn)
    monkeypatch.setattr("isycode.tui.provider_complete", provider)
    monkeypatch.setattr(app, "_ensure_flow_local_mcps", no_live_mcps)
    async with app.run_test(size=(120, 40)):
        await app.wait_for_ready(timeout=30)
        monkeypatch.setattr(app._local_mcp_owner(), "chat_tools",
                            # More tools than the eager limit, so the catalog stays lazy.
                            lambda: [_tool(f"mcp__demo__item{i}") for i in range(EAGER_LIMIT + 4)])
        await app._run_chat("Check both repositories")
    assert len(steps) == 2
    assert {SEARCH, "git_status", "update_tasks"} <= steps[0]
    assert [r["tool"] for r in results] == [name for name, _ in requests]
    assert all(r["ok"] for r in results), results
    assert results[0]["data"]["tasks"] == 1
    assert "sibling.txt" in json.dumps(results[1])
    assert "sibling.txt" not in json.dumps(results[2])
