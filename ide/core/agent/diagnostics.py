"""Allowlisted diagnostics without provider bodies, URLs, prompts or credentials."""
from __future__ import annotations

import json
import httpx
from core.agent.providers.base import ProviderConfig, ProviderError
from core.agent.providers.failures import failure_kind, http_failure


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
        code, message = "PROVIDER_TIMEOUT", f"{_config(agent).name} no contestó a tiempo. Lo que ya había escrito se conserva."
    elif isinstance(exc, httpx.TransportError):
        code, message = "PROVIDER_TRANSPORT", f"Se cortó la conexión con {_config(agent).name}. Lo que ya había escrito se conserva."
    elif isinstance(exc, json.JSONDecodeError):
        code, message = "INVALID_JSON", "Se recibió JSON inválido. La operación no pudo completarse."
    else:
        code, message = "AGENT_INTERNAL_ERROR", "El turno falló por un error interno. Consulta el diagnóstico de la conversación."
    # Frame names/locations only. Never str(exc), request/response bodies or locals.
    frames, tb = [], exc.__traceback__
    while tb is not None:
        filename = tb.tb_frame.f_code.co_filename
        relative = filename.split("/core/", 1)[-1] if "/core/" in filename else ""
        if relative and all(c.isalnum() or c in "_/.-" for c in relative):
            frames.append({"file": "core/" + relative, "line": tb.tb_lineno})
        tb = tb.tb_next
    state = getattr(agent, "retry_state", None)
    return {"type": "agent_failed", "code": code, "message": message,
            "kind": failure_kind(exc),
            "retry": dict(state) if isinstance(state, dict) else {},
            "phase": getattr(agent, "phase", "initializing"),
            "step": getattr(agent, "turn", 0) + 1, "frames": frames[-6:]}
