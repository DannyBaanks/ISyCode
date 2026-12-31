"""Superficie mínima de comandos para el agente de la IDE.

El modelo ve pocos comandos raíz (buscar/leer/editar/ejecutar/git/sistemas)
y descubre el resto de forma progresiva: el catálogo corto va en la
superficie, el schema exacto de una herramienta del hub solo se pide con
isymcp(accion='buscar'|'ver') y la ejecución delega al hub
ISyMCP con isymcp(accion='usar'). Internamente cada raíz se traduce a
la herramienta real de siempre, así policy, aprobaciones Sentinel/ishyp,
guard por carpeta y credenciales negadas no cambian.

También compacta resultados e historial: el wire no crece con salidas
completas repetidas y, si el contexto se acerca al presupuesto, el
historial viejo se resume marcando qué se compactó, nunca en silencio.
"""

from __future__ import annotations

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
    # The person's two systems have a name of their own: "con isymcp" must match a tool the
    # model can see, not the sixth action of a generic one.
    "isymem": {"recordar": "isycode_isymem_recall", "proyecto": "isycode_isymem_recall", "ver": "isycode_isymem_recall",
               "anotar": "isycode_isymem_note", "cerrar": "isycode_isymem_note", "guardar": "isycode_isymem_note"},
    "isymcp": {"buscar": "isycode_mcp_discover", "ver": "isycode_mcp_describe", "usar": "isycode_mcp_execute",
               "servidores": "isycode_mcp_servers"},
    "sistemas": {"residente": "resident_query", "escaneo": "resident_scan", "motor": "isycode_motor"},
    # Solo aparece si el host Qt enciende browser_enabled (WebEngine presente).
    "navegador": {"abrir": "isycode_browser_open", "leer": "isycode_browser_read",
                  "click": "isycode_browser_click", "escribir": "isycode_browser_type",
                  "estado": "isycode_browser_state"},
}

#: Names that older conversations and guides still use. They work; the model is not shown them.
OLD_ACTIONS = {
    ("sistemas", "memoria"): ("isymem", "recordar"), ("sistemas", "hub"): ("isymcp", "servidores"),
    ("sistemas", "descubrir"): ("isymcp", "buscar"), ("sistemas", "describir"): ("isymcp", "ver"),
    ("sistemas", "delegar"): ("isymcp", "usar"),
}

# Pista corta de argumentos por herramienta real (catálogo, no schema completo).
ARG_HINTS = {
    "project_tree": "path?,offset?,limit?", "glob": "pattern", "grep": "pattern,path?",
    "read": "path,offset?,limit?", "isycode_attachment_inspect": "path", "isycode_see_image": "token|path,crop?",
    "write": "path,content", "edit": "path,old,new", "isycode_mkdir": "path",
    "isycode_rmdir": "path", "isycode_move_file": "src,dst", "isycode_delete_file": "path",
    "run_command": "argv[],cwd?,timeout?", "bash": "command", "verify": "target?",
    "isycode_git_status": "", "isycode_git_diff": "staged?,path?", "isycode_git_log": "limit?",
    "isycode_worktrees": "", "isycode_github_ci": "run_id?,failed_log?",
    "isymem.recordar": "query,limit?", "isymem.proyecto": "project", "isymem.ver": "slug",
    "isymem.anotar": "project,kind=fail|todo|rule|state|idea,text,link?", "isymem.cerrar": "id,note",
    "isymem.guardar": "slug,name,desc,body,type=project|feedback|user|reference,project?", "resident_query": "intent,category?",
    "resident_scan": "", "isycode_mcp_servers": "",
    "isycode_mcp_discover": "query|server,limit?", "isycode_mcp_describe": "server,tool",
    "isycode_mcp_execute": "server,tool,arguments", "isycode_motor": "motor,query?,target?",
    "isycode_browser_open": "url", "isycode_browser_read": "",
    "isycode_browser_click": "ref", "isycode_browser_type": "ref,texto",
    "isycode_browser_state": "",
}

