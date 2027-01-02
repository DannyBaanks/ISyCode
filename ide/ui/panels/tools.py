"""Tool calls & Management panel.

Displays real-time tool execution logs with evidence, and allows operators
to inspect and persistently enable/disable implemented tools for the agent.
"""

from __future__ import annotations

from .. import theme
from .tool_wizard import ToolWizard
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog,
                                QFormLayout, QHBoxLayout, QHeaderView,
                                QLabel, QLineEdit, QMessageBox,
                                QPlainTextEdit, QPushButton, QTabWidget, QTableWidgetItem,
                                QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                                QWidget)

from ..tool_details import details_html
from ..tool_presentation import present_tool
from core.agent.run import AVAILABLE_TOOLS


# Schemas come from the agent runtime catalog, rather than a second handwritten list.
ALL_CATALOG_TOOLS = [{**tool["function"], "builtin": True} for tool in AVAILABLE_TOOLS]

# What the user reads in the table; the model keeps the original English description.
TOOL_SUMMARIES_ES = {
    "project_tree": "Abre una carpeta del árbol del proyecto, sin leer los archivos.",
    "read": "Lee un archivo.",
    "write": "Escribe un archivo (te pide aprobación).",
    "edit": "Cambia un fragmento de un archivo (te pide aprobación).",
    "glob": "Busca archivos del proyecto por nombre.",
    "grep": "Busca un texto dentro de los archivos del proyecto.",
    "bash": "Ejecuta un comando en tu proyecto como en tu terminal, con tu entorno, red, git y gh (te pide permiso).",
    "isycode_github_ci": "Consulta ejecuciones, trabajos y registros de Actions con gh.",
    "run_command": "Ejecuta un comando exacto en una copia aislada y sin red (te pide permiso).",
    "python": "Ejecuta Python; no está disponible hasta activar un entorno aislado.",
    "verify": "Revisa los contratos internos del IDE; no corre las pruebas del proyecto.",
    "resident_query": "Pregunta a la memoria del proyecto qué archivos, reglas y pruebas importan.",
    "resident_scan": "Lee el proyecto y guarda un mapa de sus partes.",
    "isycode_git_status": "Muestra el estado de Git: rama, cambios y commits por subir o bajar.",
    "isycode_git_diff": "Muestra el diff de Git de tus cambios.",
    "isycode_git_log": "Muestra los últimos commits.",
    "isycode_worktrees": "Lista los worktrees de Git del repositorio.",
    "isycode_isymem_recall": "Lee tu memoria compartida: recuerdos por tarea, la tarjeta de un proyecto o una nota (te pide permiso una vez por conversación).",
    "isycode_isymem_note": "Anota en tu memoria compartida lo que falló, quedó pendiente o se decidió (modo Coder, te pide aprobación).",
    "isycode_mcp_servers": "Muestra el estado del Hub de ISyMCP y sus servidores.",
    "isycode_mcp_discover": "Descubre las herramientas del Hub de ISyMCP (te pide permiso).",
    "isycode_mcp_describe": "Lee qué datos pide una herramienta del Hub de ISyMCP.",
    "isycode_mcp_execute": "Usa una herramienta del Hub de ISyMCP (modo Coder, te pide permiso).",
    "isycode_motor": "Hace varios pasos guiados en uno para ahorrar turnos.",
    "isycode_attachment_inspect": "Inspecciona un archivo adjunto o del proyecto, de cualquier tipo.",
    "isycode_see_image": "Lee una imagen para modelos sin visión (FlowSight).",
    "isycode_mkdir": "Crea una carpeta en el proyecto (te pide aprobación).",
    "isycode_rmdir": "Borra una carpeta vacía del proyecto (te pide aprobación).",
    "isycode_move_file": "Mueve o renombra un archivo del proyecto (te pide aprobación).",
    "isycode_delete_file": "Borra un archivo del proyecto (te pide aprobación).",
    "isycode_browser_open": "Abre una URL en una pestaña del navegador embebido (grant por pestaña+origen, te pide aprobación).",
    "isycode_browser_read": "Lee el snapshot de una pestaña aprobada y sus iframes, con refs eN y fKeN para click/escribir.",
    "isycode_browser_click": "Click en una pestaña del navegador, también dentro de iframes (te pide aprobación cada vez, salvo AGENTE LIBRE con Dar permisos).",
    "isycode_browser_type": "Escribe en una pestaña del navegador (te pide aprobación; passwords denegados).",
    "isycode_browser_state": "Lista pestañas, control y grants del navegador embebido.",
    "isycode_browser_screenshot": "Captura una pestaña aprobada como imagen efímera para el modelo (te pide aprobación cada vez; campos sensibles enmascarados).",
    "isycode_browser_close": "Cierra una pestaña del navegador y revoca sus grants (te pide aprobación).",
    "isycode_browser_keys": "Pulsa teclas con nombre en una pestaña (te pide aprobación cada vez; sin copiar ni pegar).",
    "isycode_browser_select": "Elige una opción de una lista desplegable (te pide aprobación cada vez).",
    "isycode_browser_drag": "Arrastra un elemento sobre otro (te pide aprobación cada vez).",
    "isycode_browser_hover": "Pasa el puntero sobre un elemento para abrir menús (pestaña ya aprobada).",
    "isycode_browser_scroll": "Desplaza una página ya aprobada.",
    "isycode_browser_wait": "Espera a que aparezca un texto en una página ya aprobada.",
    "isycode_browser_history": "Vuelve atrás o adelante entre sitios ya aprobados.",
    "isycode_terminal_request": "Te deja un comando en tu terminal para que tú decidas si lo corres; recibe un aviso al terminar.",
    "isycode_iphone_status": "Estado del iPhone real (WDA/foreground/pantalla); sesión de espejo iniciada por ti y grant por conversación.",
    "isycode_iphone_elements": "Elementos con texto en pantalla del iPhone (solo lectura con grant; apps sensibles bloqueadas).",
    "isycode_iphone_screenshot": "Captura del iPhone como imagen efímera para el modelo (te pide aprobación cada vez, nunca auto).",
    "isycode_iphone_tap": "Tap en un punto del iPhone real (te pide aprobación cada vez).",
    "isycode_iphone_tap_element": "Tap a un elemento por su texto en el iPhone (te pide aprobación cada vez).",
    "isycode_iphone_swipe": "Swipe en el iPhone real (te pide aprobación cada vez).",
    "isycode_iphone_type": "Escribe en el campo enfocado del iPhone (te pide aprobación; secretos denegados).",
    "isycode_iphone_button": "Botón Home/volumen del iPhone (te pide aprobación; lock fuera del MVP).",
    "isycode_iphone_launch": "Abre una app en el iPhone (te pide aprobación; Gmail/banca/ajustes denegados).",
    "isycode_plan_view": "Lee el plan/tareas visible de esta conversación y su aprobación.",
    "isycode_plan_propose": "Propone un plan borrador; el humano lo edita/aprueba en Plan y cola. No ejecuta nada.",
    "isycode_plan_update": "Actualiza el estado de una tarea del plan aprobado (pending/in_progress/done/blocked/cancelled).",
    "isycode_subagent_launch": "Lanza un subagente acotado en segundo plano (te pide aprobación cada vez, nunca auto; sin heredar navegador/iPhone).",
    "isycode_subagent_list": "Lista los subagentes de esta conversación con estado y uso.",
    "isycode_subagent_status": "Estado de un subagente por id.",
    "isycode_subagent_cancel": "Cancela un subagente (te pide aprobación).",
    "isycode_subagent_result": "Resultado final de un subagente terminado.",
}


