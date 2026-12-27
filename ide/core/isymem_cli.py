"""ISyMem through its own program, the way Codex, AGY and Claude use it.

The IDE used to read the bank by itself: it refused the real one (its folder is a link),
found nothing outside ISyCo, and ranked notes by counting words in the first lines. The
``isymem`` program already knows where the bank is, ranks by meaning, keeps one card per
project and signs what is saved. Here it only gets exact arguments, never a shell.

Reading shows notes to the model's provider and writing changes a bank that other agents
read: both go through the host's approval, in ``tool_execution``.
"""
from __future__ import annotations

import os
import re

from core.isymcp_hub_client import _resolve_trusted_executable, mcp_process_environment
from core.processes import ProcessFailure, capture_process
from core.runtime.base import ExecutionResult

KINDS = ("fail", "todo", "rule", "state", "idea")
TYPES = ("project", "feedback", "user", "reference")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
_ANCHOR = re.compile(r"[0-9a-f]{4,12}")
MAX_TEXT = 12_000


def command() -> str | None:
    """The installed program, or None to keep the old reading (a bank set by hand, other machines)."""
    if os.environ.get("ISYCODE_IDE_SHARED_MEMORY", "").strip() or os.environ.get("ISYCODE_ISYMEM_CLI", "1") == "0":
        return None
    return _resolve_trusted_executable("isymem")


def _name(value, what: str) -> str:
    text = str(value or "").strip().lstrip("#")
    if not _NAME.fullmatch(text):
        raise ValueError(f"Falta {what}, o no es un nombre válido (letras, números, punto y guion).")
    return text


def _text(value, what: str, limit: int = MAX_TEXT) -> str:
    text = str(value or "").strip()
    if not text or "\0" in text or len(text) > limit:
        raise ValueError(f"Falta {what}, o pasa de {limit} caracteres.")
    return text


def read_steps(arguments: dict) -> list[list[str]]:
    """What to run for a reading, from the most precise request to the widest."""
    if arguments.get("slug"):
        return [["show", _name(arguments["slug"], "slug")]]
    query = str(arguments.get("query") or "").strip()
    project = str(arguments.get("project") or "").strip()
    try:
        limit = max(1, min(15, int(arguments.get("limit") or 6)))
    except (TypeError, ValueError):
        limit = 6
    if query:
        wanted = _text(f"{project} {query}".strip(), "query", 400)
        return [["recall", "--limit", str(limit), "--", wanted]]
    if project:
        name = _name(project, "project")
        return [["project", name], ["project", name, "--open", "--rules"]]
    return [["projects"]]


def write_step(arguments: dict) -> list[str]:
    """The exact arguments of one note. Long text travels as ``--key=value``: it can not become a flag."""
    kind = str(arguments.get("kind") or "").strip().lower()
    if kind in KINDS:
        step = ["add", _name(arguments.get("project"), "project"), f"--{kind}={_text(arguments.get('text'), 'text', 1500)}"]
        if arguments.get("link"):
            step.append("--link=" + _name(arguments["link"], "link"))
        return step
    if kind == "close":
        anchor = str(arguments.get("id") or "").strip().rpartition("#")[2]
        if not _ANCHOR.fullmatch(anchor):
            raise ValueError("Falta id: las cuatro letras de la línea, como 31cb.")
        return ["close", anchor, "--note=" + _text(arguments.get("note"), "note (la evidencia)", 1500)]
    if kind == "save":
        note_type = str(arguments.get("type") or "project")
        if note_type not in TYPES:
            raise ValueError("type debe ser " + ", ".join(TYPES) + ".")
        step = ["save", _name(arguments.get("slug"), "slug"), "--name=" + _text(arguments.get("name"), "name", 160),
                "--desc=" + _text(arguments.get("desc"), "desc", 300), "--type=" + note_type,
                "--body=" + _text(arguments.get("body"), "body"), "--destination=shared"]
        if arguments.get("project"):
            step.append("--project=" + _name(arguments["project"], "project"))
        for extra in ("why", "how"):
            if arguments.get(extra):
                step.append(f"--{extra}=" + _text(arguments[extra], extra, 3000))
        return step
    raise ValueError("kind debe ser " + ", ".join((*KINDS, "close", "save")) + ".")


def describe(arguments: dict) -> str:
    """What the person approves, in words and complete."""
    step = write_step(arguments)
    shown = "\n".join("  " + part.removeprefix("--").replace("=", ": ", 1) for part in step[1:])
    title = {"add": "Anotar en ISyMem", "close": "Cerrar una línea de ISyMem", "save": "Guardar una nota en ISyMem"}[step[0]]
    return f"{title} (la leen todos tus agentes):\n{shown}"


async def _run(program: str, step: list[str]) -> ExecutionResult:
    extra = {key: os.environ[key] for key in ("ISYMEM_DIR", "ISYMEM_STATE_DIR", "ISYMEM_PROJECT_ROOT") if key in os.environ}
    environment = mcp_process_environment({**extra, "ISYMEM_AUTHOR": "isycode-ide"})
    try:
        done = await capture_process([program, *step], env=environment, timeout=20)
    except TimeoutError:
        return ExecutionResult(False, stderr="ISyMem no contestó en 20 s.", returncode=1, error_code="ISYMEM_TIMEOUT")
    except (OSError, ProcessFailure):
        return ExecutionResult(False, stderr="No pude abrir ISyMem.", returncode=1, error_code="ISYMEM_UNAVAILABLE")
    out = done.stdout.decode("utf-8", "replace").strip()
    err = done.stderr.decode("utf-8", "replace").strip()
    if done.returncode:
        return ExecutionResult(False, stdout=out, stderr=err[-2000:] or "ISyMem rechazó la orden.",
                               returncode=done.returncode, error_code="ISYMEM_REFUSED")
    return ExecutionResult(True, stdout="\n".join(part for part in (out, err) if part))


async def read(arguments: dict) -> ExecutionResult:
    program = command()
    if program is None:
        return ExecutionResult(False, stderr="ISyMem no está instalado.", returncode=1, error_code="ISYMEM_UNAVAILABLE")
    try:
        steps = read_steps(arguments)
    except ValueError as exc:
        return ExecutionResult(False, stderr=str(exc), returncode=1, error_code="INVALID_ARGUMENTS")
    parts = []
    for step in steps:
        result = await _run(program, step)
        if not result.success:
            return result
        if result.stdout and result.stdout not in parts:
            parts.append(result.stdout)
    return ExecutionResult(True, stdout="\n\n".join(parts) or "Sin resultados.")


async def write(arguments: dict) -> ExecutionResult:
    program = command()
    if program is None:
        return ExecutionResult(False, stderr="ISyMem no está instalado.", returncode=1, error_code="ISYMEM_UNAVAILABLE")
    try:
        step = write_step(arguments)
    except ValueError as exc:
        return ExecutionResult(False, stderr=str(exc), returncode=1, error_code="INVALID_ARGUMENTS")
    return await _run(program, step)
