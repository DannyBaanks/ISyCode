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
#: How long automatic reconnection keeps trying, from the first failure.
RETRY_WINDOW = 180.0
#: Retry instants (seconds after the first failure): every 5 s to 0:30,
#: every 10 s to 1:30, every 30 s to 3:00.
RETRY_OFFSETS = (5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 120, 150, 180)
_RATE = re.compile(r"rate.?limit|too many requests|quota", re.I)
_TPM = re.compile(r"tokens? per minute|tokens?/min|tpm\b|per.minute.*token", re.I)
_WAIT = re.compile(r"(?:retry|try again|wait)[^0-9]{0,24}(\d{1,6}(?:\.\d+)?)\s*(ms|m(?:in)?|s|$|\b)", re.I)
_CONTEXT = re.compile(r"context.{0,24}(?:length|window|limit)|too many tokens|maximum.{0,24}tokens.{0,40}prompt|prompt is too long", re.I)
_OUTPUT = re.compile(r"max_(?:completion_)?tokens|maxOutputTokens|num_predict", re.I)
_USAGE = re.compile(r"stream_options|include_usage", re.I)
_EFFORT = re.compile(r"effort|thinking.?level|\bthink(?:ing)?\b", re.I)
_VISION = re.compile(r"image_url|vision|multimodal|image input|does not support image|unsupported.*image", re.I)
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
        # Some gateways cap tokens per minute for the whole account, across
        # every model (measured on Adaption): switching model cannot help,
        # and the card must say so instead of offering that dead end.
        if host.endswith(RATE_LIMIT_AS_400) or _TPM.search(text):
            message = (f"{name} llegó al límite de tokens por minuto de tu cuenta (HTTP {status}). "
                       f"Cambiar de modelo dentro de {name} no lo evita: cada paso reenvía "
                       "la conversación completa y el límite es de la cuenta.")
        else:
            message = f"{name} puso un límite de uso (HTTP {status})."
        message += f" Pide esperar {wait_text(wait)}." if wait else " La reconexión automática sigue intentando."
        if signals.code in {"insufficient_quota", "billing_hard_limit_reached"}:
            kind, message = "credit", f"Tu cuenta de {name} se quedó sin saldo o cuota para {model}."
    elif status == 401:
        kind, message = "key", f"{name} no aceptó tu clave API (HTTP 401). Revísala en Conexiones."
    elif status == 402:
        kind, message = "credit", f"{name} pide saldo para usar {model} (HTTP 402). Elige otro modelo o recarga en su sitio."
    elif status == 403:
        kind, message = "access", f"Tu cuenta de {name} no tiene permiso para usar {model} (HTTP 403). Elige otro modelo."
    elif status in {400, 422} and _VISION.search(text + " " + signals.param):
        kind = "vision"
        message = (f"{model} no acepta imagenes en la peticion (HTTP {status}). "
                   "La captura se lee con FlowSight en texto; no se reintenta igual.")
    elif status in {400, 422} and getattr(config, "reasoning_effort", "") and _EFFORT.search(text + " " + signals.param):
        # Before the model check: "this model does not support reasoning_effort" names both.
        kind = "effort"
        message = (f"{model} no aceptó el effort «{config.reasoning_effort}» (HTTP {status}). "
                   "Elige otro nivel o déjalo en Automático.")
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


#: Failures waiting can fix. Auth, credit, permission, a missing model and a
#: malformed request fail fast with their real cause instead.
TRANSIENT = {"rate", "server", "transport", "timeout"}


def failure_kind(exc: Exception) -> str:
    if isinstance(exc, ProviderHTTPError):
        return exc.kind
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError) or getattr(exc, "code", "") == "PROVIDER_STREAM_INCOMPLETE":
        return "transport"
    return ""


def retry_wait(exc: Exception, elapsed: float = 0.0) -> float | None:
    """Seconds to wait before the next attempt, or None when waiting cannot help
    or the three minutes of reconnection are used up.

    ``elapsed`` is measured from the first failure of this model call, so the
    attempts land on RETRY_OFFSETS. A provider ``retry-after`` larger than the
    next slot wins: never retry before the provider asked, and if it asks for
    more than the window has left, give up to the manual card instead of
    pretending the schedule still applies.
    """
    if failure_kind(exc) not in TRANSIENT:
        return None
    elapsed = max(0.0, float(elapsed))
    target = next((float(offset) for offset in RETRY_OFFSETS if offset > elapsed + 0.001), None)
    if target is None:
        return None
    asked = getattr(exc, "wait", None)
    if asked is not None:
        target = max(target, elapsed + max(0.0, float(asked)))
    if target > RETRY_WINDOW + 0.001:
        return None
    return max(0.0, target - elapsed)


__all__ = ["ProviderHTTPError", "RETRY_OFFSETS", "RETRY_WINDOW", "TRANSIENT",
           "failure_kind", "http_failure", "retry_wait", "stream_failure", "wait_text"]
