"""Provider workspace: catalog, editable profiles and asynchronous model discovery."""

from __future__ import annotations

from .. import theme
import asyncio
import atexit

from PySide6.QtCore import QTimer, Qt, QThread, Signal, QSize
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QDialog, QDialogButtonBox, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from core.agent.providers.base import ProviderConfig
from core.agent.providers.registry import validate_config
from core.provider_service import (ConnectionReport, ProbeTarget,
                                     human_provider_error, probe_many)
from ui.icons import model_icon, provider_icon


class _InspectWorker(QThread):
    report_ready = Signal(object)

    def __init__(self, service, config, key):
        super().__init__()
        self.service, self.config, self.key = service, config, key
        self.loop = None
        self.task = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self.loop is not None and self.task is not None:
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass

    def run(self):
        async def inspect():
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.current_task()
            if self.cancelled:
                return
            try:
                report = await self.service.inspect_config(self.config, self.key)
            except asyncio.CancelledError:
                report = ConnectionReport(self.config.name, "cancelled", "Consulta cancelada.")
            except Exception:
                report = ConnectionReport(self.config.name, "error", "No se pudo consultar el catálogo.")
            self.report_ready.emit(report)
        try:
            asyncio.run(inspect())
        finally:
            self.key = None
            self.loop = self.task = None


class _ProbeAllWorker(QThread):
    """Dataflow de pruebas: pool acotado en su hilo, señales Qt al panel.

    Reusa ProviderService.ping_model (la misma llamada de «Probar modelo»);
    probe_many pone gate global de 8 y gate por proveedor/host de 2.
    """
    progress = Signal(int, int, int, object)
    finished_all = Signal(object)

    def __init__(self, service, targets):
        super().__init__()
        self.service, self.targets = service, list(targets)
        self.loop = None
        self.cancel_event = None
        self._cancel_requested = False

    def cancel(self):
        self._cancel_requested = True
        if self.loop is not None and self.cancel_event is not None:
            try:
                self.loop.call_soon_threadsafe(self.cancel_event.set)
            except RuntimeError:
                pass

    def run(self):
        from core.provider_service import ModelPingStore
        store = ModelPingStore()

        async def go():
            self.loop = asyncio.get_running_loop()
            self.cancel_event = asyncio.Event()
            if self._cancel_requested:
                self.cancel_event.set()
            return await probe_many(
                self.targets,
                lambda provider, model: self.service.ping_model(
                    provider, model, store=store),
                on_progress=lambda done, total, running, outcome:
                    self.progress.emit(done, total, running, outcome),
                cancel_event=self.cancel_event)
        try:
            outcomes = asyncio.run(go())
        except Exception:
            outcomes = []
        finally:
            self.loop = self.cancel_event = None
        self.finished_all.emit(outcomes)


# Keep running threads alive if the floating providers window closes.
_INSPECTIONS = set()


def drain_inspections(timeout_ms: int = 2000) -> list:
    """Cancel and wait for detached catalog lookups; return the ones still running.

    ``_INSPECTIONS`` outlives the providers window on purpose, so nothing else
    stops these threads. Destroying a running QThread at interpreter exit aborts
    the process ("QThread: Destroyed while thread is still running").
    """
    workers = list(_INSPECTIONS)
    for worker in workers:
        try:
            worker.cancel()
        except RuntimeError:  # pragma: no cover - C++ object already destroyed
            pass
    still_running = []
    for worker in workers:
        try:
            if not worker.wait(timeout_ms):
                still_running.append(worker)
        except RuntimeError:  # pragma: no cover
            continue
    return still_running


atexit.register(drain_inspections)


