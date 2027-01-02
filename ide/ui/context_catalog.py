"""Action inventory for the Qt surfaces in docs/design/clic-derecho.md.

Targets are attributes of the panel unless prefixed by window. A button is
invoked through click(), keeping the original validation and confirmation.
Only this module supplies bindings, never project data or item metadata.
"""

from typing import NamedTuple


class Action(NamedTuple):
    label: str
    operation: str
    target: str


SCREENS = {
    "Conversaciones": (
        Action("Nueva conversación", "click", "new_button"),
        Action("Filtrar conversaciones", "focus", "search"),
        Action("Abrir carpeta…", "click", "add_folder_button"),
    ),
    "Chat": (
        Action("Escribir en el chat", "focus", "input"),
        Action("Adjuntar archivos…", "click", "attach_button"),
        Action("Ir al final", "call", "_scroll_to_bottom_forced"),
        Action("Nueva conversación", "call", "window._new_session"),
    ),
    "Workspace": (
        Action("Buscar archivos", "focus", "search"),
        Action("Plegar carpetas", "call", "tree.collapseAll"),
        Action("Abrir rápido…", "call", "window.open_quick_open"),
    ),
    "Editor": (
        Action("Guardar", "click", "save_button"),
        Action("Buscar y reemplazar", "find", "toggle_find_bar"),
        Action("Ver diferencias", "page", "Diff"),
        Action("Abrir rápido…", "call", "window.open_quick_open"),
    ),
    "Cambios": (
        Action("Actualizar propuestas", "call", "refresh"),
        Action("Ver diferencias del editor", "page", "Diff"),
        Action("Ver evidencia", "page", "Evidence"),
    ),
    "Diff": (
        Action("Actualizar diferencias", "call", "window._refresh_diff"),
        Action("Volver al editor", "page", "Editor"),
        Action("Ver propuestas", "page", "Cambios"),
    ),
    "GitHub": (
        Action("Buscar repositorios", "focus", "rail.search"),
        Action("Inicio de Git", "click", "rail.home_button"),
        Action("Actualizar repositorios", "click", "rail.refresh_button"),
        Action("Ver procesos", "page", "Procesos"),
    ),
    "Procesos": (
        Action("Filtrar por repositorio o tarea", "focus", "repo_filter"),
        Action("Actualizar procesos", "call", "refresh"),
        Action("Ver estado del sistema", "page", "Status"),
    ),
    "Espacios": (
        Action("Filtrar ubicaciones", "focus", "search"),
        Action("Medir de nuevo", "click", "reload"),
        Action("Elegir otra carpeta…", "click", "choose"),
        Action("Ver procesos", "page", "Procesos"),
    ),
    "ISyMCP": (
        Action("Comprobar todo", "click", "refresh_btn"),
        Action("Buscar skills", "focus", "skill_search"),
        Action("Ver herramientas", "page", "Tool calls"),
    ),
    "Tool calls": (
        Action("Añadir herramienta…", "call", "_open_add_tool"),
        Action("Comprobar herramientas", "click", "eco_refresh_btn"),
        Action("Ver servidores y conectores", "page", "ISyMCP"),
    ),
    "Tests": (
        Action("Editar comando", "focus", "command"),
        Action("Detectar pruebas", "click", "discover_button"),
        Action("Revisar y ejecutar…", "click", "run_button"),
        Action("Ver evidencia", "page", "Evidence"),
    ),
    "Evidence": (
        Action("Actualizar recibos", "click", "refresh_receipts_btn"),
        Action("Ver informe", "click", "report_button"),
        Action("Ver contratos de ISyCo", "click", "bridge_button"),
        Action("Ver pruebas", "page", "Tests"),
    ),
    "Status": (
        Action("Actualizar estado", "click", "refresh_btn"),
        Action("Ver componentes", "page", "Sistemas"),
        Action("Ver procesos", "page", "Procesos"),
    ),
    "Policy": (
        Action("Actualizar políticas", "call", "refresh"),
        Action("Ver permisos en ajustes", "page", "Ajustes"),
    ),
    "Resident": (
        Action("Buscar en el grafo", "focus", "graph_search"),
        Action("Encuadrar grafo", "call", "graph_view.fit_all"),
        Action("Escribir consulta", "focus", "query_input"),
        Action("Consultar estado", "click", "status_button"),
    ),
    "Worktrees": (
        Action("Actualizar copias", "click", "refresh_btn"),
        Action("Crear worktree…", "click", "create_btn"),
        Action("Ver uso de espacio", "page", "Espacios"),
    ),
    "Sistemas": (
        Action("Comprobar componentes", "click", "refresh_button"),
        Action("Ver estado del sistema", "page", "Status"),
    ),
    "Config": (
        Action("Actualizar conexiones", "click", "refresh_button"),
        Action("Filtrar modelos", "focus", "model_filter"),
        Action("Elegir ejecutable…", "click", "subscriptions.browse"),
        Action("Ver ficha del modelo", "page", "Modelo"),
    ),
    "Modelo": (
        Action("Editar nombre del modelo", "focus", "model_edit"),
        Action("Traer del proveedor…", "click", "fetch_button"),
        Action("Ver conexiones", "page", "Config"),
    ),
    "Ajustes": (
        Action("Actualizar permisos", "call", "refresh_grants"),
        Action("Buscar actualizaciones", "click", "update_button"),
        Action("Ver políticas", "page", "Policy"),
    ),
    "Terminal": (
        Action("Escribir comando", "focus", "input"),
        Action("Comando anterior", "call", "history_up"),
        Action("Comando siguiente", "call", "history_down"),
        Action("Ver procesos", "page", "Procesos"),
    ),
    "Plan y cola": (
        Action("Nueva tarea", "focus", "new_task"),
        Action("Encolar un mensaje", "focus", "new_prompt"),
        Action("Aprobar plan", "click", "approve_button"),
    ),
    "Subagentes": (
        Action("Escribir la tarea", "focus", "task_input"),
        Action("Lanzar subagente", "click", "launch_button"),
        Action("Cancelar todos", "click", "cancel_all_button"),
    ),
    "Checkpoints": (
        Action("Actualizar", "click", "refresh_button"),
        Action("Deshacer el turno elegido", "click", "undo_button"),
        Action("Rehacer el turno elegido", "click", "redo_button"),
    ),
    "Navegador": (
        Action("Escribir una dirección", "focus", "address"),
        Action("Recargar", "click", "reload_button"),
        Action("Tomar o devolver el control", "click", "takeover_button"),
        Action("Detener", "click", "stop_button"),
    ),
    "iPhone": (
        Action("Iniciar o detener el espejo", "click", "mirror_button"),
        Action("Tomar o devolver el control", "click", "takeover_button"),
        Action("Detener", "click", "stop_button"),
    ),
    "ishyp": (Action("Comprobar de nuevo", "click", "refresh_button"), Action("Ver sistemas", "page", "Sistemas")),
    "Casos/Audit": (Action("Comprobar de nuevo", "click", "refresh_button"), Action("Ver evidencia", "page", "Evidence")),
    "Hive/isymem": (Action("Comprobar de nuevo", "click", "refresh_button"), Action("Ver memoria", "page", "Resident")),
    "GUS": (Action("Comprobar de nuevo", "click", "window.gus_panel.refresh_button"), Action("Ver sistemas", "page", "Sistemas")),
    "Tareas": (Action("Pedir a GUS", "call", "create"), Action("Filtrar las tareas", "focus", "filter")),
}
