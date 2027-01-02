"""Panel iPhone: espejo humano + host del gate del agente.

Panel derecho → iPhone. El humano inicia el espejo explícitamente; la sesión
expira sola. Ojos fase 2: MJPEG de WDA (9100) vía forward usbmux solo a
127.0.0.1, latest-frame con throttle, sin token y sin puentear el 8100 de
control; si MJPEG no está, fallback a polling iphone_screenshot vía hub.
Ningún frame del stream llega al agente: su captura y toda acción siguen
por el gate con aprobación. Indicador
HUMANO/AGENTE/ESPERANDO/DETENIDO en texto+color. Click en la imagen solo
con takeover activo (control humano explícito, agente ciego). Detener
revoca grants y para el espejo; Revocar solo quita grants del agente.
El estado/grants viven en core/iphone_host.py; el gate del agente en
core/iphone_gate.py. Nunca se mata WDA ni se abre Gmail/ajustes desde aquí
(Home es el único botón de hardware del panel).
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from collections import deque

from PySide6.QtCore import QPointF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)

from core.iphone_host import IPhoneHost, letterbox_rect, letterbox_to_points
from core.iphone_mjpeg import MjpegError, MjpegStream
from core.iphone_receipts import append_receipt

_STATE_STYLE = {
    "HUMANO": "background:#14532d;color:#dcfce7",
    "AGENTE": "background:#4c1d95;color:#ede9fe",
    "ESPERANDO": "background:#713f12;color:#fef9c3",
    "DETENIDO": "background:#7f1d1d;color:#fee2e2",
}
_TARGET_PERIOD = 0.33  # polling fallback; medido 31 dic: hub ~1.25 s, fps <1. MJPEG medido: ~26 fps crudos, emisión UI <=15


class _MirrorView(QWidget):
    """QPixmap con letterbox; click -> puntos del iPhone (o None fuera)."""

    tapped = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._screen = (0, 0)
        self._points = []       # dónde toca el agente, en puntos del iPhone
        self._fade = QTimer(self)
        self._fade.setSingleShot(True)
        self._fade.setInterval(4000)
        self._fade.timeout.connect(lambda: self.mark([]))
        self.setMinimumSize(220, 260)
        self.setAccessibleName("Espejo del iPhone")

    def set_frame(self, pixmap, screen):
        self._pixmap = pixmap
        self._screen = screen
        self.update()

    def mark(self, points):
        self._points = list(points)
        if self._points:
            self._fade.start()
        self.update()

    def clear_frame(self):
        self._pixmap = QPixmap()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        if self._pixmap.isNull():
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "Sin espejo\nPulsa «Iniciar espejo»")
            return
        x, y, w, h = letterbox_rect(self.width(), self.height(),
                                    self._pixmap.width(), self._pixmap.height())
        painter.drawPixmap(int(x), int(y), int(w), int(h), self._pixmap)
        if not self._points or not all(self._screen):
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        spots = [QPointF(x + px / self._screen[0] * w, y + py / self._screen[1] * h) for px, py in self._points]
        accent = QColor("#8b5cf6")
        if len(spots) > 1:
            painter.setPen(QPen(accent, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(spots[0], spots[-1])
        painter.setPen(QPen(QColor("white"), 2))
        painter.setBrush(accent)
        painter.drawEllipse(spots[-1], 9, 9)
        accent.setAlpha(70)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(spots[-1], 20, 20)

    def mousePressEvent(self, event):
        if self._pixmap.isNull() or event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        points = letterbox_to_points(
            pos.x(), pos.y(), self.width(), self.height(),
            self._pixmap.width(), self._pixmap.height(),
            self._screen[0], self._screen[1])
        if points is not None:
            self.tapped.emit(points[0], points[1])


class _PollWorker(QThread):
    """Espejo en hilo propio: MJPEG latest-frame o fallback polling.

    MJPEG solo ojos humanos; al fallar (sin forwarder/teléfono/stream)
    avisa y sigue por polling hub sin matar WDA. stop() cierra stream y
    mata el forwarder. El estado (foreground/WDA) va en hilo aparte para
    no frenar los frames.
    """

    frame_ready = Signal(object)
    status_ready = Signal(object)
    failed = Signal(str)
    source_ready = Signal(str)

    def __init__(self, host, use_mjpeg=True, parent=None):
        super().__init__(parent)
        self._host = host
        self._use_mjpeg = use_mjpeg
        self._running = True
        self._stream = None
        self.source = "polling"

    def stop(self):
        self._running = False
        if self._stream is not None:
            self._stream.stop()

    def _alive(self):
        return self._running and self._host.state()["mirroring"]

    def _status_loop(self):
        while self._alive():
            try:
                self.status_ready.emit(asyncio.run(self._host.fetch_status()))
            except Exception as exc:
                self.failed.emit(str(getattr(exc, "message", exc))[:300])
            for _ in range(20):
                if not self._alive():
                    return
                time.sleep(0.25)

    def run(self):
        threading.Thread(target=self._status_loop, daemon=True).start()
        if self._use_mjpeg:
            try:
                self._stream = MjpegStream().start()
                self.source = "mjpeg"
                self.source_ready.emit("mjpeg")
                self._stream.run(self.frame_ready.emit,
                                 should_stop=lambda: not self._alive())
                return
            except MjpegError as exc:
                if not self._alive():
                    return
                self.failed.emit(f"MJPEG no disponible ({exc.message}) "
                                 "Espejo por polling.")
            finally:
                if self._stream is not None:
                    self._stream.stop()
                    self._stream = None
            if not self._alive():
                return
        self.source = "polling"
        self.source_ready.emit("polling")
        while self._alive():
            started = time.monotonic()
            try:
                frame = asyncio.run(self._host.fetch_frame())
            except Exception as exc:
                self.failed.emit(str(getattr(exc, "message", exc))[:300])
                self.msleep(1000)
                continue
            frame.setdefault("source", "polling")
            self.frame_ready.emit(frame)
            elapsed = time.monotonic() - started
            wait = max(0.05, _TARGET_PERIOD - elapsed)
            if elapsed > 1.0:
                wait = 0.2
            self.msleep(int(wait * 1000))


class IPhonePanel(QWidget):
    #: Lo que hace el agente, en palabras: abre el panel derecho y se lee en su encabezado.
    agent_activity = Signal(str)
    agent_points = Signal(object)

    def __init__(self, controller=None, parent=None, host=None, use_mjpeg=None):
        super().__init__(parent)
        self.controller = controller
        workspace = getattr(controller, "working_dir", None)
        self.host = host or IPhoneHost(workspace=workspace)
        if workspace is not None:
            self.host.workspace = workspace
        self.available = self.host.available
        self.agent_points.connect(self._show_points)
        # Llega desde el hilo del agente; Qt lo encola al de la ventana.
        self.host.on_agent = lambda text, points: (self.agent_activity.emit(text), self.agent_points.emit(points))
        # MJPEG solo con host real (sin cliente inyectado de tests) y sin
        # opt-out ISYCODE_IPHONE_MJPEG=0; si no, polling fase 1.
        if use_mjpeg is None:
            use_mjpeg = (not getattr(self.host, "client_injected", False)
                         and os.environ.get("ISYCODE_IPHONE_MJPEG", "1") != "0")
        self.use_mjpeg = bool(use_mjpeg)
        self._source = "—"
        self._worker = None
        self._frame_times = deque(maxlen=30)
        self._last_frame_at = 0.0
        self._metrics = {"fps": 0.0, "latency_ms": 0.0, "width": 0,
                         "height": 0, "bytes": 0}
        self._status = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        bar = QHBoxLayout()
        self.mirror_button = QPushButton("Iniciar espejo")
        self.mirror_button.setAccessibleName("Iniciar o detener el espejo del iPhone")
        self.mirror_button.setToolTip(
            "Inicia una sesión de espejo de 10 min (MJPEG local o polling, sin "
            "guardar imagen). El agente no puede iniciarla; expira sola.")
        self.mirror_button.clicked.connect(self._toggle_mirror)
        self.state_label = QLabel("DETENIDO")
        self.state_label.setObjectName("iphoneState")
        bar.addWidget(self.mirror_button)
        bar.addStretch(1)
        bar.addWidget(self.state_label)
        layout.addLayout(bar)
        controls = QHBoxLayout()
        self.takeover_button = QPushButton("Tomar control")
        self.takeover_button.setToolTip(
            "Takeover ciego: clicas tú en el espejo y el agente no lee, "
            "captura ni actúa hasta devolver el control.")
        self.takeover_button.clicked.connect(self._toggle_takeover)
        self.home_button = QPushButton("Home")
        self.home_button.setToolTip("Botón Home del iPhone (solo con takeover).")
        self.home_button.clicked.connect(self._home)
        self.stop_button = QPushButton("Detener")
        self.stop_button.setToolTip(
            "Global: para el espejo, revoca grants del agente y exige reabrir.")
        self.stop_button.clicked.connect(self._stop_all)
        self.revoke_button = QPushButton("Revocar permisos")
        self.revoke_button.setToolTip("Revoca los grants del agente; el espejo sigue.")
        self.revoke_button.clicked.connect(self.clear_grants)
        for button in (self.takeover_button, self.home_button,
                       self.stop_button, self.revoke_button):
            controls.addWidget(button)
        controls.addStretch(1)
        layout.addLayout(controls)
        self.notice_label = QLabel(
            "Espejo apagado. El agente solo puede pedir acciones con sesión "
            "iniciada por ti y aprobación cada vez (nunca auto)." if self.available
            else "ISyMCP Hub no disponible: panel iPhone deshabilitado (fail-closed).")
        self.notice_label.setWordWrap(True)
        layout.addWidget(self.notice_label)
        self.mirror = _MirrorView(self)
        self.mirror.tapped.connect(self._human_tap)
        layout.addWidget(self.mirror, 1)
        self.metrics_label = QLabel("FPS — · latencia — · resolución — · edad frame —")
        self.metrics_label.setWordWrap(True)
        layout.addWidget(self.metrics_label)
        self.foreground_label = QLabel("WDA — · foreground —")
        self.foreground_label.setWordWrap(True)
        layout.addWidget(self.foreground_label)
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self._refresh()

    # -- interfaz para main_window / gate ---------------------------------
    @property
    def iphone_host(self):
        return self.host

    def _show_points(self, points):
        self.mirror.mark(points)

    def clear_grants(self):
        self.host.clear_grants()
        self._notice("Permisos del agente revocados (el espejo sigue si estaba activo).")
        self._refresh()

    def bind_workspace(self, workspace):
        self.host.workspace = workspace
        self.clear_grants()  # grants no cruzan de proyecto

    def shutdown(self):
        self._stop_worker()
        self.host.stop_mirror()

    # -- acciones humanas ---------------------------------------------------
    def _notice(self, text):
        self.notice_label.setText(text)

    def _toggle_mirror(self):
        if self.host.state()["mirroring"]:
            self.host.stop_mirror()
            self._stop_worker()
            self.mirror.clear_frame()
            self._notice("Espejo detenido y grants revocados.")
        else:
            if not self.available:
                self._notice("ISyMCP Hub no disponible; no se inicia el espejo.")
                return
            self.host.start_session()
            self._start_worker()
            self._notice("Espejo activo 10 min. El agente puede pedir estado/"
                         "elementos con grant y captura/acciones con tu "
                         "aprobación cada vez. Takeover lo ciega (el stream "
                     "sigue solo para tus ojos; ningún frame va al agente).")
        self._refresh()

    def _toggle_takeover(self):
        state = self.host.state()
        if not state["mirroring"]:
            self._notice("Inicia el espejo antes de tomar el control.")
            return
        self.host.set_takeover(not state["takeover"])
        self._notice("Takeover: clicas tú; agente ciego." if not state["takeover"]
                     else "Control devuelto: el agente puede pedir acciones.")
        self._refresh()

    def _stop_all(self):
        self.host.stop_all()
        self._stop_worker()
        self.mirror.clear_frame()
        self._notice("DETENIDO: espejo parado y grants revocados. Reabre con «Iniciar espejo».")
        self._refresh()

    def _human_action(self, tool, arguments, action, x=0.0, y=0.0):
        state = self.host.state()
        if not state["mirroring"] or not state["takeover"]:
            self._notice("Control humano inactivo: pulsa «Tomar control» para actuar tú.")
            return False
        # Hilo corto: la llamada hub no bloquea la GUI ni mata WDA.
        def work():
            result, detail = "ok", ""
            try:
                asyncio.run(self.host.hub(tool, arguments, timeout=30.0))
            except Exception as exc:
                result, detail = "error", str(getattr(exc, "message", exc))[:200]
            if self.host.workspace is not None:
                try:
                    append_receipt(self.host.workspace, action=action,
                                   actor="HUMANO", approval="human",
                                   result=result, detail=detail, x=x, y=y,
                                   foreground_before=state["foreground"])
                except OSError:
                    pass
        threading.Thread(target=work, daemon=True).start()
        return True

    def _human_tap(self, x, y):
        if self._human_action("iphone_tap", {"x": x, "y": y, "then": "none"},
                              "tap_humano", x=x, y=y):
            self._notice(f"Tap humano en ({x:g},{y:g}) puntos.")

    def _home(self):
        if self._human_action("iphone_press_button",
                              {"button": "home", "then": "none"}, "boton_humano"):
            self._notice("Home humano enviado.")

    # -- polling ------------------------------------------------------------
    def _start_worker(self):
        self._stop_worker()
        self._worker = _PollWorker(self.host, use_mjpeg=self.use_mjpeg,
                                   parent=self)
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.status_ready.connect(self._on_status)
        self._worker.failed.connect(lambda msg: self._notice(f"Espejo: {msg}"))
        self._worker.source_ready.connect(self._on_source)
        self._worker.start()

    def _stop_worker(self):
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(3000)
            self._worker = None

    def _on_source(self, source):
        self._source = source
        self._notice("Espejo MJPEG activo (ojos locales; acciones por el "
                     "gate)." if source == "mjpeg" else
                     "Espejo por polling (MJPEG no disponible).")
        if self.host.workspace is not None:
            try:
                append_receipt(self.host.workspace, action="espejo_fuente",
                               actor="HUMANO", approval="human",
                               result="ok", detail=f"fuente={source}")
            except OSError:
                pass
        self._refresh()

    def _on_status(self, status):
        self._status = status or {}
        self._refresh()

    def _on_frame(self, frame):
        image = QImage.fromData(frame["image"])
        if image.isNull():
            self._notice("Frame no decodificable; se descarta.")
            return
        state = self.host.state()
        screen = (state["screen_width"] or frame["width"],
                  state["screen_height"] or frame["height"])
        if image.height() > 1400:  # pintar 1170x2532 entero es desperdicio
            image = image.scaledToHeight(
                1400, Qt.TransformationMode.SmoothTransformation)
        self.mirror.set_frame(QPixmap.fromImage(image), screen)
        now = time.monotonic()
        self._frame_times.append(now)
        self._last_frame_at = now
        fps = 0.0
        if len(self._frame_times) >= 2:
            span = self._frame_times[-1] - self._frame_times[0]
            fps = (len(self._frame_times) - 1) / span if span > 0 else 0.0
        if frame.get("source"):
            self._source = frame["source"]
        if frame.get("fps"):
            fps = frame["fps"]
        self._metrics = {"fps": fps, "latency_ms": frame["latency_ms"],
                         "width": frame["width"], "height": frame["height"],
                         "bytes": frame["bytes"]}
        self._refresh()

    def _refresh(self):
        state = self.host.state()
        if state["expired"] and self._worker is not None:
            self._stop_worker()
            self.mirror.clear_frame()
            self._notice("Sesión de espejo expirada: grants revocados. Inicia de nuevo si quieres.")
        control = state["control"]
        suffix = " (takeover)" if state["takeover"] else ""
        self.state_label.setText(f"iPhone: {control}{suffix}")
        self.state_label.setStyleSheet(
            _STATE_STYLE[control] + ";padding:4px 10px;border-radius:8px;font-weight:600")
        self.mirror_button.setText("Detener espejo" if state["mirroring"] else "Iniciar espejo")
        self.takeover_button.setText("Devolver control" if state["takeover"] else "Tomar control")
        self.takeover_button.setEnabled(state["mirroring"])
        self.home_button.setEnabled(state["mirroring"] and state["takeover"])
        metrics = self._metrics
        age = (time.monotonic() - self._last_frame_at) if self._last_frame_at else None
        self.metrics_label.setText(
            f"{self._source} · FPS stream {metrics['fps']:.1f} · intervalo "
            f"{metrics['latency_ms']:.0f} ms · "
            f"resolución {metrics['width']}x{metrics['height']} · "
            f"edad frame {age:.1f} s" if age is not None else
            "FPS — · latencia — · resolución — · edad frame —")
        wda = self._status.get("wda_ready", state["wda_ready"])
        foreground = self._status.get("foreground") or state["foreground"] or "—"
        locked = self._status.get("locked", state["locked"])
        self.foreground_label.setText(
            f"WDA {'listo' if wda else 'no listo' if wda is not None else '—'} · "
            f"{'bloqueado' if locked else 'desbloqueado' if locked is not None else 'bloqueo —'} · "
            f"foreground {foreground} · grants agente {state['grants']} · "
            f"sesión {state['expires_in']:.0f}s" if state["mirroring"] else
            f"WDA {'listo' if wda else 'no listo' if wda is not None else '—'} · foreground {foreground}")
