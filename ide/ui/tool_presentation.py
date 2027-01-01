"""Deterministic presentation hook over real tool arguments/results.

This only formats native UI. It never changes model output, wire results,
policy, approval or evidence. Unknown/malformed payloads stay unknown.
"""
from __future__ import annotations

import difflib
import json
import shlex

from core import bash2

BROAD_GLOBS = {"**/*", "**", "*", "./**/*", "./*"}
TITLES = {"project_tree": "Árbol del proyecto", "read": "Leer archivo",
          "write": "Crear archivo", "edit": "Editar archivo", "glob": "Buscar archivos",
          "grep": "Buscar texto", "resident_query": "Consultar residente",
          "resident_scan": "Escaneo estructural", "run_command": "Ejecutar comando",
          "bash": "Bash", "host_bash": "Bash", "isycode_github_ci": "GitHub Actions",
          "verify": "Verificar contratos internos",
          "isycode_git_status": "Git status",
          "isycode_git_diff": "Git diff",
          "isycode_git_log": "Historial Git",
          "isycode_worktrees": "Git worktrees",
          "isycode_isymem_recall": "Leer ISyMem",
          "isycode_isymem_note": "Anotar en ISyMem",
          "isycode_mcp_servers": "Servidores de ISyMCP",
          "isycode_mcp_discover": "Buscar en ISyMCP",
          "isycode_mcp_describe": "Ver herramienta de ISyMCP",
          "isycode_mcp_execute": "Usar ISyMCP", "isycode_mcp_chain": "Cadena ISyMCP",
          "isycode_mkdir": "Crear carpeta",
          "isycode_move_file": "Mover archivo",
          "isycode_delete_file": "Eliminar archivo",
          "isycode_browser_open": "Abrir en navegador",
          "isycode_browser_read": "Leer página (snapshot)",
          "isycode_browser_click": "Click en navegador",
          "isycode_browser_type": "Escribir en navegador",
          "isycode_browser_state": "Estado del navegador",
          "isycode_browser_screenshot": "Captura del navegador",
          "isycode_browser_close": "Cerrar pestaña del navegador",
          "isycode_browser_keys": "Teclas en el navegador",
          "isycode_browser_select": "Elegir de una lista en el navegador",
          "isycode_browser_drag": "Arrastrar en el navegador",
          "isycode_browser_hover": "Pasar el puntero en el navegador",
          "isycode_browser_scroll": "Desplazar la página",
          "isycode_browser_wait": "Esperar a la página",
          "isycode_browser_history": "Atrás o adelante en el navegador",
          "isycode_terminal_request": "Pedirte un comando en tu terminal",
          "isycode_iphone_status": "Estado del iPhone",
          "isycode_iphone_elements": "Elementos del iPhone",
          "isycode_iphone_screenshot": "Captura del iPhone",
          "isycode_iphone_tap": "Tap en el iPhone",
          "isycode_iphone_tap_element": "Tap a elemento del iPhone",
          "isycode_iphone_swipe": "Swipe en el iPhone",
          "isycode_iphone_type": "Escribir en el iPhone",
          "isycode_iphone_button": "Botón del iPhone",
          "isycode_iphone_launch": "Abrir app en el iPhone",
          "isycode_subagent_launch": "Lanzar subagente",
          "isycode_subagent_list": "Listar subagentes",
          "isycode_subagent_status": "Estado del subagente",
          "isycode_subagent_cancel": "Cancelar subagente",
          "isycode_subagent_result": "Resultado del subagente",
          "isycode_plan_view": "Ver el plan", "isycode_plan_propose": "Proponer un plan",
          "isycode_plan_update": "Avanzar el plan", "isycode_motor": "Motor guiado",
          "isycode_attachment_inspect": "Leer adjunto", "isycode_see_image": "Ver imagen",
          "isycode_rmdir": "Quitar carpeta"}
