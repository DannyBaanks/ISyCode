"""The IDE as the server of its own conversations: the phone is a second front of the same system.

It listens only on this computer. ``core.mobile_tailscale`` gives it a private HTTPS address inside the
person's own Tailscale network, and every request must come from that same Tailscale account, besides
carrying the key of a phone that was paired with a one-time code.

What the phone may reach is decided here, per phone: one conversation ("chat") or everything ("todo").
What it may *do* is decided where it always was: the turn asks for its approvals, the policy of the
project applies, and the phone can only answer once, never for the whole conversation.
"""
from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
import threading
import time
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from core.ide_state import atomic_write, state_home

PORT = 8767
CODE_SECONDS = 300
CODE_TRIES = 5
#: A phone that does not come back loses its key: one conversation after a day, everything after 90.
IDLE_SECONDS = {"chat": 24 * 3600, "todo": 90 * 24 * 3600}
MAX_DEVICES = 8
MAX_BODY = 262_144
MAX_UPLOAD = 12_000_000     # a message with its photos, only from a phone that is already paired
WAIT_SECONDS = 25


class LinkError(Exception):
    """An answer that the person reads on the phone."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _name(value) -> str:
    text = " ".join(str(value or "").split())
    return "".join(ch for ch in text if ch.isprintable())[:60] or "iPhone"


class Devices:
    """The phones that were paired. Only a digest of each key is kept, never the key."""

    def __init__(self, path=None, clock=time.time):
        self.path = path or state_home() / "mobile_devices.json"
        self._clock = clock
        self._lock = threading.RLock()
        self._rows = self._load()

    def _load(self) -> list[dict]:
        try:
            if self.path.is_symlink():
                return []
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        needed = {"id": str, "name": str, "digest": str, "scope": str, "folder": str, "session": str,
                  "created": (int, float), "seen": (int, float)}
        return [row for row in rows if isinstance(row, dict) and row.get("scope") in IDLE_SECONDS
                and all(isinstance(row.get(key), kind) for key, kind in needed.items())][:MAX_DEVICES] \
            if isinstance(rows, list) else []

    def _save(self) -> None:
        atomic_write(self.path, json.dumps(self._rows, ensure_ascii=False, indent=2) + "\n")

    def _prune(self) -> None:
        now = self._clock()
        kept = [row for row in self._rows if now - row["seen"] < IDLE_SECONDS[row["scope"]]]
        if len(kept) != len(self._rows):
            self._rows = kept
            self._save()

    def all(self) -> list[dict]:
        with self._lock:
            self._prune()
            return [{key: value for key, value in row.items() if key != "digest"} for row in self._rows]

    def add(self, name: str, scope: str, folder="", session="") -> tuple[dict, str]:
        key, now = secrets.token_urlsafe(32), self._clock()
        row = {"id": secrets.token_hex(6), "name": _name(name), "digest": _digest(key), "scope": scope,
               "folder": folder, "session": session, "created": now, "seen": now}
        with self._lock:
            self._prune()
            if len(self._rows) >= MAX_DEVICES:
                raise LinkError(409, f"Ya hay {MAX_DEVICES} teléfonos conectados. Quita uno en la PC con /movil.")
            self._rows.append(row)
            self._save()
        return {k: v for k, v in row.items() if k != "digest"}, key

    def find(self, key: str) -> dict | None:
        wanted, now = _digest(key), self._clock()
        with self._lock:
            self._prune()
            for row in self._rows:
                if secrets.compare_digest(row["digest"], wanted):
                    if now - row["seen"] > 600:  # not a write per request
                        row["seen"] = now
                        self._save()
                    return {k: v for k, v in row.items() if k != "digest"}
        return None

    def remove(self, identifier: str) -> bool:
        with self._lock:
            kept = [row for row in self._rows if row["id"] != identifier]
            gone = len(kept) != len(self._rows)
            if gone:
                self._rows = kept
                self._save()
            return gone


class MobileLink:
    """One loopback server for every phone. ``api`` answers what an authorized phone asks."""

    def __init__(self, api, *, owner: str | None, devices: Devices | None = None, version: str = ""):
        self.api = api
        #: Tailscale account that every request must come from. None only in tests, without Tailscale.
        self.owner = owner
        self.devices = devices or Devices()
        self.version = version
        self._lock = threading.RLock()
        self._offer: dict | None = None
        self._server: ThreadingHTTPServer | None = None
        self._news = threading.Condition()
        self._tick = 0
        self._answers: OrderedDict[tuple, tuple] = OrderedDict()
        self._slots = threading.BoundedSemaphore(24)
        self.closing = False
        self.paired = None      # callable(device) for the window, from any thread

    # --- life ---------------------------------------------------------------------------------
    @property
    def port(self) -> int:
        return self._server.server_port if self._server else 0

    def start(self, port: int = PORT) -> None:
        if self._server:
            return
        server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        server.daemon_threads = True
        server.link = self
        self.closing = False
        self._server = server
        threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True, name="movil").start()

    def stop(self) -> None:
        self.closing = True
        self.touch()
        server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()

    def touch(self) -> None:
        """Something the phone may be looking at has changed."""
        with self._news:
            self._tick += 1
            self._news.notify_all()

    def tick(self) -> int:
        return self._tick

    def wait(self, tick: int, seconds: float) -> None:
        with self._news:
            self._news.wait_for(lambda: self._tick != tick or self.closing, seconds)

    # --- pairing ------------------------------------------------------------------------------
    def offer(self, scope: str, folder: str = "", session: str = "") -> str:
        """A code of six digits, for one phone, for five minutes. A new one cancels the previous."""
        if scope not in IDLE_SECONDS or scope == "chat" and not (folder and session):
            raise ValueError("Elige qué vas a compartir.")
        with self._lock:
            self._offer = {"code": f"{secrets.randbelow(1_000_000):06d}", "scope": scope, "folder": folder,
                           "session": session, "tries": CODE_TRIES, "until": time.monotonic() + CODE_SECONDS}
            return self._offer["code"]

    def offer_left(self) -> int:
        """Seconds that the code on screen still works. 0 when it was used, failed too often or ran out."""
        with self._lock:
            return max(0, int(self._offer["until"] - time.monotonic())) if self._offer else 0

    def withdraw_offer(self) -> None:
        with self._lock:
            self._offer = None

    def _pair(self, body: dict) -> dict:
        with self._lock:
            offer = self._offer
            if offer is None or time.monotonic() >= offer["until"]:
                self._offer = None
                raise LinkError(410, "Ese código ya no sirve. Escribe /movil en la PC para sacar otro.")
            code = body.get("code")
            if not isinstance(code, str) or not code.isascii() or not secrets.compare_digest(code, offer["code"]):
                offer["tries"] -= 1
                if offer["tries"] <= 0:
                    self._offer = None
                    raise LinkError(410, "Fueron demasiados intentos. Escribe /movil en la PC para sacar otro código.")
                raise LinkError(401, "El código no es ese. Revísalo en la PC.")
            device, key = self.devices.add(body.get("device_name"), offer["scope"], offer["folder"], offer["session"])
            self._offer = None
        if self.paired:
            self.paired(device)
        self.touch()
        return {"token": key, "device_id": device["id"], "scope": device["scope"], "computer": platform.node(),
                "version": self.version}

    def revoke(self, identifier: str) -> bool:
        gone = self.devices.remove(identifier)
        self.touch()
        return gone

    # --- requests -----------------------------------------------------------------------------
    def handle(self, method: str, target: str, headers, read_body) -> tuple[int, dict]:
        if self.closing:    # a connection that was already open outlives the server
            raise LinkError(503, "El IDE se está cerrando.")
        if self.owner is not None and (headers.get("Tailscale-User-Login") or "").casefold() != self.owner.casefold():
            raise LinkError(403, "Esa cuenta de Tailscale no es la de esta computadora.")
        if "Origin" in headers or "Transfer-Encoding" in headers:
            raise LinkError(403, "Esta dirección es solo para la app.")
        url = urlsplit(target)
        parts = [unquote(part) for part in url.path.strip("/").split("/")]
        if parts[:1] != ["v2"] or len(parts) < 2:
            raise LinkError(404, "Esta versión del IDE no conoce esa función.")
        if (method, parts[1:]) == ("GET", ["hello"]):
            return 200, {"app": "isycode-ide", "version": self.version, "computer": platform.node()}
        if (method, parts[1:]) == ("POST", ["pair"]):
            return 201, self._pair(read_body(MAX_BODY))
        authorization = headers.get("Authorization") or ""
        device = self.devices.find(authorization[7:]) if authorization.startswith("Bearer ") else None
        if device is None:
            raise LinkError(401, "Este teléfono ya no está conectado. Escribe /movil en la PC y pon el código nuevo.")
        body = read_body(MAX_UPLOAD if parts[-1] in {"chats", "send"} else MAX_BODY) if method == "POST" else {}
        if (method, parts[1:]) == ("POST", ["unpair"]):
            self.revoke(device["id"])
            return 200, {}
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        if method == "GET":
            return 200, self.api.read(self, device, parts[1:], query)
        return 200, self._once(device, parts[1:], body)

    def _once(self, device: dict, route: list[str], body: dict) -> dict:
        """A retry after a lost answer gets the same answer, and nothing is done twice."""
        request = body.pop("request_id", None)
        if not isinstance(request, str) or not re.fullmatch(r"[0-9a-fA-F-]{16,64}", request):
            raise LinkError(422, "Falta el identificador de la acción.")
        key, mark = (device["id"], request), _digest(json.dumps([route, body], sort_keys=True))
        with self._lock:
            known = self._answers.get(key)
            if known is None:
                done = threading.Event()
                self._answers[key] = (mark, done, [])
                while len(self._answers) > 400:
                    self._answers.popitem(last=False)
        if known is not None:
            if known[0] != mark:
                raise LinkError(409, "Ese identificador ya se usó para otra cosa.")
            if not known[1].wait(WAIT_SECONDS) or not known[2]:
                raise LinkError(409, "Esa acción todavía no termina en la PC.")
            outcome = known[2][0]
        else:
            try:
                outcome = self.api.write(self, device, route, body)
            except LinkError as exc:
                outcome = exc
            except BaseException:
                with self._lock:
                    self._answers.pop(key, None)
                done.set()
                raise
            self._answers.get(key, (None, None, []))[2].append(outcome)
            done.set()
            self.touch()
        if isinstance(outcome, LinkError):
            raise outcome
        return outcome


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *_arguments):
        pass  # never request lines nor keys

    def _body(self, limit: int) -> dict:
        if self.headers.get_content_type() != "application/json":
            raise LinkError(415, "La app mandó algo que el IDE no entiende.")
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= limit:
            self.close_connection = True
            raise LinkError(413, "Ese mensaje es demasiado grande.")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(body, dict):
            raise LinkError(422, "La app mandó algo que el IDE no entiende.")
        self._read = True
        return body

    def _answer(self):
        link = self.server.link
        self._read = False
        if not link._slots.acquire(blocking=False):
            status, payload = 503, {"error": "La PC está atendiendo demasiadas peticiones."}
        else:
            try:
                status, payload = link.handle(self.command, self.path, self.headers, self._body)
            except LinkError as exc:
                status, payload = exc.status, {"error": str(exc)}
            except (ValueError, RecursionError):
                status, payload = 422, {"error": "La app mandó algo que el IDE no entiende."}
            except Exception:
                traceback.print_exc()    # the phone is told to look at the PC: there must be something there to see
                status, payload = 500, {"error": "El IDE no pudo completar eso. Revisa la PC."}
            finally:
                link._slots.release()
        if self.command == "POST" and not self._read:
            self.close_connection = True    # its body is still in the pipe
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
        try:
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True

    do_GET = do_POST = _answer
