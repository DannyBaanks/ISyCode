"""Subagentes de la IDE: motor, límites, gate y recibos.

El padre propone; el humano aprueba cada lanzamiento (kind=subagent, nunca
modo auto). Cada hijo corre con conversación propia y SIN heredar grants de
navegador/iPhone ni la raíz subagentes (profundidad 1, fail-closed). Sus
acciones sensibles siguen pidiendo tarjeta por el canal del padre; en
lanzamiento manual desde el panel, toda aprobación se deniega.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.runtime.base import ExecutionResult, ToolCall
from core.subagent_receipts import append_receipt
from core.token_usage import UsageBucket, estimated_cost_usd, normalize_usage, prices

SUBAGENT_LAUNCH = "isycode_subagent_launch"
SUBAGENT_LIST = "isycode_subagent_list"
SUBAGENT_STATUS = "isycode_subagent_status"
SUBAGENT_CANCEL = "isycode_subagent_cancel"
SUBAGENT_RESULT = "isycode_subagent_result"
SUBAGENT_TOOLS = {SUBAGENT_LAUNCH, SUBAGENT_LIST, SUBAGENT_STATUS,
                  SUBAGENT_CANCEL, SUBAGENT_RESULT}

MAX_CONCURRENT = 3
MAX_PER_PARENT = 8
MAX_TASK_CHARS = 12000
MAX_RESULT_CHARS = 24000
DEFAULT_MAX_STEPS = 12
MAX_STEPS = 50
DEFAULT_TIMEOUT_S = 300
MAX_TIMEOUT_S = 1800
DEFAULT_TOKEN_BUDGET = 64000
MAX_TOKEN_BUDGET = 1000000
TERMINAL = {"done", "failed", "cancelled", "timeout", "budget"}


@dataclass
class ChildRecord:
    id: str
    parent: str
    provider: str
    model: str
    mode: str
    task: str
    max_steps: int
    timeout_s: int
    token_budget: int
    usd_budget: float = 0.0
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    ended_at: float = 0.0
    last_event: str = "en cola"
    events: list = field(default_factory=list)
    result: str = ""
    error: str = ""
    usage: UsageBucket = field(default_factory=UsageBucket)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    budget_exceeded: bool = False
    _task: object = None
    _loop: object = None

    @property
    def cost_usd(self):
        return estimated_cost_usd(self.provider, self.model, self.usage)

    def elapsed_s(self) -> float:
        end = self.ended_at or time.time()
        return max(0.0, end - (self.started_at or self.created_at))

    def public(self, *, include_result=False) -> dict:
        cost = self.cost_usd
        data = {
            "id": self.id, "parent": self.parent, "provider": self.provider,
            "model": self.model, "mode": self.mode, "status": self.status,
            "task_preview": " ".join(self.task.split())[:240],
            "created_at": self.created_at, "started_at": self.started_at,
            "ended_at": self.ended_at, "elapsed_s": round(self.elapsed_s(), 1),
            "last_event": self.last_event, "events": list(self.events[-30:]),
            "max_steps": self.max_steps, "timeout_s": self.timeout_s,
            "token_budget": self.token_budget, "usd_budget": self.usd_budget,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "total_tokens": self.usage.total,
            "unknown_requests": self.usage.unknown_requests,
            "cost_usd": round(cost, 6) if cost is not None else None,
            "error": self.error[:1000],
        }
        if include_result:
            data["result"] = self.result[:MAX_RESULT_CHARS]
        return data


class SubagentManager:
    """Registro compartido por panel y agentes; seguro entre hilos/loops."""

    def __init__(self, workspace, max_concurrent=MAX_CONCURRENT):
        self.workspace = Path(workspace).resolve()
        self.max_concurrent = max(1, min(8, int(max_concurrent)))
        self._records: dict[str, ChildRecord] = {}
        self._lock = threading.Lock()
        self._seq = 0
        self._waiting: dict[str, None] = {}

    def prepare(self, *, parent, provider, model, mode, task, max_steps,
                timeout_s, token_budget, usd_budget=0.0) -> ChildRecord:
        with self._lock:
            alive = [r for r in self._records.values()
                     if r.parent == parent and r.status not in TERMINAL]
            if len(alive) >= MAX_PER_PARENT:
                raise ValueError(
                    f"SUBAGENT_LIMIT: ya hay {MAX_PER_PARENT} subagentes vivos "
                    "de esta conversación; cancela o espera.")
            self._seq += 1
            record = ChildRecord(
                id=f"sa{self._seq}-{uuid.uuid4().hex[:6]}", parent=str(parent),
                provider=str(provider), model=str(model), mode=str(mode),
                task=str(task), max_steps=int(max_steps),
                timeout_s=int(timeout_s), token_budget=int(token_budget),
                usd_budget=float(usd_budget or 0.0))
            self._records[record.id] = record
            # Poda: conserva terminales recientes para el panel.
            terminal = [r for r in self._records.values() if r.status in TERMINAL]
            for old in sorted(terminal, key=lambda r: r.ended_at)[:-40]:
                self._records.pop(old.id, None)
            return record

    def get(self, child_id) -> ChildRecord | None:
        with self._lock:
            return self._records.get(str(child_id or ""))

    def list(self, parent=None) -> list[dict]:
        with self._lock:
            rows = [r for r in self._records.values()
                    if parent is None or r.parent == parent]
        return [r.public() for r in sorted(rows, key=lambda r: r.created_at)]

    def _event(self, record: ChildRecord, text: str) -> None:
        text = " ".join(str(text).split())[:240]
        if not text:
            return
        with self._lock:
            record.last_event = text
            record.events.append(text)
            del record.events[:-60]

    def emit(self, record: ChildRecord, event: dict) -> None:
        kind = str((event or {}).get("kind") or "")
        if kind == "usage":
            usage = normalize_usage((event or {}).get("usage"))
            with self._lock:
                record.usage.record(usage)
                over_tokens = record.usage.total > record.token_budget
                cost = record.cost_usd
                over_usd = bool(record.usd_budget and cost is not None
                                and cost > record.usd_budget)
            if over_tokens or over_usd:
                record.budget_exceeded = True
                self._event(record, "presupuesto excedido; cancelando")
                self.cancel(record.id, reason="budget")
            return
        if kind == "tool":
            self._event(record, f"herramienta: {(event or {}).get('tool', '')}")
        elif kind == "progress":
            self._event(record, str((event or {}).get("phase") or "trabajando"))
        elif kind == "text":
            self._event(record, "escribiendo respuesta")
        elif kind == "approval":
            self._event(record, f"esperando aprobación: {(event or {}).get('tool', '')}")

    def cancel(self, child_id, reason="cancelled") -> bool:
        record = self.get(child_id)
        if record is None or record.status in TERMINAL:
            return False
        record.cancel_event.set()
        if reason == "budget":
            record.budget_exceeded = True
        task, loop = record._task, record._loop
        if task is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        self._event(record, "cancelación pedida")
        return True

    def cancel_all(self, parent=None) -> int:
        with self._lock:
            ids = [r.id for r in self._records.values()
                   if r.status not in TERMINAL
                   and (parent is None or r.parent == parent)]
        return sum(1 for child_id in ids if self.cancel(child_id))

    def _claim_slot(self, record) -> bool:
        # A worker can reach its loop before a sibling launched earlier.
        # Reserve in launch order and change state under the same lock.
        with self._lock:
            if record.cancel_event.is_set():
                raise asyncio.CancelledError()
            self._waiting.setdefault(record.id, None)  # run() also works without start()
            running = sum(r.status == "running" for r in self._records.values())
            if running >= self.max_concurrent or next(iter(self._waiting)) != record.id:
                return False
            self._waiting.pop(record.id)
            record.status = "running"
            record.started_at = time.time()
            return True

    def _receipt(self, record, action, result, detail="", approval=""):
        try:
            append_receipt(
                self.workspace, action=action, child=record.id,
                parent=record.parent, provider=record.provider,
                model=record.model, mode=record.mode, approval=approval,
                result=result, detail=detail, task=record.task,
                result_text=record.result, max_steps=record.max_steps,
                timeout_s=record.timeout_s, token_budget=record.token_budget,
                usd_budget=record.usd_budget,
                input_tokens=record.usage.input_tokens,
                output_tokens=record.usage.output_tokens,
                unknown_requests=record.usage.unknown_requests,
                cost_usd=record.cost_usd or 0.0)
        except OSError:
            pass  # el recibo no debe tumbar al hijo; el estado sigue visible

    async def run(self, record: ChildRecord, runner) -> ChildRecord:
        """runner(record, emit) -> str. Cola FIFO + timeout + presupuesto."""
        record._task = asyncio.current_task()
        record._loop = asyncio.get_running_loop()
        try:
            while not self._claim_slot(record):
                await asyncio.sleep(0.1)
            self._event(record, "corriendo")
            result = await asyncio.wait_for(
                runner(record, lambda event: self.emit(record, event)),
                timeout=record.timeout_s)
            with self._lock:
                record.result = str(result or "")[:MAX_RESULT_CHARS]
                record.status = "budget" if record.budget_exceeded else "done"
            self._event(record, "terminó" if record.status == "done" else "presupuesto")
        except asyncio.TimeoutError:
            with self._lock:
                record.status = "timeout"
                record.error = f"timeout de {record.timeout_s} s"
            self._event(record, record.error)
        except asyncio.CancelledError:
            with self._lock:
                record.status = "budget" if record.budget_exceeded else "cancelled"
                record.error = record.error or record.status
            self._event(record, record.status)
        except Exception as exc:  # el hijo falla solo; el padre recibe el error
            with self._lock:
                record.status = "failed"
                record.error = f"{type(exc).__name__}: {exc}"[:1000]
            self._event(record, "falló")
        finally:
            with self._lock:
                self._waiting.pop(record.id, None)
                record.ended_at = time.time()
                if record.status not in TERMINAL:
                    record.status = "failed"
            self._receipt(record, "fin", record.status, detail=record.error)
        return record

    def start(self, record: ChildRecord, runner) -> "_Started":
        """Corre al hijo en su propio hilo y su propio loop.

        El loop de quien lo lanza se cierra al terminar su turno. Un hijo que viviera ahí se
        quedaría "corriendo" para siempre y ocuparía su lugar.
        """
        future = concurrent.futures.Future()

        def work():
            try:
                asyncio.run(self.run(record, runner))
            except BaseException as exc:  # el estado y el recibo ya quedaron en run()
                future.set_exception(exc)
            else:
                future.set_result(record)

        thread = threading.Thread(target=work, name=f"subagente-{record.id}", daemon=True)
        with self._lock:
            self._waiting[record.id] = None
        try:
            thread.start()
        except RuntimeError as exc:
            with self._lock:
                self._waiting.pop(record.id, None)
                record.status = "failed"
                record.error = str(exc)[:1000]
                record.ended_at = time.time()
            self._receipt(record, "fin", "failed", detail=record.error)
            raise
        return _Started(future)


class _Started:
    """Un hijo lanzado: se puede esperar con await desde cualquier loop, o ignorar."""

    def __init__(self, future):
        self.future = future

    def __await__(self):
        return asyncio.wrap_future(self.future).__await__()


def approval_channel(approve):
    """Lleva la pregunta del hijo al loop del padre, que es el que sabe mostrar la tarjeta.

    Si el turno del padre ya terminó, o termina mientras espera, la respuesta es no.
    """
    home = asyncio.get_running_loop()

    async def ask(tool_call):
        if home.is_closed():
            return False
        question = approve(tool_call)
        try:
            asked = asyncio.run_coroutine_threadsafe(question, home)
        except RuntimeError:
            question.close()
            return False
        try:
            while not asked.done():
                if home.is_closed():
                    return False
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            asked.cancel()
            raise
        try:
            return asked.result()
        except (concurrent.futures.CancelledError, Exception):
            return False
    return ask


@dataclass
class SubagentHost:
    """Lo que el hilo del padre inyecta: manager + cómo correr un hijo."""
    manager: SubagentManager
    parent: str
    parent_provider: str
    parent_model: str
    parent_mode: str
    runner_factory: object  # callable(record, approve) -> async runner
    available: bool = True
    choose_model: object = None  # GUS only. A person binds one approved launch to its exact config.


def _deny(code, message):
    return ExecutionResult(False, stderr=message, returncode=1, error_code=code)


def _bounded_int(value, default, low, high, name):
    if value is None:
        return default
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name}: entero entre {low} y {high}.")
    return value


async def execute_subagent(service, name, arguments, call_id, approve, mode="coder"):
    host = getattr(service, "subagent_host", None)
    if host is None or not getattr(host, "available", False):
        return _deny("UNAVAILABLE_TOOL", "Subagentes disponibles solo en la IDE.")
    manager: SubagentManager = host.manager
    args = arguments if isinstance(arguments, dict) else {}
    if name == SUBAGENT_LIST:
        return ExecutionResult(True, stdout=json.dumps(
            {"subagentes": manager.list(parent=host.parent),
             "max_concurrentes": manager.max_concurrent}, ensure_ascii=False))
    if name in {SUBAGENT_STATUS, SUBAGENT_RESULT, SUBAGENT_CANCEL}:
        record = manager.get(args.get("id"))
        if record is None or record.parent != host.parent:
            return _deny("SUBAGENT_NOT_FOUND",
                         "No existe ese subagente en esta conversación.")
        if name == SUBAGENT_CANCEL:
            if record.status in TERMINAL:
                return ExecutionResult(True, stdout=json.dumps(
                    record.public(), ensure_ascii=False))
            if approve is None:
                return _deny("APPROVAL_REQUIRED", "Cancelar requiere aprobación.")
            preview = ToolCall(name, copy.deepcopy(args), call_id)
            preview.approval_kind = "subagent"
            preview.prepared_diff = (f"Cancelar subagente {record.id} "
                                     f"({record.provider} · {record.model})\n"
                                     f"Tarea: {' '.join(record.task.split())[:300]}")
            if await approve(preview) is not True:
                manager._receipt(record, "cancelar", "rechazado", approval="denegada")
                return _deny("USER_REJECTED", "El operador rechazó cancelar.")
            manager.cancel(record.id)
            manager._receipt(record, "cancelar", "pedido", approval="aprobada")
            return ExecutionResult(True, stdout=json.dumps(
                record.public(), ensure_ascii=False))
        if name == SUBAGENT_RESULT and record.status not in TERMINAL:
            return _deny("SUBAGENT_RUNNING",
                         f"{record.id} sigue {record.status}; pide estado o espera.")
        return ExecutionResult(True, stdout=json.dumps(
            record.public(include_result=name == SUBAGENT_RESULT),
            ensure_ascii=False))
    if name != SUBAGENT_LAUNCH:
        return _deny("UNAVAILABLE_TOOL", "Herramienta de subagentes desconocida.")
    # --- lanzar: validación fail-closed antes de pedir aprobación ---
    task = str(args.get("tarea") or "").strip()
    if not task or len(task) > MAX_TASK_CHARS:
        return _deny("INVALID_ARGUMENTS",
                     f"tarea: texto de 1 a {MAX_TASK_CHARS} caracteres.")
    provider = str(args.get("proveedor") or host.parent_provider or "").strip()
    model = str(args.get("modelo") or host.parent_model or "").strip()
    if not provider or not model or len(provider) > 80 or len(model) > 256:
        return _deny("INVALID_ARGUMENTS", "proveedor/modelo no válidos.")
    child_mode = str(args.get("modo") or host.parent_mode or "plan").strip().lower()
    if child_mode not in {"plan", "coder"}:
        return _deny("INVALID_ARGUMENTS", "modo: plan o coder.")
    if mode == "plan" and child_mode != "plan":
        return _deny("PLAN_MODE_WRITE_DENIED",
                     "PLAN solo lanza subagentes en PLAN (sin escalar permisos).")
    try:
        max_steps = _bounded_int(args.get("pasos"), DEFAULT_MAX_STEPS, 1, MAX_STEPS, "pasos")
        timeout_s = _bounded_int(args.get("timeout_s"), DEFAULT_TIMEOUT_S, 10, MAX_TIMEOUT_S, "timeout_s")
        token_budget = _bounded_int(args.get("presupuesto_tokens"), DEFAULT_TOKEN_BUDGET, 1000, MAX_TOKEN_BUDGET, "presupuesto_tokens")
    except ValueError as exc:
        return _deny("INVALID_ARGUMENTS", str(exc))
    usd_budget = args.get("presupuesto_usd")
    if usd_budget is None:
        usd_budget = 0.0
    if type(usd_budget) not in (int, float) or not 0 <= float(usd_budget) <= 100:
        return _deny("INVALID_ARGUMENTS", "presupuesto_usd: número entre 0 y 100.")
    usd_budget = float(usd_budget)
    if usd_budget and prices(provider, model) is None:
        return _deny("PRICE_UNKNOWN",
                     "Sin precio conocido para ese modelo no se puede acotar "
                     "en USD (fail-closed); usa presupuesto_tokens.")
    if approve is None:
        return _deny("APPROVAL_REQUIRED", "Lanzar un subagente requiere aprobación.")
    preview = ToolCall(name, copy.deepcopy(args), call_id)
    preview.approval_kind = "subagent"
    preview.prepared_diff = (
        f"Lanzar subagente ({child_mode}) con {provider} · {model}\n"
        f"Tarea: {' '.join(task.split())[:600]}\n"
        f"Límites: pasos<={max_steps} · timeout {timeout_s} s · "
        f"tokens<={token_budget}" + (f" · USD<={usd_budget}" if usd_budget else "") +
        f" · máx {manager.max_concurrent} concurrentes\n"
        "No hereda permisos de navegador ni iPhone y no lanza otros. Lo que pida "
        "permiso te sale en otra tarjeta; si este turno ya terminó, se niega.")
    selected = None
    if host.choose_model is not None:
        if set(args) != {"tarea", "modo"}:
            return _deny("INVALID_ARGUMENTS", "GUS solo puede proponer el encargo y el modo.")
        preview.name = "user.ask"
        preview.approval_kind = "gus_model"
        preview.force_ask = True
        preview.prepared_diff = (
            f"{task}\n\n{child_mode.upper()} · {max_steps} pasos · {timeout_s} s · {token_budget} tokens\n"
            f"El informe vuelve a GUS ({host.parent_provider} · {host.parent_model}). "
            "Sin acceso delegado al navegador, iPhone ni otros agentes.")
        selected = await host.choose_model(preview)
        accepted = selected is not None
        if accepted:
            provider, model = selected.name, selected.model
    else:
        accepted = await approve(preview) is True
    if not accepted:
        if host.choose_model is not None:
            return _deny("USER_REJECTED", "Encargo rechazado antes de elegir un modelo.")
        try:
            record = manager.prepare(parent=host.parent, provider=provider,
                                     model=model, mode=child_mode, task=task,
                                     max_steps=max_steps, timeout_s=timeout_s,
                                     token_budget=token_budget, usd_budget=usd_budget)
            record.status, record.ended_at = "cancelled", time.time()
            manager._receipt(record, "lanzar", "rechazado", approval="denegada")
        except ValueError:
            pass
        return _deny("USER_REJECTED", "El operador rechazó lanzar el subagente.")
    if selected is not None:
        if not service.settings.enabled(name) or not service.subagents_enabled or manager.workspace != service.workspace:
            return _deny("TOOL_DISABLED", "El proyecto o los permisos cambiaron mientras elegías el modelo.")
    try:
        record = manager.prepare(parent=host.parent, provider=provider,
                                 model=model, mode=child_mode, task=task,
                                 max_steps=max_steps, timeout_s=timeout_s,
                                 token_budget=token_budget, usd_budget=usd_budget)
    except ValueError as exc:
        return _deny("SUBAGENT_LIMIT", str(exc))
    manager._receipt(record, "lanzar", "aprobado", approval="aprobada")
    runner = (host.runner_factory(record, approval_channel(approve), selected)
              if selected is not None else host.runner_factory(record, approval_channel(approve)))
    manager.start(record, runner)
    return ExecutionResult(True, stdout=json.dumps(
        {"lanzado": record.public(),
         "nota": "Corre en segundo plano; usa estado/resultado con su id."},
        ensure_ascii=False))
