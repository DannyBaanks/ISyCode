"""Superficie mínima de comandos para el agente de la IDE.

El modelo ve pocos comandos raíz (buscar/leer/editar/ejecutar/git/sistemas)
y descubre el resto de forma progresiva: el catálogo corto va en la
superficie, el schema exacto de una herramienta del hub solo se pide con
sistemas(accion='descubrir'|'describir') y la ejecución delega al hub
ISyMCP con sistemas(accion='delegar'). Internamente cada raíz se traduce a
la herramienta real de siempre, así policy, aprobaciones Sentinel/ishyp,
guard por carpeta y credenciales negadas no cambian.

También compacta resultados e historial: el wire no crece con salidas
completas repetidas y, si el contexto se acerca al presupuesto, el
historial viejo se resume marcando qué se compactó, nunca en silencio.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os

# raíz -> {acción: herramienta real}
ROOT_ACTIONS: dict[str, dict[str, str]] = {
    "buscar": {"arbol": "project_tree", "archivos": "glob", "texto": "grep"},
    "leer": {"archivo": "read", "adjunto": "isycode_attachment_inspect", "imagen": "isycode_see_image"},
    "editar": {
        "escribir": "write", "reemplazar": "edit", "carpeta": "isycode_mkdir",
        "quitar_carpeta": "isycode_rmdir", "mover": "isycode_move_file", "borrar": "isycode_delete_file",
    },
    "ejecutar": {"comando": "run_command", "bash": "bash", "verificar": "verify"},
    "git": {
        "estado": "isycode_git_status", "diff": "isycode_git_diff", "log": "isycode_git_log",
        "worktrees": "isycode_worktrees", "ci": "isycode_github_ci",
    },
    "sistemas": {
        "memoria": "isycode_isymem_recall", "residente": "resident_query", "escaneo": "resident_scan",
        "hub": "isycode_mcp_servers", "descubrir": "isycode_mcp_discover",
        "describir": "isycode_mcp_describe", "delegar": "isycode_mcp_execute", "motor": "isycode_motor",
    },
}

# Pista corta de argumentos por herramienta real (catálogo, no schema completo).
ARG_HINTS = {
    "project_tree": "path?,offset?,limit?", "glob": "pattern", "grep": "pattern,path?",
    "read": "path", "isycode_attachment_inspect": "path", "isycode_see_image": "token|path,crop?",
    "write": "path,content", "edit": "path,old,new", "isycode_mkdir": "path",
    "isycode_rmdir": "path", "isycode_move_file": "src,dst", "isycode_delete_file": "path",
    "run_command": "argv[],cwd?,timeout?", "bash": "command", "verify": "target?",
    "isycode_git_status": "", "isycode_git_diff": "staged?,path?", "isycode_git_log": "limit?",
    "isycode_worktrees": "", "isycode_github_ci": "repo?,run?",
    "isycode_isymem_recall": "query,project?,limit?", "resident_query": "intent,category?",
    "resident_scan": "", "isycode_mcp_servers": "",
    "isycode_mcp_discover": "query|server,limit?", "isycode_mcp_describe": "server,tool",
    "isycode_mcp_execute": "server,tool,arguments", "isycode_motor": "motor,query?,target?",
}

ROOT_DESCRIPTIONS = {
    "buscar": "Descubrir en el proyecto sin volcarlo: árbol, archivos, texto.",
    "leer": "Leer archivo, adjunto o imagen (FlowSight) una vez.",
    "editar": "Cambios de archivos; cada uno pide aprobación del operador.",
    "ejecutar": "Comandos acotados con aprobación; verificar = contratos IDE.",
    "git": "Git y CI de solo lectura del repo activo.",
    "sistemas": "ISyCo vía ISyMCP hub: memoria, residente, descubrir/describir/delegar herramientas MCP, motores. Descubre con query corta; pide schema solo de la elegida.",
}

RESULT_LIMIT = 12000
DEFAULT_BUDGET_TOKENS = 64000


def estimate_tokens(value) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if len(text) > 8192:
        try:
            from core.zigcore import estimate_tokens_zig
            counted = estimate_tokens_zig(text, floor=True)
            if counted is not None:
                return counted
        except Exception:
            pass
    return max(1, len(text) // 4)


def root_schemas(allowed_real: set[str]) -> list[dict]:
    """Schemas raíz solo con las acciones reales permitidas/habilitadas."""
    schemas = []
    for root, actions in ROOT_ACTIONS.items():
        live = {a: real for a, real in actions.items() if real in allowed_real}
        if not live:
            continue
        catalog = "; ".join(f"{a}({ARG_HINTS.get(real, '')})" for a, real in live.items())
        schemas.append({
            "type": "function",
            "function": {
                "name": root,
                "description": f"{ROOT_DESCRIPTIONS[root]} Acciones: {catalog}. Pasa los argumentos de la acción en args.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "accion": {"type": "string", "enum": sorted(live)},
                        "args": {"type": "object"},
                    },
                    "required": ["accion"],
                    "additionalProperties": False,
                },
            },
        })
    return schemas


def translate(name: str, arguments: dict | None):
    """Raíz+acción -> (herramienta real, args). None si no es raíz.

    Lanza ValueError con la razón si la acción no existe: el modelo recibe
    el catálogo válido en el error en vez de un fallo mudo.
    """
    if name not in ROOT_ACTIONS:
        return None
    arguments = arguments or {}
    accion = str(arguments.get("accion", "")).strip()
    actions = ROOT_ACTIONS[name]
    if accion not in actions:
        raise ValueError(
            f"Acción '{accion}' no existe en {name}. Válidas: {', '.join(sorted(actions))}."
        )
    args = arguments.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError(f"args de {name}({accion}) debe ser un objeto.")
    return actions[accion], dict(args)


def compact_text(text: str, limit: int = RESULT_LIMIT) -> str:
    """Cabeza+cola con marca de omisión y huella para pedir más acotado."""
    text = text or ""
    if len(text) <= limit:
        return text
    try:
        from core.zigcore import compact_text_zig
        compacted = compact_text_zig(text, limit)
        if compacted is not None:
            return compacted
    except Exception:
        pass
    head = limit * 2 // 3
    tail = limit - head
    omitted = len(text) - head - tail
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    return (
        text[:head]
        + f"\n…[compactado: {omitted} caracteres omitidos de {len(text)}, sha256:{digest}; "
          "repite acotando path/pattern/rango para ver el resto]…\n"
        + text[-tail:]
    )


def compact_payload(payload: dict, limit: int = RESULT_LIMIT) -> dict:
    out = dict(payload)
    for key in ("stdout", "stderr"):
        if isinstance(out.get(key), str):
            out[key] = compact_text(out[key], limit)
    return out


def context_budget() -> int:
    raw = os.environ.get("ISYCODE_CONTEXT_BUDGET_TOKENS", "")
    try:
        value = int(raw)
        return value if value >= 4000 else DEFAULT_BUDGET_TOKENS
    except ValueError:
        return DEFAULT_BUDGET_TOKENS


def compact_history(messages: list[dict], budget_tokens: int | None = None):
    """Compacta historial viejo si supera el presupuesto.

    Orden: primero resultados de herramientas viejos, luego mensajes
    intermedios. Conserva system, el primer user y los últimos 12 mensajes.
    Devuelve (mensajes, reporte); reporte None si no hizo falta. Lo
    compactado queda marcado en el propio mensaje, nunca en silencio.
    """
    budget = budget_tokens or context_budget()
    before = estimate_tokens(messages)
    if before <= budget:
        return messages, None
    out = copy.deepcopy(messages)
    keep_tail = 12
    protected = set(range(min(2, len(out)))) | set(range(max(0, len(out) - keep_tail), len(out)))
    compacted = 0
    # 1) resultados de herramientas viejos: son el grueso del wire.
    for i, message in enumerate(out):
        if estimate_tokens(out) <= budget:
            break
        if i in protected or message.get("role") != "tool":
            continue
        content = message.get("content")
        if isinstance(content, str) and len(content) > 800:
            message["content"] = compact_text(content, 800)
            compacted += 1
    # 2) mensajes intermedios largos.
    for i, message in enumerate(out):
        if estimate_tokens(out) <= budget:
            break
        if i in protected or message.get("role") == "system":
            continue
        content = message.get("content")
        if isinstance(content, str) and len(content) > 1200:
            message["content"] = compact_text(content, 1200)
            compacted += 1
    after = estimate_tokens(out)
    if not compacted:
        return messages, None
    report = {
        "before_tokens_est": before, "after_tokens_est": after,
        "budget_tokens": budget, "messages_compacted": compacted,
    }
    note = (
        f"[contexto compactado por presupuesto: {compacted} mensajes viejos resumidos, "
        f"~{before} -> ~{after} tokens estimados de {budget}; lo omitido lleva marca y huella]"
    )
    if out and out[0].get("role") == "system" and isinstance(out[0].get("content"), str):
        if "contexto compactado por presupuesto" not in out[0]["content"]:
            out[0]["content"] += "\n\n" + note
    return out, report
