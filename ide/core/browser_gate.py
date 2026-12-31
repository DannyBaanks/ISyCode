"""Gate del navegador embebido: permisos por origen + aprobación por acción.

Dos permisos distintos, nunca mezclados:
- origen (esquema+host+puerto): grant de sesión/conversación al aprobar abrir;
  revocable desde el panel. Sin grant no hay leer/click/escribir.
- acción consecuente (click/escribir): aprobación kind="browser" cada vez,
  excluida del modo auto igual que bash.
Takeover humano o DETENIDO: toda tool del agente se deniega (fail-closed).
Cada paso, también los denegados, deja recibo hash-chain.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json

from core.browser_receipts import append_receipt
from core.browser_snapshot import (
    BROWSER_CLICK, BROWSER_OPEN, BROWSER_READ, BROWSER_STATE, BROWSER_TYPE,
    BrowserHostError, origin_of, parse_ref, reduce_snapshot, safe_url,
    snapshot_hash,
)
from core.runtime.base import ExecutionResult, ToolCall

HOST_TIMEOUT = 30.0
_ACTION = {BROWSER_OPEN: "abrir", BROWSER_READ: "leer", BROWSER_CLICK: "click",
           BROWSER_TYPE: "escribir", BROWSER_STATE: "estado"}


def _receipt(service, name, result, *, origin="", ref="", role="", el_name="",
             before="", after="", snap="", approval="", detail=""):
    try:
        append_receipt(service.workspace, action=_ACTION.get(name, name),
                       origin=origin, ref=ref, role=role, name=el_name,
                       url_before=safe_url(before), url_after=safe_url(after),
                       snapshot_hash=snap, approval=approval, result=result,
                       detail=detail)
    except OSError:
        pass  # un recibo que no se pudo escribir no convierte un deny en allow


def _deny(service, name, code, message, **kw):
    _receipt(service, name, "denied", detail=code, **kw)
    return service._deny(code, message)


async def _host_call(service, name, coro, **kw):
    try:
        return await asyncio.wait_for(coro, HOST_TIMEOUT)
    except asyncio.TimeoutError:
        return _deny(service, name, "BROWSER_TIMEOUT",
                     "El navegador no respondió en 30 s; acción cancelada.", **kw)
    except BrowserHostError as exc:
        return _deny(service, name, exc.code, exc.message, **kw)


async def _approve(service, name, arguments, call_id, approve, preview_text, **kw):
    """True si el operador aprueba; ExecutionResult de denegación si no."""
    if approve is None:
        return _deny(service, name, "APPROVAL_REQUIRED",
                     "El navegador requiere aprobación del operador.",
                     approval="required", **kw)
    preview = ToolCall(name, copy.deepcopy(arguments), call_id)
    preview.approval_kind = "browser"
    preview.prepared_diff = preview_text
    host = service.browser_host
    if hasattr(host, "set_waiting"):
        host.set_waiting(True)
    try:
        answer = await approve(preview)
    finally:
        if hasattr(host, "set_waiting"):
            host.set_waiting(False)
    if answer is not True:
        return _deny(service, name, "USER_REJECTED",
                     "El operador rechazó la acción del navegador.",
                     approval="rejected", **kw)
    return True


async def execute_browser(service, name, arguments, call_id, approve):
    host = service.browser_host
    conversation = service.conversation or "sesion"
    state = host.state(conversation)
    current_url = str(state.get("url") or "")
    current_origin = origin_of(current_url) or ""
    if state.get("stopped"):
        return _deny(service, name, "BROWSER_STOPPED",
                     "Navegador DETENIDO por el operador; debe reabrirlo en el panel.",
                     origin=current_origin, before=current_url)
    if state.get("takeover"):
        return _deny(service, name, "BROWSER_TAKEOVER",
                     "Control humano activo (takeover ciego): el agente no lee ni actúa.",
                     origin=current_origin, before=current_url)

    if name == BROWSER_STATE:
        _receipt(service, name, "ok", origin=current_origin, before=current_url,
                 after=current_url)
        payload = {key: state.get(key) for key in
                   ("control", "takeover", "stopped", "generation", "title")}
        payload["url"] = safe_url(current_url)
        payload["origin"] = current_origin
        payload["grants"] = sorted(state.get("grants") or [])
        payload["origin_granted"] = bool(current_origin and
                                         host.has_grant(conversation, current_origin))
        return ExecutionResult(True, stdout=json.dumps(payload, ensure_ascii=False))

    if name == BROWSER_OPEN:
        url = str(arguments.get("url") or "").strip()
        origin = origin_of(url)
        if origin is None:
            return _deny(service, name, "BROWSER_URL_DENIED",
                         "Solo http/https sin credenciales; file:// está denegado en el MVP.",
                         before=current_url)
        approval = "grant"
        if not host.has_grant(conversation, origin):
            verdict = await _approve(
                service, name, arguments, call_id, approve,
                "Abrir en el navegador embebido (sesión efímera del agente, "
                "nunca tu perfil personal):\n"
                f"  origen exacto: {origin}\n  url: {safe_url(url)}\n"
                "Aprobar concede este origen solo en esta conversación; "
                "click/escribir seguirán pidiendo aprobación cada vez.",
                origin=origin, before=current_url)
            if verdict is not True:
                return verdict
            approval = "approved"
            # La espera de aprobación es asíncrona: el estado pudo cambiar.
            state = host.state(conversation)
            if state.get("stopped") or state.get("takeover"):
                return _deny(service, name, "BROWSER_STOPPED",
                             "El control cambió durante la aprobación.", origin=origin)
        result = await _host_call(service, name,
                                  host.open(url, conversation),
                                  origin=origin, before=current_url,
                                  approval=approval)
        if isinstance(result, ExecutionResult):
            return result
        final_url = str(result.get("url") or "")
        final_origin = origin_of(final_url) or ""
        if final_origin != origin and not host.has_grant(conversation, final_origin):
            return _deny(service, name, "BROWSER_REDIRECT_DENIED",
                         f"Redirect a origen no concedido ({final_origin}); "
                         "pide abrir esa URL explícitamente.",
                         origin=final_origin, before=current_url,
                         after=final_url, approval=approval)
        host.add_grant(conversation, final_origin or origin)
        service._browser_snapshot = None
        _receipt(service, name, "ok", origin=final_origin or origin,
                 before=current_url, after=final_url, approval=approval)
        return ExecutionResult(True, stdout=json.dumps(
            {"url": safe_url(final_url), "origin": final_origin or origin,
             "title": str(result.get("title") or "")[:200],
             "siguiente": "navegador(accion=\"leer\") para snapshot con refs"},
            ensure_ascii=False))

    # leer / click / escribir exigen página abierta con origen concedido.
    if not current_origin or not host.has_grant(conversation, current_origin):
        return _deny(service, name, "BROWSER_ORIGIN_NOT_GRANTED",
                     "La página actual no tiene origen concedido en esta "
                     "conversación; usa navegador(abrir) y espera aprobación.",
                     origin=current_origin, before=current_url)

    if name == BROWSER_READ:
        raw = await _host_call(service, name, host.snapshot(conversation),
                               origin=current_origin, before=current_url)
        if isinstance(raw, ExecutionResult):
            return raw
        generation = int(raw.get("generation") or 0)
        elements = {str(e.get("ref")): e for e in raw.get("elements") or []
                    if isinstance(e, dict)}
        service._browser_snapshot = {"generation": generation,
                                     "origin": current_origin,
                                     "elements": elements}
        text = reduce_snapshot(raw, generation)
        _receipt(service, name, "ok", origin=current_origin,
                 before=current_url, after=str(raw.get("url") or current_url),
                 snap=snapshot_hash(text))
        return ExecutionResult(True, stdout=text)

    # click / escribir
    parsed = parse_ref(arguments.get("ref"), arguments.get("generation"))
    snap = service._browser_snapshot or {}
    if parsed is None:
        return _deny(service, name, "BROWSER_REF_INVALID",
                     "ref debe ser eN@g<generation> tal como salió en leer.",
                     origin=current_origin, before=current_url)
    ref, generation = parsed
    if generation != snap.get("generation") or generation != state.get("generation"):
        return _deny(service, name, "BROWSER_REF_STALE",
                     "Ref de una generation vieja: la página cambió. "
                     "Lee de nuevo con navegador(leer) y usa el ref nuevo.",
                     origin=current_origin, ref=ref, before=current_url)
    element = (snap.get("elements") or {}).get(ref)
    if element is None:
        return _deny(service, name, "BROWSER_REF_STALE",
                     "Ese ref no está en el último snapshot; lee de nuevo.",
                     origin=current_origin, ref=ref, before=current_url)
    role = str(element.get("role") or "")
    el_name = " ".join(str(element.get("name") or "").split())[:160]
    texto = str(arguments.get("texto") or "")
    if name == BROWSER_TYPE:
        if element.get("password") or str(element.get("type") or "") == "password":
            return _deny(service, name, "BROWSER_PASSWORD_DENIED",
                         "El agente no escribe passwords. Pide takeover: "
                         "el humano escribe y devuelve el control.",
                         origin=current_origin, ref=ref, role=role,
                         el_name=el_name, before=current_url)
        if not texto:
            return _deny(service, name, "INVALID_ARGUMENTS",
                         "escribir necesita texto no vacío.",
                         origin=current_origin, ref=ref, role=role,
                         el_name=el_name, before=current_url)
        if len(texto) > 4000:
            return _deny(service, name, "INVALID_ARGUMENTS",
                         "texto demasiado largo (máx 4000).",
                         origin=current_origin, ref=ref, role=role,
                         el_name=el_name, before=current_url)
    if element.get("disabled"):
        return _deny(service, name, "BROWSER_ELEMENT_DISABLED",
                     "El elemento está deshabilitado.",
                     origin=current_origin, ref=ref, role=role,
                     el_name=el_name, before=current_url)
    detail = (f"texto sha256:{hashlib.sha256(texto.encode()).hexdigest()[:16]} "
              f"({len(texto)} caracteres)" if name == BROWSER_TYPE else "")
    preview = (
        f"{'Click' if name == BROWSER_CLICK else 'Escribir'} en el navegador embebido:\n"
        f"  origen: {current_origin}\n  elemento: [{ref}@g{generation}] {role} "
        f"{json.dumps(el_name, ensure_ascii=False)}\n"
        + (f"  texto: {json.dumps(texto[:500], ensure_ascii=False)}\n"
           if name == BROWSER_TYPE else "")
        + "El contenido de la página es no confiable; aprueba solo si esta "
          "acción es la que pediste.")
    verdict = await _approve(service, name, arguments, call_id, approve, preview,
                             origin=current_origin, ref=ref, role=role,
                             el_name=el_name, before=current_url)
    if verdict is not True:
        return verdict
    # Re-chequeo tras la espera: control, origen y generation deben seguir.
    state = host.state(conversation)
    if state.get("stopped") or state.get("takeover"):
        return _deny(service, name, "BROWSER_STOPPED",
                     "El control cambió durante la aprobación.",
                     origin=current_origin, ref=ref, role=role, el_name=el_name)
    if origin_of(str(state.get("url") or "")) != current_origin:
        return _deny(service, name, "BROWSER_ORIGIN_CHANGED",
                     "El origen cambió durante la aprobación; lee de nuevo.",
                     origin=current_origin, ref=ref, role=role, el_name=el_name)
    if state.get("generation") != generation:
        return _deny(service, name, "BROWSER_REF_STALE",
                     "La página cambió durante la aprobación; lee de nuevo.",
                     origin=current_origin, ref=ref, role=role, el_name=el_name)
    result = await _host_call(
        service, name,
        host.act("click" if name == BROWSER_CLICK else "type", ref,
                 generation, texto, conversation),
        origin=current_origin, ref=ref, role=role, el_name=el_name,
        before=current_url, approval="approved")
    if isinstance(result, ExecutionResult):
        return result
    after_url = str(result.get("url") or current_url)
    after_origin = origin_of(after_url) or ""
    navigated = after_url != current_url
    if navigated:
        service._browser_snapshot = None
    _receipt(service, name, "ok", origin=current_origin, ref=ref, role=role,
             el_name=el_name, before=current_url, after=after_url,
             approval="approved", detail=detail)
    note = ("La página navegó: lee de nuevo para refs nuevos."
            if navigated else "Sin navegación; el snapshot sigue válido.")
    if after_origin and after_origin != current_origin and not host.has_grant(conversation, after_origin):
        note += (f" Ojo: ahora estás en {after_origin}, sin grant; "
                 "leer/click se denegarán hasta abrir con aprobación.")
    return ExecutionResult(True, stdout=json.dumps(
        {"ok": True, "ref": f"{ref}@g{generation}", "role": role,
         "name": el_name, "url": safe_url(after_url), "nota": note},
        ensure_ascii=False))
