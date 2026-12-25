"""Explicit private subscription setup. No automatic account/token import.

UTIM lives here too, as the account it is: it offers no third-party OAuth,
so the account connects with its official API key -- the same connection
and the same keyring entry the API tab uses, never a second copy.
"""
from __future__ import annotations

import asyncio
import shutil
from PySide6.QtCore import QThread, Signal, QUrl, Qt, QSize
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from core.subscriptions import SubscriptionService, KINDS, ENDPOINTS

UTIM_KIND = "utim-account"
UTIM_ENDPOINT = "https://api.utim.dev/v1"
UTIM_HOME = "https://utim.dev/"
UTIM_FREE_MODELS = ("utim/deepseek-v4.1-flash-1214-free", "utim/deepseek-v4.1-flash-free",
                    "utim/glm-5.3-flash-free")
from ui.icons import provider_icon


class AccountJob(QThread):
    ready = Signal(object)
    failed = Signal(str)
    challenge = Signal(object)

    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.loop = self.task = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self.loop and self.task:
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass

    def run(self):
        async def run():
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.current_task()
            if self.cancelled:
                return
            try:
                self.ready.emit(await self.operation(self.challenge.emit))
            except asyncio.CancelledError:
                self.failed.emit("Operación cancelada; el conector conserva su estado de autenticación.")
            except Exception:
                self.failed.emit("No se pudo comprobar el conector. Revisa el CLI seleccionado, su versión y el acceso en el navegador.")
        try:
            asyncio.run(run())
        finally:
            self.loop = self.task = None