# Danny's compact prefixes: ASCII-art icons, no emoji: consola [>_],
# lupa [O-], documento [|=+]/[|=>]/[|=~], eslabones [o-o], nodos [o*o],
# pergamino {==}. The kind is presentation
# only; policy still sees the real tool name and arguments.
TOOL_KINDS = {
    "EXECUTE": ("[>_]", {"bash", "host_bash", "run_command", "verify", "python",
                     "isycode_browser_open", "isycode_browser_click", "isycode_browser_type",
                     "isycode_browser_close", "isycode_browser_keys", "isycode_browser_select",
                     "isycode_browser_drag", "isycode_browser_hover", "isycode_browser_history",
                     "isycode_terminal_request", "isycode_iphone_tap", "isycode_iphone_tap_element",
                     "isycode_iphone_swipe", "isycode_iphone_type", "isycode_iphone_button",
                     "isycode_iphone_launch", "isycode_subagent_launch",
                     "isycode_subagent_cancel"}),
    "READ": ("[O-]", {"read", "project_tree", "glob", "grep", "resident_query", "resident_scan",
                     "isycode_git_status", "isycode_git_diff", "isycode_git_log", "isycode_worktrees",
                     "isycode_isymem_recall", "isycode_mcp_servers", "isycode_mcp_discover",
                     "isycode_mcp_describe", "isycode_attachment_inspect", "isycode_see_image",
                     "isycode_github_ci", "isycode_browser_read", "isycode_browser_state",
                     "isycode_browser_screenshot", "isycode_browser_scroll", "isycode_browser_wait",
                     "isycode_iphone_status",
                     "isycode_iphone_elements", "isycode_iphone_screenshot",
                     "isycode_subagent_list", "isycode_subagent_status",
                     "isycode_subagent_result"}),
    "WRITE": ("[|=+]", {"write", "isycode_mkdir", "isycode_move_file", "isycode_isymem_note"}),
    "EDIT": ("[|=>]", set()),  # edit con solo adiciones; ver classify_tool
    "DIFF": ("[|=~]", {"isycode_rmdir", "isycode_delete_file"}),
    "CHAIN": ("[o-o]", {"isycode_mcp_chain"}),
    "PLAN": ("{==}", {"isycode_plan_view", "isycode_plan_propose", "isycode_plan_update"}),
    "MCP": ("[o*o]", {"isycode_mcp_execute", "isycode_motor"}),
}
KIND_ORDER = ("EXECUTE", "READ", "WRITE", "EDIT", "DIFF", "CHAIN", "PLAN", "MCP", "OTHER")


def classify_tool(name, arguments=None, evidence=None):
    """Return (kind, ascii_icon) for the compact summary/filter row."""
    args = arguments if isinstance(arguments, dict) else {}
    command = str(args.get("command") or "")
    if name in {"bash", "host_bash"} and "bash2" in command:
        return "EXECUTE", "[>_2]"
    if name == "isycode_mcp_execute" and str(args.get("tool") or "") == "executechain":
        return "CHAIN", "[o-o]"
    if name == "write":
        proposal = (evidence or {}).get("proposal") or args
        if isinstance(proposal, dict) and proposal.get("before_sha256"):
            before, after = proposal.get("before"), args.get("content")
            if isinstance(before, str) and isinstance(after, str) and len(after) > len(before):
                # Solo inserciones si todas las líneas originales siguen en orden.
                remaining = iter(after.splitlines())
                if all(line in remaining for line in before.splitlines()):
                    return "EDIT", "[|=>]"
            return "DIFF", "[|=~]"
    if name == "edit":
        # WRITE = archivo nuevo (write); EDIT = solo agrega lineas a uno
        # existente; DIFF = reemplaza o borra codigo.
        old, new = args.get("old"), args.get("new")
        if isinstance(old, str) and isinstance(new, str) and len(new) > len(old):
            ops = {op for op, *_ in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()}
            if ops <= {"equal", "insert"}:
                return "EDIT", "[|=>]"
        return "DIFF", "[|=~]"
    for kind in KIND_ORDER[:-1]:
        icon, names = TOOL_KINDS[kind]
        if name in names or (kind == "EXECUTE" and str(name).startswith("local_")):
            return kind, icon
    return "OTHER", "[?]"


