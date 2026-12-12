"""Local MCP servers over stdio, started and called behind Authority and IsySentinel.

Servers come only from the user's own config file
(``~/.config/isycode/mcp.json``), never from the workspace, because starting
one runs a program with the user's privileges. Starting a server needs a
``mcp.local.start`` grant for its exact executable plus a fresh approval of
the exact command; every tool call needs a ``mcp.local.invoke`` grant for that
server plus a fresh approval of the exact arguments. Servers run with a
minimal environment in the workspace folder and stop when ISyCode exits.
Their tool descriptions and results are untrusted data.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from isycode.action_runtime import (
    MCP_ENV_NAME_RE as ENV_NAME_RE, MCP_SERVER_NAME_RE as SERVER_NAME_RE,
    MCP_TOOL_NAME_RE as TOOL_NAME_RE, ActionOutcome, ActionReceipt, ProductActionGate,
    command_argv_valid,
)
from isycode.approvals import ActionApproval, ActionApprovalStore
from isycode.security import ActionRequest
from isycode.workspace_authority import WorkspaceAuthority
from isycode.platform_storage import storage

OWNER_ID = "mcp_local"
MAX_CONFIG_BYTES = 64 * 1024
MAX_SERVERS = 20
MAX_TOOLS_PER_SERVER = 64
MAX_LINE_BYTES = 32 * 1024 * 1024  # Bounded 32 MiB frame ceiling prevents OOM on runaway MCP servers.
START_TIMEOUT_S = 30
CALL_TIMEOUT_S = 120
MAX_CALL_TIMEOUT_S = 3600
# Server-pushed messages that may start a turn, only from servers whose
# mcp.json entry says "wake": true (Claude Code's channel method is reused so
# one server works in both clients).
WAKE_METHODS = frozenset({"notifications/claude/channel", "notifications/isycode/wake"})
MAX_WAKE_CHARS = 4000
WAKE_MIN_INTERVAL_S = 2.0
PROTOCOL_VERSION = "2025-06-18"
BASE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "SHELL")
PLAYWRIGHT_COMMAND = ("npx", "-y", "@playwright/mcp@0.0.83")
PLAYWRIGHT_READ_TOOL = "browser_snapshot"


def process_environment(config_env: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Fixed base environment plus the keys the user wrote in mcp.json.

    Provider keys and the rest of the host environment are not copied. A value
    is present only when that mcp.json entry names it.
    """
    env = {key: os.environ[key] for key in BASE_ENV_KEYS if key in os.environ}
    env.update(dict(config_env))
    return env


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "isycode" / "mcp.json"


@dataclass(frozen=True)
class ServerConfig:
    name: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    wake: bool = False
    call_timeout_s: float = CALL_TIMEOUT_S

    @property
    def digest(self) -> str:
        # Env values may be secrets: only their names and a digest are bound.
        fields: list[Any] = [self.name, self.argv, self.env]
        extras = {key: value for key, value in (("wake", self.wake),
                                                ("call_timeout_s", self.call_timeout_s))
                  if value != {"wake": False, "call_timeout_s": CALL_TIMEOUT_S}[key]}
        if extras:  # older entries keep their digest, so their grants stay valid
            fields.append(extras)
        material = json.dumps(fields, ensure_ascii=False)
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def load_config(path: Path | None = None) -> dict[str, ServerConfig]:
    """``{"servers": {"name": {"command": ["prog", "arg"], "env": {"KEY": "value"},
    "wake": false, "call_timeout_s": 120}}}``.

    ``wake`` lets the server's pushed messages start a turn; ``call_timeout_s``
    (1..3600) bounds each tool call, e.g. a long ``wait_for_change``.
    """
    path = path or config_path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size > MAX_CONFIG_BYTES):
        raise ValueError(f"{path} must be a regular file under 64 KiB")
    if os.name == "posix" and info.st_mode & 0o022:
        raise ValueError(f"{path} must not be writable by other users")
    if os.name == "nt" and not storage.private(path):
        raise ValueError(f"{path} must have a private Windows owner and DACL")
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(servers, dict) or len(servers) > MAX_SERVERS:
        raise ValueError('mcp.json needs a "servers" object with at most 20 entries')
    result = {}
    for name, entry in servers.items():
        command = entry.get("command") if isinstance(entry, dict) else None
        env = entry.get("env", {}) if isinstance(entry, dict) else None
        argv = tuple(command) if isinstance(command, list) else None
        if (not isinstance(name, str) or not SERVER_NAME_RE.match(name)
                or not command_argv_valid(argv) or not isinstance(env, dict)
                or not all(isinstance(k, str) and ENV_NAME_RE.match(k) and isinstance(v, str)
                           and "\x00" not in v for k, v in env.items())):
            raise ValueError(f"MCP server {name!r} has an invalid name, command or env")
        wake = entry.get("wake", False)
        timeout = entry.get("call_timeout_s", CALL_TIMEOUT_S)
        if (not isinstance(wake, bool) or isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or not 1 <= timeout <= MAX_CALL_TIMEOUT_S):
            raise ValueError(f"MCP server {name!r} needs a boolean wake and call_timeout_s "
                             f"between 1 and {MAX_CALL_TIMEOUT_S}")
        result[name] = ServerConfig(name, argv, tuple(sorted(env.items())), wake, float(timeout))
    return result


