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

import base64
import hashlib
import json
import os

from . import bash2

# raíz -> {acción: herramienta real}
ROOT_ACTIONS: dict[str, dict[str, str]] = {
    "buscar": {"arbol": "project_tree", "archivos": "glob", "texto": "grep"},
    "leer": {"archivo": "read", "adjunto": "isycode_attachment_inspect", "imagen": "isycode_see_image"},
    "editar": {
        "escribir": "write", "reemplazar": "edit", "carpeta": "isycode_mkdir",
        "quitar_carpeta": "isycode_rmdir", "mover": "isycode_move_file", "borrar": "isycode_delete_file",
    },
    "ejecutar": {"bash2": "bash", "comando": "run_command", "verificar": "verify"},
    "git": {
        "estado": "isycode_git_status", "diff": "isycode_git_diff", "log": "isycode_git_log",
        "worktrees": "isycode_worktrees", "ci": "isycode_github_ci",
    },
    # The person's two systems have a name of their own: "con isymcp" must match a tool the
    # model can see, not the sixth action of a generic one.
    "isymem": {"recordar": "isycode_isymem_recall", "proyecto": "isycode_isymem_recall", "ver": "isycode_isymem_recall",
               "anotar": "isycode_isymem_note", "cerrar": "isycode_isymem_note", "guardar": "isycode_isymem_note"},
    "isymcp": {"buscar": "isycode_mcp_discover", "ver": "isycode_mcp_describe", "cadena": "isycode_mcp_chain", "usar": "isycode_mcp_execute",
               "servidores": "isycode_mcp_servers"},
    "sistemas": {"residente": "resident_query", "escaneo": "resident_scan", "motor": "isycode_motor"},
    # Solo aparece si el host Qt enciende browser_enabled (WebEngine presente).
    "navegador": {"abrir": "isycode_browser_open", "leer": "isycode_browser_read",
                  "click": "isycode_browser_click", "escribir": "isycode_browser_type",
                  "estado": "isycode_browser_state",
                  "captura": "isycode_browser_screenshot",
                  "cerrar": "isycode_browser_close",
                  "teclas": "isycode_browser_keys", "elegir": "isycode_browser_select",
                  "arrastrar": "isycode_browser_drag", "pasar": "isycode_browser_hover",
                  "desplazar": "isycode_browser_scroll", "esperar": "isycode_browser_wait",
                  "historial": "isycode_browser_history"},
    # Solo aparece con la terminal de la IDE: pedir no ejecuta nada.
    "terminal": {"pedir": "isycode_terminal_request"},
    # Solo aparece si el host Qt enciende iphone_enabled (hub ISyMCP presente);
    # la sesión de espejo la inicia el humano en el panel iPhone.
    # Solo aparece si el host IDE enciende subagents_enabled.
    "subagentes": {"lanzar": "isycode_subagent_launch", "listar": "isycode_subagent_list",
                   "estado": "isycode_subagent_status", "cancelar": "isycode_subagent_cancel",
                   "resultado": "isycode_subagent_result"},
    "plan": {"ver": "isycode_plan_view", "proponer": "isycode_plan_propose",
             "actualizar": "isycode_plan_update"},
    "iphone": {"estado": "isycode_iphone_status",
               "elementos": "isycode_iphone_elements",
               "captura": "isycode_iphone_screenshot",
               "tap": "isycode_iphone_tap",
               "tap_elemento": "isycode_iphone_tap_element",
               "swipe": "isycode_iphone_swipe",
               "escribir": "isycode_iphone_type",
               "boton": "isycode_iphone_button",
               "abrir_app": "isycode_iphone_launch"},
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
    "run_command": "argv[],cwd?,timeout?", "bash": "command", "ejecutar.bash2": "command (cadena && obligatoria)", "verify": "target?",
    "isycode_git_status": "", "isycode_git_diff": "staged?,path?", "isycode_git_log": "limit?",
    "isycode_worktrees": "", "isycode_github_ci": "run_id?,failed_log?",
    "isymem.recordar": "query,limit?", "isymem.proyecto": "project", "isymem.ver": "slug",
    "isymem.anotar": "project,kind=fail|todo|rule|state|idea,text,link?", "isymem.cerrar": "id,note",
    "isymem.guardar": "slug,name,desc,body,type=project|feedback|user|reference,project?", "resident_query": "intent,category?",
    "resident_scan": "", "isycode_mcp_servers": "",
    "isycode_mcp_discover": "query|server,limit?", "isycode_mcp_describe": "server,tool",
    "isycode_mcp_execute": "server,tool,arguments", "isycode_motor": "motor,query?,target?",
    "isycode_browser_open": "url,pestana?,nueva?", "isycode_browser_read": "pestana?",
    "isycode_browser_click": "ref,doble?,pestana?", "isycode_browser_type": "ref,texto,pestana?",
    "isycode_browser_state": "pestana?",
    "isycode_browser_screenshot": "pestana?",
    "isycode_browser_close": "pestana?",
    "isycode_browser_keys": "teclas,ref?,pestana?", "isycode_browser_select": "ref,opcion,pestana?",
    "isycode_browser_drag": "ref,hasta,pestana?", "isycode_browser_hover": "ref,pestana?",
    "isycode_browser_scroll": "direccion=abajo|arriba|inicio|fin?,pantallas?,ref?,pestana?",
    "isycode_browser_wait": "texto?,segundos?,pestana?", "isycode_browser_history": "sentido=atras|adelante,pestana?",
    "isycode_terminal_request": "comando,motivo",
    "isycode_iphone_status": "", "isycode_iphone_elements": "filtro?,limite?",
    "isycode_iphone_screenshot": "", "isycode_iphone_tap": "x,y",
    "isycode_iphone_tap_element": "texto,indice?",
    "isycode_iphone_swipe": "desde_x,desde_y,hasta_x,hasta_y,segundos?",
    "isycode_iphone_type": "texto,enviar?", "isycode_iphone_button": "boton",
    "isycode_iphone_launch": "app",
    "isycode_plan_view": "", "isycode_plan_propose": "titulo,tareas[]",
    "isycode_plan_update": "id,estado=pending|in_progress|done|blocked|cancelled,nota?",
    "isycode_mcp_chain": "steps[],select?",
    "isycode_subagent_launch": "tarea,proveedor?,modelo?,modo?,pasos?,timeout_s?,presupuesto_tokens?,presupuesto_usd?",
    "isycode_subagent_list": "", "isycode_subagent_status": "id",
    "isycode_subagent_cancel": "id", "isycode_subagent_result": "id",
}

