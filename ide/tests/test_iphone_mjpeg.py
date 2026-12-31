"""Fase 2 MJPEG: parser, stream latest-frame y fail-closed sin teléfono."""
import socket
import sys
import threading
import time

import pytest

from core.iphone_mjpeg import (DEVICE_MJPEG_PORT, MjpegError, MjpegParser,
                               MjpegStream, find_forwarder)


def jpeg(width=2, height=3, payload=b"x" * 40):
    # JPEG mínimo: SOI + SOF0 con dimensiones + relleno + EOI.
    sof = b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + \
        height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + sof + payload + b"\xff\xd9"


def part(frame):
    return (b"--BoundaryString\r\nContent-type: image/jpeg\r\n"
            b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n" + frame)


def test_parser_chunks_y_resincroniza():
    parser = MjpegParser()
    blob = b"basura" + part(jpeg()) + part(jpeg(4, 5))
    frames = []
    for i in range(0, len(blob), 7):  # chunks arbitrarios
        frames += parser.feed(blob[i:i + 7])
    assert len(frames) == 2
    assert frames[0][:2] == b"\xff\xd8"


def test_parser_frame_gigante_se_descarta():
    parser = MjpegParser()
    huge = (b"--BoundaryString\r\nContent-Length: 99999999\r\n\r\n" + b"y" * 100)
    assert parser.feed(huge + part(jpeg())) == [jpeg()]
    assert parser.dropped >= 1


def test_sin_forwarder_es_error_para_fallback(monkeypatch):
    monkeypatch.setenv("ISYCODE_PYMOBILEDEVICE3", "/no/existe/pymobiledevice3")
    assert find_forwarder() is None
    with pytest.raises(MjpegError) as exc:
        MjpegStream().start(timeout=0.5)
    assert exc.value.code == "MJPEG_NO_FORWARDER"
    assert DEVICE_MJPEG_PORT == 9100  # ojos; jamás 8100 control


class FakeMjpegServer(threading.Thread):
    """Sirve multipart en 127.0.0.1:<port> como haría el forward usbmux."""

    def __init__(self, port, frames=30, interval=0.01):
        super().__init__(daemon=True)
        self.port, self.frames, self.interval = port, frames, interval
        self.ready = threading.Event()

    def run(self):
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", self.port))
            server.listen(1)
            self.ready.set()
            conn, _ = server.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: "
                             b"multipart/x-mixed-replace; "
                             b"boundary=--BoundaryString\r\n\r\n")
                for _ in range(self.frames):
                    try:
                        conn.sendall(part(jpeg(390, 844)))
                    except OSError:
                        return
                    time.sleep(self.interval)
                time.sleep(0.5)


def test_stream_latest_frame_throttle_y_stop():
    # Forwarder falso: un proceso dormido; el servidor falso ocupa el puerto.
    stream = MjpegStream(forwarder_cmd=[sys.executable, "-c",
                                        "import time; time.sleep(30)"])
    server = FakeMjpegServer(stream.port, frames=40, interval=0.005)
    server.start()
    assert server.ready.wait(5)
    stream.start(timeout=5)
    emitted, result = [], {}
    runner = threading.Thread(
        target=lambda: result.update(
            stream.run(emitted.append, emit_max_fps=10.0)), daemon=True)
    runner.start()
    deadline = time.monotonic() + 5
    while stream.stats["frames_received"] < 35 and time.monotonic() < deadline:
        time.sleep(0.02)
    stream.stop()  # parada limpia: run devuelve stats sin error
    runner.join(5)
    assert not runner.is_alive()
    stats = result
    # 40 frames a ~200fps, emisión <=10fps: hay drops y no se emite todo.
    assert stats["frames_received"] >= 30
    assert 0 < len(emitted) < stats["frames_received"]
    assert stats["frames_dropped"] > 0
    assert emitted[0]["source"] == "mjpeg"
    assert emitted[0]["width"] == 390 and emitted[0]["height"] == 844
    assert "image" in emitted[0] and emitted[0]["sha256"]
    assert stream._proc is None  # forwarder muerto y olvidado al detener
    assert not stream.running


def test_stream_caido_es_error_para_polling():
    stream = MjpegStream(forwarder_cmd=[sys.executable, "-c",
                                        "import time; time.sleep(30)"])
    server = FakeMjpegServer(stream.port, frames=2, interval=0.01)
    server.start()
    assert server.ready.wait(5)
    stream.start(timeout=5)
    with pytest.raises(MjpegError):
        stream.run(lambda frame: None)
    stream.stop()
