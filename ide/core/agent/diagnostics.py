"""Allowlisted diagnostics without provider bodies, URLs, prompts or credentials."""
from __future__ import annotations

import json
import sqlite3

import httpx
from core.agent.providers.base import ProviderConfig, ProviderError
from core.agent.providers.failures import failure_kind, http_failure

# Host-written refusal messages that are safe and useful to show verbatim.
# Anything else stays generic: an arbitrary ValueError may carry user input,
# a path or a credential, and this card is not a log viewer.
_KNOWN_LOCAL = (
    "Configura una clave API", "Selecciona un provider configurado",
    "Esta conversación ya tiene un turno activo", "La conversación no existe",
    "El historial no puede atravesar enlaces simbólicos",
    "PROJECT_REQUIRED:", "Usa un nombre de", "Protocolo de provider no soportado",
    "Introduce un identificador de modelo válido", "Introduce un endpoint",
    "El puerto del endpoint", "El endpoint debe ser", "Timeout: entre",
    "El límite de salida", "Temperatura: entre", "Autenticación no soportada",
    "Los endpoints autenticados requieren HTTPS", "HTTP solo se admite",
    "La suscripción usa su conector", "Este protocolo",
    "No se pudo leer la configuración", "La configuración de providers",
    "max_turns debe ser",
)


def _config(agent) -> ProviderConfig:
    known = getattr(getattr(agent, "ctx", None), "provider_config", None)
    return known if isinstance(known, ProviderConfig) else ProviderConfig("El proveedor", "", "ese modelo", "")


def _body(response) -> bytes:
    try:
        return response.content[:65536]
    except httpx.StreamError:
        return b""


def agent_failure(exc: Exception, agent=None) -> dict:
    if isinstance(exc, ProviderError):
        code, message = exc.code, exc.public_message
    elif isinstance(exc, httpx.HTTPStatusError):
        failure = http_failure(_config(agent), exc.response.status_code, exc.response.headers, _body(exc.response))
        code, message = failure.code, failure.public_message
    elif isinstance(exc, httpx.TimeoutException):
        code, message = "PROVIDER_TIMEOUT", (
            f"{_config(agent).name} aceptó la petición, pero {_config(agent).model} dejó de contestar. "
            "Prueba con otro modelo; lo que ya había escrito se conserva.")
    elif isinstance(exc, httpx.TransportError):
        code, message = "PROVIDER_TRANSPORT", f"Se cortó la conexión con {_config(agent).name}. Lo que ya había escrito se conserva."
    elif isinstance(exc, json.JSONDecodeError):
        code, message = "INVALID_JSON", "Se recibió JSON inválido. La operación no pudo completarse."
    elif isinstance(exc, ValueError) and str(exc).startswith(_KNOWN_LOCAL):
        # A known local refusal (missing key, bad profile, busy conversation)
        # is not an internal error and often happens before any turn exists
        # to attach a diagnostic to: name it on the card itself.
        code, message = "LOCAL_CONFIG_ERROR", str(exc)
    elif isinstance(exc, (OSError, sqlite3.Error)):
        code, message = "LOCAL_STATE_ERROR", "No se pudo leer o guardar el estado local de la conversación. Revisa el disco y reintenta."
    else:
        code = "AGENT_INTERNAL_ERROR"
        message = f"El turno falló por un error interno ({type(exc).__name__}). El diagnóstico quedó guardado en la conversación."
    # Frame names/locations only. Never str(exc), request/response bodies or locals.
    frames, tb = [], exc.__traceback__
    while tb is not None:
        filename = tb.tb_frame.f_code.co_filename
        relative = filename.split("/core/", 1)[-1] if "/core/" in filename else filename.rsplit("/", 1)[-1]
        if relative and all(c.isalnum() or c in "_/.-" for c in relative):
            frames.append({"file": ("core/" + relative) if "/core/" in filename else relative, "line": tb.tb_lineno})
        tb = tb.tb_next
    state = getattr(agent, "retry_state", None)
    if code == "AGENT_INTERNAL_ERROR" and frames:
        message += f" Último punto: {frames[-1]['file']}:{frames[-1]['line']}."
    return {"type": "agent_failed", "code": code, "message": message, "exc_type": type(exc).__name__,
            "kind": failure_kind(exc),
            "retry": dict(state) if isinstance(state, dict) else {},
            "phase": getattr(agent, "phase", "initializing"),
            "step": getattr(agent, "turn", 0) + 1, "frames": frames[-6:]}
