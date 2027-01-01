"""Host del iPhone (sin Qt): sesión, grants y transporte ISyMCP Hub.

El panel (ui/panels/iphone.py) es la cara humana; este host guarda el
estado que el gate del agente (core/iphone_gate.py) consulta:

- Sesión/espejo: solo el humano lo inicia (botón explícito), expira solo
  (SESSION_TTL_SECONDS) y al expirar/detener revoca los grants. El agente
  nunca inicia el espejo ni levanta el viewer/MJPEG: todo pasa por el hub
  ISyMCP (server "iphone"), polling acotado de iphone_screenshot.
- Grant por (conversación, dispositivo): lo concede la aprobación del
  operador en el primer uso de esa conversación; no cruza conversaciones
  ni proyectos (clear_grants al cambiar de workspace).
- Takeover: el humano toma el control y el agente queda ciego.
- Detener: global, revoca grants, para el espejo y exige reabrir.

Nunca se guarda una imagen en disco: el frame vive en memoria del panel
(latest frame) y la captura del agente viaja efímera al provider.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time

SESSION_TTL_SECONDS = 600.0  # 10 min de espejo por inicio explícito
SCREENSHOT_MAX_BYTES = 1_500_000
DEVICE_LABEL = "iphone"  # sin UDID: el grant es al dispositivo conectado

# Apps sensibles: el agente no lee elementos, no captura y no actúa con
# una de estas en primer plano (solo puede pedir botón Home para salir).
# Coincidencia por bundle exacto o token dentro del bundle/nombre.
DENIED_BUNDLES = {
    "com.google.gmail", "com.apple.preferences", "com.apple.wallet",
    "com.apple.passbook", "com.apple.keychainaccess",
    "com.apple.passwords", "com.paypal.ppmobile",
}
_DENIED_TOKENS = (
    "gmail", "preferences", "settings", "ajustes", "wallet", "passbook",
    "keychain", "password", "contrasena", "bank", "banca", "banco",
    "bbva", "santander", "banorte", "banamex", "citibanamex", "hsbc",
    "scotiabank", "inbursa", "azteca", "paypal", "spinbyoxxo",
    "mercadopago", "bitso", "protonmail", "yahoomail", "authenticator", "bitwarden",
)
# Nombres cortos: solo como palabra completa ("nu" no debe tocar "menu").
_DENIED_WORDS = {
    "nu", "klar", "stori", "storicard", "uala", "dimo",                         # dinero
    "mail", "correo", "mobilemail", "outlook",                                  # correo
    "mensajes", "messages", "mobilesms", "whatsapp", "telegram", "telegraph", "signal",  # traen codigos
    "authy", "1password", "2fas",                                               # llaves
}
#: Lo que contesta el telefono cuando no sabe que app esta abierta.
_UNKNOWN_APPS = {"", "unknown", "none", "null", "?", "desconocida"}


def is_unknown_app(bundle_or_name) -> bool:
    return str(bundle_or_name or "").strip().lower() in _UNKNOWN_APPS


def is_sensitive_app(bundle_or_name) -> bool:
    text = str(bundle_or_name or "").strip().lower()
    if not text:
        return False
    if text in DENIED_BUNDLES:
        return True
    compact = re.sub(r"[^a-z0-9]", "", text)
    return bool(_DENIED_WORDS & set(re.split(r"[^a-z0-9]+", text))) or any(token in compact for token in _DENIED_TOKENS)


_STATUS_SCREEN = re.compile(r"Screen:\s*(\d+)x(\d+)\s*points", re.I)


def parse_status(text) -> dict:
    """iphone_status (texto del daemon) -> dict acotado."""
    raw = str(text or "")
    foreground = ""
    wda_ready = False
    locked = None
    daemon = ""
    for line in raw.splitlines():
        low = line.strip().lower()
        if low.startswith("wda ready:"):
            wda_ready = low.split(":", 1)[1].strip() in {"true", "yes", "sí", "si"}
        elif low.startswith("locked:"):
            value = low.split(":", 1)[1].strip()
            locked = value not in {"unlocked", "false", "no"}
        elif low.startswith("foreground app:"):
            foreground = line.split(":", 1)[1].strip()[:160]
        elif low.startswith("daemon:"):
            daemon = line.split(":", 1)[1].strip()[:80]
    match = _STATUS_SCREEN.search(raw)
    width = int(match.group(1)) if match else 0
    height = int(match.group(2)) if match else 0
    return {"wda_ready": wda_ready, "locked": locked,
            "foreground": foreground, "daemon": daemon,
            "screen_width": width, "screen_height": height,
            "sensitive": is_sensitive_app(foreground)}


def hub_text(result) -> str:
    """Texto de un resultado hub sin arrastrar el base64 de la imagen."""
    if not isinstance(result, dict):
        return ""
    raw = result.get("raw") if isinstance(result.get("raw"), dict) else {}
    parts = [str(item.get("text") or "") for item in raw.get("content") or []
             if isinstance(item, dict) and item.get("type") == "text"]
    if parts:
        return "\n".join(parts)
    text = str(result.get("text") or "")
    # _extract_mcp_text vuelca la imagen como JSON: nunca devolver eso.
    if '"type": "image"' in text[:80] or text.startswith("{\"type\": \"image\""):
        return ""
    return text


def hub_image(result) -> tuple[bytes, str]:
    """(bytes, mime) de la imagen del resultado hub, o (b'', '')."""
    if not isinstance(result, dict):
        return b"", ""
    raw = result.get("raw") if isinstance(result.get("raw"), dict) else {}
    for item in raw.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "image" and item.get("data"):
            try:
                data = base64.b64decode(str(item["data"]), validate=False)
            except (ValueError, TypeError):
                return b"", ""
            return data, str(item.get("mimeType") or "image/jpeg")[:40]
    return b"", ""


def image_dimensions(data: bytes) -> tuple[int, int, str]:
    """(ancho, alto, mime) de JPEG/PNG sin dependencias; (0,0,'') si no."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return (int.from_bytes(data[16:20], "big"),
                int.from_bytes(data[20:24], "big"), "image/png")
    if data[:2] == b"\xff\xd8":  # JPEG: buscar SOF0/SOF2
        pos = 2
        while pos + 9 < len(data):
            if data[pos] != 0xFF:
                pos += 1
                continue
            marker = data[pos + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                height = int.from_bytes(data[pos + 5:pos + 7], "big")
                width = int.from_bytes(data[pos + 7:pos + 9], "big")
                return width, height, "image/jpeg"
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                pos += 2
                continue
            length = int.from_bytes(data[pos + 2:pos + 4], "big")
            if length < 2:
                break
            pos += 2 + length
    return 0, 0, ""


def letterbox_rect(view_w, view_h, image_w, image_h):
    """Rectángulo (x, y, w, h) de la imagen centrada con letterbox."""
    if min(view_w, view_h, image_w, image_h) <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    scale = min(view_w / image_w, view_h / image_h)
    w, h = image_w * scale, image_h * scale
    return ((view_w - w) / 2.0, (view_h - h) / 2.0, w, h)


def letterbox_to_points(px, py, view_w, view_h, image_w, image_h,
                        screen_w, screen_h):
    """Click en la vista -> puntos del iPhone, o None fuera de la imagen.

    La captura va en puntos (píxeles de captura = puntos), así que con
    image==screen es identidad escalada; si difieren, se mapea igual.
    """
    x0, y0, w, h = letterbox_rect(view_w, view_h, image_w, image_h)
    if w <= 0 or not (x0 <= px <= x0 + w and y0 <= py <= y0 + h):
        return None
    if screen_w <= 0 or screen_h <= 0:
        screen_w, screen_h = image_w, image_h
    return (round((px - x0) / w * screen_w, 1),
            round((py - y0) / h * screen_h, 1))


class IPhoneHostError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class IPhoneHost:
    """Estado de sesión/grants + llamadas hub. Seguro entre hilos."""

    def __init__(self, workspace=None, client=None, clock=time.monotonic):
        self.workspace = workspace
        self._client = client  # inyectable en tests (fake hub)
        self.client_injected = client is not None  # fake => sin MJPEG real
        self._clock = clock
        #: El panel lo pone para enseñar lo que hace el agente: (texto, [(x, y), ...] en puntos).
        self.on_agent = None
        self._lock = threading.Lock()
        self._mirroring = False
        self._stopped = False
        self._expired = False
        self._takeover = False
        self._waiting = False
        self._agent_active = 0
        self._expires_at = 0.0
        self._grants: set[tuple[str, str]] = set()
        self._foreground = ""
        self._screen = (0, 0)
        self._wda_ready = None
        self._locked = None

    # -- transporte ------------------------------------------------------
    @property
    def client(self):
        if self._client is None:
            from core.isymcp_hub_client import ISyMCPHubClient
            self._client = ISyMCPHubClient()
        return self._client

    @property
    def available(self) -> bool:
        try:
            return bool(self.client.available)
        except Exception:
            return False

    async def hub(self, tool, arguments=None, timeout=30.0) -> dict:
        result = await self.client.execute(
            "iphone", tool, arguments or {}, timeout=timeout)
        if not isinstance(result, dict):
            raise IPhoneHostError("IPHONE_HUB_ERROR", "El hub no devolvió resultado.")
        if not result.get("ok"):
            detail = str(result.get("error") or hub_text(result) or "error del hub")
            raise IPhoneHostError("IPHONE_HUB_ERROR", detail[:400])
        return result

    async def fetch_status(self) -> dict:
        status = parse_status(hub_text(await self.hub("iphone_status", {})))
        with self._lock:
            self._foreground = status["foreground"]
            self._wda_ready = status["wda_ready"]
            self._locked = status["locked"]
            if status["screen_width"] and status["screen_height"]:
                self._screen = (status["screen_width"], status["screen_height"])
        return status

    async def fetch_frame(self) -> dict:
        """Un frame del espejo humano: bytes en memoria, nunca a disco."""
        started = self._clock()
        result = await self.hub("iphone_screenshot", {}, timeout=30.0)
        latency_ms = (self._clock() - started) * 1000.0
        data, _mime = hub_image(result)
        width, height, mime = image_dimensions(data)
        if not data or not width or len(data) > SCREENSHOT_MAX_BYTES:
            raise IPhoneHostError("IPHONE_SCREENSHOT_FAILED",
                                  "La captura no produjo una imagen válida acotada.")
        return {"image": data, "mime": mime, "width": width, "height": height,
                "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "latency_ms": latency_ms, "captured_at": self._clock(),
                "note": hub_text(result)[:200]}

    # -- sesión humana ---------------------------------------------------
    def _check_expiry_locked(self):
        if self._mirroring and self._clock() >= self._expires_at:
            self._mirroring = False
            self._expired = True
            self._takeover = False
            self._waiting = False
            self._grants.clear()

    def start_session(self, ttl=SESSION_TTL_SECONDS):
        """Inicio explícito del humano; también reabre tras Detener."""
        with self._lock:
            self._stopped = False
            self._expired = False
            self._mirroring = True
            self._takeover = False
            self._waiting = False
            self._expires_at = self._clock() + max(30.0, float(ttl))

    def stop_mirror(self):
        with self._lock:
            self._mirroring = False
            self._takeover = False
            self._waiting = False
            self._grants.clear()

    def stop_all(self):
        """Detener global: revoca grants y exige reabrir el espejo."""
        with self._lock:
            self._stopped = True
            self._mirroring = False
            self._takeover = False
            self._waiting = False
            self._grants.clear()

    def clear_grants(self):
        with self._lock:
            self._grants.clear()

    def set_takeover(self, takeover: bool):
        with self._lock:
            self._check_expiry_locked()
            self._takeover = bool(takeover) and self._mirroring and not self._stopped
            if self._takeover:
                self._waiting = False

    def announce(self, text, points=()):
        if self.on_agent is not None:
            try:
                self.on_agent(str(text)[:120], [(float(x), float(y)) for x, y in points])
            except RuntimeError:
                pass    # el panel ya se cerró

    def set_waiting(self, waiting: bool):
        with self._lock:
            self._waiting = bool(waiting)

    def agent_begin(self):
        with self._lock:
            self._agent_active += 1

    def agent_end(self):
        with self._lock:
            self._agent_active = max(0, self._agent_active - 1)

    # -- grants ----------------------------------------------------------
    def has_grant(self, conversation) -> bool:
        with self._lock:
            self._check_expiry_locked()
            return (str(conversation or ""), DEVICE_LABEL) in self._grants

    def add_grant(self, conversation):
        with self._lock:
            self._check_expiry_locked()
            if self._mirroring and not self._stopped:
                self._grants.add((str(conversation or ""), DEVICE_LABEL))

    # -- estado ----------------------------------------------------------
    def control(self) -> str:
        with self._lock:
            self._check_expiry_locked()
            return self._control_locked()

    def _control_locked(self) -> str:
        if self._stopped or not self._mirroring:
            return "DETENIDO"
        if self._waiting:
            return "ESPERANDO"
        if self._agent_active:
            return "AGENTE"
        return "HUMANO"

    def state(self, conversation="") -> dict:
        with self._lock:
            self._check_expiry_locked()
            remaining = max(0.0, self._expires_at - self._clock()) \
                if self._mirroring else 0.0
            return {
                "available": self.available,
                "mirroring": self._mirroring, "stopped": self._stopped,
                "expired": self._expired, "takeover": self._takeover,
                "waiting": self._waiting, "control": self._control_locked(),
                "device": DEVICE_LABEL,
                "grant": (str(conversation or ""), DEVICE_LABEL) in self._grants,
                "grants": len(self._grants),
                "expires_in": round(remaining, 1),
                "foreground": self._foreground,
                "screen_width": self._screen[0], "screen_height": self._screen[1],
                "wda_ready": self._wda_ready, "locked": self._locked,
            }