class ToolsPanel(QWidget):
    """Tool execution log + Tool management catalog with enable/disable switches."""

    def __init__(self, parent=None, controller=None):
        super().__init__(parent)
        self.controller = controller
        self.tools_catalog = [{**tool, "available": False, "enabled": False} for tool in ALL_CATALOG_TOOLS]
        self.enabled_tools: set[str] = {
            t["name"] for t in self.tools_catalog if t.get("enabled", False)
        }
        self._history_root = getattr(controller, "working_dir", None)
        self._pending: dict[str, QTreeWidgetItem] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Header with help
        top_row = QHBoxLayout()
        top_row.addStretch(1)

        self.help_button = QPushButton("?")
        self.help_button.setObjectName("helpButton")
        self.help_button.setAccessibleName("Ayuda de herramientas")
        self.help_button.setAccessibleDescription("Explica el historial de llamadas y la gestión de herramientas disponibles")
        self.help_button.setToolTip(
            "Tool calls: Muestra el registro en tiempo real de cada llamada a herramienta propuesta por el agente.\n"
            "Gestión: habilita herramientas implementadas por proyecto. Un JSON Schema no ejecuta una herramienta."
        )
        top_row.addWidget(self.help_button)
        layout.addLayout(top_row)

        self.tabs = QTabWidget()

        # Tab 1: Execution Log
        log_widget = QWidget()
        log_layout = QVBoxLayout(log_widget)
        log_layout.setContentsMargins(4, 4, 4, 4)
        log_layout.setSpacing(6)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Herramienta", "Estado", "Detalle", "Responsable"])
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemDoubleClicked.connect(self._show_details)
        log_layout.addWidget(self.tree, stretch=1)

        btn_row = QHBoxLayout()
        clear_btn = QPushButton("Limpiar historial")
        clear_btn.clicked.connect(self._clear_history)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch(1)
        log_layout.addLayout(btn_row)

        self.tabs.addTab(log_widget, "Historial")

        # Tab 2: Catalog & Configuration
        mgmt_widget = QWidget()
        mgmt_layout = QVBoxLayout(mgmt_widget)
        mgmt_layout.setContentsMargins(4, 4, 4, 4)
        mgmt_layout.setSpacing(8)

        mgmt_top = QHBoxLayout()
        mgmt_info = QLabel("Activa o desactiva las herramientas que el agente tiene disponibles:")
        theme.set_role(mgmt_info, "muted")
        mgmt_top.addWidget(mgmt_info)
        mgmt_top.addStretch(1)

        add_tool_btn = QPushButton("+ Añadir herramienta")
        add_tool_btn.setEnabled(self.controller is not None)
        add_tool_btn.setToolTip("Crear una herramienta Bash o MCP con GUS")
        add_tool_btn.clicked.connect(self._open_add_tool)
        mgmt_top.addWidget(add_tool_btn)
        mgmt_layout.addLayout(mgmt_top)

        self.table = theme.data_table(0, 4)
        self.table.setHorizontalHeaderLabels(["Activa", "Nombre", "Tipo", "Descripción"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        thdr = self.table.horizontalHeader()
        thdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        thdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        thdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        thdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._show_schema)
        mgmt_layout.addWidget(self.table, stretch=1)

        self.tabs.addTab(mgmt_widget, "Activar o desactivar herramientas")

        # Tab 3: ISyCo & ISyMCP Ecosystem Integration
        eco_widget = QWidget()
        eco_layout = QVBoxLayout(eco_widget)
        eco_layout.setContentsMargins(4, 4, 4, 4)
        eco_layout.setSpacing(8)
        eco_top = QHBoxLayout()
        self.eco_summary = QLabel("Integración con herramientas locales y públicas de ISyCo / ISyMCP:")
        theme.set_role(self.eco_summary, "muted")
        eco_top.addWidget(self.eco_summary, 1)
        self.eco_refresh_btn = QPushButton("Comprobar herramientas")
        self.eco_refresh_btn.setProperty("variant", "primary")
        self.eco_refresh_btn.clicked.connect(self.refresh_ecosystem)
        eco_top.addWidget(self.eco_refresh_btn)
        eco_layout.addLayout(eco_top)

        self.eco_table = theme.data_table(0, 4)
        self.eco_table.setHorizontalHeaderLabels(["Herramienta", "Estado", "Ruta / Endpoint", "Descripción"])
        self.eco_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.eco_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        ehdr = self.eco_table.horizontalHeader()
        ehdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ehdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ehdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ehdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        eco_layout.addWidget(self.eco_table, stretch=1)

        self.mcp_preview = QPlainTextEdit()
        self.mcp_preview.setReadOnly(True)
        self.mcp_preview.setMaximumHeight(130)
        theme.set_role(self.mcp_preview, "mono")
        eco_layout.addWidget(self.mcp_preview)
        self.tabs.addTab(eco_widget, "Ecosistema ISyCo e ISyMCP")

        layout.addWidget(self.tabs, stretch=1)
        self._populate_tools_table()
        self.refresh_settings()
        self.refresh_ecosystem()
        self.tabs.setCurrentIndex(1)

    def refresh_ecosystem(self) -> None:
        """Inspect installed ISyCo public tools & ISyMCP hub without mutating them or leaking secrets."""
        import shutil
        import socket
        from datetime import datetime
        from pathlib import Path

        def _port_open(port: int) -> bool:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    return True
            except OSError:
                return False

        def _find_bin(name: str) -> str:
            found = shutil.which(name)
            if found:
                return found
            local = Path.home() / ".local" / "bin" / name
            return str(local) if local.exists() else ""

        rows = []
        hub_up = _port_open(8798)
        mon_up = _port_open(8799)
        isymcp_bin = _find_bin("isymcp")
        mcp_cfg = Path.home() / ".config" / "isycode" / "mcp.json"
        rows.append((
            "ISyMCP Hub",
            "ACTIVO (:8798)" if hub_up else ("Instalado (detenido)" if isymcp_bin else "No instalado"),
            "http://127.0.0.1:8798" if hub_up else (isymcp_bin or "—"),
            f"Gateway MCP local de ISyCo · monitor :8799 {'ON' if mon_up else 'OFF'} · mcp.json {'sí' if mcp_cfg.is_file() else 'no'}",
        ))
        for name, desc in (
            ("isymem", "Memoria compartida multi-harness (docs/agent/memory/)"),
            ("ziggrep", "Búsqueda rápida de código compatible con grep/rg en Zig"),
            ("isycode", "CLI/TUI oficial de ISyCode (DannyBaanks/ISyCode)"),
            ("isyco", "CLI del monorepo de investigación ISyCo"),
            ("gh", "GitHub CLI (catálogo público y sincronización de DannyBaanks)"),
        ):
            path = _find_bin(name)
            rows.append((name, "Disponible" if path else "No encontrado", path or "—", desc))

        self.eco_table.setRowCount(len(rows))
        for idx, (tool_name, state, loc, desc) in enumerate(rows):
            self.eco_table.setItem(idx, 0, QTableWidgetItem(tool_name))
            self.eco_table.setItem(idx, 1, QTableWidgetItem(state))
            self.eco_table.setItem(idx, 2, QTableWidgetItem(loc))
            self.eco_table.setItem(idx, 3, QTableWidgetItem(desc))

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        avail = sum(1 for _, st, _, _ in rows if "Disponible" in st or "ACTIVO" in st or "Instalado" in st)
        self.eco_summary.setText(f"Ecosistema ISyCo · {avail}/{len(rows)} integraciones detectadas (comprobado {stamp})")

        if mcp_cfg.is_file():
            try:
                data = json.loads(mcp_cfg.read_text(encoding="utf-8"))
                servers = data.get("mcpServers") or data.get("servers") or data
                if isinstance(servers, dict):
                    names = list(servers.keys())
                    self.mcp_preview.setPlainText(
                        f"Servidores MCP registrados en {mcp_cfg}:\n"
                        + ("\n".join(f"  • {k}" for k in names) if names else "  (ninguno)")
                        + "\n\n(Valores de entorno/tokens omitidos por seguridad.)"
                    )
                else:
                    self.mcp_preview.setPlainText(f"Archivo {mcp_cfg} encontrado.")
            except Exception:
                self.mcp_preview.setPlainText(f"No se pudo leer {mcp_cfg} como JSON.")
        else:
            self.mcp_preview.setPlainText("No se encontró ~/.config/isycode/mcp.json. ISyMCP puede conectarse en cuanto exista configuración MCP.")

    def _populate_tools_table(self) -> None:
        self.table.setRowCount(len(self.tools_catalog))
        for row, t in enumerate(self.tools_catalog):
            name = t["name"]
            is_enabled = name in self.enabled_tools

            # Checkbox widget
            cb_container = QWidget()
            cb_layout = QHBoxLayout(cb_container)
            cb_layout.setContentsMargins(6, 0, 6, 0)
            cb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(is_enabled)
            cb.setEnabled(bool(t.get("available")))
            if not t.get("available"):
                cb.setToolTip("No disponible: falta un runtime aislado habilitado.")
            cb.toggled.connect(lambda checked, n=name: self._toggle_tool(n, checked))
            cb_layout.addWidget(cb)
            self.table.setCellWidget(row, 0, cb_container)

            # Name
            self.table.setItem(row, 1, QTableWidgetItem(name))
            # Type (Built-in / Custom)
            tipo = ("Incluida" if t.get("builtin") else "Personalizada") if t.get("available") else "No disponible"
            self.table.setItem(row, 2, QTableWidgetItem(tipo))
            # Description
            description = QTableWidgetItem(TOOL_SUMMARIES_ES.get(name, t.get("description", "")))
            description.setToolTip(t.get("description", ""))
            self.table.setItem(row, 3, description)

    def _clear_history(self):
        self._pending.clear()
        self.tree.clear()

    def refresh_settings(self) -> None:
        if self.controller is None:
            return
        if self.controller.working_dir != self._history_root:
            self._clear_history()
            self._history_root = self.controller.working_dir
        try:
            self.tools_catalog = self.controller.tool_settings.catalog()
        except (ValueError, OSError):
            self.tools_catalog = [{**tool, "available": False, "enabled": False} for tool in ALL_CATALOG_TOOLS]
        self.enabled_tools = {t["name"] for t in self.tools_catalog if t.get("enabled")}
        self._populate_tools_table()

    def _toggle_tool(self, name: str, enabled: bool) -> None:
        if self.controller is None:
            return
        try:
            self.controller.tool_settings.set_enabled(name, enabled)
        except (ValueError, OSError):
            QMessageBox.warning(self, "Herramientas", "No se pudo guardar el switch del proyecto.")
            self.refresh_settings()
            return
        if enabled:
            self.enabled_tools.add(name)
        else:
            self.enabled_tools.discard(name)

    def _open_add_tool(self) -> None:
        if not self.controller:
            return
        provider, model = self.model_selection() if hasattr(self, "model_selection") else ("", "")
        dialog = ToolWizard(self.controller, provider, model, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh_settings()
            for row, tool in enumerate(self.tools_catalog):
                if tool["name"] == dialog.key:
                    self.table.selectRow(row)
                    self.table.scrollToItem(self.table.item(row, 1))
                    break
        dialog.deleteLater()

    def _show_schema(self, item: QTableWidgetItem) -> None:
        row = item.row()
        tool_data = self.tools_catalog[row]
        body = (
            f"Herramienta: {tool_data['name']}\n"
            f"Tipo: {'Nativa' if tool_data.get('builtin') else 'Personalizada'}\n"
            f"Descripción: {tool_data.get('description', '')}\n\n"
            f"--- JSON Schema de Parámetros ---\n"
            f"{json.dumps(tool_data.get('parameters', {}), indent=2, ensure_ascii=False)}"
        )
        if not tool_data.get("builtin"):
            preset = self.controller.tool_settings.presets.load().get(tool_data["name"], {})
            body = tool_data["description"] + "\n\n" + preset.get("command", "")
        box = QMessageBox(self)
        box.setWindowTitle(tool_data["name"])
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(body)
        box.exec()

    # --- Tool Call Execution Log handlers (Maintains full existing API) ---

    def on_tool_call(self, event: dict) -> None:
        args = event.get("arguments", {})
        view = present_tool(event.get("tool", "?"), args)
        args_text = view["summary"]
        item = QTreeWidgetItem([
            view["title"],
            view["status"],
            args_text,
            "POLICY → RUNTIME",
        ])
        self.tree.addTopLevelItem(item)
        self._pending[event.get("id", "")] = item

    def on_tool_result(self, event: dict) -> None:
        item = self._pending.pop(event.get("id", ""), None)
        if item is None:
            item = QTreeWidgetItem([event.get("tool", "?"), "", "", ""])
            self.tree.addTopLevelItem(item)
        view = event.get("presentation") or present_tool(event.get("tool", "?"), event.get("arguments", {}), event)
        item.setText(0, view["title"])
        item.setText(1, view["status"])
        item.setText(2, view["summary"].replace("\n", " · "))
        actor = "CODER"
        evidence = event.get("evidence") or {}
        if evidence.get("actor"):
            actor = str(evidence["actor"])
        item.setText(3, actor)
        item.setToolTip(2, (event.get("stdout") or "")[:8000])
        item.setData(0, Qt.ItemDataRole.UserRole, event)

    def _show_details(self, item: QTreeWidgetItem, _column: int) -> None:
        event = item.data(0, Qt.ItemDataRole.UserRole)
        if not event:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(present_tool(event.get("tool", "?"), event.get("arguments", {}), event)["title"])
        dialog.resize(760, 520)
        view = QTextBrowser()
        view.setOpenLinks(False)
        view.setHtml(details_html(event.get("tool", "?"), event.get("arguments", {}), done=True, **{
            key: event[key] for key in ("success", "stdout", "stderr", "returncode", "error_code", "evidence",
                                        "stdout_truncated", "stderr_truncated") if key in event}))
        QVBoxLayout(dialog).addWidget(view)
        dialog.exec()