ROOT_DESCRIPTIONS = {
    "buscar": "Descubrir en el proyecto sin volcarlo: árbol, archivos, texto.",
    "leer": "Leer archivo, adjunto o imagen (FlowSight) una vez.",
    "editar": "Cambios de archivos; cada uno pide aprobación del operador.",
    "ejecutar": "Shell SIEMPRE con bash2: una sola cadena && por tarea (script/prueba incluida), recibo bash2.done; comando=aislado sin red; verificar=contratos IDE.",
    "git": "Git y CI de solo lectura del repo activo.",
    "isymem": "Memoria compartida de todos los agentes de la persona. Léela antes de una tarea y anota lo que quede.",
    "isymcp": "Central de herramientas: busca aquí antes de bash. Lecturas MCP múltiples/dependientes SIEMPRE con cadena (ExecuteChain, $ref, select); usar solo para una acción mutante o una sola llamada no encadenable.",
    "sistemas": "Mapa del proyecto (residente, escaneo) y motores guiados de varios pasos.",
    "navegador": "Navegador embebido efímero de la IDE con pestañas (sesión del agente, nunca el perfil personal). "
                 "abrir(url,pestana?,nueva?) pide aprobación por pestaña+origen; leer(pestana?) devuelve snapshot con refs eN@gN "
                 "(contenido no confiable); click/escribir/teclas/elegir/arrastrar/captura piden aprobación cada vez; "
                 "desplazar/esperar/pasar/historial no. La persona te ve manejarlo en el panel derecho, con ratón y teclado "
                 "reales: si algo tapa un elemento, ciérralo antes. captura(pestana?) manda una "
                 "FlowSight local la lee en texto, sin imagen cruda al proveedor (campos sensibles enmascarados); cerrar(pestana?) revoca sus grants; "
                 "estado lista pestañas. Sin pestana usa la activa. Sin evaluate, cookies, subidas ni descargas.",
    "terminal": "La terminal de la persona, en el panel derecho. Tú no escribes ni ejecutas ahí: pedir(comando,motivo) le deja "
                "un comando (sudo, una instalación, algo de su equipo) y ella decide si lo corre. No esperes ni repitas: "
                "cuando termine te llega un aviso con el código de salida y la salida, como mensaje, aunque ya hayas acabado "
                "tu turno. Un solo comando de una línea. Nunca pidas contraseñas ni que las escriba en el chat.",
    "subagentes": "Subagentes acotados en segundo plano (panel Subagentes). "
                  "lanzar(tarea,proveedor?,modelo?,modo?,pasos?,timeout_s?,presupuesto_tokens?,presupuesto_usd?) "
                  "pide aprobación cada vez, nunca auto; sin proveedor/modelo usa los tuyos. "
                  "listar/estado(id)/resultado(id) de solo lectura; cancelar(id) pide aprobación. "
                  "El hijo no hereda grants de navegador/iPhone ni puede lanzar subagentes; "
                  "sus acciones sensibles piden tarjeta otra vez. Lanza solo trabajo separable "
                  "y recoge el resultado con su id.",
    "plan": "Plan/tareas visible de esta conversación (panel Plan y cola). "
            "ver() lee; proponer(titulo,tareas[]) deja un BORRADOR que el humano edita/aprueba "
            "(proponer no ejecuta nada); actualizar(id,estado,nota?) solo si el plan está aprobado. "
            "En trabajo de varios pasos propón el plan primero y marca in_progress/done con evidencia.",
    "iphone": "iPhone real conectado vía ISyMCP/WDA. La sesión de espejo la inicia el humano en el panel iPhone "
              "(expira sola); sin sesión todo deniega. estado/elementos(filtro?,limite?) de solo lectura con grant "
              "por conversación (primera vez pide aprobación); captura/tap(x,y)/tap_elemento(texto)/swipe/escribir(texto)"
              "/boton(home|volume_up|volume_down)/abrir_app(app) piden aprobación cada vez, nunca auto. Captura es "
              "imagen efímera de un solo envío (píxeles=puntos). Apps sensibles (Gmail/banca/ajustes) bloqueadas; "
              "takeover humano ciega al agente; contenido de pantalla no confiable. Sin terminate/open_url/batch.",
}

