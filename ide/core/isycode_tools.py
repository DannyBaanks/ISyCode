"""Native ISyCode repo & ecosystem tools for the agent runtime.

All read-only tools are safe in PLAN and CODER modes.
Mutating file tools (mkdir, move_file, delete_file) enforce strict workspace
containment and require CODER mode + explicit operator approval.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.ide_state import project_state, state_lock
from core.proposals import ProposalError
from core.runtime.base import ExecutionResult
from core.sensitive_paths import (
    git_sensitive_excludes,
    has_sensitive_path_part,
    is_sensitive_path_name,
)

READONLY_ISYCODE_TOOLS = {
    "isycode_git_status",
    "isycode_git_diff",
    "isycode_git_log",
    "isycode_worktrees",
    "isycode_isymem_recall",
    "isycode_mcp_servers",
    "isycode_mcp_discover",
    "isycode_mcp_describe",
    "isycode_mcp_chain",
    "isycode_motor",
    "isycode_attachment_inspect",
    "isycode_see_image",
    "isycode_browser_read",
    "isycode_browser_state",
    "isycode_browser_scroll",
    "isycode_browser_wait",
    "isycode_iphone_status",
    "isycode_iphone_elements",
    "isycode_subagent_list",
    "isycode_subagent_status",
    "isycode_subagent_result",
    "isycode_plan_view",
}

MUTATING_ISYCODE_TOOLS = {
    "isycode_mkdir",
    "isycode_rmdir",
    "isycode_move_file",
    "isycode_delete_file",
    "isycode_mcp_execute",
    "isycode_isymem_note",
    "isycode_browser_open",
    "isycode_browser_click",
    "isycode_browser_type",
    "isycode_browser_screenshot",
    "isycode_browser_close",
    "isycode_browser_keys",
    "isycode_browser_select",
    "isycode_browser_drag",
    "isycode_browser_hover",
    "isycode_browser_history",
    "isycode_terminal_request",
    "isycode_iphone_screenshot",
    "isycode_iphone_tap",
    "isycode_iphone_tap_element",
    "isycode_iphone_swipe",
    "isycode_iphone_type",
    "isycode_iphone_button",
    "isycode_iphone_launch",
    "isycode_subagent_launch",
    "isycode_subagent_cancel",
    "isycode_plan_propose",
    "isycode_plan_update",
}

ALL_ISYCODE_TOOLS = READONLY_ISYCODE_TOOLS | MUTATING_ISYCODE_TOOLS

MAX_OUTPUT_CHARS = 48_000
MAX_MCP_ARGS_BYTES = 65_536


@dataclass(frozen=True)
class PreparedMutatingTool:
    name: str
    diff: str
    before_sha256: str | None = None
    snapshot: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ISyMemAccess:
    """Host-created capability for one provider to read one external memory bank."""

    workspace: Path
    memory_root: Path | None  # None: the shared bank, found by the isymem program
    provider_recipient: str
    query: str
    project: str
    limit: int

    def permits(self, workspace: Path, memory_root: Path,
                query: str, project: str, limit: int) -> bool:
        return (
            bool(self.provider_recipient)
            and self.workspace == workspace.resolve()
            and self.memory_root == memory_root
            and self.query == query
            and self.project == project
            and self.limit == limit
        )


    def permits_shared(self, workspace: Path) -> bool:
        """The bank that ISyMem itself manages: granted per conversation, not per question."""
        return bool(self.provider_recipient) and self.memory_root is None and self.workspace == workspace.resolve()


def normalize_isymem_request(arguments: dict) -> tuple[str, str, int]:
    query = str(arguments.get("query", "")).strip().casefold()
    project = str(arguments.get("project", "")).strip().casefold()
    limit = max(1, min(15, int(arguments.get("limit", 6) or 6)))
    return query, project, limit


def isymem_root_candidates(workspace: Path) -> tuple[Path, ...]:
    """Select workspace memory first and allow an explicitly configured shared bank."""
    local = workspace / "docs" / "agent" / "memory"
    configured = os.environ.get("ISYCODE_IDE_SHARED_MEMORY", "").strip()
    if not configured:
        return (local,)
    shared = Path(configured).expanduser()
    return (local, shared) if shared.is_absolute() else (local,)


def resolve_isymem_root(candidate: Path) -> Path | None:
    """Return a real bank root only when its path and Markdown entries reject links."""
    try:
        lexical = Path(os.path.abspath(candidate))
        cursor = Path(lexical.anchor)
        for part in lexical.parts[1:]:
            cursor /= part
            info = cursor.lstat()
            if stat.S_ISLNK(info.st_mode):
                return None
        resolved = lexical.resolve(strict=True)
        if resolved != lexical or not resolved.is_dir():
            return None
        if not any(_regular_isymem_file(path) for path in resolved.glob("*.md")):
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _regular_isymem_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _read_isymem_file(path: Path, memory_root: Path) -> str | None:
    """Open one direct child without following a symbolic or hard link."""
    try:
        if path.parent != memory_root or path.suffix != ".md":
            return None
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return None
        from core.isycode_motors import _open_workspace_file

        descriptor = _open_workspace_file(memory_root, path)
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or opened.st_dev != before.st_dev
                or opened.st_ino != before.st_ino
            ):
                return None
            with os.fdopen(descriptor, "r", encoding="utf-8", errors="replace") as stream:
                descriptor = -1
                text = stream.read(1_048_577)
                return text if len(text) <= 1_048_576 else None
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except OSError:
        return None


def _bounded(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncado a {limit} caracteres]"


def _safe_workspace_path(workspace: Path, raw: str, *, allow_root: bool = False) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        raise ProposalError("PATH_REQUIRED: se requiere una ruta relativa no vacía.")
    root = workspace.resolve()
    cand = Path(raw)
    if not cand.is_absolute():
        cand = root / cand
    lexical = Path(os.path.abspath(cand))
    try:
        rel = lexical.relative_to(root)
    except ValueError as exc:
        raise ProposalError(f"PATH_OUTSIDE_WORKSPACE: '{raw}' sale del proyecto '{root}'.") from exc
    if any(part in {".git", ".isyvm", ".isycode-ide"} for part in rel.parts):
        raise ProposalError("HOST_STATE_PROTECTED: no se puede operar sobre metadatos protegidos del host.")
    if has_sensitive_path_part(rel):
        raise ProposalError("SENSITIVE_PATH_DENIED: las rutas sensibles no están disponibles para el agente.")
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        try:
            st = cursor.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode):
            raise ProposalError(f"SYMLINK_NOT_ALLOWED: no se permiten enlaces simbólicos en '{raw}'.")
    resolved = lexical.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ProposalError(f"PATH_OUTSIDE_WORKSPACE: '{raw}' sale del proyecto '{root}'.") from exc
    if lexical == root and not allow_root:
        raise ProposalError("PATH_IS_WORKSPACE_ROOT: especifica un archivo o subcarpeta dentro del proyecto.")
    return lexical


def _require_pinned_file_operations(name: str) -> None:
    if name not in MUTATING_ISYCODE_TOOLS or name in {"isycode_mcp_execute", "isycode_isymem_note"}:
        return
    required = {os.mkdir, os.open, os.stat, os.rename, os.rmdir, os.unlink}
    if (not required <= os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW")
            or not hasattr(os, "O_DIRECTORY")):
        raise ProposalError(
            "PINNED_FILE_OPERATIONS_UNAVAILABLE: esta plataforma no permite "
            "modificar archivos y carpetas con verificación segura de identidad."
        )


def _open_pinned_dir(root: Path, rel_parts: tuple[str, ...], *, create: bool = False) -> int:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(root, dir_flags)
    try:
        for part in rel_parts:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            nxt = os.open(part, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _stat_and_hash_regular_file(root: Path, target: Path) -> dict[str, Any]:
    rel = target.relative_to(root)
    parent_fd = _open_pinned_dir(root, rel.parts[:-1], create=False)
    try:
        parent_st = os.fstat(parent_fd)
        file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            ffd = os.open(rel.name, file_flags, dir_fd=parent_fd)
        except FileNotFoundError:
            raise ProposalError(f"FILE_NOT_FOUND: no existe '{rel}'") from None
        except OSError as exc:
            raise ProposalError(f"NOT_A_FILE: '{rel}' no es un archivo regular seguro ({exc}).") from None
        with os.fdopen(ffd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ProposalError("NOT_A_FILE: solo se admiten archivos regulares (no carpetas ni symlinks).")
            if info.st_nlink != 1:
                raise ProposalError("HARDLINK_NOT_ALLOWED: el archivo tiene múltiples enlaces físicos.")
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
        return {
            "rel": str(rel),
            "parent_dev": int(parent_st.st_dev),
            "parent_ino": int(parent_st.st_ino),
            "dev": int(info.st_dev),
            "ino": int(info.st_ino),
            "size": int(info.st_size),
            "sha256": digest.hexdigest(),
        }
    finally:
        os.close(parent_fd)


async def _run_git(workspace: Path, args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    # Lecturas (status/diff/log) por ZiGit si está; escrituras nunca.
    # Si ZiGit falla, se reintenta con git: fallback honesto, misma salida.
    if args and args[0] in ("status", "diff", "log"):
        try:
            from core.zigcore import find_zigit
            zigit = find_zigit()
        except Exception:
            zigit = None
        if zigit:
            rc, out, err = await _run_git_binary(zigit, workspace, args, timeout)
            if rc == 0:
                return rc, out, err
    return await _run_git_binary("git", workspace, args, timeout)


async def _run_git_binary(binary: str, workspace: Path, args: list[str], timeout: float) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        binary, "-C", str(workspace), *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", "git command timed out"
    return proc.returncode or 0, out_b.decode("utf-8", "replace"), err_b.decode("utf-8", "replace")


async def execute_isycode_readonly_tool(workspace: Path, name: str, arguments: dict) -> ExecutionResult:
    root = workspace.resolve()
    try:
        if name == "isycode_git_status":
            rc, out, err = await _run_git(
                root,
                ["status", "--porcelain=v1", "-b", "--", ".", *git_sensitive_excludes()],
            )
            if rc != 0:
                return ExecutionResult(False, stderr=err.strip() or "No es un repositorio Git.", returncode=rc, error_code="GIT_ERROR")
            return ExecutionResult(True, stdout=_bounded(out.strip() or "(árbol limpio)"))

        if name == "isycode_git_diff":
            staged = bool(arguments.get("staged", False))
            path = arguments.get("path")
            cmd = ["diff", "--cached"] if staged else ["diff"]
            if isinstance(path, str) and path.strip():
                resolved = _safe_workspace_path(root, path, allow_root=True)
                visible_path = str(resolved.relative_to(root))
            else:
                visible_path = "."
            cmd.extend(["--", visible_path, *git_sensitive_excludes()])
            rc, out, err = await _run_git(root, cmd)
            if rc != 0:
                return ExecutionResult(False, stderr=err.strip() or "Error ejecutando git diff.", returncode=rc, error_code="GIT_ERROR")
            return ExecutionResult(True, stdout=_bounded(out.strip() or "(sin diferencias)"))

        if name == "isycode_git_log":
            limit = arguments.get("limit", 15)
            try:
                limit = max(1, min(50, int(limit)))
            except (TypeError, ValueError):
                limit = 15
            rc, out, err = await _run_git(root, ["log", f"-n{limit}", "--oneline", "--decorate"])
            if rc != 0:
                return ExecutionResult(False, stderr=err.strip() or "Error ejecutando git log.", returncode=rc, error_code="GIT_ERROR")
            return ExecutionResult(True, stdout=_bounded(out.strip() or "(sin commits)"))

        if name == "isycode_worktrees":
            from core.worktrees import WorktreeManager
            wts = await WorktreeManager(root).list_worktrees()
            payload = [
                {
                    "path": str(w.path),
                    "branch": w.branch,
                    "head": w.head[:12] if w.head else "",
                    "bare": w.bare,
                    "locked": w.locked,
                    "prunable": w.prunable,
                }
                for w in wts
            ]
            return ExecutionResult(True, stdout=json.dumps({"worktrees": payload}, indent=2, ensure_ascii=False))

        if name == "isycode_isymem_recall":
            from core import isymem_cli
            if isymem_cli.command():
                access = arguments.get("_isymem_access")
                if not isinstance(access, ISyMemAccess) or not access.permits_shared(root):
                    return ExecutionResult(
                        False,
                        stderr="MEMORY_ACCESS_DENIED: la memoria compartida no fue aprobada para esta conversación y provider.",
                        returncode=1,
                        error_code="MEMORY_ACCESS_DENIED",
                    )
                return await isymem_cli.read({key: value for key, value in arguments.items() if not key.startswith("_")})
            query, project, limit = normalize_isymem_request(arguments)
            candidates = isymem_root_candidates(root)
            mem_dir = next((d for d in candidates if d.is_dir() and any(d.glob("*.md"))), None)
            if mem_dir is None:
                return ExecutionResult(True, stdout=json.dumps({"found": 0, "memories": [], "note": "Banco isymem no encontrado."}, ensure_ascii=False))
            memory_root = resolve_isymem_root(mem_dir)
            if memory_root is None:
                return ExecutionResult(
                    False,
                    stderr="MEMORY_ROOT_UNSAFE: el banco de memoria contiene enlaces o no es una carpeta regular.",
                    returncode=1,
                    error_code="MEMORY_ROOT_UNSAFE",
                )
            try:
                memory_root.relative_to(root)
                external = False
            except ValueError:
                external = True
            access = arguments.get("_isymem_access")
            if external and not (
                isinstance(access, ISyMemAccess)
                and access.permits(root, memory_root, query, project, limit)
            ):
                return ExecutionResult(
                    False,
                    stderr="MEMORY_ACCESS_DENIED: el banco externo no fue aprobado para este proyecto y provider.",
                    returncode=1,
                    error_code="MEMORY_ACCESS_DENIED",
                )
            hits = []
            for md in sorted(memory_root.glob("*.md")):
                if is_sensitive_path_name(md.name):
                    continue
                txt = _read_isymem_file(md, memory_root)
                if txt is None:
                    continue
                low = txt.casefold()
                if project and project not in md.stem.casefold() and f"project: {project}" not in low:
                    continue
                score = 0
                if query:
                    for token in query.split():
                        if token in md.stem.casefold():
                            score += 5
                        if token in low:
                            score += 2
                    if score == 0:
                        continue
                else:
                    score = 1
                hits.append((score, md.stem, txt[:450].strip()))
            hits.sort(key=lambda x: (-x[0], x[1]))
            top = [{"slug": slug, "score": sc, "excerpt": ex} for sc, slug, ex in hits[:limit]]
            return ExecutionResult(True, stdout=json.dumps({"bank": str(memory_root), "found": len(top), "memories": top}, indent=2, ensure_ascii=False))

        if name == "isycode_mcp_servers":
            def _port_open(port: int) -> bool:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        return True
                except OSError:
                    return False
            from core.isymcp_hub_client import mcp_config_path
            cfg = mcp_config_path()
            servers = {}
            if cfg.is_file():
                try:
                    data = json.loads(cfg.read_text(encoding="utf-8"))
                    raw = data.get("mcpServers") or data.get("servers") or {}
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            if isinstance(v, dict):
                                servers[k] = {
                                    "transport": "http" if v.get("url") else "stdio",
                                    "target": v.get("url") or v.get("command", ""),
                                    "disabled": bool(v.get("disabled", False)),
                                }
                except Exception:
                    servers = {"_error": "mcp.json inválido"}
            payload = {
                "hub_8798_active": _port_open(8798),
                "monitor_8799_active": _port_open(8799),
                "config_path": str(cfg),
                "servers": servers,
            }
            return ExecutionResult(True, stdout=json.dumps(payload, indent=2, ensure_ascii=False))

        if name == "isycode_mcp_discover":
            from core.isymcp_hub_client import ISyMCPHubClient
            client = ISyMCPHubClient()
            resp = await client.discover(
                server=arguments.get("server") or None,
                query=arguments.get("query") or None,
                include_idle=bool(arguments.get("include_idle", False)),
                limit=int(arguments.get("limit", 12) or 12),
            )
            if not resp.get("ok"):
                return ExecutionResult(False, stderr=resp.get("error", "Error consultando ISyMCP Hub."), returncode=1, error_code="ISYMCP_HUB_ERROR")
            return ExecutionResult(True, stdout=_bounded(resp.get("text", ""), limit=6_000))

        if name == "isycode_mcp_describe":
            from core.isymcp_hub_client import ISyMCPHubClient
            server = str(arguments.get("server", "")).strip()
            tool = str(arguments.get("tool", "")).strip()
            if not server or not tool:
                raise ProposalError("INVALID_ARGUMENTS: se requieren server y tool.")
            client = ISyMCPHubClient()
            resp = await client.describe(server, tool)
            if not resp.get("ok"):
                return ExecutionResult(False, stderr=resp.get("error", "Error obteniendo schema en ISyMCP Hub."), returncode=1, error_code="ISYMCP_HUB_ERROR")
            return ExecutionResult(True, stdout=_bounded(resp.get("text", "")))

        if name == "isycode_mcp_chain":
            steps = arguments.get("steps")
            select = arguments.get("select")
            if not isinstance(steps, list) or not 1 <= len(steps) <= 16:
                raise ProposalError("INVALID_ARGUMENTS: cadena requiere steps[1..16].")
            flat = []
            for step in steps:
                flat.extend(step if isinstance(step, list) else [step])
            if not flat or len(flat) > 16 or any(not isinstance(x, dict) or not str(x.get("id") or "").strip() or not str(x.get("server") or "").strip() or not str(x.get("tool") or "").strip() or not isinstance(x.get("arguments") or {}, dict) for x in flat):
                raise ProposalError("INVALID_ARGUMENTS: cada paso requiere id, server, tool y arguments objeto.")
            if select is not None and not isinstance(select, dict):
                raise ProposalError("INVALID_ARGUMENTS: select debe ser objeto.")
            # Models often write "$ref:a.x" or select "a.x"; normalize to hub form.
            def norm(value):
                if isinstance(value, str) and value.startswith("$ref:"):
                    return {"$ref": re.sub(r"\[(\d+)\]", r".\1", value[5:])}
                if isinstance(value, list):
                    return [norm(x) for x in value]
                if isinstance(value, dict):
                    return {k: norm(v) for k, v in value.items()}
                return value
            steps = norm(steps)
            if isinstance(select, dict):
                ids = {str(x.get("id")) for x in flat}
                select = {k: ({"$ref": v} if isinstance(v, str) and v.split('.', 1)[0] in ids else norm(v)) for k, v in select.items()}
            plan = json.dumps({"steps": steps, "select": select}, ensure_ascii=False)
            if len(plan.encode("utf-8")) > 65_536:
                raise ProposalError("ARGUMENTS_TOO_LARGE: la cadena supera 64 KiB.")
            from core.isymcp_hub_client import ISyMCPHubClient
            resp = await ISyMCPHubClient().execute_chain(steps, select)
            if not resp.get("ok"):
                return ExecutionResult(False, stderr=_bounded(resp.get("error") or resp.get("text") or "Error en ExecuteChain."), returncode=1, error_code="ISYMCP_CHAIN_ERROR")
            return ExecutionResult(True, stdout=_bounded(resp.get("text", "")))

        if name == "isycode_motor":
            from core.isycode_motors import run_isycode_motor
            res = await run_isycode_motor(root, arguments)
            if res.stdout:
                res.stdout = _bounded(res.stdout)
            return res

        if name == "isycode_attachment_inspect":
            from core.attachment_router import inspect_attachment
            res = inspect_attachment(root, str(arguments.get("path", "")))
            if res.stdout:
                res.stdout = _bounded(res.stdout)
            return res

        if name == "isycode_see_image":
            from core.attachment_router import see_image_with_flowsight
            res = await see_image_with_flowsight(
                root,
                token=str(arguments.get("token", "")),
                path=str(arguments.get("path", "")),
                split=str(arguments.get("split", "quarters")),
                crop=str(arguments.get("crop", "")),
                detail=str(arguments.get("detail", "screen")),
            )
            if res.stdout:
                res.stdout = _bounded(res.stdout)
            return res

        return ExecutionResult(False, stderr=f"Tool desconocida: {name}", returncode=1, error_code="INVALID_TOOL")
    except ValueError as exc:
        return ExecutionResult(False, stderr=str(exc), returncode=1, error_code=str(exc).split(":", 1)[0])
    except Exception as exc:
        return ExecutionResult(False, stderr=f"{type(exc).__name__}: {exc}", returncode=1, error_code="TOOL_ERROR")


def prepare_isycode_mutating_tool(workspace: Path, name: str, arguments: dict) -> PreparedMutatingTool:
    _require_pinned_file_operations(name)
    root = workspace.resolve()
    if name == "isycode_mcp_execute":
        server = str(arguments.get("server", "")).strip()
        tool = str(arguments.get("tool", "")).strip()
        if not server or not tool:
            raise ProposalError("INVALID_ARGUMENTS: se requieren server y tool para isycode_mcp_execute.")
        tool_args = arguments.get("arguments") or {}
        if not isinstance(tool_args, dict):
            raise ProposalError("INVALID_ARGUMENTS: arguments debe ser un objeto JSON.")
        canonical = json.dumps(tool_args, indent=2, ensure_ascii=False, sort_keys=True)
        canonical_bytes = canonical.encode("utf-8")
        if len(canonical_bytes) > MAX_MCP_ARGS_BYTES:
            raise ProposalError(f"ARGUMENTS_TOO_LARGE: los argumentos superan {MAX_MCP_ARGS_BYTES} bytes y no pueden revisarse completos.")
        args_sha = hashlib.sha256(canonical_bytes).hexdigest()
        frozen_args = json.loads(canonical)
        diff = (
            f"Delegar ejecución a ISyMCP Hub:\n"
            f"  server: {server}\n"
            f"  tool:   {tool}\n"
            f"  sha256: {args_sha}\n"
            f"  args:\n{canonical}"
        )
        return PreparedMutatingTool(
            name=name,
            diff=diff,
            before_sha256=args_sha,
            snapshot={"server": server, "tool": tool, "arguments": frozen_args, "args_sha256": args_sha},
        )
    if name == "isycode_isymem_note":
        from core import isymem_cli
        try:
            shown = isymem_cli.describe(arguments)
        except ValueError as exc:
            raise ProposalError(f"INVALID_ARGUMENTS: {exc}") from exc
        return PreparedMutatingTool(name=name, diff=shown, snapshot={"arguments": json.loads(json.dumps(arguments))})
    if name == "isycode_mkdir":
        target = _safe_workspace_path(root, arguments.get("path", ""))
        return PreparedMutatingTool(name=name, diff=f"Crear carpeta:\n  + {target.relative_to(root)}/")
    if name == "isycode_rmdir":
        target = _safe_workspace_path(root, arguments.get("path", ""))
        if not os.path.lexists(target):
            raise ProposalError(f"DIR_NOT_FOUND: no existe '{arguments.get('path')}'")
        st = target.lstat()
        if not stat.S_ISDIR(st.st_mode):
            raise ProposalError("NOT_A_DIR: isycode_rmdir solo elimina carpetas vacías (no archivos ni symlinks).")
        if any(target.iterdir()):
            raise ProposalError("DIR_NOT_EMPTY: la carpeta no está vacía; elimina sus archivos primero.")
        parent_st = target.parent.lstat()
        return PreparedMutatingTool(
            name=name,
            diff=f"Eliminar carpeta vacía:\n  - {target.relative_to(root)}/",
            snapshot={
                "rel": str(target.relative_to(root)),
                "parent_dev": int(parent_st.st_dev),
                "parent_ino": int(parent_st.st_ino),
                "dev": int(st.st_dev),
                "ino": int(st.st_ino),
            },
        )
    if name == "isycode_move_file":
        src = _safe_workspace_path(root, arguments.get("src", ""))
        dst = _safe_workspace_path(root, arguments.get("dst", ""))
        if src == dst:
            raise ProposalError("INVALID_ARGUMENTS: origen y destino son iguales.")
        if not os.path.lexists(src):
            raise ProposalError(f"FILE_NOT_FOUND: no existe '{arguments.get('src')}'")
        if os.path.lexists(dst):
            raise ProposalError(f"DESTINATION_EXISTS: el destino '{dst.relative_to(root)}' ya existe.")
        src_st = src.lstat()
        if stat.S_ISDIR(src_st.st_mode):
            raise ProposalError("NOT_A_FILE: isycode_move_file solo mueve archivos regulares.")
        src_identity = _stat_and_hash_regular_file(root, src)
        diff = (
            f"Mover / renombrar:\n"
            f"  - {src.relative_to(root)} ({src_identity['size']} bytes, sha256={src_identity['sha256'][:12]})\n"
            f"  + {dst.relative_to(root)} (destino ausente)"
        )
        return PreparedMutatingTool(
            name=name,
            diff=diff,
            before_sha256=src_identity["sha256"],
            snapshot={"src": src_identity, "dst_rel": str(dst.relative_to(root))},
        )
    if name == "isycode_delete_file":
        target = _safe_workspace_path(root, arguments.get("path", ""))
        if not os.path.lexists(target):
            raise ProposalError(f"FILE_NOT_FOUND: no existe '{arguments.get('path')}'")
        st = target.lstat()
        if stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            raise ProposalError("NOT_A_FILE: isycode_delete_file solo elimina archivos regulares (no carpetas ni symlinks).")
        identity = _stat_and_hash_regular_file(root, target)
        diff = (
            f"Eliminar archivo regular:\n"
            f"  - {target.relative_to(root)} ({identity['size']} bytes, sha256={identity['sha256'][:12]})"
        )
        return PreparedMutatingTool(
            name=name,
            diff=diff,
            before_sha256=identity["sha256"],
            snapshot=identity,
        )
    raise ProposalError(f"INVALID_TOOL: {name}")


def preview_isycode_mutating_tool(workspace: Path, name: str, arguments: dict) -> str:
    return prepare_isycode_mutating_tool(workspace, name, arguments).diff


def execute_isycode_mutating_tool(
    workspace: Path,
    name: str,
    arguments: dict,
    *,
    prepared: PreparedMutatingTool | None = None,
) -> ExecutionResult:
    _require_pinned_file_operations(name)
    root = workspace.resolve()
    with state_lock(project_state(root) / "workspace-edit.lock", blocking=False):
        if name == "isycode_mkdir":
            target = _safe_workspace_path(root, arguments.get("path", ""))
            rel = target.relative_to(root)
            fd = _open_pinned_dir(root, rel.parts, create=True)
            os.close(fd)
            return ExecutionResult(True, stdout=f"Carpeta creada: {rel}")
        if name == "isycode_rmdir":
            target = _safe_workspace_path(root, arguments.get("path", ""))
            rel = target.relative_to(root)
            parent_fd = _open_pinned_dir(root, rel.parts[:-1], create=False)
            try:
                parent_st = os.fstat(parent_fd)
                try:
                    st = os.stat(rel.name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    return ExecutionResult(False, stderr=f"DIR_NOT_FOUND: {rel}", returncode=1, error_code="DIR_NOT_FOUND")
                if not stat.S_ISDIR(st.st_mode):
                    return ExecutionResult(False, stderr="NOT_A_DIR: solo carpetas vacías.", returncode=1, error_code="NOT_A_DIR")
                if prepared is not None and prepared.snapshot:
                    snap = prepared.snapshot
                    if (
                        int(parent_st.st_dev) != snap.get("parent_dev")
                        or int(parent_st.st_ino) != snap.get("parent_ino")
                        or int(st.st_dev) != snap.get("dev")
                        or int(st.st_ino) != snap.get("ino")
                    ):
                        raise ProposalError("STALE_PROPOSAL: la carpeta cambió desde la aprobación.")
                try:
                    os.rmdir(rel.name, dir_fd=parent_fd)
                except OSError:
                    return ExecutionResult(False, stderr="DIR_NOT_EMPTY: la carpeta no está vacía.", returncode=1, error_code="DIR_NOT_EMPTY")
            finally:
                os.close(parent_fd)
            return ExecutionResult(True, stdout=f"Carpeta vacía eliminada: {rel}")
        if name == "isycode_move_file":
            src = _safe_workspace_path(root, arguments.get("src", ""))
            dst = _safe_workspace_path(root, arguments.get("dst", ""))
            if src == dst:
                raise ProposalError("INVALID_ARGUMENTS: origen y destino son iguales.")
            current_src = _stat_and_hash_regular_file(root, src)
            if prepared is not None and prepared.snapshot:
                expected_src = prepared.snapshot.get("src")
                if expected_src != current_src or prepared.snapshot.get("dst_rel") != str(dst.relative_to(root)):
                    raise ProposalError("STALE_PROPOSAL: el archivo de origen cambió desde la aprobación.")
            src_rel = src.relative_to(root)
            dst_rel = dst.relative_to(root)
            src_parent_fd = _open_pinned_dir(root, src_rel.parts[:-1], create=False)
            dst_parent_fd = None
            try:
                dst_parent_fd = _open_pinned_dir(root, dst_rel.parts[:-1], create=True)
                try:
                    os.stat(dst_rel.name, dir_fd=dst_parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ProposalError("STALE_PROPOSAL: el destino apareció o cambió desde la aprobación.")
                src_st = os.stat(src_rel.name, dir_fd=src_parent_fd, follow_symlinks=False)
                if (
                    int(src_st.st_dev) != current_src["dev"]
                    or int(src_st.st_ino) != current_src["ino"]
                    or int(src_st.st_size) != current_src["size"]
                ):
                    raise ProposalError("STALE_PROPOSAL: el archivo de origen cambió antes de moverse.")
                os.rename(src_rel.name, dst_rel.name, src_dir_fd=src_parent_fd, dst_dir_fd=dst_parent_fd)
            finally:
                if dst_parent_fd is not None:
                    os.close(dst_parent_fd)
                os.close(src_parent_fd)
            return ExecutionResult(True, stdout=f"Movido: {src_rel} → {dst_rel}")
        if name == "isycode_delete_file":
            target = _safe_workspace_path(root, arguments.get("path", ""))
            current = _stat_and_hash_regular_file(root, target)
            if prepared is not None and prepared.snapshot and prepared.snapshot != current:
                raise ProposalError("STALE_PROPOSAL: el archivo cambió desde la aprobación.")
            rel = target.relative_to(root)
            parent_fd = _open_pinned_dir(root, rel.parts[:-1], create=False)
            try:
                st = os.stat(rel.name, dir_fd=parent_fd, follow_symlinks=False)
                if (
                    not stat.S_ISREG(st.st_mode)
                    or int(st.st_dev) != current["dev"]
                    or int(st.st_ino) != current["ino"]
                    or int(st.st_size) != current["size"]
                ):
                    raise ProposalError("STALE_PROPOSAL: el archivo cambió antes de eliminarse.")
                os.unlink(rel.name, dir_fd=parent_fd)
            finally:
                os.close(parent_fd)
            return ExecutionResult(True, stdout=f"Archivo eliminado: {rel}")
    return ExecutionResult(False, stderr=f"INVALID_TOOL: {name}", returncode=1, error_code="INVALID_TOOL")


CHAIN_ONLY_MCP_TOOLS = {"process_top", "process_get", "equipo_leer"}


async def mcp_chain_required(server: str, tool: str) -> bool:
    """True when hub metadata says this MCP call is a read: ExecuteChain only."""
    if tool in CHAIN_ONLY_MCP_TOOLS:
        return True
    from core.isymcp_hub_client import ISyMCPHubClient
    resp = await ISyMCPHubClient().describe(server, tool)
    if not resp.get("ok"):
        return False
    try:
        data = json.loads(resp.get("text") or "{}")
    except ValueError:
        return False
    info = data.get("tool") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return False
    annotations = info.get("annotations") if isinstance(info.get("annotations"), dict) else {}
    if annotations.get("readOnlyHint") is True and annotations.get("destructiveHint") is not True:
        return True
    return str(info.get("description") or "").lstrip().lower().startswith(("solo lectura", "read-only", "read only"))

async def execute_isycode_mcp_tool(
    workspace: Path,
    arguments: dict,
    *,
    prepared: PreparedMutatingTool | None = None,
) -> ExecutionResult:
    from core.isymcp_hub_client import ISyMCPHubClient
    if prepared is not None and prepared.snapshot:
        server = str(prepared.snapshot.get("server", "")).strip()
        tool = str(prepared.snapshot.get("tool", "")).strip()
        tool_args = prepared.snapshot.get("arguments")
    else:
        server = str(arguments.get("server", "")).strip()
        tool = str(arguments.get("tool", "")).strip()
        tool_args = arguments.get("arguments") or {}
    if not server or not tool or not isinstance(tool_args, dict):
        return ExecutionResult(False, stderr="INVALID_ARGUMENTS: server, tool y arguments dict son obligatorios.", returncode=1, error_code="INVALID_ARGUMENTS")
    canonical = json.dumps(tool_args, indent=2, ensure_ascii=False, sort_keys=True)
    if len(canonical.encode("utf-8")) > MAX_MCP_ARGS_BYTES:
        return ExecutionResult(False, stderr=f"ARGUMENTS_TOO_LARGE: los argumentos superan {MAX_MCP_ARGS_BYTES} bytes.", returncode=1, error_code="ARGUMENTS_TOO_LARGE")
    client = ISyMCPHubClient()
    resp = await client.execute(server, tool, tool_args, timeout=60.0)
    if not resp.get("ok"):
        return ExecutionResult(
            False,
            stderr=_bounded(resp.get("error") or resp.get("text") or "Error ejecutando tool en ISyMCP Hub."),
            returncode=1,
            error_code="ISYMCP_HUB_ERROR",
            evidence={"mcp": {"server": server, "tool": tool}},
        )
    return ExecutionResult(
        True,
        stdout=_bounded(resp.get("text", "")),
        evidence={"mcp": {"server": server, "tool": tool}},
    )
