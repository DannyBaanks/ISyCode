"""Panel Navegador: pestañas WebEngine efímeras compartidas humano/agente.

Sesión off-the-record (sin cookies persistentes ni caché en disco): nunca el
perfil personal. Grants por (conversación, pestaña, origen) en
core/browser_gate.py; este panel es el host gráfico. «Dar permisos» activa
AGENTE LIBRE solo en la pestaña activa y la conversación actual, visible y
con expiración; Revocar/Detener/takeover/cerrar lo apagan. El snapshot lee
cada iframe (same y cross-origin) con QWebEngineFrame y refs fKeN; el ratón
de Qt entra por coordenadas sumando el offset del iframe. Takeover ciego por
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
from threading import RLock
from collections import deque

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, Qt, QTimer, QUrl, Signal
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)

from core import browser_actions
from core.browser_receipts import append_receipt
from core.browser_snapshot import (MASK_SENSITIVE_JS, MAX_TABS,
                                   SCREENSHOT_MAX_BYTES, SCREENSHOT_MAX_WIDTH,
                                   SNAPSHOT_JS, UNMASK_SENSITIVE_JS,
                                   BrowserHostError, act_js, frame_of_ref,
                                   local_ref, origin_of, safe_url)

try:
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile,
                                         QWebEngineSettings)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    WEBENGINE_AVAILABLE = True
    WEBENGINE_ERROR = ""
except Exception as exc:  # degradación elegante: panel placeholder, sin raíz
    WEBENGINE_AVAILABLE = False
    WEBENGINE_ERROR = f"{type(exc).__name__}: {exc}"

from ..browser_driver import BrowserDriver
from ..motion import motion

_WORLD = 1  # ApplicationWorld: mundo aislado, comparte DOM, no el JS de la página
_STATE_STYLE = {
    "HUMANO": "background:#14532d;color:#dcfce7",
    "AGENTE": "background:#4c1d95;color:#ede9fe",
    "ESPERANDO": "background:#713f12;color:#fef9c3",
    "DETENIDO": "background:#7f1d1d;color:#fee2e2",
    "AGENTE LIBRE": "background:#9a3412;color:#ffedd5",
}
#: AGENTE LIBRE expira solo; renovar es volver a tocar «Dar permisos».
FREE_TTL_SECONDS = 1800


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
    #: Lo que hace el agente, en palabras: abre el panel derecho y se lee en su encabezado.
    agent_activity = Signal(str)

    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.available = WEBENGINE_AVAILABLE
        self.console_buffer = deque(maxlen=50)
        # (conversación, pestaña) -> orígenes concedidos
        self.agent_snapshots = {}   # conversation -> tab -> last read; see core/browser_gate.py
        self.grant_epoch = 0
        self._grant_lock = RLock()
        self._grants: dict[tuple[str, str], set[str]] = {}
        # (conversación, pestaña) -> vencimiento monotónico de AGENTE LIBRE
        self._free: dict[tuple[str, str], float] = {}
        self.session_provider = None  # MainWindow: conversación actual
        self._last_conversation: dict[str, str] = {}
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
        self.reload_button = QPushButton("↻")
        self.reload_button.setAccessibleName("Recargar la pestaña activa")
        for small, tip in ((self.back_button, "Atrás"), (self.forward_button, "Adelante"), (self.reload_button, "Recargar")):
            small.setObjectName("browserSmall")
            small.setToolTip(tip)
        self.back_button.clicked.connect(lambda: self._manual("back"))
        self.forward_button.clicked.connect(lambda: self._manual("forward"))
        self.reload_button.clicked.connect(lambda: self._manual("reload"))
        self.address = QLineEdit()
        self.address.setAccessibleName("Dirección de la pestaña activa")
        self.address.setPlaceholderText("Escribe una dirección")
        self.address.setToolTip("Tú navegas libre; el agente necesita tu permiso por pestaña y sitio")
        self.address.returnPressed.connect(self._go_manual)
        self.new_tab_button = QPushButton("+")
        self.new_tab_button.setObjectName("browserSmall")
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
        self.free_button = QPushButton("Dar permisos")
        self.free_button.setCheckable(True)
        self.free_button.setAccessibleName("Dar permisos al agente en la pestaña activa")
        self.free_button.setToolTip(
            "AGENTE LIBRE en la pestaña activa y esta conversación (30 min): "
            "el agente usa el navegador sin tarjeta por acción, con ratón y "
            "orígenes nuevos registrados en recibos. Passwords, descargas y "
            "cámara/mic/geo siguen denegados. Revocar, Detener, Tomar "
            "control o cerrar la pestaña lo apagan al instante.")
        self.free_button.clicked.connect(self._toggle_free)
        self.grants_label = QLabel("Permisos: ninguno")
        self.grants_label.setWordWrap(True)
        controls.addWidget(self.takeover_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.revoke_button)
        controls.addStretch(1)
        layout.addLayout(controls)
        status = QHBoxLayout()      # its own row: beside the chat the buttons need the whole width
        status.addWidget(self.state_label)
        status.addWidget(self.free_button)      # junto al estado: arriba no caben cuatro botones en 1366
        status.addWidget(self.grants_label, 1)
        layout.addLayout(status)
        self.notice_label = QLabel("")
        self.notice_label.setWordWrap(True)
        self.notice_label.hide()
        layout.addWidget(self.notice_label)

        self.tabs_widget = QTabWidget(self)
        self.tabs_widget.setTabsClosable(True)
        self.tabs_widget.setMovable(True)
        self.tabs_widget.setAccessibleName("Pestañas del navegador embebido")
        self.tabs_widget.tabCloseRequested.connect(self._close_tab_ui)
        self.tabs_widget.currentChanged.connect(lambda _i: self._refresh_status())
        layout.addWidget(self.tabs_widget, 1)
        self._create_tab(activate=True)
        self._free_timer = QTimer(self)  # cuenta atrás y expiración visibles
        self._free_timer.timeout.connect(self._refresh_status)
        self._free_timer.start(30000)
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
        driver = BrowserDriver(view, animated=lambda: motion().level == "full")
        tab = {"id": tab_id, "view": view, "driver": driver, "generation": 1, "takeover": False,
               "waiting": False, "loading": False, "manual_nav": False,
               "agent_until": 0.0, "agent_allowed": set(), "free_active": False,
               "frame_maps": {},
               "popup_pending": popup, "blocked": ""}
        self._tabs[tab_id] = tab
        view.loadStarted.connect(lambda tid=tab_id: self._on_load_started(tid))
        view.page().loadingChanged.connect(lambda info, tid=tab_id: self._on_loading(tid, info))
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
        if not tab["takeover"] and any(self.has_free(conv, tab["id"])
                                       for conv, tid in list(self._free) if tid == tab["id"]):
            return "AGENTE LIBRE"
        if any(r.get("tab") == tab["id"] for r in self._pending):
            return "AGENTE"
        return "HUMANO"

    # -- AGENTE LIBRE («Dar permisos») --------------------------------------
    def _current_conversation(self, tab_id=""):
        if self.session_provider is not None:
            try:
                value = self.session_provider()
            except Exception:
                value = None
            return str(value) if value else None
        return self._last_conversation.get(tab_id, "sesion")

    def has_free(self, conversation, tab):
        expiry = self._free.get((str(conversation or "sesion"), str(tab)))
        if expiry is None:
            return False
        if time.monotonic() >= expiry or self._stopped:
            self._free.pop((str(conversation or "sesion"), str(tab)), None)
            return False
        current = self._tabs.get(str(tab))
        return current is not None and not current["takeover"]

    def free_remaining(self, conversation, tab):
        expiry = self._free.get((str(conversation or "sesion"), str(tab)), 0)
        return max(0, int(expiry - time.monotonic())) if self.has_free(conversation, tab) else 0

    def _clear_free(self, tab_id=None):
        for key in [k for k in self._free if tab_id is None or k[1] == tab_id]:
            del self._free[key]

    def _toggle_free(self, checked):
        tab = self._active_tab()
        if tab is None:
            self.free_button.setChecked(False)
            return
        if not checked:
            self._clear_free(tab["id"])  # apagar es total en esa pestaña
            self._notice(f"AGENTE LIBRE apagado en {tab['id']}: vuelve la tarjeta por acción.")
            self._receipt_toggle("quitar_permisos", tab)
            self._refresh_status()
            return
        conversation = self._current_conversation(tab["id"])
        if conversation is None:
            self.free_button.setChecked(False)
            self._notice("Dar permisos necesita una conversación abierta: "
                         "manda un mensaje primero y vuelve a tocarlo.")
            return
        if self._stopped or tab["takeover"]:
            self.free_button.setChecked(False)
            self._notice("No se puede dar permisos con el navegador detenido o en takeover.")
            return
        self._free[(conversation, tab["id"])] = time.monotonic() + FREE_TTL_SECONDS
        origin = origin_of(tab["view"].url().toString())
        if origin:
            self._grants.setdefault((conversation, tab["id"]), set()).add(origin)
        self._notice(f"AGENTE LIBRE en {tab['id']} para esta conversación "
                     f"({FREE_TTL_SECONDS // 60} min): sin tarjeta por acción, "
                     "con ratón; cada acción deja recibo. Passwords, descargas "
                     "y cámara/mic/geo siguen denegados. Revocar lo corta ya.")
        self._receipt_toggle("dar_permisos", tab)
        self._refresh_status()

    def _receipt_toggle(self, action, tab):
        workspace = getattr(self.controller, "working_dir", None)
        if workspace is None:
            return
        try:
            append_receipt(workspace, action=action, tab=tab["id"],
                           origin=origin_of(tab["view"].url().toString()) or "",
                           approval="operador", result="ok",
                           detail="AGENTE LIBRE " + ("activado" if action == "dar_permisos" else "apagado"))
        except OSError:
            pass

    def _remove_tab(self, tab_id, create_if_empty=False):
        tab = self._tabs.pop(tab_id, None)
        if tab is None:
            return False
        for key in [k for k in self._grants if k[1] == tab_id]:
            del self._grants[key]
        self._clear_free(tab_id)
        self._last_conversation.pop(tab_id, None)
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
            self.notice_label.setVisible(bool(text))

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
            conversation = self._current_conversation(active["id"])
            mine = bool(conversation) and self.has_free(conversation, active["id"])
            self.free_button.setChecked(mine or control == "AGENTE LIBRE")
            self.free_button.setEnabled(not self._stopped and not active["takeover"])
            self.free_button.setStyleSheet(
                "background:#9a3412;color:#ffedd5;font-weight:700" if control == "AGENTE LIBRE" else "")
        else:
            self.state_label.setText("Sin pestañas")
            self.state_label.setStyleSheet(
                _STATE_STYLE["HUMANO"] + ";padding:4px 10px;border-radius:8px;font-weight:600")
        parts = []
        for tab_id in sorted(self._tabs, key=lambda t: int(t[1:]) if t[1:].isdigit() else 0):
            origins = sorted({o for (_c, t), oo in self._grants.items() if t == tab_id for o in oo})
            if origins:
                parts.append(f"{tab_id}: {', '.join(origins)}")
        free_parts = []
        for (conversation, tab_id) in sorted(list(self._free)):
            if self.has_free(conversation, tab_id):
                mine = conversation == self._current_conversation(tab_id)
                free_parts.append(f"AGENTE LIBRE en {tab_id} "
                                  f"({max(1, self.free_remaining(conversation, tab_id) // 60)} min, "
                                  + ("esta conversación)" if mine else "otra conversación)"))
        label = "Permisos por pestaña: " + ("; ".join(parts) or "ninguno")
        if free_parts:
            label += " · " + "; ".join(free_parts)
        self.grants_label.setText(label)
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
            self._clear_free(tab["id"])  # takeover apaga AGENTE LIBRE ya
            tab["driver"].hide()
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
        self._invalidate_grants()
        for tab in self._tabs.values():
            tab["view"].stop()
            tab["driver"].hide()
            tab["waiting"] = False
        for request in list(self._pending):
            self._complete(request, error=BrowserHostError(
                "BROWSER_STOPPED", "Detenido por el operador."))
        self._notice("DETENIDO (global): acciones canceladas y permisos revocados.")
        self._refresh_status()

    def _invalidate_grants(self):
        with self._grant_lock:
            self.grant_epoch += 1
            self._grants.clear()
            self._clear_free()

    def clear_grants(self):
        self._invalidate_grants()
        for request in list(self._pending):
            self._complete(request, error=BrowserHostError(
                "BROWSER_REVOKED", "Permisos revocados durante la acción."))
        self._notice("Permisos revocados en todas las pestañas; AGENTE LIBRE apagado.")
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
            if tab.get("free_active"):
                # Origen nuevo dentro del alcance libre de esta pestaña:
                # el gate lo concede y lo registra en el recibo al volver.
                return True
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
            tab["http"] = 0
            tab["generation"] += 1

    def _on_loading(self, tab_id, info):
        tab = self._tabs.get(tab_id)
        if tab is not None and info.errorDomain() == info.ErrorDomain.HttpStatusCodeDomain:
            tab["http"] = info.errorCode()      # 404 y parecidos: hay página, y el agente la puede leer

    def _on_load_finished(self, tab_id, ok):
        if not ok:      # el código del sitio puede llegar justo después
            QTimer.singleShot(0, lambda: self._loaded(tab_id, bool((self._tabs.get(tab_id) or {}).get("http"))))
        else:
            self._loaded(tab_id, True)

    def _loaded(self, tab_id, ok):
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
                "free": self.has_free(conversation, tab["id"]),
                "free_seconds": self.free_remaining(conversation, tab["id"]),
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

    def grant_if_current(self, epoch, conversation, tab, origin, free):
        with self._grant_lock:
            target = self._tabs.get(tab)
            if (epoch != self.grant_epoch or not target or self._stopped
                    or target["takeover"] or (free and not self.has_free(conversation, tab))):
                return False
            self.add_grant(conversation, tab, origin)
            return True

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

    async def act(self, action, ref, generation, text, conversation, tab, extra=None):
        return await self._call({"op": "act", "action": action, "ref": ref,
                                 "generation": generation, "text": text, "extra": extra or {},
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
        request["epoch"] = self.grant_epoch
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
            tab["free_active"] = False
            tab["waiting"] = False
            if error is not None:
                driver = tab["driver"]
                if driver._held != Qt.MouseButton.NoButton:
                    driver.release(driver.pointer.at)   # nunca dejar el botón apretado
                driver._arrived = None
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
        if request.get("epoch", self.grant_epoch) != self.grant_epoch:
            self._complete(request, error=BrowserHostError("BROWSER_REVOKED", "Permisos revocados."))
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
        self._last_conversation[tab["id"]] = conversation
        tab["free_active"] = self.has_free(conversation, tab["id"])
        self._pending.append(request)
        index = self.tabs_widget.indexOf(tab["view"])
        if index >= 0:
            self.tabs_widget.setCurrentIndex(index)     # la persona ve la pestaña que se está usando
        self.agent_activity.emit(self._describe(request, tab))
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
                        "title": view.title(), "http": tab.get("http") or 0,
                        "generation": tab["generation"]} if ok else None,
                error=None if ok else BrowserHostError(
                    "BROWSER_LOAD_FAILED",
                    f"La página no cargó ({safe_url(request['url'])}); "
                    "puede ser red, certificado o redirect bloqueado."))
            QTimer.singleShot(25000, lambda: self._timeout(request))
            view.setUrl(QUrl(request["url"]))
        elif op == "snapshot":
            self._snapshot(request, tab, conversation)
        elif op == "act":
            tab["agent_until"] = time.monotonic() + 24
            tab["blocked"] = ""
            QTimer.singleShot(27000, lambda: self._timeout(request))
            self._act(request, tab)
        elif op == "screenshot":
            tab["agent_until"] = time.monotonic() + 20
            QTimer.singleShot(20000, lambda: self._timeout(request))
            self._screenshot(request, tab)

    # -- acciones con ratón y teclado ---------------------------------------
    _DOING = {"click": "Clic en", "dblclick": "Doble clic en", "type": "Escribe en", "keys": "Pulsa", "select": "Elige en",
              "drag": "Arrastra", "hover": "Apunta a", "scroll": "Desplaza la página", "wait": "Espera",
              "back": "Vuelve atrás", "forward": "Va adelante"}

    def _describe(self, request, tab):
        op = request["op"]
        if op == "open":
            return f"Abre {origin_of(request['url']) or 'una página'}"
        if op != "act":
            return {"snapshot": "Lee la página", "screenshot": "Toma una captura"}.get(op, "Usa el navegador")
        action = request["action"]
        words = self._DOING.get(action, "Usa la página")
        if action == "keys":
            return f"{words} {request.get('text', '')}"[:80]
        seen = (self.agent_snapshots.get(request.get("conversation") or "sesion", {}).get(tab["id"]) or {}).get("elements") or {}
        element = seen.get(request.get("ref") or "") or {}
        name = " ".join(str(element.get("name") or element.get("role") or "").split())[:40]
        return f"{words} «{name}»" if name and request.get("ref") else words

    # -- iframes: arbol, offsets y JS por marco -----------------------------
    def _frame_tree(self, tab):
        """Marcos en orden DFS: principal (clave '') e iframes f1, f2..."""
        nodes, counter = [], [0]
        def walk(frame, path, parent_key):
            if path:
                counter[0] += 1
                key = f"f{counter[0]}"
            else:
                key = ""
            try:
                size = frame.size()
                node = {"key": key, "frame": frame, "path": path,
                        "parent": parent_key, "url": frame.url().toString(),
                        "name": frame.name(), "html_name": frame.htmlName(),
                        "size": (size.width(), size.height()), "offset": None}
                children = frame.children() if frame.isValid() else []
            except RuntimeError:
                return
            nodes.append(node)
            for index, child in enumerate(children):
                walk(child, path + (index,), key)
        walk(tab["view"].page().mainFrame(), (), "")
        return nodes

    def _match_offsets(self, tree, rects_by_key):
        """Offset de cada marco en el viewport principal (o None si no se ubica)."""
        offsets = {"": (0.0, 0.0)}
        children = {}
        for node in tree:
            if node["key"]:
                children.setdefault(node["parent"], []).append(node)
        for node in tree:
            kids = children.get(node["key"], [])
            rects = rects_by_key.get(node["key"]) or []
            matched = {}
            if len(rects) == len(kids):
                matched = {kid["key"]: rect for kid, rect in zip(kids, rects)}
            else:
                used = set()
                for kid in kids:
                    best, best_score = None, 0
                    for i, rect in enumerate(rects):
                        if i in used:
                            continue
                        score = (4 if rect.get("src") and rect["src"] == kid["url"] else 0) + \
                            (2 if rect.get("name") and rect["name"] in {kid["name"], kid["html_name"]} else 0) + \
                            (2 if abs(rect.get("w", 0) - kid["size"][0]) < 3
                             and abs(rect.get("h", 0) - kid["size"][1]) < 3 else 0) + \
                            (1 if rect.get("visible") else 0)
                        if score > best_score:
                            best, best_score = i, score
                    if best is not None:
                        used.add(best)
                        matched[kid["key"]] = rects[best]
            for kid in kids:
                rect = matched.get(kid["key"])
                parent = offsets.get(node["key"])
                offsets[kid["key"]] = ((parent[0] + rect["x"], parent[1] + rect["y"])
                                       if rect is not None and parent is not None else None)
        for node in tree:
            node["offset"] = offsets.get(node["key"])
        return offsets

    def _refresh_offsets(self, request, tab, conversation, then):
        """Reubica los iframes ahora (la pagina pudo desplazarlos) y sigue."""
        tree = self._frame_tree(tab)
        rects_by_key, remaining = {}, [len(tree)]
        def one(key, raw):
            try:
                data = json.loads(raw) if isinstance(raw, str) else {}
            except ValueError:
                data = {}
            rects_by_key[key] = data.get("frames") or []
            remaining[0] -= 1
            if remaining[0] or request.get("done"):
                return
            offsets = self._match_offsets(tree, rects_by_key)
            known = tab["frame_maps"].get(conversation) or {}
            for node in tree:
                if node["key"] in known:
                    known[node["key"]]["offset"] = offsets.get(node["key"])
            then(offsets)
        for node in tree:
            node["frame"].runJavaScript(browser_actions.FRAME_RECTS_JS, _WORLD,
                                         lambda raw, k=node["key"]: one(k, raw))

    def _frame_node(self, tab, key, conversation):
        """Nodo del marco de un ref, verificado contra el ultimo snapshot."""
        tree = self._frame_tree(tab)
        node = next((n for n in tree if n["key"] == key), None)
        if node is None or not key:
            return node
        known = (tab["frame_maps"].get(conversation) or {}).get(key)
        if known is None or known.get("path") != node["path"] or \
                known.get("url") != safe_url(node["url"]):
            return None  # el iframe navego o cambio: refs viejos, leer de nuevo
        return node

    def _snapshot(self, request, tab, conversation):
        """Snapshot de TODOS los marcos: refs eN y fKeN con su origen."""
        tab["agent_until"] = time.monotonic() + 10
        generation = tab["generation"]
        tree = self._frame_tree(tab)
        snaps, rects_by_key, remaining = {}, {}, [2 * len(tree)]
        def finish():
            main = snaps.get("")
            if not main:
                self._complete(request, error=BrowserHostError(
                    "BROWSER_SNAPSHOT_FAILED",
                    "Snapshot vacio; la pagina pudo navegar. Lee de nuevo."))
                return
            offsets = self._match_offsets(tree, rects_by_key)
            tab["frame_maps"][conversation] = {
                node["key"]: {"path": node["path"], "url": safe_url(node["url"]),
                               "origin": origin_of(node["url"]) or "",
                               "offset": offsets.get(node["key"]),
                               "size": node["size"], "parent": node["parent"]}
                for node in tree}
            per_frame, unread = [], 0
            for node in tree:
                data = snaps.get(node["key"])
                if not data:
                    if node["key"]:
                        unread += 1
                    continue
                items = []
                for item in data.get("elements") or []:
                    if not isinstance(item, dict):
                        continue
                    item = dict(item)
                    if node["key"]:
                        item["ref"] = node["key"] + str(item.get("ref") or "")
                        item["frame"] = node["key"]
                        item["frame_origin"] = origin_of(node["url"]) or ""
                    items.append(item)
                per_frame.append((node, data, items))
            # Cupo total 300: el iframe que es la app (barra de pestanas de
            # ChatGPT) no queda fuera porque el marco de fuera llene el cupo.
            caps = {node["key"]: (120 if node["key"] == "" and len(tree) > 1
                                   else max(40, 180 // max(1, len(tree) - 1)) if node["key"] else 300)
                    for node, _d, _i in per_frame}
            spare = 300 - sum(min(caps[n["key"]], len(i)) for n, _d, i in per_frame)
            for node, _d, items in per_frame:
                extra = min(spare, max(0, len(items) - caps[node["key"]]))
                caps[node["key"]] += extra
                spare -= extra
            elements, detail, texts = [], [], []
            for node, data, items in per_frame:
                taken = items[:caps[node["key"]]]
                elements.extend(taken)
                if node["key"]:
                    detail.append({"frame": node["key"],
                                   "origin": origin_of(node["url"]) or "",
                                   "url": safe_url(node["url"]),
                                   "elements": len(taken),
                                   "offset": offsets.get(node["key"])})
                    if data.get("text"):
                        texts.append(f"[iframe {node['key']} {origin_of(node['url']) or ''}] "
                                     + str(data["text"])[:1600])
            main_text = str(main.get("text") or "")
            text = (main_text[:1200] if texts else main_text)
            if texts:
                text = (text + " " + " ".join(texts)).strip()
            merged = {"url": main.get("url", ""), "title": main.get("title", ""),
                      "elements": elements, "text": text,
                      "frames": max(0, len(tree) - 1), "frames_unread": unread,
                      "frames_detail": detail, "scroll": main.get("scroll") or {},
                      "generation": generation, "tab": tab["id"]}
            self._complete(request, result=merged)
        def one(store, key, raw):
            try:
                data = json.loads(raw) if isinstance(raw, str) else {}
            except ValueError:
                data = {}
            store[key] = data.get("frames") or [] if store is rects_by_key else data
            remaining[0] -= 1
            if not remaining[0] and not request.get("done"):
                finish()
        for node in tree:
            node["frame"].runJavaScript(SNAPSHOT_JS, _WORLD,
                                         lambda raw, k=node["key"]: one(snaps, k, raw))
            node["frame"].runJavaScript(browser_actions.FRAME_RECTS_JS, _WORLD,
                                         lambda raw, k=node["key"]: one(rects_by_key, k, raw))
        QTimer.singleShot(10000, lambda: self._timeout(request))

    def _run(self, request, tab, script, then, frame_key="", verify=True):
        """Un guion en el marco del ref; sigue solo si sigue vivo y salio bien."""
        def back(raw):
            if request.get("done") or tab["id"] not in self._tabs:
                return
            try:
                data = json.loads(raw) if isinstance(raw, str) else {}
            except ValueError:
                data = {}
            if data.get("ok"):
                then(data)
            else:
                self._fail(request, data)
        node = (self._frame_node(tab, frame_key, request.get("conversation", ""))
                if verify else next((n for n in self._frame_tree(tab)
                                     if n["key"] == frame_key), None))
        if node is None:
            self._fail(request, {"error": "frame_gone"})
            return
        node["frame"].runJavaScript(script, _WORLD, back)

    def _fail(self, request, data):
        self._complete(request, error=BrowserHostError(*browser_actions.explain(data)))

    def _act(self, request, tab):
        view, driver = tab["view"], tab["driver"]
        action, ref, text, extra = request["action"], request.get("ref") or "", request.get("text") or "", request.get("extra") or {}
        conversation = request.get("conversation", "")
        frame_key, local = frame_of_ref(ref), local_ref(ref)
        alive = lambda: not request.get("done") and tab["id"] in self._tabs and not tab["takeover"]
        finish = lambda **more: QTimer.singleShot(more.pop("after", 700), lambda: self._finish_act(request, tab, more))
        label = self._describe(request, tab)
        zoom = view.zoomFactor()

        def with_offset(data, offsets, key):
            offset = offsets.get(key)
            if key and offset is None:
                return None
            offset = offset or (0.0, 0.0)
            return QPointF((data["x"] + offset[0]) * zoom, (data["y"] + offset[1]) * zoom)

        def reach(target, then):
            """Trae el elemento (en su marco), lleva el puntero sumando el
            offset del iframe y vuelve a mirar: si se movio o lo taparon, no toca."""
            key, loc = frame_of_ref(target), local_ref(target)
            def arrived(first):
                def travel(offsets):
                    point = with_offset(first, offsets, key)
                    if point is None:
                        self._fail(request, {"error": "frame_offset"})
                        return
                    def again(now):
                        def done(offsets2):
                            point2 = with_offset(now, offsets2, key)
                            if point2 is None:
                                self._fail(request, {"error": "frame_offset"})
                            elif alive():
                                then(point2, now)
                        self._refresh_offsets(request, tab, conversation, done)
                    driver.travel(point, label, lambda: alive() and self._run(
                        request, tab, browser_actions.locate_js(loc, scroll=False), again, key))
                self._refresh_offsets(request, tab, conversation, travel)
            self._run(request, tab, browser_actions.locate_js(loc), arrived, key)

        if action in {"back", "forward"}:
            getattr(view, action)()
            finish()
        elif action == "wait":
            until = time.monotonic() + float(extra.get("seconds") or 2)
            def look():
                if not alive():
                    return
                tab["agent_until"] = time.monotonic() + 3
                if not text:
                    (finish(after=0) if time.monotonic() >= until else QTimer.singleShot(200, look))
                    return
                tree = self._frame_tree(tab)  # el texto puede estar en un iframe
                found, remaining = [False], [len(tree)]
                def seen(raw):
                    try:
                        data = json.loads(raw) if isinstance(raw, str) else {}
                    except ValueError:
                        data = {}
                    found[0] = found[0] or bool(data.get("found"))
                    remaining[0] -= 1
                    if remaining[0] or not alive():
                        return
                    if found[0] or time.monotonic() >= until:
                        finish(after=0, found=found[0])
                    else:
                        QTimer.singleShot(300, look)
                for node in tree:
                    node["frame"].runJavaScript(browser_actions.wait_js(text), _WORLD, seen)
            look()
        elif action == "select":
            def choose(*_):
                self._run(request, tab, browser_actions.select_js(local, text),
                          lambda d: finish(chosen=d["chosen"]), frame_key)
            reach(ref, choose) if view.isVisible() else choose()
        elif action == "scroll" and ref:
            def located(data):
                def travel(offsets):
                    point = with_offset(data, offsets, frame_key)
                    if point is None:
                        self._fail(request, {"error": "frame_offset"})
                    elif view.isVisible():
                        driver.travel(point, label, lambda: finish(after=150))
                    else:
                        finish(after=150)
                self._refresh_offsets(request, tab, conversation, travel)
            self._run(request, tab, browser_actions.locate_js(local), located, frame_key)
        elif not view.isVisible():
            # Panel cerrado: click y escribir por JS en el marco del ref.
            if action in {"click", "type"}:
                self._run(request, tab, act_js(action, local, text),
                          lambda _d: finish(after=900), frame_key)
            else:
                self._fail(request, {"error": "panel_hidden"})
        elif action == "scroll":
            # Sin ref: desplaza el marco que haya bajo el centro (si la app
            # vive en un iframe, la rueda y la medicion van a ese iframe).
            center = (view.width() / zoom / 2, view.height() / zoom / 2)
            known = tab["frame_maps"].get(conversation) or {}
            scroll_key, best_area = "", None
            for key, info in known.items():
                offset, size = info.get("offset"), info.get("size") or (0, 0)
                if key and offset and offset[0] <= center[0] < offset[0] + size[0] \
                        and offset[1] <= center[1] < offset[1] + size[1]:
                    area = size[0] * size[1]
                    if best_area is None or area < best_area:
                        scroll_key, best_area = key, area
            def measured(d):
                where = extra.get("where")
                pixels = {"inicio": -d["y"], "fin": d["max"] - d["y"]}.get(
                    where, d["h"] * 0.85 * float(extra.get("pages") or 1) * (-1 if where == "arriba" else 1))
                driver.say(label)
                driver.wheel(pixels * zoom, at=QPointF(view.width() / 2, view.height() / 2))
                def settled(before, tries=0):
                    def now(n):
                        if n["y"] != before and tries < 12:
                            QTimer.singleShot(200, lambda: alive() and settled(n["y"], tries + 1))
                        elif where in {"inicio", "fin"} and abs(n["y"] - (0 if where == "inicio" else n["max"])) > 40:
                            self._run(request, tab, browser_actions.jump_js(where == "fin"),
                                      done, scroll_key, verify=False)
                        else:
                            done(n)
                    self._run(request, tab, browser_actions.SCROLL_STATE_JS, now,
                              scroll_key, verify=False)
                done = lambda n: finish(after=0, scroll=f"{n['y']} de {n['max']} px")
                QTimer.singleShot(400, lambda: alive() and settled(-1))
            self._run(request, tab, browser_actions.SCROLL_STATE_JS, measured,
                      scroll_key, verify=False)
        elif action == "hover":
            reach(ref, lambda _point, _d: finish())
        elif action in {"click", "dblclick"}:
            reach(ref, lambda point, _d: (driver.click(point, double=action == "dblclick"), finish()))
        elif action == "type":
            def focused(data):
                clean = text if data.get("multiline") else " ".join(text.splitlines())
                driver.type(clean, lambda: self._run(
                    request, tab, browser_actions.value_js(local),
                    lambda d: finish(after=250, value_ok=bool(d.get("gone")) or clean.strip() in str(d.get("value") or "")),
                    frame_key), alive)
            reach(ref, lambda point, _d: (driver.click(point), QTimer.singleShot(60, lambda: alive() and self._run(
                request, tab, browser_actions.focus_js(local), focused, frame_key))))
        elif action == "keys":
            keys = browser_actions.parse_keys(text) or []
            def press(active=None):
                names = {name for name, _mods in keys}
                if (active or {}).get("password") and names - {"Key_Tab", "Key_Escape", "Key_Return"}:
                    self._fail(request, {"error": "password"})
                    return
                driver.say(label)
                def each(rest):
                    if not alive():
                        return
                    if rest:
                        driver.key(*rest[0])
                        QTimer.singleShot(40, lambda: each(rest[1:]))
                    else:
                        finish()
                each(keys)
            if ref:
                check = lambda *_: self._run(request, tab, browser_actions.ACTIVE_JS, press, frame_key)
                self._run(request, tab, browser_actions.focus_js(local), check, frame_key)
            else:
                view.setFocus()
                tree = self._frame_tree(tab)  # password con foco en un iframe tambien deniega
                state, remaining = [False], [len(tree)]
                def seen(raw):
                    try:
                        data = json.loads(raw) if isinstance(raw, str) else {}
                    except ValueError:
                        data = {}
                    state[0] = state[0] or bool(data.get("password"))
                    remaining[0] -= 1
                    if not remaining[0] and alive():
                        press({"password": state[0]})
                for node in tree:
                    node["frame"].runJavaScript(browser_actions.ACTIVE_JS, _WORLD, seen)
        elif action == "drag":
            target = extra.get("target") or ""
            target_key, target_local = frame_of_ref(target), local_ref(target)
            def taken(point, data):
                if data.get("draggable") and target_key == frame_key:
                    self._run(request, tab, browser_actions.html_drag_js(local, target_local),
                              lambda d: finish(dropped=d["taken"]), frame_key)
                    return
                driver.press(point)
                def located(d):
                    def travel(offsets):
                        point2 = with_offset(d, offsets, target_key)
                        if point2 is None:
                            driver.release(point)
                            self._fail(request, {"error": "frame_offset"})
                            return
                        driver.travel(point2, label, lambda: (driver.release(point2), finish(dropped=True)))
                    self._refresh_offsets(request, tab, conversation, travel)
                self._run(request, tab, browser_actions.locate_js(target_local, scroll=False),
                          located, target_key)
            reach(ref, taken)
        else:
            self._fail(request, {})

    def _finish_act(self, request, tab, more=None):
        if request.get("done") or tab["id"] not in self._tabs:
            return
        view = tab["view"]
        result = lambda: {"tab": tab["id"], "url": view.url().toString(), "blocked": tab.get("blocked", ""), **(more or {})}
        if tab["loading"]:
            request["on_load"] = lambda ok: self._complete(request, result=result())
            QTimer.singleShot(10000, lambda: self._complete(request, result=result()))
        else:
            self._complete(request, result=result())

    def _mask_all(self, tab, script, then):
        """Enmascara/restaura en TODOS los marcos: un password dentro de un
        iframe tambien sale en la captura si no se tapa. then(ok, total)."""
        tree = self._frame_tree(tab)
        state, remaining = [True, 0], [len(tree)]
        def one(raw):
            try:
                data = json.loads(raw) if isinstance(raw, str) else {}
            except ValueError:
                data = {}
            state[0] = state[0] and bool(data.get("ok"))
            state[1] += int(data.get("masked") or data.get("restored") or 0)
            remaining[0] -= 1
            if not remaining[0]:
                then(state[0], state[1])
        for node in tree:
            node["frame"].runJavaScript(script, _WORLD, one)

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
                self._mask_all(tab, UNMASK_SENSITIVE_JS, lambda _ok, _n: None)
            except Exception:
                pass
            restore_selection()
            self._complete(request, error=BrowserHostError(code, message))

        def masked(ok, count):
            if not ok:
                fail("BROWSER_MASK_FAILED",
                     "No se pudieron enmascarar los campos sensibles; captura denegada.")
                return

            def grab():
                if tab["id"] not in self._tabs:
                    restore_selection()
                    return
                if request.get("done"):
                    self._mask_all(tab, UNMASK_SENSITIVE_JS, lambda _ok, _n: None)
                    restore_selection()
                    return
                tab["driver"].pointer.hide()    # el puntero es para la persona, no para la captura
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
                def unmasked(_ok=True, _n=0):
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
                self._mask_all(tab, UNMASK_SENSITIVE_JS, unmasked)
                QTimer.singleShot(3000, lambda: unmasked())
            QTimer.singleShot(150, grab)
        # Pase lo que pase, la página vuelve a su pestaña.
        QTimer.singleShot(19000, lambda: restore_selection() if stage is not None else None)
        # Espera breve a pintar si hubo cambio de pestaña.
        QTimer.singleShot(700 if stage else 350 if switched else 0,
                          lambda: self._mask_all(tab, MASK_SENSITIVE_JS, masked))

    def _timeout(self, request):
        if not request.get("done"):
            self._complete(request, error=BrowserHostError(
                "BROWSER_TIMEOUT", "El navegador no respondió a tiempo."))
