"""Native appearance settings and explicit additive legacy migration."""

from .. import theme
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QMessageBox,
                               QLabel, QPushButton, QScrollArea,
                               QSpinBox, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)
import json
from pathlib import Path

from core.ide_state import migrate_project_metadata, migrate_provider_metadata
from core.ui_preferences import UiPreferences
from ui.widgets import button_row, enable_on_selection, format_command, mono_font, stretch_columns


class SettingsPanel(QWidget):
    appearance_changed = Signal(dict)
    migration_done = Signal()
    workspace_change_requested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.busy_guard = lambda: False
        self.preferences = UiPreferences()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        title = QLabel("Ajustes")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("Tu espacio de trabajo, tus preferencias")
        subtitle.setObjectName("pageSubtitle")
        layout.addWidget(subtitle)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        sections = QVBoxLayout(body)
        sections.setSpacing(20)
        appearance = QGroupBox("Interfaz")
        form = QFormLayout(appearance)
        form.setContentsMargins(18, 12, 18, 16)
        form.setSpacing(16)
        self.view = QComboBox()
        self.view.addItem("Conversación", "conversation")
        self.view.addItem("Código + chat", "code")
        self.view.setMaximumWidth(320)
        form.addRow("Vista inicial", self.view)
        self.remember = QCheckBox("Recordar la última vista")
        form.addRow("", self.remember)
        self.font_size = QSpinBox()
        self.font_size.setRange(9, 24)
        self.font_size.setSuffix(" pt")
        form.addRow("Fuente del editor", self.font_size)
        self.animations = QComboBox()
        for label, level in (("Según tu sistema", "auto"), ("Completas", "full"),
                             ("Sin movimiento", "still"), ("Apagadas", "off")):
            self.animations.addItem(label, level)
        self.animations.setMaximumWidth(320)
        self.animations.setToolTip("El faro, la bahía del proyecto, el gato y las pruebas.\n"
                                   "«Sin movimiento» conserva los dibujos y su estado, quietos.")
        form.addRow("Animaciones", self.animations)
        self.limit_turns = QCheckBox("Limitar pasos máximos por turno (desactivado = libre / sin límite)")
        self.max_turns_spin = QSpinBox()
        self.max_turns_spin.setRange(1, 1000)
        self.max_turns_spin.setValue(20)
        self.max_turns_spin.setSuffix(" pasos")
        self.max_turns_spin.setEnabled(False)
        self.limit_turns.toggled.connect(self.max_turns_spin.setEnabled)
        form.addRow("Límite de turnos", self.limit_turns)
        form.addRow("Máximo de pasos", self.max_turns_spin)
        save = QPushButton("Guardar preferencias")
        save.setProperty("variant", "primary")
        save.clicked.connect(self.save)
        form.addRow("", button_row(save, align="left"))
        sections.addWidget(appearance)

        ws_group = QGroupBox("Proyecto activo")
        ws_box = QVBoxLayout(ws_group)
        ws_box.setContentsMargins(18, 12, 18, 16)
        self.workspace_info = QLabel(str(self.controller.working_dir))
        self.workspace_info.setTextFormat(Qt.TextFormat.PlainText)
        self.workspace_info.setWordWrap(True)
        ws_box.addWidget(self.workspace_info)
        ws_btn = QPushButton("Cambiar carpeta de proyecto…")
        ws_btn.clicked.connect(self.workspace_change_requested.emit)
        ws_box.addLayout(button_row(ws_btn, align="left"))
        sections.addWidget(ws_group)

        permissions = QGroupBox("Permisos de comandos · este proyecto")
        permission_box = QVBoxLayout(permissions)
        permission_box.setContentsMargins(18, 12, 18, 16)
        hint = QLabel("«Permitir siempre» guarda ese comando exacto en esta carpeta, sin variaciones. Si lo quitas, se aplica desde la siguiente vez. Los cambios de archivos siempre te piden aprobación.")
        hint.setWordWrap(True)
        permission_box.addWidget(hint)
        self.grants_empty_label = QLabel("Aún no hay comandos permitidos siempre. Aparecen aquí cuando eliges «Permitir siempre» en el chat.")
        self.grants_empty_label.setWordWrap(True)
        theme.set_role(self.grants_empty_label, "muted")
        permission_box.addWidget(self.grants_empty_label)
        self.grants = QTreeWidget()
        self.grants.setHeaderLabels(["Comando", "Estado"])
        self.grants.setMinimumHeight(160)
        self.grants.setRootIsDecorated(False)
        self.grants.setAlternatingRowColors(True)
        self.grants.setFont(mono_font(10))
        stretch_columns(self.grants.header(), 0, fit=(1,))
        permission_box.addWidget(self.grants)
        self.revoke_button = revoke = QPushButton("Revocar permiso")
        revoke.setProperty("variant", "danger")
        revoke.clicked.connect(self.revoke_grant)
        refresh = QPushButton("Actualizar")
        refresh.setProperty("variant", "ghost")
        refresh.clicked.connect(self.refresh_grants)
        permission_box.addLayout(button_row(refresh, revoke))
        enable_on_selection(self.grants, revoke)
        sections.addWidget(permissions)
        self.migration_group = migration = QGroupBox("Migración desde IsyVM")
        box = QVBoxLayout(migration)
        box.setContentsMargins(18, 12, 18, 16)
        self.migration_state_label = QLabel("")
        self.migration_state_label.setWordWrap(True)
        theme.set_role(self.migration_state_label, "muted")
        box.addWidget(self.migration_state_label)
        hint = QLabel("Importa metadatos públicos y estado conocido. Conserva el origen, los conflictos y las credenciales existentes.")
        hint.setWordWrap(True)
        box.addWidget(hint)
        global_button = QPushButton("Importar configuración pública de providers")
        global_button.clicked.connect(lambda: self.migrate(False))
        project_button = QPushButton("Importar estado antiguo de este proyecto")
        project_button.clicked.connect(lambda: self.migrate(True))
        box.addLayout(button_row(global_button, project_button, align="left"))
        sections.addWidget(migration)
        update_group = QGroupBox("Actualización de ISyCode")
        update_box = QVBoxLayout(update_group)
        update_box.setContentsMargins(18, 12, 18, 16)
        update_hint = QLabel("El mismo actualizador de la terminal (isycode update): primero comprueba sin instalar y solo actualiza si aceptas.")
        update_hint.setWordWrap(True)
        update_box.addWidget(update_hint)
        self.update_button = QPushButton("Buscar actualizaciones")
        self.update_button.setProperty("variant", "primary")
        self.update_button.clicked.connect(self.check_update)
        update_box.addLayout(button_row(self.update_button, align="left"))
        self.update_status = QLabel("")
        self.update_status.setWordWrap(True)
        self.update_status.setTextFormat(Qt.TextFormat.PlainText)
        update_box.addWidget(self.update_status)
        sections.addWidget(update_group)
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        sections.addWidget(self.notice)
        sections.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        self.refresh()

    def refresh(self):
        try:
            values = self.preferences.load()
        except (OSError, ValueError):
            values = self.preferences.defaults
            self.notice.setText("No se pudieron leer las preferencias; el archivo existente se conserva.")
        self.view.setCurrentIndex(self.view.findData(values["view"]))
        self.remember.setChecked(values["remember_view"])
        self.font_size.setValue(values["editor_font_size"])
        self.animations.setCurrentIndex(max(0, self.animations.findData(values.get("animations", "auto"))))
        saved_turns = int(values.get("max_turns", 0) or 0)
        self.limit_turns.setChecked(saved_turns > 0)
        self.max_turns_spin.setValue(saved_turns if saved_turns > 0 else 20)
        self.max_turns_spin.setEnabled(saved_turns > 0)
        if hasattr(self, "workspace_info"):
            self.workspace_info.setText(f"Carpeta activa: {self.controller.working_dir}")
        if hasattr(self, "migration_state_label"):
            has_legacy_global = (Path.home() / ".isyvm" / "config.yaml").is_file()
            has_legacy_proj = (self.controller.working_dir / ".isyvm").is_dir()
            if has_legacy_global or has_legacy_proj:
                parts = []
                if has_legacy_global:
                    parts.append("config global legacy detectada (~/.isyvm)")
                if has_legacy_proj:
                    parts.append("estado legacy en proyecto (.isyvm/)")
                self.migration_state_label.setText("Estado: Pendiente / disponible (" + ", ".join(parts) + ")")
                self.migration_group.setVisible(True)
            else:
                self.migration_group.setVisible(False)
                self.migration_state_label.setText("Estado: No aplica (no se detectó estado legacy de IsyVM en este proyecto ni en ~/.isyvm)")
        self.refresh_grants()

    def refresh_grants(self):
        self.grants.clear()
        try:
            records = self.controller.tool_execution.grants.list()
        except (OSError, ValueError):
            self.notice.setText("No se pudo leer el registro de permisos; no se concede ninguno por defecto.")
            return
        if hasattr(self, "grants_empty_label"):
            self.grants_empty_label.setVisible(not records)
        for record in records:
            identity = record["identity"]
            item = QTreeWidgetItem([format_command(identity["argv"]), "Activo" if record["enabled"] else "Revocado"])
            item.setData(0, Qt.ItemDataRole.UserRole, record["key"])
            item.setToolTip(0, json.dumps(identity, ensure_ascii=False, indent=2))
            self.grants.addTopLevelItem(item)

    def revoke_grant(self):
        item = self.grants.currentItem()
        if item is None:
            return
        try:
            self.controller.tool_execution.grants.revoke(item.data(0, Qt.ItemDataRole.UserRole))
        except (OSError, ValueError):
            self.notice.setText("No se pudo revocar el permiso. Vuelve a consultar su estado.")
            return
        self.refresh_grants()
        self.notice.setText("Permiso revocado. Un proceso ya iniciado termina o se detiene con Detener.")

    def save(self):
        try:
            configured_turns = self.max_turns_spin.value() if self.limit_turns.isChecked() else 0
            values = self.preferences.save(
                view=self.view.currentData(),
                remember_view=self.remember.isChecked(),
                editor_font_size=self.font_size.value(),
                animations=self.animations.currentData(),
                max_turns=configured_turns,
            )
        except (OSError, ValueError):
            self.notice.setText("No se pudieron guardar las preferencias. Revisa el estado global del IDE.")
            return
        self.appearance_changed.emit(values)
        self.notice.setText("Preferencias guardadas.")

    def migrate(self, project):
        if self.busy_guard():
            self.notice.setText("Espera a que termine el agente o la operación Git antes de migrar estado.")
            return
        try:
            report = (migrate_project_metadata(self.controller.working_dir) if project else migrate_provider_metadata())
        except (OSError, ValueError):
            self.notice.setText("La migración no pudo terminar. Conserva origen y destino; revisa el manifiesto antes de volver a intentarlo.")
            return
        self.notice.setText("Migración: " + report["status"] + "\nImportados: " + ", ".join(report["imported"]) +
                            "\nConflictos conservados: " + ", ".join(report["conflicts"]))
        self.migration_done.emit()


    # --- self update, same engine as the terminal ----------------------

    def _run_updater(self, args, done):
        class _UpdateWorker(QThread):
            finished_report = Signal(int, str)
            def run(self):
                import shutil, subprocess
                exe = shutil.which("isycode")
                if not exe:
                    self.finished_report.emit(127, "No encontré el comando isycode en PATH.")
                    return
                try:
                    proc = subprocess.run([exe, "update", *args], capture_output=True,
                                          text=True, timeout=600)
                    self.finished_report.emit(proc.returncode,
                                              (proc.stdout + proc.stderr).strip())
                except (OSError, subprocess.TimeoutExpired):
                    self.finished_report.emit(1, "La actualización no pudo terminar; revisa el estado con isycode update --check.")
        worker = _UpdateWorker(self)
        self._update_worker = worker
        worker.finished_report.connect(done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def check_update(self):
        if self.busy_guard():
            self.update_status.setText("Espera a que termine el agente antes de actualizar.")
            return
        self.update_button.setEnabled(False)
        self.update_status.setText("Comprobando actualizaciones…")
        def checked(code, report):
            self.update_button.setEnabled(True)
            self.update_status.setText(report or "Sin novedades.")
            if code != 0:
                return
            if QMessageBox.question(self, "Actualizar ISyCode",
                    "¿Actualizar ahora con el mismo actualizador de la terminal?\n\n" + (report or "")) != QMessageBox.StandardButton.Yes:
                return
            self.update_button.setEnabled(False)
            self.update_status.setText("Actualizando…")
            def updated(code2, report2):
                self.update_button.setEnabled(True)
                self.update_status.setText(report2 or ("Actualizado." if code2 == 0 else "La actualización no terminó."))
            self._run_updater(["--yes"], updated)
        self._run_updater(["--check"], checked)
