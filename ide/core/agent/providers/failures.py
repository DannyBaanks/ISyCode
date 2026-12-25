"""Why a provider call failed, in words the user can act on, and whether to try again.

The provider's body is only read to classify the failure. It is never shown,
logged or stored: a gateway may echo the prompt, the URL or the key in it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

import httpx

from .base import ProviderError

# Hosts that send their rate limit as HTTP 400 (same list as the terminal).
RATE_LIMIT_AS_400 = ("adaptionlabs.ai",)
MAX_WAIT = 90.0
_RATE = re.compile(r"rate.?limit|too many requests|quota", re.I)
_WAIT = re.compile(r"(?:retry|try again|wait)[^0-9]{0,24}(\d{1,6}(?:\.\d+)?)\s*(ms|m(?:in)?|s|$|\b)", re.I)
_CONTEXT = re.compile(r"context.{0,24}(?:length|window|limit)|too many tokens|maximum.{0,24}tokens.{0,40}prompt|prompt is too long", re.I)
_OUTPUT = re.compile(r"max_(?:completion_)?tokens|maxOutputTokens|num_predict", re.I)
_USAGE = re.compile(r"stream_options|include_usage", re.I)
_NO_MODEL = re.compile(r"model.{0,80}(?:not found|does not exist|not exist|unknown|invalid|unavailable|not supported)|no such model|unknown model", re.I)
_FIELD = re.compile(r"[A-Za-z0-9_.\-\[\]]{1,80}\Z")


@dataclass(frozen=True)
class Signals:
    """What a body says, reduced to closed facts."""

    text: str = ""
    param: str = ""
    code: str = ""


def read_signals(body: bytes | str) -> Signals:
    try:
        data = json.loads(body)
    except (ValueError, TypeError, UnicodeDecodeError):
        raw = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body or "")
        return Signals(raw[:4000])
    if isinstance(data, list):
        data = data[0] if data else {}
    error = data.get("error", data) if isinstance(data, dict) else {}
    if not isinstance(error, dict):
        return Signals(str(error)[:4000])
    text = error.get("message") or error.get("detail") or data.get("message") or data.get("detail") or ""
    param, code = error.get("param"), error.get("code") or error.get("type") or error.get("status")
    return Signals((text if isinstance(text, str) else json.dumps(text))[:4000],
                   param if isinstance(param, str) and _FIELD.match(param) else "",
                   code if isinstance(code, str) and _FIELD.match(code) else "")


def wait_seconds(headers, text: str) -> float | None:
    """The wait the provider asks for, from its header or its own message."""
    raw = (headers.get("retry-after") or "") if headers is not None else ""
    try:
        if raw:
            return max(0.0, float(raw))
    except ValueError:
        pass
    found = _WAIT.search(text or "")
    if not found:
        return None
    value, unit = float(found.group(1)), (found.group(2) or "s").lower()
    return value / 1000 if unit == "ms" else value * 60 if unit.startswith("m") else value


class ProviderHTTPError(ProviderError):
    def __init__(self, code, message, *, status, kind, wait=None):
        super().__init__(code, message)
        self.status, self.kind, self.wait = status, kind, wait


def http_failure(config, status: int, headers, body: bytes | str) -> ProviderHTTPError:
    signals = read_signals(body)
    text, name, model = signals.text, config.name, config.model
    wait = wait_seconds(headers, text)
    host = httpx.URL(config.endpoint).host if config.endpoint else ""
    field = f" Campo rechazado: {signals.param}." if signals.param else ""
    kind, message = "request", f"{name} rechazó la petición (HTTP {status}).{field}"
    limited_400 = status == 400 and host.endswith(RATE_LIMIT_AS_400) and _RATE.search(text)
    if status == 429 or limited_400:
        kind = "rate"
        message = f"{name} puso un límite de uso (HTTP {status})." + (
            f" Pide esperar {wait_text(wait)}." if wait else " Espera un poco o cambia de modelo.")
        if signals.code in {"insufficient_quota", "billing_hard_limit_reached"}:
            kind, message = "credit", f"Tu cuenta de {name} se quedó sin saldo o cuota para {model}."
    elif status == 401:
        kind, message = "key", f"{name} no aceptó tu clave API (HTTP 401). Revísala en Conexiones."
    elif status == 402:
        kind, message = "credit", f"{name} pide saldo para usar {model} (HTTP 402). Elige otro modelo o recarga en su sitio."
    elif status == 403:
        kind, message = "access", f"Tu cuenta de {name} no tiene permiso para usar {model} (HTTP 403). Elige otro modelo."
    elif status in {404, 410} or _NO_MODEL.search(text):
        kind = "model"
        message = f"{name} no tiene disponible el modelo {model} (HTTP {status}). Elige otro de su lista."
    elif status == 413 or signals.code == "context_length_exceeded" or _CONTEXT.search(text):
        kind = "context"
        message = f"La conversación ya no cabe en {model} (HTTP {status})."
    elif status in {400, 422} and _USAGE.search(text + signals.param):
        kind = "usage_option"
    elif status in {400, 422} and _OUTPUT.search(text + signals.param):
        kind = "output_limit"
        message = f"{model} no acepta una salida de {config.max_tokens} tokens (HTTP {status}). Bájala en la pestaña Modelo."
    elif status in {408, 409, 425} or status >= 500:
        kind, message = "server", f"El servidor de {name} falló (HTTP {status})."
    return ProviderHTTPError(f"PROVIDER_HTTP_{status}", message, status=status, kind=kind, wait=wait)


def stream_failure(config, error) -> ProviderHTTPError:
    """An ``error`` object sent inside a stream that had started with HTTP 200."""
    signals = read_signals(json.dumps({"error": error}))
    status = error.get("code") if isinstance(error, dict) else None
    if type(status) is int and 400 <= status < 600:
        return http_failure(config, status, None, json.dumps({"error": error}))
    if _RATE.search(signals.text + signals.code):
        return http_failure(config, 429, None, json.dumps({"error": error}))
    detail = f" ({signals.code})" if signals.code else ""
    return ProviderHTTPError("PROVIDER_STREAM_ERROR", f"{config.name} cortó la respuesta de {config.model} con un error suyo{detail}.",
                             status=0, kind="server", wait=None)


def wait_text(seconds: float) -> str:
    seconds = max(1, round(seconds))
    return f"{seconds} s" if seconds < 120 else f"{round(seconds / 60)} min"


#: Attempts after the first one, by kind of failure.
RETRIES = {"rate": 4, "server": 3, "transport": 3, "timeout": 1}
_BACKOFF = {"rate": (5, 15, 30, 60), "server": (2, 6, 15), "transport": (1, 4, 10), "timeout": (1,)}


def failure_kind(exc: Exception) -> str:
    if isinstance(exc, ProviderHTTPError):
        return exc.kind
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError) or getattr(exc, "code", "") == "PROVIDER_STREAM_INCOMPLETE":
        return "transport"
    return ""


def retry_wait(exc: Exception, attempt: int) -> float | None:
    """Seconds to wait before attempt ``attempt + 1``, or None when retrying cannot help."""
    kind = failure_kind(exc)
    if attempt >= RETRIES.get(kind, 0):
        return None
    asked = getattr(exc, "wait", None)
    if asked is not None:
        return None if asked > MAX_WAIT else max(1.0, asked)
    return float(_BACKOFF[kind][attempt])


__all__ = ["ProviderHTTPError", "failure_kind", "http_failure", "retry_wait", "stream_failure", "wait_text"]
