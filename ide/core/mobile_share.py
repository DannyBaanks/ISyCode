"""Opt-in, single-thread Mobile Host. A private HTTPS proxy terminates TLS."""
import hashlib
import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core.mobile_inbox import Conflict, MobileInbox
from core.mobile_transcript import snapshot


class MobileShare:
    def __init__(self, store, session):
        if not session:
            raise ValueError("Selecciona una conversación guardada.")
        self._store = store
        self._session = session
        self._lock = threading.RLock()
        self._server = None
        self._closed = False
        self._digest = None
        self._attempts = 5
        self._deadline = time.monotonic() + 300
        self.pin = f"{secrets.randbelow(1_000_000):06d}"
        self.device_name = self.key_id = None
        self.authorized = False
        self.inbox = MobileInbox()

    @property
    def expired(self):
        with self._lock:
            return self._closed or self._attempts == 0 or time.monotonic() >= self._deadline

    def start(self, port=8766):
        with self._lock:
            if self.expired or self._server:
                raise RuntimeError("Crea otro vínculo.")
            server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
            server.share = self
            self._server = server
            self.port = server.server_port
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        with self._lock:
            self._closed = True
            self._digest = self.key_id = self.device_name = None
            self.authorized = False
            self.pin = ""
            self.inbox.close()
            server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()

    def authorize(self):
        with self._lock:
            if not self._digest or self.expired:
                return False
            self.authorized = True
            return True

    def _exchange(self, body):
        if self._digest:
            return 410, {}
        code = body.get("code")
        name = body.get("device_name")
        if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 100:
            return 422, {}
        name.encode("utf-8")
        if not isinstance(code, str) or not code.isascii() or not secrets.compare_digest(code, self.pin):
            self._attempts -= 1
            return 401, {}
        key = secrets.token_urlsafe(32)
        self._digest = hashlib.sha256(key.encode()).digest()
        self.pin = ""
        self._deadline = time.monotonic() + 3600
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        self.device_name = name.strip()
        self.key_id = secrets.token_hex(6)
        return 201, {"api_key": key, "key_id": self.key_id,
                     "expires_at": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "scopes": ["client:heartbeat", "ide:thread"]}

    def dispatch(self, method, path, auth, body):
        route = (method, path)
        with self._lock:
            if self.expired:
                return 410, {}
            if route == ("GET", "/v1/health"):
                return 200, {"status": "ok"}
            if route == ("POST", "/v1/pair/exchange"):
                return self._exchange(body)
            if (not self._digest or not auth.startswith("Bearer ") or not secrets.compare_digest(
                    hashlib.sha256(auth[7:].encode()).digest(), self._digest)):
                return 401, {}
            if route == ("POST", "/v1/clients/heartbeat"):
                return 200, {"status": "ok"}
            if not self.authorized:
                return 403, {}
            if route == ("POST", "/v1/ide/messages"):
                if set(body) != {"request_id", "text"}:
                    return 422, {}
                try:
                    status = self.inbox.submit(body["request_id"], body["text"])
                except (Conflict, BufferError):
                    return 409, {}
                return 202 if status == "pending" else 200, {"status": status}
            if method == "GET" and path.startswith("/v1/ide/messages/"):
                status = self.inbox.status(path.removeprefix("/v1/ide/messages/"))
                return (200, {"status": status}) if status else (404, {})
            if route != ("GET", "/v1/ide/thread"):
                return 404, {}
            share_id = self.key_id

        # Reading SQLite must not block revocation on the Qt thread.
        result = snapshot(self._store, self._session, share_id)
        with self._lock:
            if self.expired or not self.authorized:
                return 410, {}
            return 200, result


class _Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass  # Never log request lines or credentials.

    def _handle(self):
        try:
            status, payload = self._request()
        except (ValueError, RecursionError):
            status, payload = 422, {}
        except (sqlite3.Error, OSError):
            status, payload = 503, {}
        data = json.dumps(payload, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def _request(self):
        if "Origin" in self.headers or "Transfer-Encoding" in self.headers:
            return 403, {}
        body = {}
        if self.command == "POST":
            if self.headers.get_content_type() != "application/json":
                return 415, {}
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32768:
                return 413, {}
            body = json.loads(self.rfile.read(length).decode())
            if not isinstance(body, dict):
                return 422, {}
        return self.server.share.dispatch(self.command, self.path, self.headers.get("Authorization", ""), body)

    do_GET = do_POST = _handle
