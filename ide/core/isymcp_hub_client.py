"""Native async stdio JSON-RPC client for ISyMCP Hub (`isymcp-hub connect`).

Allows ISyCode IDE's agent and composite motors to discover, describe, and
execute tools exposed by any MCP server registered in the local ISyMCP Hub.
"""

from __future__ import annotations

import asyncio
from isycode_ide import __version__
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_BASE_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "USER",
    "SHELL",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
)
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_SUMMARY_CACHE: dict[tuple[str, int | None, tuple[str, ...]], tuple[float, dict[str, Any]]] = {}
_SUMMARY_TTL_SECONDS = 45.0
_MAX_RPC_LINE = 1024 * 1024  # A complete JSON-RPC response is one stdio line.


def clear_hub_summary_cache() -> None:
    """Drop cached hub summaries when configuration or discovery enablement changes."""
    _SUMMARY_CACHE.clear()


def _active_home() -> Path:
    return Path.home().resolve()


def mcp_config_path() -> Path:
    """Return the active OS account's MCP configuration file path."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        base = Path(xdg).expanduser()
        if base.is_absolute():
            return base / "isycode" / "mcp.json"
    return _active_home() / ".config" / "isycode" / "mcp.json"


def _default_hub_candidates() -> tuple[Path, ...]:
    home = _active_home()
    return (
        home / ".codex-web-http" / "bin" / "isymcp-hub",
        home / ".local" / "bin" / "isymcp-hub",
    )


def _trusted_config_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if os.name == "posix":
        uid = os.getuid()
        if info.st_uid not in {uid, 0}:
            return False
        if info.st_mode & 0o002:
            return False
        if info.st_uid == 0 and (info.st_mode & 0o020):
            return False
    return True


def _resolve_trusted_executable(program: str) -> str | None:
    if not isinstance(program, str) or not program.strip() or "\0" in program:
        return None
    raw = Path(program).expanduser()
    if raw.is_absolute() or "/" in program:
        candidate = raw
    else:
        found = shutil.which(program)
        if not found:
            return None
        candidate = Path(found)
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK):
        return None
    if os.name == "posix":
        uid = os.getuid()
        if info.st_uid not in {uid, 0}:
            return None
        if info.st_mode & 0o002:
            return None
        if info.st_uid == 0 and (info.st_mode & 0o020):
            return None
    return str(resolved)


def mcp_process_environment(env_extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Minimal allowlisted child environment plus explicit per-server entries."""
    env = {key: os.environ[key] for key in _BASE_ENV_KEYS if key in os.environ}
    if env_extra:
        for key, value in env_extra.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if not _ENV_KEY_RE.fullmatch(key) or "\0" in value:
                continue
            env[key] = value
    return env


def _load_mcp_servers_map() -> tuple[bool, dict[str, Any] | None]:
    """Return (config_exists, servers_dict_or_None_on_error)."""
    cfg_path = mcp_config_path()
    if not cfg_path.exists() and not cfg_path.is_symlink():
        return False, {}
    if not _trusted_config_file(cfg_path):
        return True, None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw = data.get("mcpServers") or data.get("servers") or {}
        if not isinstance(raw, dict):
            return True, None
        return True, raw
    except Exception:
        return True, None


def resolve_hub_command() -> list[str] | None:
    """Resolve `isymcp-hub connect` for the active OS account; explicit disabled is terminal."""
    cfg_exists, servers = _load_mcp_servers_map()
    if cfg_exists:
        if servers is None:
            return None
        if "isymcp-hub" in servers:
            spec = servers.get("isymcp-hub")
            if not isinstance(spec, dict) or spec.get("disabled"):
                return None
            cmd = spec.get("command")
            if isinstance(cmd, list) and cmd:
                exe = _resolve_trusted_executable(str(cmd[0]))
                if exe:
                    return [exe, *[str(x) for x in cmd[1:]]]
                return None
            if isinstance(cmd, str) and cmd:
                exe = _resolve_trusted_executable(cmd)
                if exe:
                    args = spec.get("args") or ["connect"]
                    return [exe, *[str(a) for a in args]]
                return None
            return None
    for candidate in _default_hub_candidates():
        exe = _resolve_trusted_executable(str(candidate))
        if exe:
            return [exe, "connect"]
    return None


def _extract_mcp_text(result: dict[str, Any]) -> str:
    """Extract readable text from an MCP tools/call result payload."""
    if not isinstance(result, dict):
        return str(result)
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, dict):
                parts.append(json.dumps(item, ensure_ascii=False))
        if parts:
            return "\n".join(parts)
    return json.dumps(result, ensure_ascii=False)


