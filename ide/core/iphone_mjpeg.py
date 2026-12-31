"""Ojos MJPEG del iPhone (fase 2): stream solo-lectura, manos por el gate.

Ruta elegida tras medir en el iPhone real (31 dic 2026): forward usbmux
SOLO del puerto MJPEG de WDA (9100 en el teléfono) a 127.0.0.1:<libre>
con pymobiledevice3. Nunca se puentea el 8100 de control (wda-bridge no
tiene auth: cualquier proceso local controlaría el teléfono) ni se usa el
viewer con token. El stream es solo para los ojos del humano en el panel:
ningún frame llega al agente (su captura sigue por iphone_gate con
aprobación cada vez) y toda acción sigue por ISyMCP hub + gate + recibos.

Medido: 1170x2532, ~158 KB/frame, ~26 fps crudos (~4.2 MB/s). Emitir eso
tal cual a Qt es desperdicio: el cliente parsea todo, conserva solo el
último frame y emite a la UI con throttle (latest-frame, drops contados).
Latencia honesta: sin reloj en pantalla no hay latencia cristal-a-ojo
medible; se reporta intervalo entre frames y edad del último frame.

Fail-closed: sin pymobiledevice3, sin teléfono o stream caído -> excepción
MjpegError y el panel cae a polling iphone_screenshot (fase 1). El
forwarder vive solo mientras dura la sesión de espejo: stop() lo mata
(grupo de procesos) y cierra el socket. Nunca se guarda un frame a disco.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from core.iphone_host import image_dimensions

DEVICE_MJPEG_PORT = 9100
MAX_FRAME_BYTES = 2_000_000
MAX_BUFFER_BYTES = 4_000_000
EMIT_MAX_FPS = 15.0


class MjpegError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def find_forwarder() -> str | None:
    """pymobiledevice3 en PATH o ~/.local/bin; None = fallback polling."""
    override = os.environ.get("ISYCODE_PYMOBILEDEVICE3")
    if override:
        return override if Path(override).exists() else None
    found = shutil.which("pymobiledevice3")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "pymobiledevice3"
    return str(local) if local.exists() else None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class MjpegParser:
    """Parser multipart/x-mixed-replace acotado, tolerante a chunks.

    WDA emite: --BoundaryString CRLF Content-type: image/jpeg CRLF
    Content-Length: N CRLF CRLF <jpeg>. Se usa Content-Length; sin él se
    busca el siguiente boundary. Buffer y frame con tope duro: un stream
    hostil o corrupto no crece sin límite, se descarta y se resincroniza.
    """

    def __init__(self, boundary: bytes = b"--BoundaryString"):
        self.boundary = boundary if boundary.startswith(b"--") else b"--" + boundary
        self._buf = bytearray()
        self.dropped = 0

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        if len(self._buf) > MAX_BUFFER_BYTES:
            # Resincronizar en el último boundary visible.
            idx = self._buf.rfind(self.boundary)
            del self._buf[: idx if idx > 0 else len(self._buf)]
            self.dropped += 1
        frames = []
        while True:
            frame = self._next()
            if frame is None:
                return frames
            if frame:
                frames.append(frame)

    def _next(self):
        buf = self._buf
        start = buf.find(self.boundary)
        if start < 0:
            if len(buf) > len(self.boundary):
                del buf[: len(buf) - len(self.boundary)]
            return None
        if start > 0:
            del buf[:start]
        header_end = buf.find(b"\r\n\r\n")
        if header_end < 0:
            return None if len(buf) < 4096 else self._skip()
        header = bytes(buf[:header_end]).lower()
        length = None
        for line in header.split(b"\r\n"):
            if line.startswith(b"content-length:"):
                try:
                    length = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    length = None
        body_start = header_end + 4
        if length is not None:
            if length <= 0 or length > MAX_FRAME_BYTES:
                return self._skip()
            if len(buf) < body_start + length:
                return None
            frame = bytes(buf[body_start: body_start + length])
            del buf[: body_start + length]
            return frame if frame[:2] == b"\xff\xd8" else b""
        nxt = buf.find(self.boundary, body_start)
        if nxt < 0:
            return None if len(buf) < MAX_FRAME_BYTES else self._skip()
        frame = bytes(buf[body_start:nxt]).rstrip(b"\r\n")
        del buf[:nxt]
        return frame if frame[:2] == b"\xff\xd8" else b""

    def _skip(self):
        idx = self._buf.find(self.boundary, len(self.boundary))
        del self._buf[: idx if idx > 0 else len(self._buf)]
        self.dropped += 1
        return b""


class MjpegStream:
    """Forwarder usbmux (solo 9100) + cliente MJPEG latest-frame."""

    def __init__(self, forwarder: str | None = None, port: int = 0,
                 forwarder_cmd: list[str] | None = None,
                 clock=time.monotonic):
        self._forwarder = forwarder
        self._forwarder_cmd = forwarder_cmd  # tests: plantilla con {port}
        self.port = int(port) or _free_port()
        self._clock = clock
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        self._stopped = threading.Event()
        self.stats = {"frames_received": 0, "frames_emitted": 0,
                      "frames_dropped": 0, "bytes_received": 0,
                      "fps_received": 0.0, "interval_ms": 0.0,
                      "width": 0, "height": 0, "frame_bytes": 0,
                      "last_frame_at": 0.0, "source": "mjpeg"}
        self._times: deque[float] = deque(maxlen=60)

    # -- ciclo de vida ----------------------------------------------------
    def start(self, timeout: float = 8.0):
        cmd = self._command()
        try:
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
        except OSError as exc:
            raise MjpegError("MJPEG_FORWARDER_FAILED",
                             f"No se pudo lanzar el forwarder MJPEG: {exc}") from exc
        deadline = self._clock() + timeout
        last_exc: Exception | None = None
        while self._clock() < deadline and not self._stopped.is_set():
            if self._proc.poll() is not None:
                raise MjpegError("MJPEG_FORWARDER_EXITED",
                                 "El forwarder MJPEG terminó al arrancar "
                                 "(¿iPhone conectado por USB?).")
            try:
                self._connect()
                return self
            except (OSError, MjpegError) as exc:
                last_exc = exc
                self._close_socket()
                time.sleep(0.25)
        self.stop()
        raise MjpegError("MJPEG_CONNECT_FAILED",
                         f"MJPEG no respondió en 127.0.0.1:{self.port}: {last_exc}")

    def _command(self) -> list[str]:
        if self._forwarder_cmd:
            return [part.format(port=self.port) for part in self._forwarder_cmd]
        binary = self._forwarder or find_forwarder()
        if not binary:
            raise MjpegError("MJPEG_NO_FORWARDER",
                             "pymobiledevice3 no encontrado; espejo por polling.")
        # Solo ojos: dst 9100 (MJPEG). Jamás 8100 (control sin auth).
        return [binary, "usbmux", "forward", str(self.port),
                str(DEVICE_MJPEG_PORT), "--host", "127.0.0.1"]

    def _connect(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        sock.settimeout(2.0)
        sock.sendall(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
        head = bytearray()
        while b"\r\n\r\n" not in head and len(head) < 8192:
            chunk = sock.recv(4096)
            if not chunk:
                raise MjpegError("MJPEG_CLOSED", "El stream MJPEG cerró al conectar.")
            head += chunk
        header, _, rest = bytes(head).partition(b"\r\n\r\n")
        if b" 200" not in header.split(b"\r\n", 1)[0]:
            raise MjpegError("MJPEG_HTTP_ERROR",
                             f"MJPEG respondió: {header[:120]!r}")
        boundary = b"--BoundaryString"
        for line in header.split(b"\r\n"):
            if b"boundary=" in line.lower():  # clave insensible, valor exacto
                boundary = line.split(b"=", 1)[1].strip().strip(b'"')
        self._parser = MjpegParser(boundary)
        self._pending = rest
        self._sock = sock

    def stop(self):
        self._stopped.set()
        self._close_socket()
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    proc.kill()

    def _close_socket(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    @property
    def running(self) -> bool:
        return self._sock is not None and not self._stopped.is_set()

    # -- lectura ------------------------------------------------------------
    def run(self, on_frame, should_stop=lambda: False,
            emit_max_fps: float = EMIT_MAX_FPS) -> dict:
        """Bloquea leyendo; emite latest-frame con throttle. Devuelve stats.

        on_frame(frame_dict) con la misma forma que iphone_host.fetch_frame
        más source/fps/dropped. Si el stream muere -> MjpegError (el panel
        cae a polling). Parada limpia si should_stop() o stop().
        """
        if self._sock is None:
            raise MjpegError("MJPEG_NOT_STARTED", "Stream MJPEG no iniciado.")
        min_interval = 1.0 / max(1.0, emit_max_fps)
        last_emit = 0.0
        latest: bytes | None = None
        pending = self._pending
        self._pending = b""
        while not self._stopped.is_set() and not should_stop():
            if pending:
                data, pending = pending, b""
            else:
                try:
                    data = self._sock.recv(262144)
                except (socket.timeout, TimeoutError):
                    if self._proc is not None and self._proc.poll() is not None:
                        raise MjpegError("MJPEG_FORWARDER_EXITED",
                                         "El forwarder MJPEG terminó.")
                    continue
                except OSError as exc:
                    if self._stopped.is_set() or should_stop():
                        break
                    raise MjpegError("MJPEG_READ_FAILED",
                                     f"Lectura MJPEG falló: {exc}") from exc
                if not data:
                    if self._stopped.is_set() or should_stop():
                        break
                    raise MjpegError("MJPEG_CLOSED",
                                     "El stream MJPEG cerró (¿teléfono desconectado?).")
            self.stats["bytes_received"] += len(data)
            frames = self._parser.feed(data)
            now = self._clock()
            for frame in frames:
                self.stats["frames_received"] += 1
                if latest is not None:
                    self.stats["frames_dropped"] += 1
                latest = frame
                self._times.append(now)
            if frames:
                self.stats["last_frame_at"] = now
                if len(self._times) >= 2:
                    span = self._times[-1] - self._times[0]
                    if span > 0:
                        self.stats["fps_received"] = (len(self._times) - 1) / span
                        self.stats["interval_ms"] = span / (len(self._times) - 1) * 1000.0
            if latest is not None and now - last_emit >= min_interval:
                width, height, mime = image_dimensions(latest)
                if width and len(latest) <= MAX_FRAME_BYTES:
                    self.stats.update(width=width, height=height,
                                      frame_bytes=len(latest))
                    self.stats["frames_emitted"] += 1
                    on_frame({"image": latest, "mime": mime or "image/jpeg",
                              "width": width, "height": height,
                              "bytes": len(latest),
                              "sha256": hashlib.sha256(latest).hexdigest(),
                              "latency_ms": self.stats["interval_ms"],
                              "captured_at": now, "source": "mjpeg",
                              "fps": self.stats["fps_received"],
                              "dropped": self.stats["frames_dropped"]})
                    last_emit = now
                latest = None
        return dict(self.stats)
