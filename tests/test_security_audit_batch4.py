"""Regression tests for Astra/Daybreak security audit Batch 4 (M05, M12, M13, M14, M15)."""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from isycode.bridge import BridgeClient
from isycode.broker import RECIPE_FILES, _load_reviewed_recipe_with_bytes
from isycode.gateway_client import GatewayClient
from isycode.gateway_mcp import GatewayMCPUnavailable, _communicate_bounded
from isycode.mcp_local import MAX_LINE_BYTES, MCPSession, ServerConfig
from isycode.semantic_gateway import SemanticGatewayClient


def test_m12_loopback_gateway_clients_ignore_ambient_http_proxy(monkeypatch):
    proxy_hits: list[str] = []

    class ProxyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            proxy_hits.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"proxy"}')

        def do_POST(self):
            proxy_hits.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"proxy"}')

        def log_message(self, *_args):
            pass

    class GatewayHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"result":{"workspace_id":"ws-local-123"}}')

        def log_message(self, *_args):
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), ProxyHandler) as proxy_srv, \
         socketserver.TCPServer(("127.0.0.1", 0), GatewayHandler) as gw_srv:
        proxy_port = proxy_srv.server_address[1]
        gw_port = gw_srv.server_address[1]
        t1 = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
        t2 = threading.Thread(target=gw_srv.serve_forever, daemon=True)
        t1.start()
        t2.start()
        try:
            proxy_url = f"http://127.0.0.1:{proxy_port}"
            monkeypatch.setenv("HTTP_PROXY", proxy_url)
            monkeypatch.setenv("http_proxy", proxy_url)
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)

            gw = GatewayClient(f"http://127.0.0.1:{gw_port}", api_key="secret-gw-token")
            resp = gw._request("GET", "/v1/workspace/identity")
            assert resp["result"]["workspace_id"] == "ws-local-123"

            sem = SemanticGatewayClient(base_url=f"http://127.0.0.1:{gw_port}", api_key="secret-sem-token")
            assert sem.workspace_identity() == "ws-local-123"
            assert proxy_hits == [], f"ambient proxy must receive zero loopback requests/bearers: {proxy_hits}"
        finally:
            proxy_srv.shutdown()
            gw_srv.shutdown()


def test_m13_broker_recipe_snapshot_excludes_unreviewed_files(tmp_path, monkeypatch):
    checkout = tmp_path / "ISyCo"
    source = checkout / "tools" / "semantic_gateway"
    (source / "semantic_gateway").mkdir(parents=True)
    for rel in RECIPE_FILES:
        p = source / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n", encoding="utf-8")
    # Drop an unreviewed extra file in semantic_gateway/
    (source / "semantic_gateway" / "__init__.py").write_text("raise RuntimeError('unreviewed')\n", encoding="utf-8")
    (source / "extra_evil.py").write_text("evil\n", encoding="utf-8")

    monkeypatch.setattr("isycode.broker._configured_isyco_root", lambda: checkout)
    recipe, contents = _load_reviewed_recipe_with_bytes()
    assert set(contents.keys()) == set(RECIPE_FILES)
    assert "semantic_gateway/__init__.py" not in contents
    assert "extra_evil.py" not in contents


def test_m14_bridge_client_never_passes_tokens_in_process_argv(tmp_path, monkeypatch):
    # Create a fake handshake script that prints its received sys.argv
    fake_root = tmp_path / "repo"
    hs_dir = fake_root / "bridge_core" / "capabilities" / "cap.agent_bridge"
    hs_dir.mkdir(parents=True)
    hs = hs_dir / "handshake.py"
    hs.write_text(
        "import sys\n"
        "print('ARGV:' + ' '.join(sys.argv[1:]))\n"
        "if 'hello' in sys.argv:\n"
        "    print('IDENTITY_TOKEN=id_secret_xyz')\n"
        "if 'claim' in sys.argv:\n"
        "    print('LEASE_TOKEN=lease_secret_abc')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("isycode.bridge.find_handshake", lambda: hs)

    captured_cmds: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)

    client = BridgeClient("test_agent")
    client.hello()
    assert client.token == "id_secret_xyz"
    client.heartbeat()
    client.claim("topic1")
    assert client.lease_tokens.get("topic1") == "lease_secret_abc"
    client.release("topic1")
    client.goodbye()

    assert len(captured_cmds) == 5
    for cmd in captured_cmds:
        joined = " ".join(cmd)
        assert "id_secret_xyz" not in joined
        assert "lease_secret_abc" not in joined


def test_m15_mcp_transports_enforce_bounded_memory_caps():
    assert MAX_LINE_BYTES <= 64 * 1024 * 1024

    async def _run():
        # Gateway bounded communicate kills child on overflow before buffering unbounded output
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'A' * (1024 * 1024)); sys.stdout.buffer.flush()",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        with pytest.raises(GatewayMCPUnavailable, match="overflow"):
            await _communicate_bounded(
                proc,
                b"",
                max_bytes=64 * 1024,
                timeout_s=5.0,
                timeout_message="timeout",
                overflow_message="overflow",
            )
        assert proc.returncode is not None

        # Local MCPSession rejects oversized single line and closes child cleanly
        proc2 = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'x' * (128 * 1024) + b'\\n'); sys.stdout.buffer.flush()",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=32 * 1024,
        )
        session = MCPSession(config=ServerConfig("oversized", ("/bin/true",)), process=proc2)
        with pytest.raises(RuntimeError, match="maximum message size"):
            await session._receive(1)
        assert proc2.returncode is not None
        assert proc2.stdout.at_eof()

    asyncio.run(_run())