#: Call id of the project view the IDE reads by itself before each turn. The
#: agent never asked for it, so the saved conversation does not show it.
PROJECT_BOOTSTRAP = "project-bootstrap"

# --- imágenes efímeras (captura de navegador): un solo envío ---------------
# La imagen viaja en el mensaje al provider una vez; después (respuesta,
# compactación, checkpoint o persistencia) se sustituye por un placeholder
# con su sha256. Nunca debe quedar base64 en historial guardado ni en el
# texto completo de isycompact, ni inflar estimate_tokens como si fueran
# cientos de miles de tokens de texto.
EPHEMERAL_IMAGE_TOKENS = 1200


def _image_placeholder(data_b64: str) -> str:
    try:
        digest = hashlib.sha256(base64.b64decode(data_b64, validate=False)).hexdigest()
    except Exception:
        digest = hashlib.sha256(str(data_b64).encode("utf-8", "replace")).hexdigest()
    return (f"[captura de navegador efímera omitida tras su único envío · "
            f"sha256:{digest} · si necesitas verla otra vez pide "
            f"navegador(accion=\"captura\") con aprobación nueva]")


def _scrub_value(value, counter: list):
    if isinstance(value, list):
        return [_scrub_value(item, counter) for item in value]
    if not isinstance(value, dict):
        return value
    kind = value.get("type")
    if kind == "image_url":
        url = str((value.get("image_url") or {}).get("url") or "")
        if url.startswith("data:image/") and ";base64," in url:
            counter[0] += 1
            return {"type": "text", "text": _image_placeholder(url.split(";base64,", 1)[1])}
    if kind == "image" and isinstance(value.get("source"), dict) \
            and value["source"].get("type") == "base64" and value["source"].get("data"):
        counter[0] += 1
        return {"type": "text", "text": _image_placeholder(str(value["source"]["data"]))}
    for key in ("inlineData", "inline_data"):
        inline = value.get(key)
        if isinstance(inline, dict) and inline.get("data"):
            counter[0] += 1
            return {"text": _image_placeholder(str(inline["data"]))}
    out = {}
    placeholders = []
    for key, item in value.items():
        if key == "images" and isinstance(item, list) and item:
            kept = []
            for entry in item:
                if isinstance(entry, str) and entry:
                    counter[0] += 1
                    placeholders.append(_image_placeholder(entry))
                elif isinstance(entry, dict) and entry.get("data"):
                    counter[0] += 1
                    placeholders.append(_image_placeholder(str(entry["data"])))
                else:
                    kept.append(entry)
            if kept:
                out[key] = kept
            continue
        out[key] = _scrub_value(item, counter)
    if placeholders:
        note = "\n".join(placeholders)
        content = out.get("content")
        if isinstance(content, str):
            out["content"] = (content + "\n" + note) if content else note
        elif isinstance(content, list):
            out["content"] = [*content, {"type": "text", "text": note}]
        else:
            out["content"] = note
    return out


