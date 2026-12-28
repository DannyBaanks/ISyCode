"""Bounded stdio JSON-RPC responses from a local fixture."""
import asyncio
import sys
from core.isymcp_hub_client import ISyMCPHubClient


def test_mcp_accepts_large_text_and_bounds_oversized_lines():
    script = """
import json,sys
for line in sys.stdin:
    message = json.loads(line)
    if 'id' not in message:
        continue
    size = int(sys.argv[1]) if message['method']=='tools/call' else 0
    print(json.dumps({'id':message['id'], 'jsonrpc':'2.0',
        'result':{'content':[{'type':'text','text':'x'*size}]}}), flush=True)
"""
    client = ISyMCPHubClient(command=[])

    def call(size):
        return asyncio.run(client._call_stdio_mcp(
            [sys.executable, "-c", script, str(size)], "tools/call", {"name": "fixture"}, timeout=5))

    result = call(100_000)
    assert result["ok"] and len(result["text"]) == 100_000
    result = call(1_100_000)
    assert not result["ok"] and "1 MiB" in result["error"]
