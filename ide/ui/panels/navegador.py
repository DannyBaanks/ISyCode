"""Panel Navegador: pestañas WebEngine efímeras compartidas humano/agente.

Sesión off-the-record (sin cookies persistentes ni caché en disco): nunca el
perfil personal. Grants por (conversación, pestaña, origen) en
core/browser_gate.py; este panel es el host gráfico. Takeover ciego por
pestaña; Detener global cancela todo y revoca todos los permisos. Popups y
target=_blank abren pestaña nueva SIN grant: el agente no la lee hasta
abrir con aprobación en esa pestaña. Captura: enmascara campos sensibles,
PNG acotado, restaura; si no puede enmascarar, deniega. Descargas,
permisos de cámara/mic/geo y errores de certificado: denegados.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer, QUrl, Signal
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)

from core.browser_snapshot import (MASK_SENSITIVE_JS, MAX_TABS,
                                   SCREENSHOT_MAX_BYTES, SCREENSHOT_MAX_WIDTH,
                                   SNAPSHOT_JS, UNMASK_SENSITIVE_JS,
                                   BrowserHostError, act_js, origin_of, safe_url)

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
        def __init__(self, profile, panel, tab_id, parent=None):
            super().__init__(profile, parent)
            self._panel = panel
            self._tab_id = tab_id

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):
            return self._panel._accept_navigation(self._tab_id, url, is_main_frame)

        def createWindow(self, _type):
            # Popup/target=_blank: pestaña nueva sin grant (fail-closed agente).
            return self._panel._create_popup_page()

        def javaScriptConsoleMessage(self, level, message, line, source):
            self._panel.console_buffer.append(
                f"{str(message)[:300]} ({str(source)[:120]}:{line})")


class NavegadorPanel(QWidget):
    _agent_request = Signal(object)
    _waiting_changed = Signal(object)

    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.available = WEBENGINE_AVAILABLE
        self.console_buffer = deque(maxlen=50)
        # (conversación, pestaña) -> orígenes concedidos
        self.agent_snapshots = {}   # conversation -> tab -> last read; see core/browser_gate.py
        self._grants: dict[tuple[str, str], set[str]] = {}
        self._tabs: dict[str, dict] = {}
        self._next_tab = 1
        self._stopped = False
        self._pending: list[dict] = []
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
        # Profile off-the-record compartido por las pestañas; hijo del panel
        # para destruirse después de páginas/vistas en _shutdown.
        profile = QWebEngineProfile(self)
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        profile.downloadRequested.connect(self._deny_download)
        self._profile = profile

        bar = QHBoxLayout()
        self.back_button = QPushButton("←")
        self.back_button.setAccessibleName("Atrás en la pestaña activa")
        self.forward_button = QPushButton("→")
        self.forward_button.setAccessibleName("Adelante en la pestaña activa")
        self.reload_button = QPushButton("Recargar")
        self.back_button.clicked.connect(lambda: self._manual("back"))
        self.forward_button.clicked.connect(lambda: self._manual("forward"))
        self.reload_button.clicked.connect(lambda: self._manual("reload"))
        self.address = QLineEdit()
        self.address.setAccessibleName("Dirección de la pestaña activa")
        self.address.setPlaceholderText("https://… (navegación manual libre; el agente necesita permiso por pestaña)")
        self.address.returnPressed.connect(self._go_manual)
        self.new_tab_button = QPushButton("+ Pestaña")
        self.new_tab_button.setToolTip(f"Nueva pestaña (máx {MAX_TABS}); nace sin permisos para el agente.")
        self.new_tab_button.setAccessibleName("Nueva pestaña del navegador")
        self.new_tab_button.clicked.connect(lambda: self._new_tab_ui())
        self.state_label = QLabel()
        self.state_label.setObjectName("browserState")
        bar.addWidget(self.back_button)
        bar.addWidget(self.forward_button)
        bar.addWidget(self.reload_button)
        bar.addWidget(self.address, 1)
        bar.addWidget(self.new_tab_button)
        bar.addWidget(self.state_label)
        layout.addLayout(bar)

        controls = QHBoxLayout()
        self.takeover_button = QPushButton("Tomar control")
        self.takeover_button.setToolTip(
            "Takeover ciego de la pestaña activa: tú controlas; el agente no "
            "lee, captura ni actúa en esa pestaña hasta devolver el control. "
            "Las demás pestañas siguen su gate.")
        self.takeover_button.clicked.connect(self._toggle_takeover)
        self.stop_button = QPushButton("Detener")
        self.stop_button.setToolTip("Global: cancela acciones en vuelo en todas las pestañas, revoca todos los permisos y exige reabrir.")
        self.stop_button.clicked.connect(self._toggle_stop)
        self.revoke_button = QPushButton("Revocar permisos")
        self.revoke_button.setToolTip("Revoca todos los permisos de todas las pestañas y conversaciones. No cierra pestañas.")
        self.revoke_button.clicked.connect(self.clear_grants)
        self.grants_label = QLabel("Permisos: ninguno")
        self.grants_label.setWordWrap(True)
        controls.addWidget(self.takeover_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.revoke_button)
        controls.addWidget(self.grants_label, 1)
        layout.addLayout(controls)
        self.notice_label = QLabel("")
        self.notice_label.setWordWrap(True)
        layout.addWidget(self.notice_label)

        self.tabs_widget = QTabWidget(self)
        self.tabs_widget.setTabsClosable(True)
        self.tabs_widget.setMovable(True)
        self.tabs_widget.setAccessibleName("Pestañas del navegador embebido")
        self.tabs_widget.tabCloseRequested.connect(self._close_tab_ui)
        self.tabs_widget.currentChanged.connect(lambda _i: self._refresh_status())
        layout.addWidget(self.tabs_widget, 1)
        self._create_tab(activate=True)
        self._refresh_status()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shutdown)

    def _create_tab(self, activate=True, popup=False):
        if len(self._tabs) >= MAX_TABS:
            self._notice(f"Límite de {MAX_TABS} pestañas; cierra una primero.")
            return None
        tab_id = f"t{self._next_tab}"
        self._next_tab += 1
        view = QWebEngineView(self.tabs_widget)
        page = _Page(self._profile, self, tab_id, view)
        view.setPage(page)
        settings = page.settings()
        for attr, value in (
                (QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True),
                (QWebEngineSettings.WebAttribute.PluginsEnabled, False),
                (QWebEngineSettings.WebAttribute.AllowRunningInsecureContent, False),
                (QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False),
                (QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)):
            settings.setAttribute(attr, value)
        page.featurePermissionRequested.connect(
            lambda url, feature, p=page: self._deny_feature(p, url, feature))
        page.certificateError.connect(lambda error: error.rejectCertificate())
        tab = {"id": tab_id, "view": view, "generation": 1, "takeover": False,
               "waiting": False, "loading": False, "manual_nav": False,
               "agent_until": 0.0, "agent_allowed": set(),
               "popup_pending": popup, "blocked": ""}
        self._tabs[tab_id] = tab
        view.loadStarted.connect(lambda tid=tab_id: self._on_load_started(tid))
        view.loadFinished.connect(lambda ok, tid=tab_id: self._on_load_finished(tid, ok))
        view.urlChanged.connect(lambda _u, tid=tab_id: self._refresh_status())
        view.titleChanged.connect(lambda _t, tid=tab_id: self._refresh_status())
        index = self.tabs_widget.addTab(view, tab_id)
        if activate:
            self.tabs_widget.setCurrentIndex(index)
        self._refresh_status()
        return tab

    def _create_popup_page(self):
        if self._stopped:
            self._notice("Popup denegado: navegador DETENIDO.")
            return None
        tab = self._create_tab(activate=True, popup=True)
        if tab is None:
            return None
        self._notice(f"Popup en pestaña {tab['id']} sin permiso: el agente no la "
                     "lee hasta abrir con aprobación en esa pestaña.")
        return tab["view"].page()

    def _new_tab_ui(self):
        tab = self._create_tab(activate=True)
        if tab is not None:
            self.address.clear()
            self.address.setFocus()

    def _shutdown(self):
        for tab in list(self._tabs.values()):
            try:
                import shiboken6
                view = tab["view"]
                page = view.page()
                view.stop()
                shiboken6.delete(page)
                shiboken6.delete(view)
            except Exception:
                pass
        self._tabs.clear()
        try:
            import shiboken6
            if getattr(self, "_profile", None) is not None:
                shiboken6.delete(self._profile)
                self._profile = None
        except Exception:
            pass

    # -- pestañas ----------------------------------------------------------
    def _active_tab(self):
        widget = self.tabs_widget.currentWidget() if hasattr(self, "tabs_widget") else None
        return next((t for t in self._tabs.values() if t["view"] is widget), None)

    def _tab_control(self, tab):
        if self._stopped:
            return "DETENIDO"
        if tab["waiting"]:
            return "ESPERANDO"
        if any(r.get("tab") == tab["id"] for r in self._pending):
            return "AGENTE"
        return "HUMANO"

    def _remove_tab(self, tab_id, create_if_empty=False):
        tab = self._tabs.pop(tab_id, None)
        if tab is None:
            return False
        for key in [k for k in self._grants if k[1] == tab_id]:
            del self._grants[key]
        for request in list(self._pending):
            if request.get("tab") == tab_id:
                self._complete(request, error=BrowserHostError(
                    "BROWSER_TAB_CLOSED", f"Pestaña {tab_id} cerrada."))
        index = self.tabs_widget.indexOf(tab["view"])
        if index >= 0:
            self.tabs_widget.removeTab(index)
        try:
            tab["view"].stop()
            tab["view"].disconnect()
            tab["view"].deleteLater()
        except Exception:
            pass
        if create_if_empty and not self._tabs:
            self._create_tab(activate=True)
        self._refresh_status()
        return True

    def _close_tab_ui(self, index):
        widget = self.tabs_widget.widget(index)
        tab = next((t for t in self._tabs.values() if t["view"] is widget), None)
        if tab is not None:
            self._notice(f"Pestaña {tab['id']} cerrada; sus permisos quedaron revocados.")
            self._remove_tab(tab["id"], create_if_empty=True)

    # -- estado visible ---------------------------------------------------
    def _notice(self, text):
        if hasattr(self, "notice_label"):
            self.notice_label.setText(text)

    def _refresh_status(self):
        if not self.available or not hasattr(self, "state_label"):
            return
        for tab in list(self._tabs.values()):
            try:
                index = self.tabs_widget.indexOf(tab["view"])
            except RuntimeError:
                continue  # vista ya destruida por Qt (deleteLater)
            if index < 0:
                continue
            control = self._tab_control(tab)
            title = " ".join((tab["view"].title() or "").split())
            url = tab["view"].url().toString()
            label = title or (origin_of(url) or "Nueva pestaña")
            suffix = " (takeover)" if tab["takeover"] and not self._stopped else ""
            text = f"{tab['id']} · {label[:26]} · {control}{suffix}"
            self.tabs_widget.setTabText(index, text)
            grants = sorted({o for (_c, t), origins in self._grants.items()
                             if t == tab["id"] for o in origins})
            self.tabs_widget.setTabToolTip(
                index,
                f"{tab['id']} · {title or 'Sin título'}\n{safe_url(url) or url}\n"
                f"Control: {control}{suffix}\n"
                f"Permisos: {', '.join(grants) or 'ninguno (agente sin acceso)'}")
        active = self._active_tab()
        if active is not None:
            control = self._tab_control(active)
            suffix = " (takeover)" if active["takeover"] and not self._stopped else ""
            self.state_label.setText(f"{active['id']}: {control}{suffix}")
            self.state_label.setStyleSheet(
                _STATE_STYLE[control] + ";padding:4px 10px;border-radius:8px;font-weight:600")
            if not self.address.hasFocus():
                self.address.setText(active["view"].url().toString())
            self.takeover_button.setText(
                "Devolver control" if active["takeover"] else "Tomar control")
        else:
            self.state_label.setText("Sin pestañas")
            self.state_label.setStyleSheet(
                _STATE_STYLE["HUMANO"] + ";padding:4px 10px;border-radius:8px;font-weight:600")
        parts = []
        for tab_id in sorted(self._tabs, key=lambda t: int(t[1:]) if t[1:].isdigit() else 0):
            origins = sorted({o for (_c, t), oo in self._grants.items() if t == tab_id for o in oo})
            if origins:
                parts.append(f"{tab_id}: {', '.join(origins)}")
        self.grants_label.setText("Permisos por pestaña: " + ("; ".join(parts) or "ninguno"))
        self.stop_button.setText("Reabrir" if self._stopped else "Detener")
        self.new_tab_button.setEnabled(len(self._tabs) < MAX_TABS)

    def _on_waiting(self, payload):
        waiting, tab_id = payload if isinstance(payload, tuple) else (payload, "")
        tab = self._tabs.get(tab_id) or self._active_tab()
        if tab is not None and not self._stopped and not tab["takeover"]:
            tab["waiting"] = bool(waiting)
        self._refresh_status()

    def set_waiting(self, waiting, tab=""):
        """Desde el hilo del agente: ESPERANDO en esa pestaña mientras apruebas."""
        self._waiting_changed.emit((bool(waiting), str(tab or "")))

    def _toggle_takeover(self):
        tab = self._active_tab()
        if tab is None:
            return
        tab["takeover"] = not tab["takeover"]
        if tab["takeover"]:
            tab["waiting"] = False
            for request in list(self._pending):
                if request.get("tab") == tab["id"]:
                    self._complete(request, error=BrowserHostError(
                        "BROWSER_TAKEOVER", "Takeover humano en esa pestaña."))
            self._notice(f"Takeover en {tab['id']}: el agente no lee, captura ni actúa ahí.")
        else:
            self._notice(f"Control de {tab['id']} devuelto; el agente puede pedir acciones.")
        self._refresh_status()

    def _toggle_stop(self):
        if self._stopped:
            self._stopped = False
            self._notice("Navegador reabierto; los permisos siguen revocados.")
            self._refresh_status()
            return
        self._stopped = True
        self._grants.clear()
        for tab in self._tabs.values():
            tab["view"].stop()
            tab["waiting"] = False
        for request in list(self._pending):
            self._complete(request, error=BrowserHostError(
                "BROWSER_STOPPED", "Detenido por el operador."))
        self._notice("DETENIDO (global): acciones canceladas y permisos revocados.")
        self._refresh_status()

    def clear_grants(self):
        self._grants.clear()
        self._notice("Permisos revocados en todas las pestañas.")
        self._refresh_status()

    # -- navegación manual (libre) e interceptores ------------------------
    def _manual(self, action):
        tab = self._active_tab()
        if tab is None:
            return
        tab["manual_nav"] = True
        getattr(tab["view"], action)()

    def _go_manual(self):
        tab = self._active_tab()
        if tab is None:
            tab = self._create_tab(activate=True)
            if tab is None:
                return
        text = self.address.text().strip()
        if not text:
            return
        if "://" not in text:
            local = text.startswith(("localhost", "127.0.0.1", "[::1]"))
            text = ("http://" if local else "https://") + text
        if origin_of(text) is None:
            self._notice("URL no permitida: solo http/https (file:// denegado).")
            return
        tab["manual_nav"] = True
        tab["view"].setUrl(QUrl(text))

    def _accept_navigation(self, tab_id, url, is_main_frame):
        tab = self._tabs.get(tab_id)
        if tab is None:
            return False
        scheme = url.scheme().lower()
        if scheme in {"file", "javascript"}:
            self._notice(f"Navegación {scheme}: denegada en {tab_id}.")
            return False
        if not is_main_frame:
            return scheme in {"http", "https", "data", "blob", "about"}
        if scheme in {"about", "data", "blob"}:
            return time.monotonic() >= tab["agent_until"] or tab["manual_nav"] or tab["popup_pending"]
        if scheme not in {"http", "https"}:
            return False
        if tab["popup_pending"]:
            tab["popup_pending"] = False  # primera navegación del popup, sin grant
            return True
        if tab["manual_nav"]:
            tab["manual_nav"] = False
            return True
        if time.monotonic() < tab["agent_until"]:
            origin = origin_of(url.toString())
            if origin not in tab["agent_allowed"]:
                tab["blocked"] = origin or ""
                self._notice(f"Redirect/navegación del agente a {origin} bloqueada "
                             f"en {tab_id}: origen sin permiso en esa pestaña.")
                return False
        return True

    def _deny_download(self, download):
        download.cancel()
        self._notice("Descarga denegada (sin descargas).")

    def _deny_feature(self, page, url, feature):
        page.setFeaturePermission(
            url, feature, QWebEnginePage.PermissionPolicy.PermissionDeniedByUser)
        self._notice("Permiso de sitio denegado (cámara/mic/geo/notificaciones).")

    def _on_load_started(self, tab_id):
        tab = self._tabs.get(tab_id)
        if tab is not None:
            tab["loading"] = True
            tab["generation"] += 1

    def _on_load_finished(self, tab_id, ok):
        tab = self._tabs.get(tab_id)
        if tab is not None:
            tab["loading"] = False
        self._refresh_status()
        for request in list(self._pending):
            if request.get("tab") != tab_id:
                continue
            waiter = request.get("on_load")
            if waiter is not None:
                request["on_load"] = None
                waiter(ok)

    # -- interfaz host para core/browser_gate.py --------------------------
    def state(self, conversation=""):
        tabs = []
        active = self._active_tab() if self.available else None
        for tab in self._tabs.values():
            url = tab["view"].url().toString()
            tabs.append({
                "id": tab["id"], "url": url, "origin": origin_of(url) or "",
                "title": tab["view"].title(), "generation": tab["generation"],
                "control": self._tab_control(tab), "takeover": tab["takeover"],
                "active": active is tab,
                "grants": sorted(self._grants.get((conversation, tab["id"]), set())),
            })
        selected = next((t for t in tabs if t["active"]), {})
        return {"available": self.available, "stopped": self._stopped,
                "takeover": bool(selected.get("takeover")),
                "control": selected.get("control", "HUMANO"),
                "active_tab": selected.get("id", ""), "tabs": tabs,
                "url": selected.get("url", ""), "origin": selected.get("origin", ""),
                "title": selected.get("title", ""),
                "generation": selected.get("generation", 0),
                "grants": selected.get("grants", [])}

    def has_grant(self, conversation, tab, origin):
        return bool(origin) and origin in self._grants.get((conversation, tab), set())

    def add_grant(self, conversation, tab, origin):
        if origin and tab:
            self._grants.setdefault((conversation, tab), set()).add(origin)
            self._agent_request.emit({"op": "refresh"})

    async def open(self, url, conversation, tab="", new=False):
        return await self._call({"op": "open", "url": url, "tab": tab,
                                 "new": bool(new), "conversation": conversation})

    async def snapshot(self, conversation, tab):
        return await self._call({"op": "snapshot", "tab": tab,
                                 "conversation": conversation})

    async def act(self, action, ref, generation, text, conversation, tab):
        return await self._call({"op": "act", "action": action, "ref": ref,
                                 "generation": generation, "text": text,
                                 "tab": tab, "conversation": conversation})

    async def screenshot(self, conversation, tab):
        return await self._call({"op": "screenshot", "tab": tab,
                                 "conversation": conversation})

    async def close_tab(self, conversation, tab):
        return await self._call({"op": "close", "tab": tab,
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
        tab = self._tabs.get(request.get("tab") or "")
        if tab is not None:
            tab["agent_until"] = 0.0
            tab["waiting"] = False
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
        self._refresh_status()

    # -- ejecución en hilo GUI --------------------------------------------
    def _handle_request(self, request):
        if request.get("op") == "refresh":
            self._refresh_status()
            return
        if self._stopped:
            self._complete(request, error=BrowserHostError(
                "BROWSER_STOPPED", "Navegador detenido."))
            return
        op = request["op"]
        conversation = request.get("conversation", "")
        if op == "open" and (request.get("new") or not request.get("tab")):
            tab = self._create_tab(activate=True)
            if tab is None:
                self._complete(request, error=BrowserHostError(
                    "BROWSER_TAB_LIMIT", f"Límite de {MAX_TABS} pestañas."))
                return
            request["tab"] = tab["id"]
        tab = self._tabs.get(request.get("tab") or "")
        if tab is None:
            self._complete(request, error=BrowserHostError(
                "BROWSER_TAB_NOT_FOUND", "La pestaña ya no existe."))
            return
        if tab["takeover"]:
            self._complete(request, error=BrowserHostError(
                "BROWSER_TAKEOVER", "Control humano en esa pestaña."))
            return
        if op == "close":
            tab_id = tab["id"]
            result = {"tab": tab_id, "url": tab["view"].url().toString(),
                      "title": tab["view"].title(), "closed": True}
            self._complete(request, result=result)
            self._remove_tab(tab_id, create_if_empty=False)
            self._notice(f"Pestaña {tab_id} cerrada por el agente; permisos revocados.")
            return
        self._pending.append(request)
        tab["agent_allowed"] = set(self._grants.get((conversation, tab["id"]), set()))
        view = tab["view"]
        self._refresh_status()
        if op == "open":
            origin = origin_of(request["url"])
            if origin:
                tab["agent_allowed"].add(origin)
            tab["agent_until"] = time.monotonic() + 30
            tab_id = tab["id"]
            request["on_load"] = lambda ok: self._complete(
                request,
                result={"tab": tab_id, "url": view.url().toString(),
                        "title": view.title(),
                        "generation": tab["generation"]} if ok else None,
                error=None if ok else BrowserHostError(
                    "BROWSER_LOAD_FAILED",
                    f"La página no cargó ({safe_url(request['url'])}); "
                    "puede ser red, certificado o redirect bloqueado."))
            QTimer.singleShot(25000, lambda: self._timeout(request))
            view.setUrl(QUrl(request["url"]))
        elif op == "snapshot":
            tab["agent_until"] = time.monotonic() + 10
            generation = tab["generation"]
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
                data["tab"] = tab["id"]
                self._complete(request, result=data)
            view.page().runJavaScript(SNAPSHOT_JS, _WORLD, done)
            QTimer.singleShot(10000, lambda: self._timeout(request))
        elif op == "act":
            tab["agent_until"] = time.monotonic() + 20
            tab["blocked"] = ""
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
                QTimer.singleShot(900, lambda: self._finish_act(request, tab))
            view.page().runJavaScript(script, _WORLD, done)
            QTimer.singleShot(20000, lambda: self._timeout(request))
        elif op == "screenshot":
            tab["agent_until"] = time.monotonic() + 20
            QTimer.singleShot(20000, lambda: self._timeout(request))
            self._screenshot(request, tab)

    def _finish_act(self, request, tab):
        if request.get("done"):
            return
        view = tab["view"]
        if tab["loading"]:
            request["on_load"] = lambda ok: self._complete(
                request, result={"tab": tab["id"], "url": view.url().toString()})
            QTimer.singleShot(10000, lambda: self._complete(
                request, result={"tab": tab["id"], "url": view.url().toString()}))
        else:
            self._complete(request, result={"tab": tab["id"], "url": view.url().toString(),
                                            "blocked": tab.get("blocked", "")})

    def _screenshot(self, request, tab):
        view = tab["view"]
        previous = self.tabs_widget.currentIndex()
        index = self.tabs_widget.indexOf(view)
        switched = index >= 0 and index != previous
        if switched:
            self.tabs_widget.setCurrentIndex(index)
        # A page paints only where it is shown. The approval card lives in the conversation, so
        # this panel is usually behind it: the page paints in a window that never appears.
        stage = None
        if index >= 0 and not view.isVisible():
            label = self.tabs_widget.tabText(index)
            stage = QWidget()
            stage.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            stage.resize(1280, 800)
            box = QVBoxLayout(stage)
            box.setContentsMargins(0, 0, 0, 0)
            self.tabs_widget.removeTab(index)
            box.addWidget(view)
            view.show()
            stage.show()

        def restore_selection():
            nonlocal stage
            if stage is not None and tab["id"] not in self._tabs:
                stage.deleteLater()     # closed while it was being painted
                stage = None
            elif stage is not None:
                stage.layout().removeWidget(view)
                self.tabs_widget.insertTab(min(index, self.tabs_widget.count()), view, label)
                stage.hide()
                stage.deleteLater()
                stage = None
                self.tabs_widget.setCurrentIndex(previous)
            elif switched and 0 <= previous < self.tabs_widget.count():
                self.tabs_widget.setCurrentIndex(previous)

        def fail(code, message):
            try:
                view.page().runJavaScript(UNMASK_SENSITIVE_JS, _WORLD, lambda _r: None)
            except Exception:
                pass
            restore_selection()
            self._complete(request, error=BrowserHostError(code, message))

        def masked(raw):
            try:
                data = json.loads(raw) if isinstance(raw, str) else {}
            except ValueError:
                data = {}
            if not data.get("ok"):
                fail("BROWSER_MASK_FAILED",
                     "No se pudieron enmascarar los campos sensibles; captura denegada.")
                return
            count = int(data.get("masked") or 0)

            def grab():
                if tab["id"] not in self._tabs:
                    restore_selection()
                    return
                if request.get("done"):
                    view.page().runJavaScript(UNMASK_SENSITIVE_JS, _WORLD, lambda _r: None)
                    restore_selection()
                    return
                pixmap = view.grab()
                if pixmap.isNull() or pixmap.width() <= 0:
                    fail("BROWSER_SCREENSHOT_FAILED", "La vista no produjo imagen.")
                    return
                if pixmap.width() > SCREENSHOT_MAX_WIDTH:
                    pixmap = pixmap.scaledToWidth(
                        SCREENSHOT_MAX_WIDTH, Qt.TransformationMode.SmoothTransformation)
                png = b""
                for _ in range(5):
                    buffer = QBuffer()
                    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                    pixmap.save(buffer, "PNG")
                    png = bytes(buffer.data())
                    buffer.close()
                    if len(png) <= SCREENSHOT_MAX_BYTES:
                        break
                    pixmap = pixmap.scaled(
                        max(1, int(pixmap.width() * 0.75)),
                        max(1, int(pixmap.height() * 0.75)),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
                width, height = pixmap.width(), pixmap.height()

                finished = []
                def unmasked(_raw):
                    if finished:
                        return
                    finished.append(True)
                    restore_selection()
                    if len(png) > SCREENSHOT_MAX_BYTES:
                        self._complete(request, error=BrowserHostError(
                            "BROWSER_SCREENSHOT_TOO_LARGE",
                            "La captura supera el tope de bytes tras reducirla."))
                        return
                    self._complete(request, result={
                        "tab": tab["id"], "url": view.url().toString(),
                        "title": view.title(), "png": png, "width": width,
                        "height": height, "masked": count})
                view.page().runJavaScript(UNMASK_SENSITIVE_JS, _WORLD, unmasked)
                QTimer.singleShot(3000, lambda: unmasked(None))
            QTimer.singleShot(150, grab)
        # Pase lo que pase, la página vuelve a su pestaña.
        QTimer.singleShot(19000, lambda: restore_selection() if stage is not None else None)
        # Espera breve a pintar si hubo cambio de pestaña.
        QTimer.singleShot(700 if stage else 350 if switched else 0, lambda: view.page().runJavaScript(
            MASK_SENSITIVE_JS, _WORLD, masked))

    def _timeout(self, request):
        if not request.get("done"):
            self._complete(request, error=BrowserHostError(
                "BROWSER_TIMEOUT", "El navegador no respondió a tiempo."))