class SubscriptionPanel(QWidget):
    providers_changed = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.service = SubscriptionService()
        self._worker = None
        self._kind = "codex-subscription"
        self._challenge_url = None
        self.busy_guard = lambda: False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        heading = QLabel("Cuentas de suscripción")
        heading.setObjectName("pageTitle")
        layout.addWidget(heading)
        self.intro = QLabel("Usa el CLI oficial con un perfil propio del IDE. Elige su ejecutable y pulsa Preparar antes de iniciar sesión. Los modelos siguen solicitando permisos al host.")
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.kind = QComboBox()
        self.kind.setIconSize(QSize(22, 22))
        for kind, label in [("codex-subscription", "ChatGPT · Codex oficial"), ("claude-subscription", "Claude · CLI oficial restringido"), ("grok-subscription", "Grok · sesión del CLI oficial"), (UTIM_KIND, "UTIM · cuenta")]:
            self.kind.addItem(provider_icon(config={"provider": "utim" if kind == UTIM_KIND else kind}), label, kind)
        form.addRow("Cuenta", self.kind)
        self.executable = QLineEdit()
        self.executable.setPlaceholderText("Ruta del CLI oficial instalado")
        form.addRow("Ejecutable", self.executable)
        self.browse = QPushButton("Elegir ejecutable…")
        self.browse.clicked.connect(self._browse)
        form.addRow("", self.browse)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Pega la clave API de tu cuenta UTIM")
        form.addRow("Clave API de la cuenta", self.key)
        self.form = form
        self.name = QLineEdit("chatgpt")
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setCurrentText("auto")
        form.addRow("Nombre de conexión", self.name)
        form.addRow("Modelo", self.model)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.prepare = QPushButton("Preparar conector")
        self.inspect = QPushButton("Comprobar sesión")
        self.login = QPushButton("Iniciar sesión oficial")
        self.logout = QPushButton("Cerrar sesión del IDE")
        for button, callback in [(self.prepare, self._prepare), (self.inspect, lambda: self._start(False)), (self.login, lambda: self._start(True))]:
            button.clicked.connect(lambda _checked=False, cb=callback: cb())
            actions.addWidget(button)
        layout.addLayout(actions)
        self.logout.clicked.connect(lambda: self._start("logout"))
        layout.addWidget(self.logout)
        self.cancel = QPushButton("Cancelar acceso/consulta")
        self.cancel.clicked.connect(lambda: self._worker.cancel() if self._worker else None)
        self.cancel.hide()
        layout.addWidget(self.cancel)
        self.status = QLabel("Sin comprobar. Preparar no autentica una cuenta.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.challenge = QPushButton("Abrir acceso oficial en navegador")
        self.challenge.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._challenge_url)) if self._challenge_url else None)
        self.challenge.hide()
        layout.addWidget(self.challenge)
        self.save = QPushButton("Guardar conexión de suscripción")
        self.save.setProperty("variant", "primary")
        self.save.clicked.connect(self._save)
        layout.addWidget(self.save)
        self.note = QLabel("ChatGPT usa app-server y herramientas dinámicas; Claude devuelve propuestas estructuradas con herramientas nativas apagadas. Grok usa el transporte de sesión del adaptador TUI: su compatibilidad real requiere comprobación. Las claves API son conexiones independientes. No se modifica la configuración global de Codex, Claude o Grok.")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addStretch(1)
        self.kind.currentIndexChanged.connect(self._select)
        self._select()

    def _utim_connection(self):
        """The UTIM connection already saved (API tab or here), if any.

        Same profile, same keyring entry: Suscripciones is the account face
        of that connection, not a second one.
        """
        for name, config in self.controller.providers().items():
            if "api.utim.dev" in str(config.get("endpoint", "")):
                return name, config
        return "UTIM", {}

    def _select(self):
        self._kind = self.kind.currentData()
        utim = self._kind == UTIM_KIND
        self.form.setRowVisible(self.executable, not utim)
        self.form.setRowVisible(self.browse, not utim)
        self.form.setRowVisible(self.key, utim)
        self.prepare.setVisible(not utim)
        self.login.setText("Conectar en el navegador" if utim else "Iniciar sesión oficial")
        self.logout.setText("Cerrar sesión (borrar clave guardada)" if utim else "Cerrar sesión del IDE")
        self.save.setText("Guardar conexión UTIM" if utim else "Guardar conexión de suscripción")
        if utim:
            name, config = self._utim_connection()
            self.intro.setText("UTIM no ofrece login OAuth para terceros, así que su cuenta se conecta con su clave API oficial: conéctate en el navegador, crea o copia tu clave en utim.dev y pégala aquí. No se importa la sesión de su CLI.")
            self.name.setText(name)
            self.model.clear()
            self.model.addItems(UTIM_FREE_MODELS)
            self.model.setCurrentText(config.get("model") or UTIM_FREE_MODELS[0])
            self.key.clear()
            has_key = self.controller.secret_broker.has_key(name)
            self.key.setPlaceholderText("Clave ya guardada en el keyring; pega otra solo para cambiarla" if has_key else "Pega la clave API de tu cuenta UTIM")
            self.status.setText("Clave guardada. Comprobar sesión lee tu plan y cuota en vivo." if has_key else "Sin clave guardada todavía. Conéctate en el navegador y pega tu clave API.")
            self.note.setText("Modelos free demostrados de la API: " + ", ".join(UTIM_FREE_MODELS) + ". Es la misma conexión que usa el compositor y la pestaña API; no hay una segunda clave. Cerrar sesión borra la clave guardada.")
            self.challenge.hide()
            self._challenge_url = None
            return
        self.intro.setText("Usa el CLI oficial con un perfil propio del IDE. Elige su ejecutable y pulsa Preparar antes de iniciar sesión. Los modelos siguen solicitando permisos al host.")
        self.note.setText("ChatGPT usa app-server y herramientas dinámicas; Claude devuelve propuestas estructuradas con herramientas nativas apagadas. Grok usa el transporte de sesión del adaptador TUI: su compatibilidad real requiere comprobación. Las claves API son conexiones independientes. No se modifica la configuración global de Codex, Claude o Grok.")
        executable = shutil.which(KINDS[self._kind]) or ""
        try:
            executable = self.service.identity(self._kind)["executable"]
        except (ValueError, OSError):
            pass
        self.executable.setText(executable)
        self.name.setText({"codex-subscription": "chatgpt", "claude-subscription": "claude-session", "grok-subscription": "grok-session"}[self._kind])
        self.model.clear()
        self.model.setCurrentText({"codex-subscription": "auto", "claude-subscription": "sonnet", "grok-subscription": ""}[self._kind])
        self.status.setText("Sin comprobar. El modelo se confirmará con el conector; puedes introducir su ID.")
        self.challenge.hide()
        self._challenge_url = None

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Elegir CLI oficial")
        if path:
            self.executable.setText(path)

    def _prepare(self):
        if self.busy_guard():
            self.status.setText("Espera a que termine el turno antes de cambiar el conector.")
            return
        try:
            identity = self.service.configure(self._kind, self.executable.text())
            self.status.setText("Conector preparado · ejecutable identificado por SHA-256. Perfil: " + identity["home"] + ". Comprueba o inicia sesión.")
        except (ValueError, OSError):
            self.status.setText("No se pudo preparar el conector. Selecciona un ejecutable oficial instalado.")

    def _start(self, login):
        if self._kind == UTIM_KIND:
            if login is True:
                QDesktopServices.openUrl(QUrl(UTIM_HOME))
                self.status.setText("Inicia sesión en utim.dev, crea o copia tu clave API y pégala aquí. UTIM no ofrece OAuth para terceros.")
                return
            if login == "logout":
                self._utim_logout()
                return
        if self._worker is not None:
            return
        if self.busy_guard():
            self.status.setText("Espera a que termine el turno antes de acceder a la cuenta.")
            return
        kind = self._kind
        name = self.name.text().strip() or "UTIM"
        async def operation(callback):
            if kind == UTIM_KIND:  # comprobar sesión = plan y cuota en vivo
                return await self.controller.provider_service.utim_account(name)
            if login == "logout":
                return await self.service.logout(kind)
            return await self.service.login(kind, callback) if login else await self.service.inspect(kind)
        worker = AccountJob(operation, self)
        self._worker = worker
        worker.ready.connect(self._ready)
        worker.failed.connect(self.status.setText)
        worker.challenge.connect(self._challenge)
        worker.finished.connect(lambda w=worker: self._finished(w))
        self.status.setText("Consultando plan y cuota de UTIM…" if kind == UTIM_KIND else "Iniciando acceso…" if login else "Comprobando sesión privada…")
        for widget in (self.kind, self.executable, self.prepare, self.inspect, self.login, self.logout, self.save):
            widget.setEnabled(False)
        self.cancel.show()
        worker.start()

    def _challenge(self, value):
        self._challenge_url = value.get("url")
        self.challenge.setVisible(bool(self._challenge_url))
        self.status.setText(value.get("message", "Abre el acceso oficial y completa la autenticación. Esta ventana esperará su resultado."))

    def _utim_logout(self):
        name = self.name.text().strip() or "UTIM"
        if not self.controller.secret_broker.has_key(name):
            self.status.setText("No hay clave UTIM guardada que borrar.")
            return
        if QMessageBox.question(self, "Cerrar sesión UTIM", f"¿Borrar la clave API guardada de «{name}»? La conexión dejará de responder hasta pegar otra clave.") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.secret_broker.remove(name)
        except ValueError:
            self.status.setText("No se pudo borrar la clave del keyring.")
            return
        self.key.clear()
        self.providers_changed.emit()
        self.status.setText("Sesión UTIM cerrada: clave borrada del keyring.")

    def _ready(self, report):
        if self._kind == UTIM_KIND:
            if report.get("state") == "ok":
                text = f"Sesión UTIM comprobada · plan {report.get('plan') or '?'} · cuota {report.get('percent_remaining')}% restante"
                if report.get("free_requests_remaining") is not None:
                    text += f" · modelos free hoy: {report['free_requests_remaining']}/{report.get('free_requests_limit')} pedidos"
                self.status.setText(text)
            else:
                self.status.setText(report.get("message", "Sin estado de cuenta UTIM."))
            return
        if report["state"] == "stored_session_unverified":
            self.status.setText("Sesión Grok guardada con fecha válida; el servicio todavía no se ha comprobado. Introduce el ID del modelo y revisa el resultado del primer turno.")
            return
        self.status.setText("Sesión autenticada; generación todavía sin comprobar." if report["authenticated"] else "Sesión ausente o expirada. Inicia el acceso oficial.")
        if report["models"]:
            previous = self.model.currentText()
            self.model.clear()
            self.model.addItems(report["models"])
            if previous in report["models"]:
                self.model.setCurrentText(previous)

    def _finished(self, worker):
        if self._worker is worker:
            self._worker = None
        worker.deleteLater()
        self.cancel.hide()
        self.challenge.hide()
        self._challenge_url = None
        for widget in (self.kind, self.executable, self.prepare, self.inspect, self.login, self.logout, self.save):
            widget.setEnabled(True)

    def _save(self):
        if self._kind == UTIM_KIND:
            name = self.name.text().strip() or "UTIM"
            model = self.model.currentText().strip() or UTIM_FREE_MODELS[0]
            existing = self.controller.providers().get(name)
            if existing and "api.utim.dev" not in str(existing.get("endpoint", "")):
                self.status.setText("Ese nombre pertenece a otra conexión. Elige un nombre distinto.")
                return
            try:
                storage = self.controller.add_provider(name, "openai-compatible", model,
                                                       endpoint=UTIM_ENDPOINT, auth="api_key",
                                                       api_key=self.key.text().strip() or None)
            except (ValueError, OSError):
                self.status.setText("No se pudo guardar la conexión UTIM. Revisa nombre, modelo y clave.")
                return
            self.key.clear()
            self.providers_changed.emit()
            self.status.setText("Conexión UTIM guardada" + (" con la clave en el keyring." if storage == "keyring" else " (clave solo en esta sesión)." if storage == "session" else "; falta pegar tu clave API.") + " Comprobar sesión lee tu plan y cuota.")
            return
        try:
            self.service.identity(self._kind)
            name = self.name.text().strip()
            existing = self.controller.providers().get(name)
            if existing and existing.get("provider") != self._kind:
                self.status.setText("Ese nombre pertenece a otra conexión. Elige un nombre distinto.")
                return
            self.controller.add_provider(name, self._kind, self.model.currentText().strip(), auth="subscription", endpoint=ENDPOINTS[self._kind], timeout=180)
            self.providers_changed.emit()
            self.status.setText("Conexión guardada. Selecciónala en la barra; guardar no demuestra una generación correcta.")
        except (ValueError, OSError):
            self.status.setText("Prepara el conector e introduce nombre y modelo válidos antes de guardar.")
