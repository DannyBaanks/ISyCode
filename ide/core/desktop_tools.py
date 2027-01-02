"""Desktop-only tool definitions and local, user-authored presets."""
import hashlib
import json
import os
import re
import time
from pathlib import Path

from core import bash2
from core.ide_state import atomic_write, state_home, state_lock
from core.processes import capture_process, ProcessFailure
from core.runtime.base import ExecutionResult, ToolCall

BASH = "bash"
OLD_BASH = "host_bash"   # its name until December 2026: saved settings and old conversations still use it
CI = "isycode_github_ci"


def schema(name, description, properties=None, required=()):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {},
                           "required": list(required), "additionalProperties": False}}}


DESKTOP = [
    schema(CI, "Actions via the Git panel gh account. No arguments lists recent runs on origin, run_id lists jobs, failed_log with run_id gets failed logs. User reviews the data before sharing.",
           {"run_id": {"type": "integer", "minimum": 1}, "failed_log": {"type": "boolean"}}),
    schema(BASH, "Run a Bash command in the user's project folder, with their environment, network, git and gh, like their own terminal. Changes are immediate. Each call is a new process. The IDE asks the user when needed. Never request secrets.",
           {"command": {"type": "string", "maxLength": 8192}}, ["command"]),
]


class Presets:
    def __init__(self, project):
        key = hashlib.sha256(os.fsencode(Path(project).resolve())).hexdigest()
        self.path = state_home() / "desktop-tools" / (key + ".json")

    def load(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(
            not re.fullmatch(r"local_[a-z][a-z0-9_]{0,47}", k) or not isinstance(v, dict)
            or v.get("kind") not in {"bash", "mcp"}
            or not all(isinstance(v.get(f), str) and v[f].strip() for f in ("description", "command"))
            for k, v in data.items()
        ):
            raise ValueError("Catálogo local inválido.")
        return data

    def add(self, name, description, kind, command):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name):
            raise ValueError("Usa hasta 48 letras minúsculas, números o guiones bajos. Empieza con una letra.")
        if not description or len(description) > 300 or not command.strip() or len(command) > 8192 or "\0" in command:
            raise ValueError("Escribe una descripción de hasta 300 caracteres y un comando de hasta 8192.")
        if kind == "mcp":
            parse_mcp(command)
        elif kind != "bash":
            raise ValueError("Elige Bash o MCP.")
        key = "local_" + name
        with state_lock(self.path.with_suffix(".lock")):
            rows = self.load()
            if key in rows:
                raise ValueError("Ya hay una herramienta con ese nombre.")
            rows[key] = {"kind": kind, "description": description, "command": command}
            atomic_write(self.path, json.dumps(rows, ensure_ascii=False, indent=2))
        return key


def parse_mcp(command):
    data = json.loads(command)
    if (not isinstance(data, dict) or set(data) != {"server", "tool", "arguments"}
            or not all(isinstance(data[k], str) and data[k].strip() for k in ("server", "tool"))
            or not isinstance(data["arguments"], dict)):
        raise ValueError('Usa {"server":"…","tool":"…","arguments":{}}.')
    return data


def talks_to_github(command):
    """Whether a Bash command can have changed what GitHub has or what this folder knows about it."""
    return re.search(r"\bgit\b[^\n;&|]*\b(?:push|fetch|pull|remote)\b|\bgh\s+(?:pr|repo|api|release)\b", command) is not None


def denied(message, code="USER_REJECTED"):
    return ExecutionResult(False, stderr=message, error_code=code, returncode=1)


async def share(result, recipient, approve, call_id, label):
    """The raw result stays local until the host lets it go: the user reviews it, except in a
    conversation where they turned on automatic Bash."""
    if not approve or not recipient:
        return denied("Se requiere una revisión local.", "APPROVAL_REQUIRED")
    preview = ToolCall("share_output", {}, call_id)
    preview.approval_kind = "share_output"
    preview.prepared_diff = (f"{label} · Compartir con {recipient} en el chat. Revisa si hay datos privados.\n\n"
                             + result.stdout + "\n" + result.stderr)
    if await approve(preview) is not True:
        refused = denied("El usuario decidió no compartir la salida. No repitas la consulta.")
        if "command" in (result.evidence or {}):  # it ran all the same
            refused.evidence = {"command": {**result.evidence["command"], "output": "kept"}}
        return refused
    return result


