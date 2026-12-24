"""Malbolgato se comporta según la herramienta/sistema activo.

Mapeo evento -> (pose, sistema, etiqueta). Las poses son las que ya dibuja
ui/cat.py; los clips 3D, cuando se suelten en assets/malbolgato, se cuelgan
de estas mismas claves sin tocar el mapeo.
"""
from __future__ import annotations

# (claves en el nombre de herramienta/evento, pose, sistema, etiqueta)
RULES = (
    (("zgrep", "zigrep"), "sniff", "ZiGrep", "olfateando con ZiGrep"),
    (("isymcp", "mcp"), "think", "ISyMCP", "llamando herramienta ISyMCP"),
    (("ishyp",), "run", "ishyp", "workers ishyp corriendo"),
    (("flowsight", "screenshot", "captura"), "sniff", "FlowSight", "mirando con FlowSight"),
    (("isymem", "recall"), "think", "ISyMem", "recordando con ISyMem"),
    (("ci_green", "ci verde"), "joy", "CI", "CI en verde"),
    (("ci_red", "ci rojo", "ci_failed"), "error", "CI", "CI en rojo"),
    (("ci", "actions", "workflow"), "run", "CI", "CI corriendo"),
    (("commit",), "type", "Git", "creando commit"),
    (("push",), "run", "Git", "subiendo commits"),
    (("approval", "sentinel", "permiso"), "ask", "Sentinel", "esperando tu aprobación"),
    (("error", "failed"), "error", "", "algo falló"),
)


def state_for(event: str = "", tool: str = "") -> tuple[str, str, str]:
    """(pose, sistema, etiqueta) para un evento o llamada a herramienta."""
    hay = f"{event} {tool}".lower()
    for keys, pose, system, label in RULES:
        if any(k in hay for k in keys):
            return pose, system, label
    return "sit", "", "en reposo"