def tool_prefix(name, arguments=None):
    kind, icon = classify_tool(name, arguments)
    return f"{icon} {kind}"


def compact_tool_summary(cards):
    """One line: '1 [>_] EXECUTE · 2 [O-] READ · 1 [|=+] WRITE · 1 [|=~] DIFF'."""
    return compact_kinds(classify_tool(name, arguments) for name, arguments in cards)


def compact_kinds(kinds):
    counts = {}
    for kind, icon in kinds:
        prev_count, prev_icon = counts.get(kind, (0, icon))
        # Keep the [>_2] marker when any EXECUTE in the group ran via bash2.
        counts[kind] = (prev_count + 1, "[>_2]" if "[>_2]" in (prev_icon, icon) else icon)
    return " · ".join(f"{counts[k][0]} {counts[k][1]} {k}" for k in KIND_ORDER if k in counts)

ERRORS = {"FILE_NOT_FOUND": "no encontrado", "PROJECT_PATH_NOT_FOUND": "no encontrada",
          "PATH_NOT_FOUND": "no encontrada", "NOT_A_DIRECTORY": "no es una carpeta",
          "NOT_A_FILE": "no es un archivo", "PROJECT_PATH_EXCLUDED": "excluida de la vista",
          "PROJECT_SYMLINK_EXCLUDED": "enlace excluido", "PATH_OUTSIDE_WORKSPACE": "fuera del proyecto",
          "INVALID_PAGE": "paginación inválida", "PLAN_MODE_WRITE_DENIED": "bloqueado en PLAN",
          "USER_REJECTED": "rechazado por ti", "CANCELLED": "detenida",
          "TOOL_DISABLED": "herramienta desactivada", "POLICY_DENIED": "bloqueado por la política",
          "APPROVAL_REQUIRED": "requiere aprobación", "SEARCH_LIMIT": "límite de búsqueda alcanzado"}