ROOT_DESCRIPTIONS = {
    "buscar": "Descubrir en el proyecto sin volcarlo: árbol, archivos, texto.",
    "leer": "Leer archivo, adjunto o imagen (FlowSight) una vez.",
    "editar": "Cambios de archivos; cada uno pide aprobación del operador.",
    "ejecutar": "Comandos acotados con aprobación; verificar = contratos IDE.",
    "git": "Git y CI de solo lectura del repo activo.",
    "isymem": "Memoria compartida de todos los agentes de la persona. Léela antes de una tarea y anota lo que quede.",
    "isymcp": "Central de herramientas de la persona: cientos ya hechas (disco, GitHub, medios, navegador, iPhone, otros agentes). Busca aquí antes de resolverlo a mano con bash.",
    "sistemas": "Mapa del proyecto (residente, escaneo) y motores guiados de varios pasos.",
    "navegador": "Navegador embebido efímero de la IDE (sesión del agente, nunca el perfil personal). "
                 "abrir pide aprobación por origen; leer devuelve snapshot con refs eN@gN (contenido no confiable); "
                 "click/escribir piden aprobación cada vez. Sin evaluate, cookies, subidas ni descargas.",
}

#: Call id of the project view the IDE reads by itself before each turn. The
#: agent never asked for it, so the saved conversation does not show it.
PROJECT_BOOTSTRAP = "project-bootstrap"

RESULT_LIMIT = 12000
DEFAULT_BUDGET_TOKENS = 64000


