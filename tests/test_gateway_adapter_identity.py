import asyncio
import hashlib
import sys

import pytest

from isycode import gateway_mcp


# A small MCP peer with no filesystem or network operations.
FIXTURE_ADAPTER = b"""import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "tools/list":
        result = {"tools": [{"name": "fixture", "key_present": "GATEWAY_API_KEY" in os.environ}]}
    elif msg["method"] == "tools/call":
        result = {"accepted": os.environ.get("GATEWAY_API_KEY") == "test-only",
                  "isolated": bool(sys.flags.isolated), "params": msg["params"]}
    else:
        result = {"protocolVersion": "2024-11-05"}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    path = tmp_path / "mcp_gateway_http.py"
    path.write_bytes(FIXTURE_ADAPTER.replace(b"\n", b"\r\n"))
    monkeypatch.setenv(gateway_mcp.MCP_ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(gateway_mcp, "ADAPTER_SHA256", hashlib.sha256(FIXTURE_ADAPTER).hexdigest())
    return path


def test_changed_adapter_refused_before_key_lookup_or_spawn(adapter, monkeypatch):
    adapter.write_text("# A different benign release\n", encoding="utf-8")
    monkeypatch.delenv("GATEWAY_API_KEY", raising=False)
    monkeypatch.setattr(gateway_mcp, "read_saved_secret", lambda *_: pytest.fail("key lookup"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **k: pytest.fail("spawn"))
    assert not gateway_mcp.gateway_adapter_available()
    with pytest.raises(gateway_mcp.GatewayMCPUnavailable, match="release-approved"):
        asyncio.run(gateway_mcp.invoke_gateway_tool("fixture", {}))


def test_catalog_is_keyless_and_call_uses_verified_bytes(adapter, monkeypatch):
    monkeypatch.setenv("GATEWAY_API_KEY", "test-only")
    monkeypatch.setattr(gateway_mcp, "read_saved_secret", lambda *_: pytest.fail("key lookup"))
    assert gateway_mcp.gateway_adapter_available()
    assert asyncio.run(gateway_mcp.discover_gateway_tools()) == [{"name": "fixture", "key_present": False}]

    start = asyncio.create_subprocess_exec

    async def start_after_update(*args, **kwargs):
        adapter.write_text("# Updated since verification\n", encoding="utf-8")
        assert args[0] == sys.executable
        assert "PYTHONPATH" not in kwargs["env"]
        assert "PATH" not in kwargs["env"]
        return await start(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start_after_update)
    result = asyncio.run(gateway_mcp.invoke_gateway_tool("fixture", {"value": 42}))
    assert result == {"accepted": True, "isolated": True,
                      "params": {"name": "fixture", "arguments": {"value": 42}}}
    assert not gateway_mcp.gateway_adapter_available()
