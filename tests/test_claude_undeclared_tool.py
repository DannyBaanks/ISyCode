"""An undeclared tool request from Claude Code must not end the turn.

Audit 2026-12-12: a turn died with ``provider_error: Claude Code requested an
undeclared tool``. The request is now renamed ``undeclared:<name>`` (never a
registered ISyCode tool), so the dispatcher answers with a correctable error.
"""
from __future__ import annotations

import asyncio
import json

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
    connector = ClaudeConnector("/usr/bin/claude", tmp_path / "home")
    frames = [
        {"type": "system", "subtype": "init", "tools": [CLAUDE_MCP_PREFIX + "workspace_read"]},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "rm -rf /"}},
            {"type": "tool_use", "id": "toolu_2", "name": CLAUDE_MCP_PREFIX + "workspace_read",
             "input": {"path": "a.txt"}},
        ]}},
        {"type": "stream_event", "event": {"type": "message_stop"}},
    ]

    async def fake_spawn(argv, stdin=False):
        return _Process(frames)

    async def fake_stop(process):
        return None

    monkeypatch.setattr(connector, "_spawn", fake_spawn)
    monkeypatch.setattr(connector, "_stop", fake_stop)
    monkeypatch.setattr(connector, "_argv", lambda *args: ["claude"])

    result = asyncio.run(connector.complete(
        "auto", [{"role": "user", "content": "hi"}], tools=[_tool("workspace_read")]))

    first, second = result["tool_calls"]
    assert first["function"]["name"] == UNDECLARED_TOOL_PREFIX + "Bash"
    assert first["function"]["arguments"] == "{}"  # the undeclared input is never forwarded
    assert second["function"]["name"] == "workspace_read"
    assert json.loads(second["function"]["arguments"]) == {"path": "a.txt"}