def compact(value, limit=180):
    if isinstance(value, (dict, list, tuple)):
        return "valor estructurado · ver Detalles"
    text = " ".join(str(value).split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _payload(stdout):
    if not isinstance(stdout, str) or len(stdout) > 1_000_000:
        return None
    try:
        value = json.loads(stdout)
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None


def _count(data, field):
    value = data.get(field)
    return len(value) if isinstance(value, list) else None


def present_tool(name, arguments, result=None):
    """Return bounded plain-text title/summary/status from an actual result."""
    args = arguments if isinstance(arguments, dict) else {}
    directory = name == "project_tree" or (name == "glob" and isinstance(args.get("pattern"), str) and args["pattern"] in BROAD_GLOBS)
    title = "Árbol del proyecto" if directory else TITLES.get(name, compact(name, 60))
    kind, icon = classify_tool(name, args, (result or {}).get("evidence"))
    if kind in {"EDIT", "DIFF"}:
        title = "Agregar líneas" if kind == "EDIT" else "Reemplazar código"
    title = f"{icon} {kind} · {title}"
    path = compact(args.get("path", "."))
    if directory:
        subject = "Carpeta: " + ("raíz del proyecto" if path in {".", ""} else path)
    elif name in {"read", "write", "edit"}:
        subject = "Archivo: " + compact(args.get("path", "sin ruta"))
    elif name == "resident_query":
        subject = "Residente · categoría: " + compact(args.get("category", "general"), 50)
    elif name == "resident_scan":
        subject = "Escaneo de referencias y cambios del proyecto"
    elif name == "glob":
        subject = "Archivos: " + compact(args.get("pattern", "sin patrón"))
    elif name == "grep":
        subject = "Texto: " + compact(args.get("pattern", ""), 100) + " · carpeta: " + path
    elif name == "run_command":
        argv = args.get("argv")
        command = shlex.join(argv) if isinstance(argv, list) and all(isinstance(x, str) for x in argv) else "argumentos recibidos en formato no válido"
        subject = "Comando: " + compact(command)
    elif name in {"bash", "host_bash"}:
        command = str(args.get("command", ""))
        inside = bash2.unwrap(command)
        command = command if inside is None else inside
        subject = "$ " + compact(command, 300)
    else:
        subject = title + (" · " + compact(args.get("target")) if args.get("target") else "")
    if result is None:
        return {"title": title, "summary": subject + " · ejecutando…", "status": "ejecutando…"}
    if not result.get("success"):
        code = result.get("error_code", "")
        prefix = str(result.get("stderr") or "").split(":", 1)[0]
        # Runtime discovery currently returns a generic code with a typed prefix.
        if code == "RUNTIME_ERROR" and prefix in ERRORS:
            code = prefix
        description = ERRORS.get(code, "falló · consulta Detalles")
        if code == "COMMAND_FAILED" and result.get("returncode") is not None:
            description = f"código de salida {result['returncode']}"
        return {"title": title, "summary": subject + " · " + description,
                "status": "■ detenida" if code == "CANCELLED" else "✗ " + description}
    data = _payload(result.get("stdout", "")) if name in {"project_tree", "glob", "grep", "resident_query", "resident_scan"} else None
    status, summary = "✓ completada", subject + " · completado"
    if directory and data is not None and isinstance(data.get("entries"), list):
        count = len(data["entries"])
        partial = bool(data.get("truncated"))
        status = f"✓ {count} elementos" + (" · vista parcial" if partial else "")
        summary = subject + (" · sin entradas visibles" if count == 0 and not partial else f" · {count} elementos en esta página")
        if partial:
            summary += " · vista parcial"
        names = [compact(item.get("path", ""), 65) for item in data["entries"][:4] if isinstance(item, dict)]
        if names:
            summary += "\n" + " · ".join(names) + (" · …" if count > 4 else "")
    elif name == "resident_query" and data is not None:
        references = _count(data, "relevant")
        restrictions = _count(data, "constraints")
        summary = "Residente: " + (f"{references} referencias registradas" if references is not None else "consulta recibida")
        if restrictions is not None:
            summary += f" · {restrictions} restricciones"
        summary += "\nExistencia de archivos en disco no comprobada por esta consulta."
        status = "✓ consulta recibida" + (" · hechos desconocidos" if data.get("status") == "unknown" else "")
    elif name == "resident_scan" and data is not None:
        changes = [(label, _count(data, key)) for label, key in (("añadidos", "files_added"), ("modificados", "files_modified"), ("eliminados", "files_deleted"))]
        summary = "Escaneo estructural: " + " · ".join(f"{n} {label}" for label, n in changes if n is not None)
        if not any(n is not None for _, n in changes):
            summary = "Escaneo estructural recibido · consulta Detalles"
    elif name == "grep" and data is not None and isinstance(data.get("matches"), list):
        count = len(data["matches"])
        summary = subject + f" · {count} coincidencias recibidas"
        if data.get("truncated"):
            summary += " · resultado parcial"
        skipped = data.get("skipped_files")
        if type(skipped) is int and skipped > 0:
            summary += f" · {skipped} archivos omitidos"
    elif name == "read":
        content = result.get("stdout") or ""
        summary = subject + (" · archivo vacío" if not content else f" · lectura recibida ({len(content.splitlines())} líneas)")
    elif name in {"write", "edit"}:
        summary = subject + " · cambio aplicado"
    elif name == "run_command":
        code = result.get("returncode")
        summary = subject + (f" · código de salida: {code}" if code is not None else " · resultado recibido")
    elif name in {"bash", "host_bash"}:
        summary = subject
    elif name == "glob":
        content = result.get("stdout") or ""
        if content.lstrip().startswith(("{", "[")):
            summary = subject + " · salida estructurada recibida · consulta Detalles"
        else:
            summary = subject + (f" · {len(content.splitlines())} rutas recibidas" if content else " · sin rutas coincidentes")
    elif name not in TITLES:
        summary = subject + " · salida disponible en Detalles"
    return {"title": title, "summary": summary[:650], "status": status}
