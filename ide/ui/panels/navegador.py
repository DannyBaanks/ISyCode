"""Panel Navegador: WebEngine efímero compartido humano/agente, con gate.

Sesión off-the-record (sin cookies persistentes ni caché en disco): nunca el
perfil personal. El agente solo actúa con grant de origen + aprobación por
acción (core/browser_gate.py); este panel es el host gráfico inyectado en
ToolExecutionService. Takeover ciego: el humano controla y el agente no lee.
Detener cancela lo que esté en vuelo y exige reabrir. Descargas, permisos de
cámara/mic/geo y errores de certificado: denegados (fail-closed).
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from core.browser_snapshot import (SNAPSHOT_JS, BrowserHostError, act_js,
                                   origin_of, safe_url)

try:
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile,
                                         QWebEngineSettings)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    WEBENGINE_AVAILABLE = True
    WEBENGINE_ERROR = ""
except Exception as exc:  # degradación elegante: panel placeholder, sin raíz
    WEBENGINE_AVAILABLE = False
    WEBENGINE_ERROR = f"{type(exc).__name__}: {exc}"

_WORLD = 1  # ApplicationWorld: mundo aislado, comparte DOM, no el JS de la página
_STATE_STYLE = {
    "HUMANO": "background:#14532d;color:#dcfce7",
    "AGENTE": "background:#4c1d95;color:#ede9fe",
    "ESPERANDO": "background:#713f12;color:#fef9c3",
    "DETENIDO": "background:#7f1d1d;color:#fee2e2",
}


if WEBENGINE_AVAILABLE:
    class _Page(QWebEnginePage):
        def __init__(self, profile, panel, parent=None):
            super().__init__(profile, parent)
            self._panel = panel

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):
            return self._panel._accept_navigation(url, is_main_frame)

        def createWindow(self, _type):
            self._panel._notice("Ventana emergente denegada (MVP: una sola vista).")
            return None

        def javaScriptConsoleMessage(self, level, message, line, source):
            self._panel.console_buffer.append(
                f"{str(message)[:300]} ({str(source)[:120]}:{line})")


class NavegadorPanel(QWidget):
    _agent_request = Signal(object)
    _waiting_changed = Signal(bool)

    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.available = WEBENGINE_AVAILABLE
        self.console_buffer = deque(maxlen=50)
        self._grants: dict[str, set[str]] = {}
        self._control = "HUMANO"
        self._takeover = False
        self._stopped = False
        self._generation = 1
        self._loading = False
        self._pending: list[dict] = []
        self._agent_until = 0.0
        self._agent_allowed: set[str] = set()
        self._manual_nav = False
        self.view = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        if not self.available:
            label = QLabel(
                "Navegador embebido no disponible: falta QtWebEngine.\n\n"
                "Instala el extra opcional en el venv de la IDE:\n"
                "  pip install 'PySide6-WebEngine>=6.7'   (o isycode-ide[browser])\n\n"
                "Sin WebEngine la raíz navegador no se ofrece al agente "
                "(fail-closed).\n" + WEBENGINE_ERROR)
            label.setWordWrap(True)
            layout.addWidget(label)
            layout.addStretch(1)
            return
        self._build(layout)
        self._agent_request.connect(self._handle_request)
        self._waiting_changed.connect(self._on_waiting)

    # -- construcción -----------------------------------------------------
    def _build(self, layout):
        self.view = QWebEngineView(self)
        # Profile hijo de la vista: se destruye después de la página.
        profile = QWebEngineProfile(self.view)  # off-the-record: sin persistencia
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        profile.downloadRequested.connect(self._deny_download)
        self._profile = profile
        page = _Page(profile, self, self.view)
        self.view.setPage(page)
        settings = page.settings()
        for attr, value in (
                (QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False),
                (QWebEngineSettings.WebAttribute.PluginsEnabled, False),
                (QWebEngineSettings.WebAttribute.AllowRunningInsecureContent, False),
                (QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False),
                (QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)):
            settings.setAttribute(attr, value)
        page.featurePermissionRequested.connect(self._deny_feature)
        page.certificateError.connect(lambda error: error.rejectCertificate())
        self.view.loadStarted.connect(self._on_load_started)
        self.view.loadFinished.connect(self._on_load_finished)
        self.view.urlChanged.connect(
            lambda url: self.address.setText(url.toString()))
        self.view.titleChanged.connect(lambda _t: self._refresh_status())

        bar = QHBoxLayout()
        self.back_button = QPushButton("←")
        self.forward_button = QPushButton("→")
        self.reload_button = QPushButton("Recargar")
        self.back_button.clicked.connect(lambda: self._manual(self.view.back))
        self.forward_button.clicked.connect(lambda: self._manual(self.view.forward))
        self.reload_button.clicked.connect(lambda: self._manual(self.view.reload))
        self.address = QLineEdit()
        self.address.setPlaceholderText("https://… (navegación manual libre; el agente necesita grant)")
        self.address.returnPressed.connect(self._go_manual)
        self.state_label = QLabel()
        self.state_label.setObjectName("browserState")
        bar.addWidget(self.back_button)
        bar.addWidget(self.forward_button)
        bar.addWidget(self.reload_button)
        bar.addWidget(self.address, 1)
        bar.addWidget(self.state_label)
        layout.addLayout(bar)

        controls = QHBoxLayout()
        self.takeover_button = QPushButton("Tomar control")
        self.takeover_button.setToolTip(
            "Takeover ciego: tú controlas; el agente no lee snapshot ni actúa "
            "hasta que devuelvas el control.")
        self.takeover_button.clicked.connect(self._toggle_takeover)
        self.stop_button = QPushButton("Detener")
        self.stop_button.setToolTip("Cancela acciones en vuelo, revoca grants y exige reabrir.")
        self.stop_button.clicked.connect(self._toggle_stop)
        self.revoke_button = QPushButton("Revocar permisos")
        self.revoke_button.clicked.connect(self.clear_grants)
        self.grants_label = QLabel("Orígenes concedidos: ninguno")
        self.grants_label.setWordWrap(True)
        controls.addWidget(self.takeover_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.revoke_button)
        controls.addWidget(self.grants_label, 1)
        layout.addLayout(controls)
        self.notice_label = QLabel("")
        self.notice_label.setWordWrap(True)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.view, 1)
        self._refresh_status()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shutdown)

    def _shutdown(self):
        # Página antes que profile, o Qt avisa "profile still in use".
        if self.view is not None:
            try:
                import shiboken6
                page = self.view.page()
                self.view.stop()
                shiboken6.delete(page)
                shiboken6.delete(self.view)
            except Exception:
                pass
            self.view = None

    # -- estado visible ---------------------------------------------------
    def _notice(self, text):
        if hasattr(self, "notice_label"):
            self.notice_label.setText(text)

    def _refresh_status(self):
        if not self.available or not hasattr(self, "state_label"):
            return
        control = "DETENIDO" if self._stopped else self._control
        suffix = " (takeover)" if self._takeover and not self._stopped else ""
        self.state_label.setText(f"Control: {control}{suffix}")
        self.state_label.setStyleSheet(
            _STATE_STYLE[control] + ";padding:4px 10px;border-radius:8px;font-weight:600")
        origins = sorted({o for grants in self._grants.values() for o in grants})
        self.grants_label.setText(
            "Orígenes concedidos (esta sesión): " + (", ".join(origins) or "ninguno"))
        self.takeover_button.setText(
            "Devolver control" if self._takeover else "Tomar control")
        self.stop_button.setText("Reabrir" if self._stopped else "Detener")

    def _set_control(self, control):
        self._control = control
        self._refresh_status()

    def _on_waiting(self, waiting):
        if not self._stopped and not self._takeover:
            self._set_control("ESPERANDO" if waiting else "HUMANO")

    def set_waiting(self, waiting):
        """Desde el hilo del agente: ESPERANDO mientras apruebas."""
        self._waiting_changed.emit(bool(waiting))

    def _toggle_takeover(self):
        self._takeover = not self._takeover
        if self._takeover:
            self._set_control("HUMANO")
            self._notice("Takeover activo: el agente no lee ni actúa.")
        else:
            self._notice("Control devuelto; el agente puede pedir acciones.")
        self._refresh_status()

    def _toggle_stop(self):
        if self._stopped:
            self._stopped = False
            self._notice("Navegador reabierto; grants siguen revocados.")
            self._refresh_status()
            return
        self._stopped = True
        self._grants.clear()
        if self.view is not None:
            self.view.stop()
        for request in list(self._pending):
            self._complete(request, error=BrowserHostError(
                "BROWSER_STOPPED", "Detenido por el operador."))
        self._notice("DETENIDO: acciones canceladas y grants revocados.")
        self._refresh_status()

    def clear_grants(self):
        self._grants.clear()
        self._notice("Permisos de origen revocados.")
        self._refresh_status()

    # -- navegación manual (libre) e interceptores ------------------------
    def _manual(self, action):
        self._manual_nav = True
        action()

    def _go_manual(self):
        text = self.address.text().strip()
        if not text:
            return
        if "://" not in text:
            local = text.startswith(("localhost", "127.0.0.1", "[::1]"))
            text = ("http://" if local else "https://") + text
        if origin_of(text) is None:
            self._notice("URL no permitida: solo http/https (file:// denegado en el MVP).")
            return
        self._manual(lambda: self.view.setUrl(QUrl(text)))

    def _accept_navigation(self, url, is_main_frame):
        scheme = url.scheme().lower()
        if scheme in {"file", "javascript"}:
            self._notice(f"Navegación {scheme}: denegada.")
            return False
        if not is_main_frame:
            return scheme in {"http", "https", "data", "blob", "about"}
        if scheme in {"about", "data", "blob"}:
            return time.monotonic() >= self._agent_until or self._manual_nav
        if scheme not in {"http", "https"}:
            return False
        if self._manual_nav:
            self._manual_nav = False
            return True
        if time.monotonic() < self._agent_until:
            origin = origin_of(url.toString())
            if origin not in self._agent_allowed:
                self._notice(f"Redirect/navegación del agente a {origin} bloqueada: "
                             "origen sin grant.")
                return False
        return True

    def _deny_download(self, download):
        download.cancel()
        self._notice("Descarga denegada (MVP sin descargas).")

    def _deny_feature(self, url, feature):
        self.view.page().setFeaturePermission(
            url, feature, QWebEnginePage.PermissionPolicy.PermissionDeniedByUser)
        self._notice("Permiso de sitio denegado (cámara/mic/geo/notificaciones).")

    def _on_load_started(self):
        self._loading = True
        self._generation += 1

    def _on_load_finished(self, ok):
        self._loading = False
        self._refresh_status()
        for request in list(self._pending):
            waiter = request.get("on_load")
            if waiter is not None:
                request["on_load"] = None
                waiter(ok)

    # -- interfaz host para core/browser_gate.py --------------------------
    def state(self, conversation=""):
        url = self.view.url().toString() if self.view is not None else ""
        return {
            "available": self.available,
            "control": "DETENIDO" if self._stopped else self._control,
            "takeover": self._takeover, "stopped": self._stopped,
            "url": url, "origin": origin_of(url) or "",
            "title": self.view.title() if self.view is not None else "",
            "generation": self._generation,
            "grants": sorted(self._grants.get(conversation, set())),
        }

    def has_grant(self, conversation, origin):
        return bool(origin) and origin in self._grants.get(conversation, set())

    def add_grant(self, conversation, origin):
        if origin:
            self._grants.setdefault(conversation, set()).add(origin)
            self._agent_request.emit({"op": "refresh"})

    async def open(self, url, conversation):
        return await self._call({"op": "open", "url": url,
                                 "conversation": conversation})

    async def snapshot(self, conversation):
        return await self._call({"op": "snapshot", "conversation": conversation})

    async def act(self, action, ref, generation, text, conversation):
        return await self._call({"op": "act", "action": action, "ref": ref,
                                 "generation": generation, "text": text,
                                 "conversation": conversation})

    async def _call(self, request):
        if not self.available:
            raise BrowserHostError("BROWSER_UNAVAILABLE",
                                   "QtWebEngine no está instalado.")
        loop = asyncio.get_running_loop()
        request["loop"] = loop
        request["future"] = loop.create_future()
        request["done"] = False
        self._agent_request.emit(request)
        return await request["future"]

    def _complete(self, request, result=None, error=None):
        if request.get("done"):
            return
        request["done"] = True
        if request in self._pending:
            self._pending.remove(request)
        self._agent_until = 0.0
        if not self._stopped and not self._takeover:
            self._set_control("HUMANO")
        loop, future = request["loop"], request["future"]

        def deliver():
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)
        try:
            loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            pass

    # -- ejecución en hilo GUI --------------------------------------------
    def _handle_request(self, request):
        if request.get("op") == "refresh":
            self._refresh_status()
            return
        if self._stopped or self._takeover:
            self._complete(request, error=BrowserHostError(
                "BROWSER_STOPPED" if self._stopped else "BROWSER_TAKEOVER",
                "Control humano o navegador detenido."))
            return
        self._pending.append(request)
        self._set_control("AGENTE")
        conversation = request.get("conversation", "")
        self._agent_allowed = set(self._grants.get(conversation, set()))
        op = request["op"]
        if op == "open":
            origin = origin_of(request["url"])
            if origin:
                self._agent_allowed.add(origin)
            self._agent_until = time.monotonic() + 30
            request["on_load"] = lambda ok: self._complete(
                request,
                result={"url": self.view.url().toString(),
                        "title": self.view.title()} if ok else None,
                error=None if ok else BrowserHostError(
                    "BROWSER_LOAD_FAILED",
                    f"La página no cargó ({safe_url(request['url'])}); "
                    "puede ser red, certificado o redirect bloqueado."))
            QTimer.singleShot(25000, lambda: self._timeout(request))
            self.view.setUrl(QUrl(request["url"]))
        elif op == "snapshot":
            self._agent_until = time.monotonic() + 10
            generation = self._generation
            def done(raw):
                try:
                    data = json.loads(raw) if isinstance(raw, str) else {}
                except ValueError:
                    data = {}
                if not data:
                    self._complete(request, error=BrowserHostError(
                        "BROWSER_SNAPSHOT_FAILED",
                        "Snapshot vacío; la página pudo navegar. Lee de nuevo."))
                    return
                data["generation"] = generation
                self._complete(request, result=data)
            self.view.page().runJavaScript(SNAPSHOT_JS, _WORLD, done)
            QTimer.singleShot(10000, lambda: self._timeout(request))
        elif op == "act":
            self._agent_until = time.monotonic() + 20
            script = act_js(request["action"], request["ref"],
                            request.get("text", ""))
            def done(raw):
                try:
                    data = json.loads(raw) if isinstance(raw, str) else {}
                except ValueError:
                    data = {}
                if not data.get("ok"):
                    code = {"password": "BROWSER_PASSWORD_DENIED"}.get(
                        data.get("error"), "BROWSER_REF_STALE")
                    self._complete(request, error=BrowserHostError(
                        code, "El elemento ya no está; lee de nuevo."))
                    return
                # Gracia breve: si el click navega, espera a que cargue.
                QTimer.singleShot(900, lambda: self._finish_act(request))
            self.view.page().runJavaScript(script, _WORLD, done)
            QTimer.singleShot(20000, lambda: self._timeout(request))

    def _finish_act(self, request):
        if request.get("done"):
            return
        if self._loading:
            request["on_load"] = lambda ok: self._complete(
                request, result={"url": self.view.url().toString()})
            QTimer.singleShot(10000, lambda: self._complete(
                request, result={"url": self.view.url().toString()}))
        else:
            self._complete(request,
                           result={"url": self.view.url().toString()})

    def _timeout(self, request):
        if not request.get("done"):
            self._complete(request, error=BrowserHostError(
                "BROWSER_TIMEOUT", "El navegador no respondió a tiempo."))