async def ci(workspace, args, call_id, recipient, approve):
    from core.github_hub import GitHubHub, quoted
    from core.github_service import GitHubError, github_identity
    number = args.get("run_id")
    logs = args.get("failed_log", False)
    if (set(args) - {"run_id", "failed_log"} or type(logs) is not bool
            or (number is not None and (type(number) is not int or number <= 0)) or (logs and not number)):
        return denied("Revisa run_id y failed_log.", "INVALID_ARGUMENTS")
    try:
        remote = await capture_process(["git", "remote", "get-url", "origin"], cwd=workspace,
                                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        if remote.returncode:
            raise GitHubError("Falta origin.")
        repo = github_identity(remote.stdout.decode().strip())
        if any(part in {".", ".."} for part in repo.split("/")):
            raise GitHubError("Repositorio inválido.")
        gh = GitHubHub()
        if logs:
            text = await gh.failed_log(repo, number)
        else:
            data = await gh.run(repo, number) if number else (await gh.runs(repo))[:12]
            text = json.dumps(data, ensure_ascii=False, indent=2)
    except (OSError, ValueError, TimeoutError):
        return denied("Revisa origin, gh y el acceso a la ejecución de Actions.", "GITHUB_CI_ERROR")
    result = ExecutionResult(True, stdout=quoted(text, "actividad de Actions de " + repo, 22000))
    return await share(result, recipient, approve, call_id, "GitHub Actions")


async def bash(workspace, args, call_id, recipient, approve, recheck):
    command = args.get("command")
    if (set(args) != {"command"} or not isinstance(command, str) or not command.strip()
            or len(command) > 8192 or "\0" in command):
        return denied("Se requiere un comando Bash válido.", "INVALID_ARGUMENTS")
    shown, tool = bash2.unwrap(command), "Bash²"
    if shown is None:
        shown, tool = command, "Bash"
    elif not bash2.find():
        return denied(bash2.MISSING, "BASH2_UNAVAILABLE")
    preview = ToolCall(BASH, {"cwd": str(workspace)}, call_id)
    preview.approval_kind = "bash"
    preview.prepared_diff = (f"{tool} sin aislamiento en {workspace}\nAcceso a red, credenciales y archivos "
                             "con tus permisos. Los cambios son inmediatos.\n\n" + shown)
    answer = await approve(preview) if approve else False
    if answer is not True and answer != "conversation":
        return denied("No se autorizó Bash.")
    if not recheck():
        return denied("El permiso de Bash cambió.", "POLICY_DENIED")
    started = time.monotonic()
    try:
        proc = await capture_process(["/bin/bash", "--noprofile", "--norc", "-c", command],
                                     cwd=workspace, env=bash2.agent_env(), timeout=120, limit=512000)
    except (OSError, TimeoutError, ProcessFailure):
        return denied("Bash no terminó o excedió el límite. Puede haber cambios en disco.", "HOST_ERROR")
    def tail(raw):
        return ("[salida recortada]\n" if len(raw) > 12000 else "") + raw[-12000:].decode(errors="replace")
    conversation = answer == "conversation"
    result = ExecutionResult(proc.returncode == 0, tail(proc.stdout), tail(proc.stderr), proc.returncode,
                             error_code="" if not proc.returncode else "COMMAND_FAILED",
                             evidence={"command": {"cwd": str(workspace), "seconds": round(time.monotonic() - started, 1),
                                                   "approval": "conversation" if conversation else "once",
                                                   "output": "none" if not proc.stdout and not proc.stderr
                                                   else "conversation" if conversation else "reviewed"}})
    if not proc.stdout and not proc.stderr:
        return result
    return await share(result, recipient, approve, call_id, f"{tool} · código {proc.returncode}")
