"""Read-only tool discovery through the native ISyCo Gateway MCP server."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import sys
import sysconfig
from pathlib import Path
from typing import Any

from isycode.config import PROJECT_ROOT
from isycode.credentials import read_saved_secret
from isycode.gateway_client import GatewayClient


MCP_ROOT_ENV = "ISYCO_GATEWAY_MCP_ROOT"


class GatewayMCPUnavailable(RuntimeError):
    pass


def tool_schema_digest(tool: dict[str, Any]) -> str:
    """Fingerprint the displayed MCP tool schema for request binding."""
    name = tool.get("name")
    schema = tool.get("inputSchema", {})
    canonical = json.dumps({"name": name, "inputSchema": schema}, ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ISyCo isyco-mcp 0.2.3, mcp_gateway_http.py at c1193829 (publisher-approved).
ADAPTER_SHA256 = "b601c37ce9964e4f8f85cfa029523019ae7076d1be12c8e1fa0e4958b1554b15"
_ADAPTER_NAME = "mcp_gateway_http.py"
_MAX_ADAPTER_BYTES = 64 * 1024


def _read_adapter(path: Path) -> bytes:
    def open_nonblocking(name, flags):
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=open_nonblocking) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise GatewayMCPUnavailable("Gateway adapter must be a regular file")
        data = stream.read(_MAX_ADAPTER_BYTES + 1)
    if len(data) > _MAX_ADAPTER_BYTES:
        raise GatewayMCPUnavailable("Gateway adapter exceeds its reviewed size limit")
    # A Windows checkout may use CRLF. Hash and execute the same normalized bytes.
    source = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != ADAPTER_SHA256:
        raise GatewayMCPUnavailable("Gateway adapter differs from the release-approved version")
    return source


def _adapter_candidates():
    configured = os.environ.get(MCP_ROOT_ENV, "").strip()
    if configured:
        yield Path(configured).expanduser() / _ADAPTER_NAME
        return
    package = Path("bridge_core/capabilities/mcp_gateway")
    yield PROJECT_ROOT.parent / package / _ADAPTER_NAME
    yield PROJECT_ROOT.parent.parent / "ISyCo" / package / _ADAPTER_NAME
    yield Path(sysconfig.get_path("purelib")) / _ADAPTER_NAME
    # A tool installed in another venv can supply data. Never run its launcher.
    launcher = shutil.which("isyco-gateway-mcp")
    if launcher:
        prefix = Path(launcher).resolve().parent.parent
        yield prefix / "Lib" / "site-packages" / _ADAPTER_NAME
        yield from sorted(prefix.glob("lib/python*/site-packages/" + _ADAPTER_NAME))


def _verified_adapter() -> bytes:
    for path in _adapter_candidates():
        try:
            return _read_adapter(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise GatewayMCPUnavailable("Gateway adapter could not be verified") from exc
    raise GatewayMCPUnavailable(f"Set {MCP_ROOT_ENV} to the approved Gateway adapter directory")


def gateway_adapter_available() -> bool:
    try:
        _verified_adapter()
    except GatewayMCPUnavailable:
        return False
    return True


MAX_GATEWAY_MCP_BYTES = 4_000_000


async def _communicate_bounded(
    process: asyncio.subprocess.Process,
    payload: bytes,
    *,
    followup: bytes | None = None,
    max_bytes: int = MAX_GATEWAY_MCP_BYTES,
    timeout_s: float,
    timeout_message: str,
    overflow_message: str,
) -> bytes:
    """Write payload to stdin and stream stdout up to max_bytes, killing the child on overflow/timeout."""
    async def _io() -> bytes:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(payload)
        await process.stdin.drain()
        pending = followup
        awaiting_response = pending is not None
        if not awaiting_response:
            process.stdin.close()
        chunks: list[bytes] = []
        total = 0
        while True:
            if awaiting_response:
                try:
                    chunk = await process.stdout.readline()
                except ValueError as exc:
                    raise GatewayMCPUnavailable(overflow_message) from exc
            else:
                chunk = await process.stdout.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise GatewayMCPUnavailable(overflow_message)
            chunks.append(chunk)
            if awaiting_response:
                message = json.loads(chunk)
                if not isinstance(message, dict):
                    raise GatewayMCPUnavailable("Gateway MCP returned an invalid message")
                if pending is not None and message.get("id") == 1:
                    if "result" not in message:
                        raise GatewayMCPUnavailable("Gateway MCP initialization did not succeed")
                    process.stdin.write(pending)
                    await process.stdin.drain()
                    pending = None
                elif pending is None and message.get("id") == 2:
                    awaiting_response = False
                    process.stdin.close()
        await process.wait()
        return b"".join(chunks)

    try:
        return await asyncio.wait_for(_io(), timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        raise GatewayMCPUnavailable(timeout_message) from exc
    except (OSError, ValueError) as exc:
        raise GatewayMCPUnavailable("Gateway MCP communication failed") from exc
    finally:
        if process.stdin is not None:
            process.stdin.close()
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            if process.stdout is not None:
                # Release any buffered pipe data so asyncio can reap the child.
                while await process.stdout.read(65536):
                    pass
            await process.wait()


async def _exchange(method: str, params: dict[str, Any], base_url: str,
                    timeout_s: float) -> dict[str, Any]:
    """Run one exchange against the same verified bytes used to authorize the child."""
    GatewayClient._validate_base_url(base_url)
    source = _verified_adapter()
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2024-11-05", "capabilities": {},
        "clientInfo": {"name": "isycode", "version": "0.1.0"},
    }}
    notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    request = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}

    def frame(message: dict) -> bytes:
        return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"

    first = source + frame(initialize)
    following = frame(notification) + frame(request)
    environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
                   if key in os.environ}
    environment["GATEWAY_BASE_URL"] = base_url
    if method == "tools/call":
        key = os.environ.get("GATEWAY_API_KEY") or read_saved_secret("isyco-gateway", "mcp")
        if key:
            environment["GATEWAY_API_KEY"] = key

    # The isolated runtime consumes only the verified prefix. The remaining
    # stdin bytes are the normal MCP stream; no filesystem path is reopened.
    entry = ("import sys\n"
             "source = sys.stdin.buffer.read(int(sys.argv[1]))\n"
             "exec(compile(source, 'mcp_gateway_http.py', 'exec'))")
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-c", entry, str(len(source)),
        cwd=Path(sys.executable).parent, env=environment, limit=MAX_GATEWAY_MCP_BYTES,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout = await _communicate_bounded(
        process, first, followup=following, timeout_s=timeout_s,
        timeout_message=f"Gateway MCP {method} timed out",
        overflow_message="Gateway MCP returned more than 4 MB of output",
    )
    if process.returncode:
        raise GatewayMCPUnavailable("Gateway MCP process exited unsuccessfully")
    for line in stdout.splitlines():
        response = json.loads(line)
        if isinstance(response, dict) and response.get("id") == 2:
            result = response.get("result")
            if "error" in response or not isinstance(result, dict):
                raise GatewayMCPUnavailable(f"Gateway MCP rejected {method}")
            return result
    raise GatewayMCPUnavailable(f"Gateway MCP did not return a {method} response")


async def discover_gateway_tools(timeout_s: float = 90.0) -> list[dict[str, Any]]:
    """Discover tools without passing credentials or invoking an operation."""
    url = os.environ.get("GATEWAY_URL") or "http://127.0.0.1:8787"
    result = await _exchange("tools/list", {}, url, timeout_s)
    tools = result.get("tools")
    if not isinstance(tools, list):
        raise GatewayMCPUnavailable("Gateway MCP returned an invalid tool catalog")
    return [item for item in tools if isinstance(item, dict)
            and isinstance(item.get("name"), str)]


async def invoke_gateway_tool(name: str, arguments: dict[str, Any], *,
                              base_url: str | None = None,
                              timeout_s: float = 45.0) -> dict[str, Any]:
    """Invoke one explicitly selected Gateway MCP tool over a fresh stdio process.

    Callers must first pass the same immutable request through Workspace
    Authority and ISySentinel and obtain a one-use approval. Discovery never
    grants invocation. The Gateway independently authenticates and authorizes
    the request.
    """
    if not isinstance(name, str) or not name or len(name) > 160:
        raise ValueError("MCP tool name is invalid")
    if not isinstance(arguments, dict):
        raise ValueError("MCP tool arguments must be a JSON object")
    url = base_url or os.environ.get("GATEWAY_URL") or "http://127.0.0.1:8787"
    return await _exchange("tools/call", {"name": name, "arguments": arguments}, url, timeout_s)