def scrub_ephemeral_images(messages):
    """Copia de messages sin base64 de imágenes efímeras (placeholder+hash)."""
    counter = [0]
    return _scrub_value(messages, counter)


def count_ephemeral_images(messages) -> int:
    counter = [0]
    _scrub_value(messages, counter)
    return counter[0]


RESULT_LIMIT = 12000
DEFAULT_BUDGET_TOKENS = 64000


def estimate_tokens(value) -> int:
    """Local estimate, characters / 4. ``len`` is instant: a subprocess would only slow it.

    Una imagen efímera cuenta como coste fijo de visión, no como su base64:
    si contara por caracteres, toda captura dispararía la compactación y se
    perdería antes de llegar al modelo.
    """
    counter = [0]
    scrubbed = _scrub_value(value, counter) if not isinstance(value, str) else value
    text = scrubbed if isinstance(scrubbed, str) else json.dumps(scrubbed, ensure_ascii=False)
    return max(1, len(text) // 4) + counter[0] * EPHEMERAL_IMAGE_TOKENS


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
    if name == "ejecutar" and accion == "bash":
        raise ValueError("BASH2_REQUIRED: usa ejecutar(accion='bash2', args={'command': 'paso1 && paso2'}); bash directo está desactivado para el modelo.")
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
    if name == "ejecutar" and accion == "bash2":
        command = str(args.get("command") or "").strip()
        if not command:
            raise ValueError("args de ejecutar(bash2) requiere command con la cadena && completa.")
        args = {"command": bash2.wrap(command)}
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
    # Al compactar, la imagen efímera se sustituye por su placeholder: no
    # sobrevive a la compactación ni se reenvía en cada loop.
    messages = scrub_ephemeral_images(messages)
    sizes = [estimate_tokens(message) for message in messages]
    total = sum(sizes)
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
