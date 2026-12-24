"""Malbolgato acts out what the agent is doing: (event, tool) -> (pose, system, label).

The poses are the ones ui/cat.py draws. Words are compared whole (``ci`` is not inside
``decide``), and what the person has to know first, an approval or a failure, wins over
the tool that was running.
"""
from __future__ import annotations

import re

_WORDS = re.compile(r"[^a-z0-9]+")

# The moment of the turn, whatever the tool.
MOMENTS = (
    ({"approval", "sentinel", "permiso"}, "ask", "Sentinel", "esperando tu aprobación"),
    ({"red", "rojo"}, "error", "CI", "CI en rojo"),
    ({"green", "verde"}, "joy", "CI", "CI en verde"),
    ({"error", "failed"}, "error", "", "algo falló"),
    ({"retrying"}, "sit", "", "esperando al proveedor"),
    ({"compacting"}, "run", "", "acortando el contexto"),
)

# Which words of a tool's name say what it does, most specific first.
TOOLS = (
    ({"zgrep", "zigrep", "ziggrep", "grep"}, "sniff", "ZiGrep", "olfateando con ZiGrep"),
    ({"isymem", "recall"}, "think", "ISyMem", "recordando con ISyMem"),
    ({"flowsight", "screenshot", "captura", "image", "attachment"}, "sniff", "FlowSight", "mirando con FlowSight"),
    ({"isymcp", "mcp"}, "think", "ISyMCP", "llamando una herramienta por ISyMCP"),
    ({"ishyp"}, "run", "ishyp", "workers ishyp corriendo"),
    ({"commit"}, "type", "Git", "creando el commit"),
    ({"push"}, "run", "Git", "subiendo commits"),
    ({"git", "worktrees"}, "sniff", "Git", "leyendo Git"),
    ({"ci", "actions", "workflow"}, "run", "CI", "mirando el CI"),
    ({"motor", "verify"}, "run", "", "corriendo las pruebas"),
    ({"write", "edit", "patch", "mkdir", "move", "rmdir", "delete"}, "type", "", "cambiando archivos"),
    ({"read", "glob", "tree", "resident"}, "sniff", "", "leyendo el proyecto"),
    ({"python", "command", "run", "bash"}, "run", "", "corriendo un comando"),
)


def _match(rules, words):
    return next((tuple(row) for keys, *row in rules if keys & words), None)


def state_for(event: str = "", tool: str = "") -> tuple[str, str, str]:
    """(pose, system, label) for an event or a tool call."""
    moment, work = set(_WORDS.split(event.lower())), set(_WORDS.split(tool.lower()))
    return _match(MOMENTS, moment) or _match(TOOLS, work) or _match(TOOLS, moment) or ("sit", "", "en reposo")