def resolve_executable(argv0: str) -> str:
    found = shutil.which(argv0) if "/" not in argv0 else argv0
    if not found:
        raise ValueError(f"{argv0!r} was not found on PATH")
    resolved = Path(found).expanduser().resolve(strict=True)
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError(f"{argv0!r} is not an executable file")
    return str(resolved)


def function_name(server: str, tool: str) -> str:
    """Provider-safe function name: only letters, digits, "_" and "-", at most 64 chars."""
    raw = f"mcp__{server}__{tool}"
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", raw)
    if len(raw) <= 64 and raw == safe and "__" not in server:
        return raw
    suffix = hashlib.sha256(json.dumps([server, tool]).encode()).hexdigest()[:12]
    return f"{safe[:50]}__{suffix}"


def visible_tools(config: ServerConfig, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Limit the pinned Playwright preset to a read-only current-page snapshot."""
    if config.argv != PLAYWRIGHT_COMMAND:
        return tools
    result = []
    for tool in tools:
        if tool.get("name") == PLAYWRIGHT_READ_TOOL:
            result.append({**tool, "description": (
                "Read the current page in the visible Playwright browser. "
                "Open the page yourself first; this action cannot navigate, click, or enter data. "
                "The snapshot is filtered and treated as untrusted content." )})
    return result


@dataclass
class MCPSession:
    config: ServerConfig
    process: asyncio.subprocess.Process
    tools: list[dict[str, Any]] = field(default_factory=list)
    instructions: str = ""
    next_id: int = 1
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Called with (method, params) for server notifications; None drops them.
    on_notification: Callable[[str, dict], None] | None = None
    pending: dict[int, asyncio.Future] = field(default_factory=dict)
    reader: asyncio.Task | None = None

    async def request(self, method: str, params: dict | None, timeout: float) -> Any:
        """One reader owns stdout for the whole session, so messages a server
        sends between calls (wake notifications) are read, and concurrent
        calls are matched to their replies by id."""
        if self.reader is None:
            self.reader = asyncio.create_task(self._read_loop())
        request_id = self.next_id
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            async with self.lock:
                await self._send({"jsonrpc": "2.0", "id": request_id, "method": method,
                                  "params": params or {}})
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self.pending.pop(request_id, None)

    async def _read_loop(self) -> None:
        error: BaseException = RuntimeError("MCP server closed its output")
        try:
            while True:
                message = await self._read_message()
                if message is None:
                    continue
                if "method" in message and "id" in message:
                    await self._answer_server_request(message)
                    continue
                if "method" in message:
                    params = message.get("params")
                    if self.on_notification is not None and isinstance(message["method"], str):
                        try:
                            self.on_notification(message["method"],
                                                 params if isinstance(params, dict) else {})
                        except Exception:  # a listener bug never kills the session
                            pass
                    continue
                future = self.pending.get(message.get("id"))
                if future is None or future.done():
                    continue
                if "error" in message:
                    detail = message["error"] if isinstance(message["error"], dict) else {}
                    future.set_exception(RuntimeError(
                        f"MCP error: {str(detail.get('message', 'unknown'))[:200]}"))
                else:
                    future.set_result(message.get("result"))
        except RuntimeError as exc:
            error = exc
        except asyncio.CancelledError:
            error = RuntimeError("MCP session stopped")
            raise
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(error)

    async def notify(self, method: str) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": {}})

    async def _send(self, message: dict) -> None:
        if self.process.stdin is None or self.process.returncode is not None:
            raise RuntimeError("MCP server is not running")
        self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
        await self.process.stdin.drain()

    async def _read_message(self) -> dict | None:
        """Next JSON object on stdout; None for noise. Raises when the stream ends."""
        try:
            line = await self.process.stdout.readline()
        except (asyncio.LimitOverrunError, ValueError) as exc:
            # readline may leave a paused pipe. Drain concurrently with stop
            # so asyncio can reap the child even when its output filled the pipe.
            async def discard() -> None:
                while await self.process.stdout.read(65536):
                    pass

            drain = asyncio.create_task(discard())
            try:
                await self.stop()
                await asyncio.wait_for(drain, timeout=1)
            except (TimeoutError, OSError):
                pass
            finally:
                drain.cancel()
                await asyncio.gather(drain, return_exceptions=True)
            raise RuntimeError("MCP server response exceeded maximum message size") from exc
        if not line:
            raise RuntimeError("MCP server closed its output")
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            return None  # servers may log noise on stdout
        return message if isinstance(message, dict) else None

    async def _answer_server_request(self, message: dict) -> None:
        # Server-to-client requests (ping, roots, sampling): answer
        # ping, refuse everything else. No capability is offered.
        reply = ({"jsonrpc": "2.0", "id": message["id"], "result": {}}
                 if message["method"] == "ping" else
                 {"jsonrpc": "2.0", "id": message["id"],
                  "error": {"code": -32601, "message": "not supported by ISyCode"}})
        async with self.lock:
            await self._send(reply)

    async def _receive(self, request_id: int) -> Any:
        """Read until one reply, without the session reader (startup probes, tests)."""
        while True:
            message = await self._read_message()
            if message is None:
                continue
            if "method" in message and "id" in message:
                await self._answer_server_request(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"] if isinstance(message["error"], dict) else {}
                raise RuntimeError(f"MCP error: {str(error.get('message', 'unknown'))[:200]}")
            return message.get("result")

    async def stop(self) -> None:
        reader, self.reader = self.reader, None
        if reader is not None and reader is not asyncio.current_task() and not reader.done():
            reader.cancel()
        if self.process.returncode is not None:
            return
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, AttributeError):
            self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=3)
        except asyncio.TimeoutError:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, AttributeError):
                self.process.kill()
            await self.process.wait()


@dataclass(frozen=True)
class StartPreview:
    request: ActionRequest
    config: ServerConfig


@dataclass(frozen=True)
class CallPreview:
    request: ActionRequest
    server: str
    tool: str
    arguments: dict


MAX_RESULT_CONTENT_BYTES = 2_000_000
MAX_RESULT_CONTENT_ITEMS = 200


class MCPResultLimitError(RuntimeError):
    """An MCP result exceeded the bounded content accepted by the client."""


def _bounded_utf8_size(value: str, remaining: int) -> int:
    """Count UTF-8 bytes without allocating another attacker-sized buffer."""
    size = 0
    for character in value:
        codepoint = ord(character)
        size += (1 if codepoint <= 0x7F else
                 2 if codepoint <= 0x7FF else
                 3 if codepoint <= 0xFFFF else 4)
        if size > remaining:
            raise MCPResultLimitError("MCP tool result exceeded the 2 MB content limit")
    return size


def _bounded_result_data(result: Any, preview: CallPreview,
                         browser_read: bool, is_error: bool) -> dict:
    content = result.get("content", []) if isinstance(result, dict) else []
    if not isinstance(content, list):
        raise MCPResultLimitError("MCP tool result content is not a list")
    if len(content) > MAX_RESULT_CONTENT_ITEMS:
        raise MCPResultLimitError("MCP tool result exceeded the 200 item content limit")

    content_bytes = 0

    def bounded_text(item: dict) -> str:
        nonlocal content_bytes
        text = item.get("text", "")
        if not isinstance(text, str):
            raise MCPResultLimitError("MCP tool result contains invalid text content")
        content_bytes += _bounded_utf8_size(
            text, MAX_RESULT_CONTENT_BYTES - content_bytes)
        return text

    def omitted_content(item: dict) -> str:
        item_type = item.get("type")
        label = (item_type if isinstance(item_type, str)
                 and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", item_type)
                 else "content")
        return f"[{label} omitted]"

    if browser_read:
        def browser_items():
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text":
                    yield bounded_text(item)
                else:
                    yield omitted_content(item)

        if is_error:
            input_chars = 0
            item_count = 0
            for text in browser_items():
                if item_count:
                    input_chars += 1
                item_count += 1
                input_chars += len(text)
            return {"server": preview.server, "tool": preview.tool,
                    "text": "", "input_chars": input_chars, "filtered_chars": 0,
                    "truncated": False, "untrusted": True,
                    "browser_read": True, "is_error": True}
        from isycode.browser_read import filter_accessibility_snapshots
        filtered = filter_accessibility_snapshots(browser_items())
        return {"server": preview.server, "tool": preview.tool,
                **filtered,
                "browser_read": True, "is_error": False}

    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append(bounded_text(item))
            continue
        parts.append(omitted_content(item))
    payload = {"server": preview.server, "tool": preview.tool,
               "truncated": False, "is_error": is_error}
    # Keep the server's data below the transport envelope. Never promote its
    # fields to trusted flags such as browser_read, tool, or server.
    text = "\n".join(parts)
    structured = result.get("structuredContent") if isinstance(result, dict) else None
    if not isinstance(structured, (dict, list)) and len(parts) == 1 and text.lstrip().startswith(("{", "[")):
        try:
            structured = json.loads(text)
        except (ValueError, RecursionError):
            pass
    if isinstance(structured, (dict, list)):
        try:
            encoded = json.dumps(structured, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            if len(encoded.encode()) > MAX_RESULT_CONTENT_BYTES:
                raise MCPResultLimitError("MCP structured result exceeded the content limit")
        except (ValueError, RecursionError) as exc:
            raise MCPResultLimitError("MCP structured result is invalid") from exc
        payload["structuredContent"] = structured if isinstance(structured, dict) else {"items": structured}
        if isinstance(structured, dict) and (structured.get("error") or structured.get("isError") is True):
            payload["is_error"] = True
    elif is_error:
        validation = re.search(r"\bvalidation errors? for\b|\bpydantic\b", text, re.I)
        payload["structuredContent"] = {"error": {
            "code": "invalid_arguments" if validation else "mcp_error",
            "message": text[:1000],
        }}
        payload["truncated"] = len(text) > 1000
    else:
        payload["text"] = text
    return payload


class LocalMCPOwner:
    """The only execution owner for mcp.local.start and mcp.local.invoke."""

    def __init__(self, root: Path, authority: WorkspaceAuthority,
                 approvals: ActionApprovalStore):
        self.root = root.resolve(strict=True)
        self.authority = authority
        self.approvals = approvals
        self.gate = ProductActionGate(self.root, authority, owner_id=OWNER_ID)
        self.sessions: dict[str, MCPSession] = {}
        # (server, content, meta) for wake messages; set by the TUI.
        self.on_wake: Callable[[str, str, dict[str, str]], None] | None = None
        self._last_wake: dict[str, float] = {}
        self._held_wakes: dict[str, list[tuple[str, dict[str, str]]]] = {}

    # ── start ────────────────────────────────────────────────────

    def prepare_start(self, name: str, configs: dict[str, ServerConfig] | None = None) -> StartPreview:
        configs = load_config() if configs is None else configs
        config = configs.get(name)
        if config is None:
            raise ValueError(f"no MCP server named {name!r} in {config_path()}")
        request = ActionRequest(
            "mcp.local.start", self.root, name,
            {"server": name, "argv": config.argv, "executable": resolve_executable(config.argv[0]),
             "cwd": str(self.root), "env_keys": tuple(key for key, _ in config.env),
             "config_sha256": config.digest,
             **({"wake": True} if config.wake else {})},
            execution_owner="mcp_local")
        return StartPreview(request, config)

    async def start(self, preview: StartPreview, approval: ActionApproval | None) -> ActionOutcome:
        request, config = preview.request, preview.config
        name = config.name
        if name in self.sessions and self.sessions[name].process.returncode is None:
            return ActionOutcome("MCP server already running.", "DENY", None, "server is already running")
        try:
            executable = resolve_executable(config.argv[0])
        except (OSError, ValueError) as exc:
            return ActionOutcome("MCP server denied.", "DENY", None, str(exc)[:200])
        if executable != request.parameters["executable"]:
            return ActionOutcome("MCP server denied.", "DENY", None,
                                 "the executable changed after review")
        _, decision = self.gate.authorize(request, approvals=self.approvals, approval=approval)
        if not decision.allowed:
            return ActionOutcome("MCP server denied.", "DENY", None,
                                 "; ".join(c.reason for c in decision.checks if not c.passed))
        env = process_environment(config.env)
        try:
            process = await asyncio.create_subprocess_exec(
                executable, *config.argv[1:], cwd=self.root, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=MAX_LINE_BYTES,
                start_new_session=True)
        except OSError as exc:
            return ActionOutcome("MCP server could not start.", "ERROR", None, type(exc).__name__)
        session = MCPSession(config, process)
        if config.wake:
            session.on_notification = lambda method, params: self._wake(name, method, params)
        try:
            init_result = await session.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "isycode", "version": "0.1.0"}}, START_TIMEOUT_S)
            await session.notify("notifications/initialized")
            listed = await session.request("tools/list", {}, START_TIMEOUT_S)
        except (asyncio.TimeoutError, RuntimeError, OSError, ValueError) as exc:
            await session.stop()
            return ActionOutcome("MCP server handshake failed.", "ERROR", None,
                                 f"{type(exc).__name__}: {str(exc)[:160]}")
        raw_instructions = (init_result or {}).get("instructions") if isinstance(init_result, dict) else None
        if isinstance(raw_instructions, str) and raw_instructions.strip():
            session.instructions = raw_instructions.strip()[:4000]
        tools = []
        for tool in (listed or {}).get("tools", [])[:MAX_TOOLS_PER_SERVER]:
            if (isinstance(tool, dict) and isinstance(tool.get("name"), str)
                    and TOOL_NAME_RE.match(tool["name"])):
                schema = tool.get("inputSchema")
                tools.append({"name": tool["name"],
                              "description": str(tool.get("description", ""))[:1000],
                              "inputSchema": schema if isinstance(schema, dict) else
                              {"type": "object", "properties": {}}})
        tools = visible_tools(config, tools)
        session.tools = tools
        outcome = self._finish(request, {"server": name, "tools": [tool["name"] for tool in tools]},
                               f"{name} started with {len(tools)} tools")
        if outcome.decision == "ALLOW":
            self.sessions[name] = session
        else:
            await session.stop()
        return outcome

    # ── tools ────────────────────────────────────────────────────

    def _functions(self):
        # Resolve exactly the same live, unambiguous set that was advertised.
        functions = {}
        for name, session in self.sessions.items():
            if session.process.returncode is not None:
                continue
            for tool in session.tools:
                function = function_name(name, tool["name"])
                functions[function] = None if function in functions else (name, tool)
        return {key: value for key, value in functions.items() if value is not None}

    def chat_tools(self) -> list[dict]:
        """Running servers' tools as function definitions (descriptions are untrusted)."""
        return [{"type": "function", "function": {
            "name": function,
            "description": (f"[MCP server {name}; untrusted description] " + tool["description"])[:1000],
            "parameters": tool["inputSchema"]}}
            for function, (name, tool) in sorted(self._functions().items())]

    def session_instructions(self) -> str:
        """Compact server instructions advertised during MCP initialize."""
        parts = []
        for name, session in sorted(self.sessions.items()):
            if session.process.returncode is None and session.instructions:
                parts.append(f"[{name}] {session.instructions}")
        return "\n".join(parts)[:6000]

    def resolve_function(self, function: str) -> tuple[str, str] | None:
        match = self._functions().get(function)
        return (match[0], match[1]["name"]) if match else None

    def prepare_call(self, server: str, tool: str, arguments: Any) -> CallPreview:
        session = self.sessions.get(server)
        if session is None or session.process.returncode is not None:
            raise ValueError(f"MCP server {server!r} is not running")
        if tool not in {item["name"] for item in session.tools}:
            raise ValueError(f"{server} has no tool named {tool!r}")
        if not isinstance(arguments, dict):
            raise ValueError("MCP tool arguments must be a JSON object")
        encoded = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        if len(encoded) > 64 * 1024:
            raise ValueError("MCP tool arguments exceed 64 KiB")
        request = ActionRequest(
            "mcp.local.invoke", self.root, server,
            {"server": server, "tool": tool, "config_sha256": session.config.digest,
             "arguments_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest()},
            execution_owner="mcp_local")
        return CallPreview(request, server, tool, json.loads(encoded))

    async def call(self, preview: CallPreview, approval: ActionApproval | None) -> ActionOutcome:
        session = self.sessions.get(preview.server)
        if session is None or session.process.returncode is not None:
            return ActionOutcome("MCP call denied.", "DENY", None, "server is not running")
        if session.config.digest != preview.request.parameters["config_sha256"]:
            return ActionOutcome("MCP call denied.", "DENY", None, "server changed after review")
        _, decision = self.gate.authorize(preview.request, approvals=self.approvals,
                                          approval=approval)
        if not decision.allowed:
            return ActionOutcome("MCP call denied.", "DENY", None,
                                 "; ".join(c.reason for c in decision.checks if not c.passed))
        try:
            result = await session.request("tools/call", {"name": preview.tool,
                                                          "arguments": preview.arguments},
                                           session.config.call_timeout_s)
        except (asyncio.TimeoutError, RuntimeError, OSError) as exc:
            return ActionOutcome("MCP call failed.", "ERROR", None,
                                 f"{type(exc).__name__}: {str(exc)[:160]}")
        is_error = bool(result.get("isError")) if isinstance(result, dict) else False
        browser_read = (session.config.argv == PLAYWRIGHT_COMMAND
                        and preview.tool == PLAYWRIGHT_READ_TOOL)
        try:
            data = _bounded_result_data(result, preview, browser_read, is_error)
        except MCPResultLimitError as exc:
            await self.stop(preview.server)
            return ActionOutcome("MCP call failed.", "ERROR", None, str(exc))
        is_error = data["is_error"]
        return self._finish(
            preview.request, data,
            f"{preview.server}.{preview.tool} returned error" if is_error
            else f"{preview.server}.{preview.tool} returned",
            outcome="FAILURE" if is_error else "SUCCESS",
        )

    async def stop(self, name: str) -> bool:
        session = self.sessions.pop(name, None)
        if session is None:
            return False
        await session.stop()
        return True

    async def stop_all(self) -> None:
        for name in list(self.sessions):
            await self.stop(name)

    def _wake(self, server: str, method: str, params: dict) -> None:
        """A wake-enabled server pushed a message: hand it to the TUI as data.

        Bounded and rate limited per server; the content is untrusted and
        never carries authority (the turn it starts re-checks every grant)."""
        if method not in WAKE_METHODS or self.on_wake is None:
            return
        content = params.get("content")
        if not isinstance(content, str) or not content.strip():
            return
        raw_meta = params.get("meta")
        meta = ({str(k)[:64]: str(v)[:200] for k, v in list(raw_meta.items())[:16]}
                if isinstance(raw_meta, dict) else {})
        held = self._held_wakes.setdefault(server, [])
        held.append((content, meta))
        wait = self._last_wake.get(server, -WAKE_MIN_INTERVAL_S) + WAKE_MIN_INTERVAL_S - time.monotonic()
        if wait <= 0:
            self._flush_wakes(server)
        elif len(held) == 1:  # bursts are coalesced into one later turn, never dropped
            asyncio.get_running_loop().call_later(wait, self._flush_wakes, server)

    def _flush_wakes(self, server: str) -> None:
        held = self._held_wakes.pop(server, [])
        if not held or self.on_wake is None:
            return
        self._last_wake[server] = time.monotonic()
        content = "\n\n".join(text for text, _ in held)
        if len(content) > MAX_WAKE_CHARS:
            content = content[:MAX_WAKE_CHARS - 1] + "…"
        meta = {**held[-1][1], **({"coalesced": str(len(held))} if len(held) > 1 else {})}
        self.on_wake(server, content, meta)

    def _finish(self, request: ActionRequest, result: dict, reason: str,
                *, outcome: str = "SUCCESS") -> ActionOutcome:
        text = json.dumps(result, ensure_ascii=False, sort_keys=True)
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), request.action_id, request.digest,
                                "ALLOW", outcome, hashlib.sha256(text.encode("utf-8")).hexdigest())
        if (not receipt.verify(request, text, allow_failure=True)
                or not self.gate.persist_receipt(request, receipt)):
            return ActionOutcome("MCP receipt could not be persisted.", "NOT_VERIFIABLE", None,
                                 "durable action journal is unavailable")
        return ActionOutcome(text, "ALLOW", receipt, reason)


__all__ = ["CallPreview", "LocalMCPOwner", "ServerConfig", "StartPreview", "config_path",
           "function_name", "load_config", "resolve_executable", "PLAYWRIGHT_COMMAND",
           "PLAYWRIGHT_READ_TOOL", "visible_tools"]