def load_local_mcp_servers() -> dict[str, dict[str, Any]]:
    """Load standalone non-disabled stdio MCP server entries for the active OS account."""
    cfg_exists, raw = _load_mcp_servers_map()
    if not cfg_exists or not raw:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict) or spec.get("disabled") or name == "isymcp-hub":
            continue
        cmd = spec.get("command")
        if isinstance(cmd, list) and cmd:
            exe = _resolve_trusted_executable(str(cmd[0]))
            if not exe:
                continue
            argv = [exe, *[str(x) for x in cmd[1:]]]
        elif isinstance(cmd, str) and cmd:
            exe = _resolve_trusted_executable(cmd)
            if not exe:
                continue
            argv = [exe, *[str(a) for a in (spec.get("args") or [])]]
        else:
            continue
        env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
        out[name] = {
            "command": argv,
            "env": {str(k): str(v) for k, v in env.items() if isinstance(k, str) and _ENV_KEY_RE.fullmatch(k)},
        }
    return out


class ISyMCPHubClient:
    """One-shot or short-lived async JSON-RPC client over `isymcp-hub connect` or local stdio MCPs."""

    def __init__(self, command: list[str] | None = None):
        self.command = resolve_hub_command() if command is None else (list(command) or None)

    @property
    def available(self) -> bool:
        return bool(self.command) or bool(load_local_mcp_servers())

    async def _call_stdio_mcp(
        self,
        command: list[str],
        method: str,
        params: dict[str, Any] | None = None,
        *,
        env_extra: dict[str, str] | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        env = mcp_process_environment(env_extra)
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_MAX_RPC_LINE,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None

        async def _send(payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            proc.stdin.write(raw)
            await proc.stdin.drain()

        async def _read_response(expected_id: int) -> dict[str, Any]:
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError as exc:
                    raise RuntimeError("La respuesta MCP supera el límite de 1 MiB por línea.") from exc
                if not line:
                    err_txt = ""
                    if proc.stderr is not None:
                        try:
                            err_b = await asyncio.wait_for(proc.stderr.read(), timeout=0.5)
                            err_txt = err_b.decode("utf-8", "replace").strip()
                        except Exception:
                            pass
                    raise RuntimeError(f"MCP cerró stdout inesperadamente. {err_txt}".strip())
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == expected_id:
                    return msg

        async def _session() -> dict[str, Any]:
            await _send({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "isycode-ide", "version": __version__},
                },
            })
            init_resp = await _read_response(1)
            if "error" in init_resp:
                return {"ok": False, "error": f"MCP init error: {init_resp['error']}"}
            await _send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            await _send({"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}})
            call_resp = await _read_response(2)
            if "error" in call_resp:
                return {"ok": False, "error": json.dumps(call_resp["error"], ensure_ascii=False)}
            res = call_resp.get("result") or {}
            is_err = bool(res.get("isError", False)) if isinstance(res, dict) else False
            text = _extract_mcp_text(res) if method == "tools/call" else json.dumps(res, ensure_ascii=False)
            return {"ok": not is_err, "text": text, "raw": res}

        try:
            return await asyncio.wait_for(_session(), timeout=timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"ISYMCP_HUB_TIMEOUT: {method} excedió {timeout:.0f}s."}
        except Exception as exc:
            return {"ok": False, "error": f"ISYMCP_HUB_ERROR: {type(exc).__name__}: {exc}"}
        finally:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    async def call_hub_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        """Call one of ISyMCP Hub's meta-tools (`hub_discover`, `hub_describe`, `hub_execute`)."""
        if not self.command:
            return {
                "ok": False,
                "error": "ISYMCP_HUB_UNAVAILABLE: no se encontró el binario isymcp-hub en esta máquina.",
            }
        return await self._call_stdio_mcp(
            self.command,
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
            timeout=timeout,
        )

    async def discover(
        self,
        *,
        server: str | None = None,
        query: str | None = None,
        include_idle: bool = False,
        limit: int = 30,
    ) -> dict[str, Any]:
        local_servers = load_local_mcp_servers()
        if server and server in local_servers and server != "isymcp":
            spec = local_servers[server]
            res = await self._call_stdio_mcp(spec["command"], "tools/list", {}, env_extra=spec["env"], timeout=20.0)
            if res.get("ok"):
                tools = (res.get("raw") or {}).get("tools") or []
                compact = [{"name": t.get("name", ""), "description": (t.get("description") or "")[:180]} for t in tools[:limit] if isinstance(t, dict)]
                return {"ok": True, "text": json.dumps({"server": server, "source": "mcp.json", "tools": compact}, ensure_ascii=False)}
            return res
        args: dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
        if server:
            args["server"] = server
        if query:
            args["query"] = query
        if include_idle:
            args["include_idle"] = True
        return await self.call_hub_tool("hub_discover", args, timeout=20.0)

    async def describe(self, server: str, tool: str) -> dict[str, Any]:
        local_servers = load_local_mcp_servers()
        if server in local_servers and server != "isymcp":
            spec = local_servers[server]
            res = await self._call_stdio_mcp(spec["command"], "tools/list", {}, env_extra=spec["env"], timeout=20.0)
            if not res.get("ok"):
                return res
            for item in (res.get("raw") or {}).get("tools") or []:
                if isinstance(item, dict) and item.get("name") == tool:
                    return {"ok": True, "text": json.dumps(item, ensure_ascii=False)}
            return {"ok": False, "error": f"Tool '{tool}' no encontrada en servidor local '{server}'."}
        found = await self.call_hub_tool("hub_describe", {"server": server, "tool": tool}, timeout=15.0)
        if not found.get("ok") and "unknown_tool" in str(found.get("text") or ""):
            home = await self._home_of(tool)
            if home and home != server:
                moved = await self.call_hub_tool("hub_describe", {"server": home, "tool": tool}, timeout=15.0)
                if moved.get("ok"):
                    moved["text"] = f'[{tool} vive en "{home}", no en "{server}"; usa ese server]\n' + str(moved.get("text", ""))
                    return moved
        return found

    async def _home_of(self, tool: str) -> str | None:
        """The one server that has a tool with exactly this name; None when there is doubt."""
        answer = await self.call_hub_tool("hub_discover", {"query": tool, "limit": 20}, timeout=15.0)
        try:
            matches = json.loads(answer.get("text") or "{}").get("matches") or []
            homes = {str(item.get("server")) for item in matches if item.get("tool") == tool}
        except (ValueError, AttributeError):
            return None
        return homes.pop() if len(homes) == 1 else None

    async def execute_chain(self, steps, select=None, *, timeout: float = 65.0) -> dict[str, Any]:
        """ISyMCP ExecuteChain: bounded read-only MCP reads in one hub call."""
        arguments: dict[str, Any] = {"steps": steps}
        if select is not None:
            arguments["select"] = select
        return await self.call_hub_tool("executechain", arguments, timeout=timeout)

    async def execute(self, server: str, tool: str, arguments: dict[str, Any] | None = None, *, timeout: float = 60.0) -> dict[str, Any]:
        local_servers = load_local_mcp_servers()
        if server in local_servers and server != "isymcp":
            spec = local_servers[server]
            return await self._call_stdio_mcp(
                spec["command"],
                "tools/call",
                {"name": tool, "arguments": arguments or {}},
                env_extra=spec["env"],
                timeout=timeout,
            )
        return await self.call_hub_tool(
            "hub_execute",
            {"server": server, "tool": tool, "arguments": arguments or {}},
            timeout=timeout,
        )


async def get_hub_summary_cached(*, approved: bool = False, discovery_enabled: bool = True) -> dict[str, Any] | None:
    """Return a scoped cached summary of ISyMCP Hub servers only when explicitly authorized."""
    if not approved or not discovery_enabled:
        return None
    cfg_path = mcp_config_path()
    try:
        mtime_ns = cfg_path.stat().st_mtime_ns if cfg_path.exists() else None
    except OSError:
        mtime_ns = None
    cmd = resolve_hub_command()
    cache_key = (str(cfg_path), mtime_ns, tuple(cmd or ()))
    now = time.monotonic()
    cached = _SUMMARY_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) < _SUMMARY_TTL_SECONDS:
        return cached[1]
    client = ISyMCPHubClient(command=cmd or [])
    if not client.available:
        summary = {"available": False, "servers": []}
        _SUMMARY_CACHE[cache_key] = (now, summary)
        return summary
    servers: list[dict[str, Any]] = []
    if client.command:
        resp = await client.discover(limit=30)
        if not resp.get("ok"):
            summary = {"available": True, "servers": [], "note": resp.get("error", "")[:160]}
            _SUMMARY_CACHE[cache_key] = (now, summary)
            return summary
        try:
            parsed = json.loads(resp.get("text", "{}"))
            for item in parsed.get("servers", [])[:20]:
                if isinstance(item, dict):
                    servers.append({
                        "name": item.get("name", ""),
                        "state": item.get("state", ""),
                        "tools": item.get("tools", 0),
                    })
        except Exception:
            pass
    seen_names = {s.get("name") for s in servers}
    for local_name in sorted(load_local_mcp_servers()):
        if local_name not in seen_names:
            servers.append({"name": local_name, "state": "local_mcp_json", "tools": "stdio"})
    summary = {"available": True, "servers": servers}
    _SUMMARY_CACHE[cache_key] = (now, summary)
    return summary