class ConfigPanel(QWidget):
    providers_changed = Signal()
    models_discovered = Signal(str, list)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.service = controller.provider_service
        self._worker = None
        self._editing = False
        self._draft_revision = 0
        self._probe_revision = 0
        self._last_checks: dict[str, str] = {}
        self._discovered_cache: dict[str, list[str]] = {}
        self._probe_worker = None
        self._last_action = ""
        self._probe_scope = ""
        self.setObjectName("providerWorkspace")

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        root_layout.addWidget(self.tabs)
        api_page = QWidget()
        self.tabs.addTab(api_page, "API y modelos locales")
        from .subscriptions import SubscriptionPanel
        self.subscriptions = SubscriptionPanel(controller, self)
        self.subscriptions.providers_changed.connect(self.providers_changed.emit)
        self.subscriptions.providers_changed.connect(self.refresh)
        self.tabs.addTab(self.subscriptions, "Suscripciones")
        layout = QVBoxLayout(api_page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("Proveedores y modelos")
        theme.set_role(title, "pageTitle")
        title_box.addWidget(title)
        subtitle = QLabel("Elige un servicio, descubre sus modelos, pruébalos y guarda la conexión. "
                          "Las claves se guardan enmascaradas y nunca se muestran.")
        subtitle.setWordWrap(True)
        theme.set_role(subtitle, "secondary")
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)
        self.connections_pill = QLabel("○ Sin conexiones")
        theme.set_role(self.connections_pill, "pill", "idle")
        self.connections_pill.setAccessibleName("Número de conexiones guardadas")
        header.addWidget(self.connections_pill, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.split = split
        left = QFrame()
        left.setObjectName("providerSideCard")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 14, 14, 14)
        ll.setSpacing(8)
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(["Todos", "API", "Local"])
        self.filter_combo.setAccessibleName("Filtrar catálogo por tipo")
        self.filter_combo.setToolTip("Muestra servicios API, locales o todos")
        self.filter_combo.currentTextChanged.connect(self._filter_catalog)
        ll.addWidget(self.filter_combo)
        catalog_label = QLabel("CATÁLOGO · elige un servicio")
        theme.set_role(catalog_label, "sectionLabel")
        ll.addWidget(catalog_label)
        self.catalog_list = QListWidget()
        self.catalog_list.setObjectName("providerCatalog")
        self.catalog_list.setAccessibleName("Catálogo de proveedores")
        self.catalog_list.setMinimumWidth(185)
        self.catalog_list.setIconSize(QSize(24, 24))
        for preset in self.service.catalog():
            item = QListWidgetItem(provider_icon(preset.id, size=24), preset.label + "  ·  " + preset.category)
            item.setToolTip(f"{preset.label} ({preset.category})\n{preset.endpoint or 'Endpoint a introducir'}\nClic para crear una conexión nueva")
            item.setSizeHint(QSize(0, 38))
            item.setData(Qt.ItemDataRole.UserRole, preset.id)
            self.catalog_list.addItem(item)
        self.catalog_list.currentItemChanged.connect(self._select_preset)
        ll.addWidget(self.catalog_list, 2)
        profiles_label = QLabel("MIS CONEXIONES · guardadas")
        theme.set_role(profiles_label, "sectionLabel")
        ll.addWidget(profiles_label)
        self.profiles = QListWidget()
        self.profiles.setObjectName("providerProfiles")
        self.profiles.setAccessibleName("Mis conexiones guardadas")
        self.profiles.setIconSize(QSize(24, 24))
        self.profiles.currentItemChanged.connect(self._select_profile)
        ll.addWidget(self.profiles, 1)
        self.refresh_button = QPushButton("Actualizar conexiones")
        self.refresh_button.setToolTip("Vuelve a leer las conexiones guardadas sin perder tu selección")
        self.refresh_button.setProperty("variant", "ghost")
        self.refresh_button.clicked.connect(self.refresh)
        ll.addWidget(self.refresh_button)
        split.addWidget(left)

        self._form_scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        right = QFrame()
        right.setObjectName("providerMainCard")
        form_box = QVBoxLayout(right)
        form_box.setContentsMargins(20, 18, 20, 18)
        form_box.setSpacing(14)
        self.profile_title = QLabel("Nueva conexión")
        theme.set_role(self.profile_title, "cardTitle")
        heading = QHBoxLayout()
        self.profile_logo = QLabel()
        self.profile_logo.setFixedSize(30, 30)
        heading.addWidget(self.profile_logo)
        heading.addWidget(self.profile_title, 1)
        self.health_pill = QLabel("○ Sin comprobar")
        theme.set_role(self.health_pill, "pill", "idle")
        heading.addWidget(self.health_pill)
        form_box.addLayout(heading)
        self.profile_hint = QLabel("Elige un servicio del catálogo o edita una conexión guardada.")
        self.profile_hint.setWordWrap(True)
        theme.set_role(self.profile_hint, "secondary")
        form_box.addWidget(self.profile_hint)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(12)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("ej. mi-openai")
        self.type_combo = QComboBox()
        self.type_combo.addItems([kind for kind in controller.provider_types() if kind != "claude" and not kind.endswith("-subscription")])
        self.type_combo.currentTextChanged.connect(self._on_provider_type_changed)
        self.endpoint_input = QLineEdit()
        self.endpoint_input.setPlaceholderText("https://servidor/v1")
        self.auth_combo = QComboBox()
        self.auth_combo.addItem("Clave API", "api_key")
        self.auth_combo.addItem("Sin autenticación (local/compatible)", "none")
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText("Introduce una clave o conserva la ya guardada")
        self.model_input = QComboBox()
        self.model_input.setEditable(True)
        self.model_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model_input.lineEdit().setPlaceholderText("Consulta modelos o escribe el ID")
        for widget, label, tip in (
                (self.name_input, "Nombre de conexión", "Nombre corto para reconocerla en el chat"),
                (self.type_combo, "Tipo de proveedor", "Protocolo que habla el servicio"),
                (self.endpoint_input, "Endpoint", "Dirección base del servicio, normalmente terminada en /v1"),
                (self.auth_combo, "Autenticación", "Clave API o sin autenticación para servicios locales"),
                (self.key_input, "Clave API", "Se guarda enmascarada en el keyring; nunca se muestra ni se escribe en logs. Vacía conserva la guardada."),
                (self.model_input, "Modelo", "Descubre los modelos o escribe el ID exacto")):
            widget.setAccessibleName(label)
            widget.setToolTip(tip)
        form.addRow("Nombre de conexión", self.name_input)
        form.addRow("Proveedor", self.type_combo)
        form.addRow("Endpoint", self.endpoint_input)
        form.addRow("Autenticación", self.auth_combo)
        form.addRow("Modelo", self.model_input)
        form_box.addLayout(form)
        # --- Banco de keys: hasta 3 por conexion, encadenado opcional ---
        bank = QFrame(); bank.setObjectName("statusCard")
        bank_box = QVBoxLayout(bank)
        bank_box.setContentsMargins(12, 10, 12, 10); bank_box.setSpacing(8)
        bank_title = QLabel("[#] Banco de keys · hasta 3 por conexión")
        theme.set_role(bank_title, "sectionLabel")
        bank_box.addWidget(bank_title)
        bank_hint = QLabel("Se guardan enmascaradas en el keyring; vacía conserva la guardada. "
                           "Con encadenado, si una key se acaba (401/403/429 o cuota) se prueba "
                           "la siguiente en silencio y el error solo sale al agotar el banco.")
        bank_hint.setWordWrap(True); theme.set_role(bank_hint, "secondary")
        bank_box.addWidget(bank_hint)
        self.key_inputs = {1: self.key_input}
        self.key_state_labels = {}
        for slot in (1, 2, 3):
            row = QHBoxLayout(); row.setSpacing(8)
            tag = QLabel(f"Key {slot}"); tag.setMinimumWidth(52)
            theme.set_role(tag, "sectionLabel")
            row.addWidget(tag)
            if slot > 1:
                edit = QLineEdit(); edit.setEchoMode(QLineEdit.EchoMode.Password)
                edit.setPlaceholderText(f"Key {slot} (opcional) o conserva la guardada")
                edit.setAccessibleName(f"Clave API {slot} del banco")
                edit.setToolTip("Enmascarada en el keyring; nunca se muestra ni va a logs")
                self.key_inputs[slot] = edit
            row.addWidget(self.key_inputs[slot], 1)
            state = QLabel("○ sin key"); state.setMinimumWidth(150)
            state.setAccessibleName(f"Estado de Key {slot}")
            self.key_state_labels[slot] = state
            row.addWidget(state)
            bank_box.addLayout(row)
        chain_row = QHBoxLayout(); chain_row.setSpacing(8)
        self.key_chain_check = QCheckBox("[->] Encadenar keys cuando una se acabe")
        self.key_chain_check.setAccessibleName("Encadenar keys automáticamente")
        self.key_chain_check.setToolTip("Ante 401/403/429 (incl. límite de tokens por minuto) o cuota, "
                                        "reintenta la misma petición con la siguiente key sin mandar error")
        chain_row.addWidget(self.key_chain_check, 1)
        self.key_reset_button = QPushButton("Reactivar todas")
        self.key_reset_button.setProperty("variant", "ghost")
        self.key_reset_button.setToolTip("Marca todas las keys como disponibles otra vez (tras recargar o esperar)")
        self.key_reset_button.clicked.connect(self._reset_key_bank)
        chain_row.addWidget(self.key_reset_button)
        bank_box.addLayout(chain_row)
        self._key_bank_frame = bank
        form_box.addWidget(bank)

        query_row = QGridLayout()
        query_row.setHorizontalSpacing(8)
        query_row.setVerticalSpacing(8)
        self.inspect_button = QPushButton("1. Descubrir modelos")
        self.inspect_button.setProperty("variant", "accent")
        self.inspect_button.setToolTip("Consulta el catálogo del endpoint sin enviar un prompt y sin guardar nada")
        self.inspect_button.setAccessibleName("Descubrir modelos del endpoint")
        self.inspect_button.clicked.connect(self.inspect_models)
        self.ping_button = QPushButton("Probar este modelo")
        self.ping_button.setToolTip("Envía una petición mínima de prueba al modelo seleccionado y mide la latencia")
        self.ping_button.setAccessibleName("Probar el modelo seleccionado")
        self.ping_button.clicked.connect(self.ping_selected_model)
        self.probe_all_button = QPushButton("Probar todos")
        self.probe_all_button.setProperty("variant", "accent")
        self.probe_all_button.setToolTip(
            "Prueba de una vez todas tus conexiones guardadas (su modelo configurado) "
            "en paralelo: máximo 8 llamadas a la vez y 2 por proveedor/host. "
            "Sin reintentos; si un proveedor devuelve 429 se omiten sus demás pruebas.")
        self.probe_all_button.setAccessibleName("Probar todas las conexiones guardadas en paralelo")
        self.probe_all_button.clicked.connect(self.probe_all_connections)
        self.ping_pill = QLabel("")
        self.ping_pill.setVisible(False)
        self.cancel_button = QPushButton("Cancelar consulta")
        self.cancel_button.clicked.connect(self._cancel_inspection)
        self.cancel_button.setVisible(False)
        query_row.addWidget(self.inspect_button, 0, 0)
        query_row.addWidget(self.ping_button, 0, 1)
        query_row.addWidget(self.probe_all_button, 0, 2)
        query_row.addWidget(self.cancel_button, 0, 3)
        query_row.addWidget(self.ping_pill, 1, 0, 1, 4)
        query_row.setColumnStretch(4, 1)
        form_box.addLayout(query_row)

        # Searchable model picker card
        picker_frame = QFrame()
        picker_frame.setObjectName("statusCard")
        picker_box = QVBoxLayout(picker_frame)
        picker_box.setContentsMargins(12, 10, 12, 10)
        picker_box.setSpacing(6)
        picker_hdr = QHBoxLayout()
        self.picker_title = QLabel("Modelos disponibles (clic para elegir)")
        theme.set_role(self.picker_title, "sectionLabel")
        picker_hdr.addWidget(self.picker_title, 1)
        self.model_filter = QLineEdit()
        self.model_filter.setPlaceholderText("Filtrar modelos (ej. llama, qwen, claude)…")
        self.model_filter.setMaximumWidth(260)
        self.model_filter.setAccessibleName("Filtrar modelos disponibles")
        self.model_filter.textChanged.connect(self._filter_model_browser)
        picker_hdr.addWidget(self.model_filter)
        self.probe_models_button = QPushButton("Probar modelos")
        self.probe_models_button.setProperty("variant", "ghost")
        self.probe_models_button.setToolTip(
            "Prueba los modelos listados de esta conexión en paralelo "
            "(máx. 8 a la vez, 2 por proveedor/host, sin reintentos; "
            "un 429 omite el resto de ese proveedor). Cancelable.")
        self.probe_models_button.setAccessibleName("Probar los modelos listados en paralelo")
        self.probe_models_button.clicked.connect(self.probe_listed_models)
        picker_hdr.addWidget(self.probe_models_button)
        picker_box.addLayout(picker_hdr)
        self.model_browser = QListWidget()
        self.model_browser.setObjectName("modelBrowser")
        self.model_browser.setIconSize(QSize(18, 18))
        self.model_browser.setMaximumHeight(150)
        self.model_browser.setAccessibleName("Modelos disponibles, clic para elegir")
        self.model_browser.itemClicked.connect(
            lambda it: self.model_input.setCurrentText(it.data(Qt.ItemDataRole.UserRole)) if it.data(Qt.ItemDataRole.UserRole) else None
        )
        picker_box.addWidget(self.model_browser)
        form_box.addWidget(picker_frame)
        self.status_banner = QFrame()
        self.status_banner.setObjectName("providerStatusBanner")
        self.status_banner.setProperty("state", "idle")
        banner_box = QHBoxLayout(self.status_banner)
        banner_box.setContentsMargins(14, 12, 14, 12)
        banner_box.setSpacing(10)
        banner_text = QVBoxLayout()
        banner_text.setSpacing(2)
        self.status_title = QLabel("○ Sin comprobar")
        self.status_title.setObjectName("providerStatusTitle")
        banner_text.addWidget(self.status_title)
        self.connection_status = QLabel("Sin comprobar. Guardar una conexión no verifica su funcionamiento.")
        self.connection_status.setWordWrap(True)
        self.connection_status.setTextFormat(Qt.TextFormat.PlainText)
        self.connection_status.setObjectName("providerConnectionStatus")
        self.connection_status.setAccessibleName("Estado de la conexión")
        banner_text.addWidget(self.connection_status)
        banner_box.addLayout(banner_text, 1)
        self.retry_button = QPushButton("Reintentar")
        self.retry_button.setToolTip("Repite la última comprobación sin perder tus datos ni tu selección")
        self.retry_button.setAccessibleName("Reintentar la última comprobación")
        self.retry_button.clicked.connect(self._retry_last)
        self.retry_button.setVisible(False)
        banner_box.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignTop)
        form_box.addWidget(self.status_banner)
        # Progreso/resultados de «Probar todos» (dataflow de 8 workers)
        self.probe_card = QFrame()
        self.probe_card.setObjectName("providerProbeCard")
        probe_box = QVBoxLayout(self.probe_card)
        probe_box.setContentsMargins(14, 12, 14, 12)
        probe_box.setSpacing(8)
        probe_hdr = QHBoxLayout()
        self.probe_label = QLabel("Pruebas en paralelo")
        theme.set_role(self.probe_label, "sectionLabel")
        probe_hdr.addWidget(self.probe_label, 1)
        self.probe_cancel_button = QPushButton("Cancelar pruebas")
        self.probe_cancel_button.setToolTip("Detiene las pruebas encoladas y cancela las que están en vuelo")
        self.probe_cancel_button.clicked.connect(self._cancel_probe)
        self.probe_cancel_button.setVisible(False)
        probe_hdr.addWidget(self.probe_cancel_button)
        probe_box.addLayout(probe_hdr)
        self.probe_progress = QProgressBar()
        self.probe_progress.setAccessibleName("Progreso de pruebas en paralelo")
        self.probe_progress.setTextVisible(True)
        probe_box.addWidget(self.probe_progress)
        self.probe_results = QListWidget()
        self.probe_results.setObjectName("providerProbeResults")
        self.probe_results.setAccessibleName("Resultados de las pruebas por conexión y modelo")
        self.probe_results.setMaximumHeight(170)
        self.probe_results.itemClicked.connect(self._select_probe_result)
        probe_box.addWidget(self.probe_results)
        self.probe_card.setVisible(False)
        form_box.addWidget(self.probe_card)
        self.storage_label = QLabel("")
        self.storage_label.setWordWrap(True)
        self.storage_label.setObjectName("providerStorageStatus")
        self._show_keyring_banner()
        form_box.addWidget(self.storage_label)
        actions = QHBoxLayout()
        self.add_button = QPushButton("2. Guardar conexión")
        self.add_button.setProperty("variant", "primary")
        self.add_button.clicked.connect(self.add_provider)
        self.remove_button = QPushButton("Eliminar conexión")
        self.remove_button.setProperty("variant", "danger")
        self.remove_button.clicked.connect(self.remove_provider)
        actions.addWidget(self.remove_button)
        actions.addStretch(1)
        actions.addWidget(self.add_button)
        form_box.addLayout(actions)
        form_box.addStretch()
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        form_box.addWidget(separator)
        note = QLabel("Para ChatGPT, Claude, Grok o tu cuenta UTIM, abre la pestaña Suscripciones. Las demás claves API se configuran aquí.")
        note.setWordWrap(True)
        form_box.addWidget(note)
        self.import_button = QPushButton("Traer claves de otros programas…")
        self.import_button.clicked.connect(self.import_from_terminals)
        self.import_button.setProperty("variant", "ghost")
        self.help_button = QPushButton("Ayuda de conexión")
        self.help_button.clicked.connect(lambda: QMessageBox.information(
            self, "Providers", "1. Elige un servicio.\n2. Introduce la dirección y la autenticación.\n3. Consulta los modelos o escribe el ID.\n4. Guarda la conexión y elígela junto a la caja de texto del chat.\n\nConsultar modelos no envía un prompt ni verifica compatibilidad con herramientas."
        ))
        self.help_button.setProperty("variant", "ghost")
        extra_row = QHBoxLayout()
        extra_row.addWidget(self.import_button)
        extra_row.addWidget(self.help_button)
        extra_row.addStretch(1)
        form_box.addLayout(extra_row)
        scroll.setWidget(right)
        split.addWidget(scroll)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 650])
        layout.addWidget(split, 1)
        for widget in (self.name_input, self.endpoint_input, self.key_input):
            widget.textChanged.connect(self._draft_changed)
        self.type_combo.currentTextChanged.connect(self._draft_changed)
        self.auth_combo.currentIndexChanged.connect(self._draft_changed)
        self.refresh()
        self.catalog_list.setCurrentRow(0)

    def _draft_changed(self, *_):
        self._draft_revision += 1
        self._set_status("Sin comprobar para esta configuración.", state="idle")

    _STATUS_TITLES = {
        "ok": "✓ Funciona", "error": "✗ No se pudo conectar",
        "warn": "⚠ Revisa esto", "info": "◌ Comprobando…",
        "idle": "○ Sin comprobar"}

    def _set_status(self, text, state=None, title=None):
        """Banner de estado legible: icono+texto, nunca solo color."""
        text = human_provider_error(text) if "ConnectTimeout" in str(text) else str(text)
        if state is None:
            low = text.lower()
            if any(k in low for k in ("descubriendo", "probando", "comprobando")):
                state = "info"
            elif any(k in low for k in ("no se pudo", "error", "rechaz", "timeout",
                                        "no contestó", "sin conexión", "falló")):
                state = "error"
            elif any(k in low for k in ("falta", "indica", "guarda primero", "cambió durante",
                                        "no existe", "sin clave", "límite")):
                state = "warn"
            elif any(k in low for k in ("guardada", "respondió", "catálogo consultado",
                                        "eliminada", "importadas", "creada", "funciona")):
                state = "ok"
            else:
                state = "idle"
        self.connection_status.setText(text)
        if hasattr(self, "status_banner"):
            self.status_banner.setProperty("state", state)
            theme.repolish(self.status_banner)
            self.status_title.setText(title or self._STATUS_TITLES.get(state, "○ Estado"))
            self.retry_button.setVisible(state in {"error", "warn"} and bool(self._last_action))

    def _show_probe_error(self, error):
        self._last_action = self._last_action or "ping"
        self._set_status(human_provider_error(error), state="error",
                         title="✗ No se pudo conectar")
        self._set_health_pill("error", "● Sin conexión")

    def _retry_last(self):
        if self._last_action == "inspect":
            self.inspect_models()
        elif self._last_action == "probe_all":
            self.probe_all_connections()
        elif self._last_action == "probe_models":
            self.probe_listed_models()
        else:
            self.ping_selected_model()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "split"):
            narrow = event.size().width() < 760
            wanted = (Qt.Orientation.Vertical if narrow
                      else Qt.Orientation.Horizontal)
            if self.split.orientation() != wanted:
                self.split.setOrientation(wanted)
                self.split.setSizes([300, 600] if narrow else [280, 650])

    def _filter_catalog(self, category):
        for row, preset in enumerate(self.service.catalog()):
            self.catalog_list.item(row).setHidden(category != "Todos" and preset.category != category)

    def _select_preset(self, item, _previous=None):
        if item is None:
            return
        preset = next(p for p in self.service.catalog() if p.id == item.data(Qt.ItemDataRole.UserRole))
        self._editing = False
        self.profiles.blockSignals(True)
        self.profiles.clearSelection()
        self.profiles.setCurrentRow(-1)
        self.profiles.blockSignals(False)
        self.name_input.setText(preset.id)
        self.type_combo.setCurrentText(preset.protocol)
        self.endpoint_input.setText(preset.endpoint)
        self.auth_combo.setCurrentIndex(self.auth_combo.findData(preset.auth))
        self.key_input.clear()
        for edit in self.key_inputs.values():
            edit.clear()
        self._refresh_key_bank()
        self.model_input.clear()
        if preset.id == "freellmapi":
            self.model_input.setCurrentText("auto")  # la cadena elige eslabón
        self.profile_title.setText(f"Nueva conexión · {preset.label}")
        self.profile_logo.setPixmap(provider_icon(preset.id, size=28).pixmap(28, 28))
        self.profile_hint.setText("Cadena local FreeLLMAPI: pega su clave local; con modelo auto el router encadena tus claves free y hace failover solo. Debe estar corriendo en 127.0.0.1:3001." if preset.id == "freellmapi" else "Conexión local: inicia el servidor antes de consultar." if preset.category == "Local" else "La cuenta UTIM vive en la pestaña Suscripciones (UTIM · cuenta): ahí conectas tu clave y ves plan y cuota. Aquí solo queda la conexión técnica y sus modelos." if preset.id == "utim" else "Introduce tu clave API. No se importan cuentas de suscripción.")
        self.remove_button.setEnabled(False)
        self.remove_button.setVisible(False)
        self.add_button.setText("2. Guardar conexión")
        self._populate_model_browser([])
        self._draft_changed()

    def _select_profile(self, item, _previous=None):
        if item is None:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        config = self.controller.providers().get(name)
        if not config:
            return
        if config.get("auth") == "subscription":
            self.tabs.setCurrentWidget(self.subscriptions)
            self.subscriptions.kind.setCurrentIndex(self.subscriptions.kind.findData(config["provider"]))
            self.subscriptions.name.setText(name)
            self.subscriptions.model.setCurrentText(config["model"])
            return
        self._editing = True
        self.name_input.setText(name)
        if self.type_combo.findText(config.get("provider", "")) < 0:
            self.type_combo.addItem(config.get("provider", ""))
        self.type_combo.setCurrentText(config.get("provider", "openai"))
        self.endpoint_input.setText(config.get("endpoint", ""))
        self.auth_combo.setCurrentIndex(self.auth_combo.findData(config.get("auth", "none" if config.get("provider") == "ollama" else "api_key")))
        self.model_input.clear()
        self.model_input.setCurrentText(config.get("model", ""))
        for edit in self.key_inputs.values():
            edit.clear()
        self._refresh_key_bank(name, config)
        self.profile_title.setText(f"Editar conexión · {name}")
        self.profile_logo.setPixmap(provider_icon(name, config, size=28).pixmap(28, 28))
        is_utim = "api.utim.dev" in str(config.get("endpoint", ""))
        self.profile_hint.setText("Cuenta UTIM: conéctala y comprueba plan y cuota en la pestaña Suscripciones. Aquí editas la conexión técnica; dejar la clave vacía conserva la actual." if is_utim else "Edita los campos y guarda. Dejar la clave vacía conserva la actual.")
        self._show_storage(name)
        self.remove_button.setEnabled(True)
        self.remove_button.setVisible(True)
        self.add_button.setText("2. Guardar conexión")
        self._draft_changed()
        if name in self._last_checks:
            self._set_status(self._last_checks[name])
        if name in self._discovered_cache:
            self._populate_model_browser(self._discovered_cache[name])
            self._set_health_pill("ok", f"● {len(self._discovered_cache[name])} modelos")
        else:
            self._populate_model_browser([config.get("model", "")] if config.get("model") else [])
            # Auto-discover models in background when credentials exist or auth is none
            has_auth = config.get("auth") == "none" or self.controller.secret_broker.has_key(name)
            if has_auth and self._worker is None:
                QTimer.singleShot(50, self.inspect_models)

    def _on_provider_type_changed(self, kind):
        if hasattr(self, "auth_combo"):
            self.auth_combo.setCurrentIndex(self.auth_combo.findData("none" if kind == "ollama" else "api_key"))

    def refresh(self):
        selected = self.profiles.currentItem()
        name = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.profiles.blockSignals(True)
        self.profiles.clear()
        try:
            providers = self.controller.providers()
            if hasattr(self, "connections_pill"):
                count = len(providers)
                self.connections_pill.setText(
                    f"● {count} {'conexiones guardadas' if count != 1 else 'conexión guardada'}"
                    if count else "○ Sin conexiones guardadas")
                theme.set_role(self.connections_pill, "pill", "ok" if count else "idle")
            for provider, config in providers.items():
                check_note = self._last_checks.get(provider, "")
                low = check_note.lower()
                symbol = "✓" if "catálogo consultado" in low or "respondió" in low else \
                    "✗" if any(k in low for k in ("timeout", "no se pudo", "rechaz", "error")) else "○"
                suffix = f" · {check_note.split('·')[0].strip()}" if check_note else " · sin comprobar"
                item = QListWidgetItem(provider_icon(provider, config, size=24),
                                       f"{symbol} {provider}\n{config.get('model', '')}{suffix}")
                item.setToolTip(f"{provider} · {config.get('model', '')}\n"
                                f"{config.get('endpoint', '')}\n"
                                f"{check_note or 'Sin comprobar todavía'}")
                item.setSizeHint(QSize(0, 52))
                item.setData(Qt.ItemDataRole.UserRole, provider)
                self.profiles.addItem(item)
                if provider == name:
                    self.profiles.setCurrentItem(item)
        except ValueError:
            self._set_status("No se pudo leer la configuración. El archivo se conserva.")
        self.profiles.blockSignals(False)
        self.remove_button.setEnabled(self._editing and name is not None)

    def _values(self, discovery=False):
        name = self.name_input.text().strip()
        existing = self.controller.providers().get(name, {}) if self._editing else {}
        values = validate_config(name, {
            "provider": self.type_combo.currentText(),
            "endpoint": self.endpoint_input.text().strip(),
            "model": self.model_input.currentText().strip() or ("catalog-discovery" if discovery else ""),
            "auth": self.auth_combo.currentData(),
            "key_chain": self.key_chain_check.isChecked(),
            "key_active": existing.get("key_active", 1),
            "key_exhausted": existing.get("key_exhausted", []),
        })
        return values

    def _refresh_key_bank(self, name=None, config=None):
        config = config or {}
        present = self.controller.secret_broker.slots_present(name) if name else []
        active, exhausted = config.get("key_active", 1), set(config.get("key_exhausted") or [])
        self.key_chain_check.setChecked(bool(config.get("key_chain")))
        for slot in (1, 2, 3):
            if slot in exhausted:
                text = "[!] agotada"
            elif slot == active and slot in present:
                text = "[>] activa · guardada"
            elif slot in present:
                text = "[+] guardada · en espera"
            else:
                text = "○ sin key"
            self.key_state_labels[slot].setText(text)

    def _reset_key_bank(self):
        name = self.name_input.text().strip()
        if not self._editing or name not in self.controller.providers():
            self._set_status("Guarda primero la conexión para reactivar su banco de keys.", state="warn")
            return
        self.controller.provider_registry.reset_key_bank(name)
        self._refresh_key_bank(name, self.controller.providers().get(name, {}))
        self._set_status("Banco de keys reactivado: todas disponibles, activa Key 1.", state="ok")

    def add_provider(self):
        try:
            values = self._values()
            name = self.name_input.text().strip()
            if not self._editing and name in self.controller.providers():
                if QMessageBox.question(self, "Actualizar conexión", "Ya existe una conexión con este nombre. ¿Actualizar sus datos?") != QMessageBox.StandardButton.Yes:
                    return
            api_keys = {slot: edit.text().strip() for slot, edit in self.key_inputs.items()
                        if edit.text().strip()}
            storage = self.controller.add_provider(name, values.pop("provider"), values.pop("model"),
                                                   api_keys=api_keys, **values)
        except ValueError as exc:
            self._set_status(str(exc))
            return
        except OSError:
            self._set_status("No se pudo guardar la configuración. Revisa los permisos de la carpeta de estado.")
            return
        for edit in self.key_inputs.values():
            edit.clear()
        self._editing = True
        self._refresh_key_bank(name, self.controller.providers().get(name, {}))
        self.refresh()
        self.remove_button.setEnabled(True)
        self._show_storage(name)
        self._set_status("Conexión guardada. Consulta modelos para comprobar acceso al catálogo.")
        self.providers_changed.emit()

    def _show_keyring_banner(self):
        info = self.controller.secret_broker.keyring_status()
        prefix = "✓ " if info["available"] else "⚠ "
        self.storage_label.setText(prefix + info["detail"])

    def _show_storage(self, name):
        kr = self.controller.secret_broker.keyring_status()
        storage = self.controller.secret_broker.storage_status(name)
        kr_badge = f"Keyring: {'disponible (' + kr['backend'] + ')' if kr['available'] else 'NO disponible (' + kr['backend'] + ')'}"
        detail = {
            "keyring": "Clave guardada en el keyring del sistema.",
            "session": "⚠ Clave solo en memoria: se perderá al cerrar la sesión.",
            "missing": "Sin clave API guardada; los servicios sin autenticación no la necesitan.",
        }[storage]
        self.storage_label.setText(f"{detail}  ·  {kr_badge}")

    def _set_health_pill(self, state: str, text: str) -> None:
        if not hasattr(self, "health_pill"):
            return
        self.health_pill.setText(text)
        theme.set_role(self.health_pill, "pill", {"ok": "ok", "loading": "info", "error": "err"}.get(state, "idle"))

    def _populate_model_browser(self, models: list[str]) -> None:
        if not hasattr(self, "model_browser"):
            return
        self._current_browser_models = list(models)
        self._filter_model_browser(self.model_filter.text() if hasattr(self, "model_filter") else "")

    def _filter_model_browser(self, text: str) -> None:
        if not hasattr(self, "model_browser"):
            return
        from core.provider_service import ModelPingStore
        ping_map = ModelPingStore().load()
        prov = self.name_input.text().strip()
        q = text.strip().casefold()
        all_models = getattr(self, "_current_browser_models", [])
        filtered = [m for m in all_models if not q or q in m.casefold()]
        self.model_browser.clear()
        for m in filtered[:250]:
            entry = ping_map.get(f"{prov}::{m}") if prov else None
            label = m
            if isinstance(entry, dict):
                if entry.get("ok"):
                    label = f"{m}   ·   ✓ {entry.get('latency_ms', 0)} ms"
                else:
                    label = f"{m}   ·   ✗ error"
            item = QListWidgetItem(model_icon(m, size=18), label)
            item.setData(Qt.ItemDataRole.UserRole, m)
            if isinstance(entry, dict) and entry.get("error"):
                item.setToolTip(f"Último error ({entry.get('checked_at', '')}): {entry.get('error')}")
            elif isinstance(entry, dict) and entry.get("ok"):
                item.setToolTip(f"Última prueba: respondió en {entry.get('latency_ms', 0)} ms ({entry.get('checked_at', '')})")
            self.model_browser.addItem(item)
        if not filtered:
            hint = QListWidgetItem("Sin coincidencias para el filtro." if all_models else "Aún no hay modelos. Pulsa «Descubrir modelos» para consultarlos.")
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            self.model_browser.addItem(hint)
        if hasattr(self, "picker_title"):
            self.picker_title.setText(f"Modelos disponibles ({len(filtered)}/{len(all_models)}) · clic para elegir")

    def refresh_ping_badges(self) -> None:
        self._filter_model_browser(self.model_filter.text() if hasattr(self, "model_filter") else "")

    def ping_selected_model(self) -> None:
        self._last_action = "ping"
        from core.provider_service import ModelPingStore
        name = self.name_input.text().strip()
        model = self.model_input.currentText().strip()
        if not name or not model:
            self._set_status("Indica nombre de conexión y modelo antes de probar el modelo.")
            return
        if name not in self.controller.providers():
            self._set_status("Guarda primero la conexión para probar el modelo.")
            return
        self.ping_button.setEnabled(False)
        self.ping_pill.setVisible(True)
        self.ping_pill.setText("… probando conectividad")
        theme.set_role(self.ping_pill, "pill", "info")

        class _ConfigPingWorker(QThread):
            done = Signal(object)

            def __init__(self, service, prov, mod):
                super().__init__()
                self._service = service
                self._prov = prov
                self._mod = mod

            def run(self):
                import asyncio
                res = asyncio.run(self._service.ping_model(self._prov, self._mod, store=ModelPingStore()))
                self.done.emit(res)

        worker = _ConfigPingWorker(self.service, name, model)
        _INSPECTIONS.add(worker)

        def _done(res):
            self.ping_button.setEnabled(True)
            if res.ok:
                self.ping_pill.setText(f"✓ {res.latency_ms} ms · {res.reply[:24]}")
                theme.set_role(self.ping_pill, "pill", "ok")
                self._set_status(f"El modelo respondió en {res.latency_ms} ms; confirma conectividad. Respuesta: {res.reply}", state="ok")
                self._set_health_pill("ok", f"● Responde · {res.latency_ms} ms")
            else:
                self.ping_pill.setText(f"✗ Sin conexión ({res.latency_ms} ms)")
                theme.set_role(self.ping_pill, "pill", "err")
                self._show_probe_error(res.error)
            self.refresh_ping_badges()

        worker.done.connect(_done)
        worker.finished.connect(lambda w=worker: _INSPECTIONS.discard(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    # -- Probar todos / modelos: dataflow de 8 workers ---------------------
    def _probe_group(self, config):
        from urllib.parse import urlsplit
        host = urlsplit(str(config.get("endpoint", ""))).hostname or ""
        return host or str(config.get("provider", "")) or "proveedor"

    def probe_all_connections(self):
        self._last_action = "probe_all"
        targets = [ProbeTarget(name, str(config.get("model", "")),
                               self._probe_group(config))
                   for name, config in self.controller.providers().items()
                   if config.get("model") and config.get("auth") != "subscription"]
        if not targets:
            self._set_status("No hay conexiones guardadas con modelo para probar. "
                             "Guarda una conexión primero.", state="warn")
            return
        self._start_probe(targets, f"{len(targets)} conexiones guardadas")

    def probe_listed_models(self):
        self._last_action = "probe_models"
        name = self.name_input.text().strip()
        models = list(getattr(self, "_current_browser_models", []) or [])
        if name not in self.controller.providers():
            self._set_status("Guarda primero la conexión para probar sus modelos.",
                             state="warn")
            return
        if not models:
            self._set_status("Aún no hay modelos listados. Pulsa «1. Descubrir modelos».",
                             state="warn")
            return
        config = self.controller.providers().get(name, {})
        group = self._probe_group(config)
        targets = [ProbeTarget(name, model, group) for model in models[:120]]
        note = f"{len(targets)} modelos de {name}"
        if len(models) > len(targets):
            note += f" (de {len(models)}; tope 120 por tanda)"
        self._start_probe(targets, note)

    def _start_probe(self, targets, scope):
        if self._probe_worker is not None:
            return
        self._probe_scope = scope
        self.probe_card.setVisible(True)
        self.probe_results.clear()
        self.probe_progress.setRange(0, len(targets))
        self.probe_progress.setValue(0)
        self.probe_progress.setFormat(f"0/{len(targets)}")
        self.probe_label.setText(
            f"Probando {scope} · máx. 8 en paralelo, 2 por proveedor/host")
        self.probe_cancel_button.setVisible(True)
        self.probe_cancel_button.setEnabled(True)
        for button in (self.probe_all_button, self.probe_models_button,
                       self.inspect_button, self.ping_button):
            button.setEnabled(False)
        self._set_status(f"Probando {scope} en paralelo (máx. 8 a la vez)… "
                         "Puedes cancelar; tus datos y tu selección se conservan.",
                         state="info", title="◌ Probando en paralelo")
        QTimer.singleShot(0, self._show_probe)
        worker = _ProbeAllWorker(self.service, targets)
        self._probe_worker = worker
        _INSPECTIONS.add(worker)
        worker.progress.connect(self._probe_progress)
        worker.finished_all.connect(self._probe_finished)
        worker.finished.connect(lambda w=worker: _INSPECTIONS.discard(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _show_probe(self):
        """The results sit under the form: bring them into view instead of leaving them below."""
        self._form_scroll.widget().layout().activate()
        self._form_scroll.ensureWidgetVisible(self.probe_card, 0, 16)

    def _probe_progress(self, done, total, running, outcome):
        self.probe_progress.setRange(0, total)
        self.probe_progress.setValue(done)
        self.probe_progress.setFormat(f"{done}/{total} · en curso {running}")
        self.probe_label.setText(
            f"Probando {self._probe_scope} · {done}/{total} · en curso {running} "
            "(máx. 8, 2 por proveedor/host)")
        if outcome is not None:
            symbol = "✓" if outcome.ok else "✗"
            detail = (f"{outcome.latency_ms} ms" if outcome.ok
                      else outcome.error)
            item = QListWidgetItem(
                f"{symbol} {outcome.provider} · {outcome.model} · {detail}")
            item.setData(Qt.ItemDataRole.UserRole,
                         (outcome.provider, outcome.model))
            item.setToolTip(detail)
            self.probe_results.addItem(item)
            self._note_probe(outcome)

    def _note_probe(self, outcome):
        """The list of connections says the same as the result: a tested one is no longer 'unchecked'."""
        config = self.controller.providers().get(outcome.provider, {})
        if outcome.model != str(config.get("model", "")) or outcome.state in {"cancelled", "skipped_rate_limit"}:
            return
        from datetime import datetime
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._last_checks[outcome.provider] = (
            f"Respondió en {outcome.latency_ms} ms · comprobado {stamp}" if outcome.ok
            else f"Error al probar · {outcome.error} · comprobado {stamp}")

    def _probe_finished(self, outcomes):
        self._probe_worker = None
        self.probe_cancel_button.setVisible(False)
        for button in (self.probe_all_button, self.probe_models_button,
                       self.inspect_button, self.ping_button):
            button.setEnabled(True)
        outcomes = list(outcomes or [])
        ok = sum(1 for o in outcomes if o.ok)
        cancelled = sum(1 for o in outcomes if o.state == "cancelled")
        skipped = sum(1 for o in outcomes if o.state == "skipped_rate_limit")
        failed = len(outcomes) - ok - cancelled - skipped
        self.probe_progress.setValue(len(outcomes))
        self.probe_progress.setFormat(f"{len(outcomes)}/{len(outcomes)}")
        summary = (f"Pruebas terminadas: ✓ {ok} · ✗ {failed}"
                   + (f" · omitidas por 429: {skipped}" if skipped else "")
                   + (f" · canceladas: {cancelled}" if cancelled else "")
                   + f" de {len(outcomes)} ({self._probe_scope}). "
                   "Clic en un resultado para seleccionarlo.")
        self.probe_label.setText(summary)
        self._set_status(summary, state="ok" if ok and not failed else
                         "warn" if ok or cancelled or skipped else "error",
                         title="✓ Pruebas terminadas" if ok and not failed
                         else "⚠ Pruebas con fallos")
        self.refresh()
        self.refresh_ping_badges()
        QTimer.singleShot(0, self._show_probe)

    def _cancel_probe(self):
        if self._probe_worker is not None:
            self.probe_cancel_button.setEnabled(False)
            self.probe_label.setText(
                "Cancelando… se detienen las encoladas y se cancelan las en vuelo.")
            self._probe_worker.cancel()

    def _select_probe_result(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        provider, model = data
        for row in range(self.profiles.count()):
            profile = self.profiles.item(row)
            if profile.data(Qt.ItemDataRole.UserRole) == provider:
                self.profiles.setCurrentItem(profile)
                break
        if model:
            self.model_input.setCurrentText(model)

    def discover_models_silent(self, provider_name: str, callback=None) -> None:
        """Background model discovery for error-recovery switcher without changing form selection."""
        try:
            config = self.controller.provider_registry.get_config(provider_name)
        except ValueError:
            return
        worker = _InspectWorker(self.service, config, None)
        _INSPECTIONS.add(worker)
        def _done(report):
            if report.models:
                models_list = list(report.models)
                self._discovered_cache[provider_name] = models_list
                self.models_discovered.emit(provider_name, models_list)
                if callback:
                    callback(models_list)
        worker.report_ready.connect(_done)
        worker.finished.connect(lambda w=worker: _INSPECTIONS.discard(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def inspect_models(self):
        self._last_action = "inspect"
        if self._worker is not None:
            return
        try:
            values = self._values(discovery=True)
        except ValueError as exc:
            self._set_status(str(exc))
            return
        protocol = values.pop("provider")
        config = ProviderConfig(name=self.name_input.text().strip(), provider_type=protocol, **values)
        self._probe_revision = self._draft_revision
        self._set_status("Descubriendo modelos…")
        self._set_health_pill("loading", "◌ Descubriendo…")
        self.inspect_button.setEnabled(False)
        self.cancel_button.setVisible(True)
        worker = _InspectWorker(self.service, config, self.key_input.text().strip() or None)
        self._worker = worker
        _INSPECTIONS.add(worker)
        worker.report_ready.connect(self._inspection_finished)
        worker.finished.connect(lambda w=worker: _INSPECTIONS.discard(w))
        worker.finished.connect(self._inspection_stopped)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _cancel_inspection(self):
        if self._worker is not None:
            self._worker.cancel()

    def _inspection_finished(self, report):
        from datetime import datetime
        if self._probe_revision != self._draft_revision:
            self._set_status("La configuración cambió durante la consulta. Consulta de nuevo.")
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        status_text = f"{report.message} · comprobado {stamp}"
        self._last_checks[report.provider] = status_text
        self._set_status(status_text, state="ok" if report.models else
                         "warn" if report.state in {"unsupported_listing", "credentials_required"}
                         else "error")
        if report.models:
            models_list = list(report.models)
            self._discovered_cache[report.provider] = models_list
            self._set_health_pill("ok", f"● {len(models_list)} modelos")
            previous = self.model_input.currentText()
            self.model_input.clear()
            for model_id in models_list:
                self.model_input.addItem(model_icon(model_id), model_id)
            if previous:
                self.model_input.setCurrentText(previous)
            self._populate_model_browser(models_list)
            self.models_discovered.emit(report.provider, models_list)
        else:
            labels = {"timeout": "● Sin conexión (timeout)",
                      "network_error": "● Sin conexión",
                      "auth_error": "● Clave rechazada",
                      "rate_limited": "● Límite alcanzado (429)",
                      "http_error": "● Error del servidor",
                      "invalid_response": "● Respuesta no válida",
                      "credentials_required": "○ Falta la clave",
                      "unsupported_listing": "○ Sin catálogo",
                      "cancelled": "○ Consulta cancelada"}
            self._set_health_pill("error" if report.state not in {"catalog_available", "unsupported_listing", "credentials_required", "cancelled"} else "idle",
                                  labels.get(report.state, "● Sin comprobar"))
        self.refresh()

    def _inspection_stopped(self):
        self._worker = None
        self.inspect_button.setEnabled(True)
        self.cancel_button.setVisible(False)

    def remove_provider(self):
        name = self.name_input.text().strip()
        if not self._editing or name not in self.controller.providers():
            return
        if QMessageBox.question(self, "Eliminar conexión", f"¿Eliminar la configuración y la clave API de {name}?") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.remove_provider(name)
        except (ValueError, OSError):
            self._set_status("No se pudo eliminar la conexión; revisa el acceso al keyring.")
            return
        self._editing = False
        self.key_input.clear()
        self.model_input.clear()
        self.refresh()
        self.providers_changed.emit()
        self._set_status("Conexión eliminada.")

    def import_from_terminals(self):
        """Two lists: the installed program, then the providers to bring from it."""
        from core.key_import import import_selected, installed_sources
        from ui.key_import_dialog import KeyImportDialog
        sources = installed_sources()
        configured = self.controller.provider_registry.list()
        dialog = KeyImportDialog(sources, configured, self.controller.secret_broker.has_key, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        source, plan = dialog.source(), dialog.plan()
        try:
            stored = import_selected(self.controller.secret_broker, source, plan,
                                     {name: row["name"] for name, row in plan.items()})
        except (OSError, ValueError):
            self._set_status("No se pudieron copiar las claves. No se cambió ninguna conexión.")
            return
        self._import_notes = [f"Claves traídas de {source.label}: {', '.join(sorted(stored)) or 'ninguna'}."]
        missing = sorted(set(plan) - set(stored))
        if missing:
            self._import_notes.append(f"Sin leer: {', '.join(missing)}.")
        for name in sorted(stored):
            row = plan[name]
            if row["name"] in configured:
                self._import_notes.append(f"{row['name']}: clave actualizada en su conexión.")
            elif not row.get("endpoint"):
                self._import_notes.append(f"{name}: clave guardada; crea la conexión con su dirección, que no conozco.")
            else:
                self._connect_imported(row)
        if set(stored.values()) & {"session"}:
            self._import_notes.append("El llavero del sistema no está disponible: duran hasta que cierres el IDE.")
        self._set_status("\n".join(self._import_notes))
        self._show_storage(self.name_input.text().strip())
        self.refresh()
        self.providers_changed.emit()

    def _connect_imported(self, row):
        """Ask the provider for its models, so the new connection starts on one that exists."""
        from core.key_import import default_model
        name = row["name"]
        config = ProviderConfig(name=name, provider_type=row["provider"], model="auto", endpoint=row["endpoint"])
        worker = _InspectWorker(self.service, config, None)
        _INSPECTIONS.add(worker)

        def connected(report):
            model = default_model(row["models"], report.models)
            if report.state == "auth_error":
                note = f"{name}: el proveedor rechazó esa clave; no creé la conexión."
            elif not model:
                note = f"{name}: clave guardada; {report.message}"
            else:
                try:
                    self.controller.provider_registry.add(name, row["provider"], model, endpoint=row["endpoint"], auth="api_key")
                except ValueError as exc:
                    note = f"{name}: {exc}"
                else:
                    note = f"{name}: conexión creada con {model}."
                    self.refresh()
                    self.providers_changed.emit()
                    if report.models:
                        self._discovered_cache[name] = list(report.models)
                        self.models_discovered.emit(name, list(report.models))
            self._import_notes.append(note)
            self._set_status("\n".join(self._import_notes))
        worker.report_ready.connect(connected)
        worker.finished.connect(lambda w=worker: _INSPECTIONS.discard(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def import_opencode(self):
        path, _ = QFileDialog.getOpenFileName(self, "Importar claves API de auth.json", "", "JSON (*.json)")
        if not path:
            return
        try:
            imported = self.controller.import_opencode_keys(path)
        except (OSError, ValueError):
            self._set_status("No se pudo importar. El archivo debe contener claves API; OAuth no se importa.")
            return
        self._set_status(f"Claves API importadas: {len(imported)}. Configura las conexiones correspondientes. OAuth no se importa.")
        self._show_storage(self.name_input.text().strip())
        self.refresh()
        self.providers_changed.emit()