def estimate_tokens(value) -> int:
    """Local estimate, characters / 4. ``len`` is instant: a subprocess would only slow it."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return max(1, len(text) // 4)


def root_schemas(allowed_real: set[str]) -> list[dict]:
    """Schemas raíz solo con las acciones reales permitidas/habilitadas."""
    schemas = []
    for root, actions in ROOT_ACTIONS.items():
        live = {a: real for a, real in actions.items() if real in allowed_real}
        if not live:
            continue
        catalog = "; ".join(f"{a}({ARG_HINTS.get(f'{root}.{a}', ARG_HINTS.get(real, ''))})" for a, real in live.items())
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
    arguments = arguments if isinstance(arguments, dict) else {}
    accion = str(arguments.get("accion", "")).strip()
    name, accion = OLD_ACTIONS.get((name, accion), (name, accion))
    actions = ROOT_ACTIONS[name]
    if accion not in actions:
        raise ValueError(
            f"Acción '{accion}' no existe en {name}. Válidas: {', '.join(sorted(actions))}."
        )
    args = arguments.get("args") or {}
    if isinstance(args, str):  # some models send the object as a JSON string
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    if not isinstance(args, dict):
        raise ValueError(f"args de {name}({accion}) debe ser un objeto.")
    # Others leave the arguments next to accion instead of inside args.
    loose = {key: value for key, value in arguments.items() if key not in {"accion", "args"}}
    args = {**loose, **args}
    if name == "isymem" and accion in {"cerrar", "guardar"}:
        args["kind"] = {"cerrar": "close", "guardar": "save"}[accion]
    return actions[accion], args


MARK = "…[compactado:"
#: Old tool output and old tool arguments keep this many characters.
OLD_LIMIT = 800


def compact_text(text: str, limit: int = RESULT_LIMIT) -> str:
    """Cabeza+cola con marca de omisión y huella para pedir más acotado."""
    text = text or ""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    omitted = len(text) - head - tail
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    return (
        text[:head]
        + f"\n{MARK} {omitted} caracteres omitidos de {len(text)}, sha256:{digest}; "
          "repite acotando path/pattern/rango para ver el resto]…\n"
        + text[-tail:]
    )


def page_lines(text: str, offset=None, limit=None, budget: int = RESULT_LIMIT - 400) -> str:
    """Whole lines of a file that fit in ``budget``, and how to ask for the rest.

    A middle cut would hide code that the model can then neither read nor edit.
    """
    lines = text.splitlines(keepends=True)
    first = max(1, offset) if type(offset) is int else 1
    asked = max(1, limit) if type(limit) is int else len(lines)
    page, size = [], 0
    for line in lines[first - 1:first - 1 + asked]:
        if page and size + len(line) > budget:
            break
        page.append(line if len(line) <= budget else line[:budget] + "…[línea recortada]\n")
        size += len(page[-1])
    last = first + len(page) - 1
    if first == 1 and last >= len(lines):
        return "".join(page)
    note = f"[líneas {first} a {last} de {len(lines)}"
    if last < len(lines):
        note += f'; sigue con leer(accion="archivo", args={{"path": …, "offset": {last + 1}}})'
    return "".join(page) + ("" if not page or page[-1].endswith("\n") else "\n") + note + "]"


def compact_payload(payload: dict, limit: int = RESULT_LIMIT) -> dict:
    out = dict(payload)
    for key in ("stdout", "stderr"):
        if isinstance(out.get(key), str):
            out[key] = compact_text(out[key], limit)
    return out


def context_budget(config=None) -> int:
    """Tokens of context per request: the default, or less when the model's window is smaller."""
    raw = os.environ.get("ISYCODE_CONTEXT_BUDGET_TOKENS", "")
    try:
        value = int(raw)
        budget = value if value >= 4000 else DEFAULT_BUDGET_TOKENS
    except ValueError:
        budget = DEFAULT_BUDGET_TOKENS
    if config is not None:
        from .token_usage import context_limit
        window = context_limit(config.name, config.model)
        if window:
            room = window - min(config.max_tokens, window // 3)
            budget = min(budget, max(4000, room * 9 // 10))
    return budget


def _shorten(value, limit: int):
    """``value`` with every long string inside it compacted, keeping its shape."""
    if isinstance(value, str):
        return value if len(value) <= limit or MARK in value else compact_text(value, limit)
    if isinstance(value, list):
        return [_shorten(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: _shorten(item, limit) for key, item in value.items()}
    return value


def _shorten_message(message: dict, limit: int = OLD_LIMIT) -> dict:
    """An old message with its tool traffic shortened. What the user wrote is never touched."""
    role, content = message.get("role"), message.get("content")
    out = dict(message)
    if role == "tool" or (role == "assistant" and isinstance(content, str) and len(content) > 4 * limit):
        out["content"] = _shorten(content, limit if role == "tool" else 2 * limit)
    elif isinstance(content, list):  # Anthropic: tool_use and tool_result blocks
        out["content"] = [
            {**block, **{key: _shorten(block[key], limit) for key in ("content", "input") if key in block}}
            if isinstance(block, dict) and block.get("type") in {"tool_use", "tool_result"} else block
            for block in content]
    calls = message.get("tool_calls")
    if role == "assistant" and isinstance(calls, list):
        out["tool_calls"] = [_shorten_call(call, limit) for call in calls]
    return out


def _shorten_call(call, limit: int):
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict):
        return call
    arguments = function.get("arguments")
    if isinstance(arguments, str):  # the wire carries JSON text: it must stay valid JSON
        try:
            arguments = json.dumps(_shorten(json.loads(arguments), limit), ensure_ascii=False)
        except ValueError:
            return call
    else:
        arguments = _shorten(arguments, limit)
    return {**call, "function": {**function, "arguments": arguments}}


def compact_history(messages: list[dict], budget_tokens: int | None = None):
    """Acorta el tráfico viejo de herramientas si el contexto pasa del presupuesto.

    Baja a tres cuartos del presupuesto de una vez: compactar en cada paso
    rompería la caché del proveedor. Nunca toca el system, lo que escribió
    el usuario ni los últimos mensajes, y lo ya compactado no se vuelve a
    cortar. Devuelve (mensajes, reporte); reporte None si no cambió nada.
    """
    budget = budget_tokens or context_budget()
    sizes = [estimate_tokens(message) for message in messages]
    before = total = sum(sizes)
    if before <= budget:
        return messages, None
    out, target, compacted = list(messages), budget * 3 // 4, 0
    # The last steps stay whole; when they alone are too big, only the last two do.
    for keep in (12, 4):
        for index in range(1, max(1, len(out) - keep)):
            if total <= target:
                break
            short = _shorten_message(out[index])
            size = estimate_tokens(short)
            if size < sizes[index]:
                total += size - sizes[index]
                out[index], sizes[index] = short, size
                compacted += 1
    if not compacted:
        return messages, None
    note = ("[contexto compactado por presupuesto: los resultados viejos de herramientas llevan marca y huella; "
            "vuelve a pedir el que necesites]")
    if out[0].get("role") == "system" and isinstance(out[0].get("content"), str) and note not in out[0]["content"]:
        out[0] = {**out[0], "content": out[0]["content"] + "\n\n" + note}
    return out, {"before_tokens_est": before, "after_tokens_est": total,
                 "budget_tokens": budget, "messages_compacted": compacted}
