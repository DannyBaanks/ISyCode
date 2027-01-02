"""Plan/tareas y cola de prompts por conversación, persistentes en la IDE.

Fuente de verdad compartida por panel, composer y worker:
- el agente propone un plan (borrador) y solo actualiza estados si el humano
  lo aprobó en el panel; el humano edita/reordena/aprueba;
- steer = entra en el siguiente paso del turno vivo;
- queue = prompt completo para el siguiente turno.
Todo vive en .isycode-ide/plan-queue.json (privado, fuera de git), con lock
entre procesos y escritura atómica. Sin sesión no hay plan ni cola: fail-closed.
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path

from core.ide_state import atomic_write, project_state, state_lock
from core.runtime.base import ExecutionResult, ToolCall

PLAN_VIEW = "isycode_plan_view"
PLAN_PROPOSE = "isycode_plan_propose"
PLAN_UPDATE = "isycode_plan_update"
PLAN_TOOLS = {PLAN_VIEW, PLAN_PROPOSE, PLAN_UPDATE}

TASK_STATES = ("pending", "in_progress", "done", "blocked", "cancelled")
TASK_ICONS = {"pending": "[ ]", "in_progress": "[>]", "done": "[x]",
              "blocked": "[!]", "cancelled": "[-]"}
QUEUE_KINDS = ("steer", "queue")
QUEUE_ICONS = {"steer": "[->]", "queue": "[>>]"}
MAX_TASKS = 50
MAX_PENDING_STEER = 8
MAX_PENDING_QUEUE = 20
MAX_TEXT = 12000
MAX_QUEUE_ATTACHMENTS = 5
MAX_QUEUE_ATTACHMENT_BYTES = 8_000_000  # total por mensaje, como móvil
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _now() -> float:
    return time.time()


def _clean_text(value, *, limit=MAX_TEXT, field="texto") -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} vacío")
    if len(text) > limit:
        raise ValueError(f"{field} supera {limit} caracteres")
    return text


def _empty() -> dict:
    return {"plan": {"title": "", "status": "empty", "tasks": [],
                      "updated_at": 0, "approved_at": 0, "proposed_by": "",
                      "banner_dismissed_at": 0},
            "queue": []}


class PlanQueueStore:
    def __init__(self, workspace):
        self.workspace = Path(workspace).resolve()
        self.path = project_state(self.workspace) / "plan-queue.json"

    # -- persistencia ----------------------------------------------------
    def _load(self) -> dict:
        if not self.path.exists():
            return {"conversations": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"plan-queue.json ilegible: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("conversations"), dict):
            raise ValueError("plan-queue.json no tiene la forma esperada")
        return data

    def _save(self, data: dict) -> None:
        atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")

    @staticmethod
    def accepts(session) -> bool:
        """True for a saved conversation. A subagent has its own id and no queue of its own."""
        return bool(_SESSION_RE.match(str(session or "").strip()))

    @staticmethod
    def _check_session(session) -> str:
        session = str(session or "").strip()
        if not _SESSION_RE.match(session):
            raise ValueError("PLAN_SESSION_REQUIRED: se necesita una conversación guardada")
        return session

    def _mutate(self, session, fn):
        session = self._check_session(session)
        with state_lock(self.path.with_suffix(".lock")):
            data = self._load()
            conv = data["conversations"].setdefault(session, _empty())
            if not isinstance(conv.get("plan"), dict) or not isinstance(conv.get("queue"), list):
                conv = data["conversations"][session] = _empty()
            result = fn(conv)
            self._save(data)
            return copy.deepcopy(result)

    def snapshot(self, session) -> dict:
        session = self._check_session(session)
        with state_lock(self.path.with_suffix(".lock")):
            conv = self._load()["conversations"].get(session) or _empty()
            return copy.deepcopy(conv)

    def all_snapshots(self) -> dict:
        """Todos los planes/colas del workspace, por conversación (solo lectura)."""
        with state_lock(self.path.with_suffix(".lock")):
            data = self._load()
        out = {}
        for session, conv in data["conversations"].items():
            if isinstance(conv, dict) and isinstance(conv.get("plan"), dict)                     and isinstance(conv.get("queue"), list):
                out[str(session)] = copy.deepcopy(conv)
        return out

    # -- plan -------------------------------------------------------------
    def propose_plan(self, session, title, tasks, *, actor="agent") -> dict:
        title = _clean_text(title, limit=240, field="título del plan")
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("El plan necesita al menos una tarea")
        if len(tasks) > MAX_TASKS:
            raise ValueError(f"Máximo {MAX_TASKS} tareas por plan")
        cleaned = []
        for raw in tasks:
            if isinstance(raw, dict):
                text = _clean_text(raw.get("text"), limit=1000, field="tarea")
                note = str(raw.get("note") or "").strip()[:1000]
            else:
                text, note = _clean_text(raw, limit=1000, field="tarea"), ""
            cleaned.append({"id": uuid.uuid4().hex[:12], "text": text, "note": note,
                            "status": "pending", "updated_at": _now()})
        def apply(conv):
            conv["plan"] = {"title": title, "status": "draft", "tasks": cleaned,
                             "updated_at": _now(), "approved_at": 0,
                             "proposed_by": actor, "banner_dismissed_at": 0}
            return conv["plan"]
        return self._mutate(session, apply)

    def approve_plan(self, session) -> dict:
        def apply(conv):
            plan = conv["plan"]
            if not plan.get("tasks"):
                raise ValueError("No hay plan que aprobar")
            plan["status"] = "approved"
            plan["approved_at"] = _now()
            plan["banner_dismissed_at"] = 0
            plan["updated_at"] = _now()
            return plan
        return self._mutate(session, apply)

    def dismiss_plan_banner(self, session) -> dict:
        """[x] del banner 'Aprobaste el plan': cierre persistente de ese plan."""
        def apply(conv):
            conv["plan"]["banner_dismissed_at"] = _now()
            return conv["plan"]
        return self._mutate(session, apply)

    def reject_plan(self, session) -> dict:
        def apply(conv):
            plan = conv["plan"]
            if not plan.get("tasks"):
                raise ValueError("No hay plan que rechazar")
            plan["status"] = "rejected"
            plan["approved_at"] = 0
            plan["updated_at"] = _now()
            return plan
        return self._mutate(session, apply)

    def add_task(self, session, text) -> dict:
        text = _clean_text(text, limit=1000, field="tarea")
        def apply(conv):
            plan = conv["plan"]
            if len(plan["tasks"]) >= MAX_TASKS:
                raise ValueError(f"Máximo {MAX_TASKS} tareas por plan")
            if plan["status"] == "empty":
                plan.update(title="Plan de la conversación", status="draft",
                            proposed_by="human")
            task = {"id": uuid.uuid4().hex[:12], "text": text, "note": "",
                    "status": "pending", "updated_at": _now()}
            plan["tasks"].append(task)
            plan["updated_at"] = _now()
            return task
        return self._mutate(session, apply)

    def update_task(self, session, task_id, *, text=None, status=None, note=None,
                    actor="human") -> dict:
        def apply(conv):
            plan = conv["plan"]
            task = next((t for t in plan["tasks"] if t["id"] == task_id), None)
            if task is None:
                raise ValueError("Tarea no encontrada en esta conversación")
            if actor == "agent":
                if plan["status"] != "approved":
                    raise ValueError("PLAN_NOT_APPROVED: el humano debe aprobar el plan "
                                     "en Plan y cola antes de que actualices estados")
                if text is not None:
                    raise ValueError("El agente no reescribe tareas aprobadas; propón un plan nuevo")
            if text is not None:
                task["text"] = _clean_text(text, limit=1000, field="tarea")
            if status is not None:
                if status not in TASK_STATES:
                    raise ValueError("Estado de tarea no válido: " + ", ".join(TASK_STATES))
                task["status"] = status
            if note is not None:
                task["note"] = str(note).strip()[:1000]
            task["updated_at"] = _now()
            plan["updated_at"] = _now()
            return task
        return self._mutate(session, apply)

    def move_task(self, session, task_id, delta) -> dict:
        def apply(conv):
            tasks = conv["plan"]["tasks"]
            idx = next((i for i, t in enumerate(tasks) if t["id"] == task_id), None)
            if idx is None:
                raise ValueError("Tarea no encontrada")
            new = max(0, min(len(tasks) - 1, idx + (1 if delta > 0 else -1)))
            tasks.insert(new, tasks.pop(idx))
            conv["plan"]["updated_at"] = _now()
            return conv["plan"]
        return self._mutate(session, apply)

    def delete_task(self, session, task_id) -> dict:
        def apply(conv):
            tasks = conv["plan"]["tasks"]
            kept = [t for t in tasks if t["id"] != task_id]
            if len(kept) == len(tasks):
                raise ValueError("Tarea no encontrada")
            conv["plan"]["tasks"] = kept
            if not kept:
                conv["plan"]["status"] = "empty"
            conv["plan"]["updated_at"] = _now()
            return conv["plan"]
        return self._mutate(session, apply)

    # -- cola -------------------------------------------------------------
    def _clean_attachments(self, attachments) -> list[dict]:
        """Adjuntos staged: solo ruta/nombre/tamaño en la cola, nunca base64."""
        if not attachments:
            return []
        if len(attachments) > MAX_QUEUE_ATTACHMENTS:
            raise ValueError(f"Máximo {MAX_QUEUE_ATTACHMENTS} adjuntos por mensaje")
        from core.sensitive_paths import has_sensitive_path_part
        roots = [self.workspace, (project_state(self.workspace) / "attachments").resolve()]
        cleaned, total = [], 0
        for raw in attachments:
            path = Path(raw.get("path") if isinstance(raw, dict) else raw).resolve()
            rel = None
            for root in roots:
                try:
                    rel = path.relative_to(root); break
                except ValueError:
                    continue
            if rel is None or has_sensitive_path_part(rel):
                raise ValueError("Adjunto fuera del workspace/adjuntos de la sesión")
            if not path.is_file() or path.is_symlink():
                raise ValueError(f"Adjunto no encontrado: {path.name}")
            size = path.stat().st_size
            total += size
            if total > MAX_QUEUE_ATTACHMENT_BYTES:
                raise ValueError("Adjuntos superan 8 MB en total por mensaje")
            cleaned.append({"path": str(path), "name": path.name, "size": size})
        return cleaned

    def enqueue(self, session, text, kind="queue", attachments=None) -> dict:
        if kind not in QUEUE_KINDS:
            raise ValueError("Tipo de cola no válido: steer|queue")
        text = _clean_text(text, field="prompt encolado")
        cleaned = self._clean_attachments(attachments)
        def apply(conv):
            pending = [q for q in conv["queue"] if q["status"] == "pending"]
            limit = MAX_PENDING_STEER if kind == "steer" else MAX_PENDING_QUEUE
            if sum(1 for q in pending if q["kind"] == kind) >= limit:
                raise ValueError(f"Cola {kind} llena ({limit})")
            item = {"id": uuid.uuid4().hex[:12], "kind": kind, "text": text,
                    "attachments": cleaned,
                    "status": "pending", "created_at": _now(), "updated_at": _now()}
            conv["queue"].append(item)
            return item
        return self._mutate(session, apply)

    def pending(self, session, kind=None) -> list[dict]:
        queue = self.snapshot(session)["queue"]
        return [q for q in queue if q["status"] == "pending"
                and (kind is None or q["kind"] == kind)]

    def update_queue(self, session, item_id, *, text=None, kind=None) -> dict:
        def apply(conv):
            item = next((q for q in conv["queue"] if q["id"] == item_id), None)
            if item is None or item["status"] != "pending":
                raise ValueError("Ese prompt ya no está pendiente")
            if text is not None:
                item["text"] = _clean_text(text, field="prompt encolado")
            if kind is not None:
                if kind not in QUEUE_KINDS:
                    raise ValueError("Tipo de cola no válido: steer|queue")
                item["kind"] = kind
            item["updated_at"] = _now()
            return item
        return self._mutate(session, apply)

    def move_queue(self, session, item_id, delta) -> list[dict]:
        def apply(conv):
            queue = conv["queue"]
            idx = next((i for i, q in enumerate(queue)
                        if q["id"] == item_id and q["status"] == "pending"), None)
            if idx is None:
                raise ValueError("Ese prompt ya no está pendiente")
            step = 1 if delta > 0 else -1
            j = idx + step
            while 0 <= j < len(queue) and queue[j]["status"] != "pending":
                j += step
            if 0 <= j < len(queue):
                queue[idx], queue[j] = queue[j], queue[idx]
                queue[idx]["updated_at"] = queue[j]["updated_at"] = _now()
            return [q for q in queue if q["status"] == "pending"]
        return self._mutate(session, apply)

    def cancel_queue(self, session, item_id) -> dict:
        def apply(conv):
            item = next((q for q in conv["queue"] if q["id"] == item_id), None)
            if item is None or item["status"] != "pending":
                raise ValueError("Ese prompt ya no está pendiente")
            item["status"] = "cancelled"
            item["updated_at"] = _now()
            return item
        return self._mutate(session, apply)

    def claim_steers(self, session) -> list[dict]:
        """El worker reclama los steer pendientes en orden, una sola vez."""
        def apply(conv):
            claimed = []
            for item in conv["queue"]:
                if item["kind"] == "steer" and item["status"] == "pending":
                    item["status"] = "applied"
                    item["updated_at"] = _now()
                    claimed.append(item)
            return claimed
        return self._mutate(session, apply)

    def claim_next_queue(self, session, item_id=None) -> dict | None:
        def apply(conv):
            for item in conv["queue"]:
                if item["kind"] == "queue" and item["status"] == "pending" \
                        and (item_id is None or item["id"] == item_id):
                    item["status"] = "dispatched"
                    item["updated_at"] = _now()
                    return item
            return None
        return self._mutate(session, apply)

    def restore_queue(self, session, item_id) -> dict:
        """Despacho fallido antes de arrancar: vuelve a pendiente, al frente."""
        def apply(conv):
            idx = next((i for i, q in enumerate(conv["queue"])
                        if q["id"] == item_id), None)
            if idx is None:
                raise ValueError("Prompt encolado no encontrado")
            item = conv["queue"].pop(idx)
            item["status"] = "pending"
            item["updated_at"] = _now()
            conv["queue"].insert(0, item)
            return item
        return self._mutate(session, apply)


def format_plan(snapshot: dict) -> str:
    plan = snapshot.get("plan") or {}
    tasks = plan.get("tasks") or []
    if not tasks:
        return "[=] Sin plan en esta conversación. Propón uno con plan(accion='proponer', args={'titulo':..., 'tareas':[...]}) y el humano lo aprueba en Plan y cola."
    lines = [f"[=] Plan «{plan.get('title') or 'sin título'}» · {plan.get('status')}"]
    for task in tasks:
        icon = TASK_ICONS.get(task.get("status"), "[ ]")
        note = f" — {task['note']}" if task.get("note") else ""
        lines.append(f"{icon} {task['id']} · {task['text']}{note}")
    if plan.get("status") != "approved":
        lines.append("[!] Borrador sin aprobar: no actualices estados hasta que el humano apruebe en Plan y cola.")
    return "\n".join(lines)


async def execute_plan(service, name, arguments, call_id, approve, mode="coder"):
    """Herramientas del agente; proponer no ejecuta nada, aprobar es humano."""
    store = getattr(service, "plan_queue_store", None)
    session = getattr(service, "conversation", "")
    if store is None or not session:
        return ExecutionResult(False, stderr="PLAN_SESSION_REQUIRED: plan solo en una conversación guardada de la IDE",
                               returncode=1, error_code="PLAN_SESSION_REQUIRED")
    try:
        if name == PLAN_VIEW:
            return ExecutionResult(True, stdout=format_plan(store.snapshot(session)))
        if name == PLAN_PROPOSE:
            current = store.snapshot(session)["plan"]
            left = [t for t in current.get("tasks") or [] if t.get("status") in {"pending", "in_progress", "blocked"}]
            if current.get("status") == "approved" and left:
                # The person approved that plan: only the person puts another in its place.
                preview = ToolCall(name, copy.deepcopy(arguments), call_id)
                preview.approval_kind = "plan"
                tasks = arguments.get("tareas") if isinstance(arguments.get("tareas"), list) else []
                preview.prepared_diff = (
                    f"El agente quiere cambiar el plan que aprobaste, «{current.get('title') or 'sin título'}», "
                    f"con {len(left)} tarea(s) sin terminar, por este otro:\n\n{str(arguments.get('titulo') or '')[:240]}\n"
                    + "\n".join(f"- {str(t.get('text') if isinstance(t, dict) else t)[:300]}" for t in tasks[:MAX_TASKS])
                    + "\n\nSi aceptas, el nuevo queda como borrador en Plan y cola.")
                if approve is None or await approve(preview) is not True:
                    return ExecutionResult(False, returncode=1, error_code="PLAN_KEPT",
                                           stderr="PLAN_KEPT: la persona conserva el plan aprobado. Sigue con sus tareas.")
            plan = store.propose_plan(session, arguments.get("titulo"),
                                      arguments.get("tareas"), actor="agent")
            return ExecutionResult(True, stdout=format_plan({"plan": plan}) +
                                   "\n[>] Propuesto como borrador; pide al humano aprobarlo en Plan y cola.")
        if name == PLAN_UPDATE:
            task = store.update_task(session, str(arguments.get("id") or ""),
                                     status=arguments.get("estado"),
                                     note=arguments.get("nota"), actor="agent")
            return ExecutionResult(True, stdout=f"{TASK_ICONS.get(task['status'], '[ ]')} {task['id']} · {task['text']} · {task['status']}")
    except ValueError as exc:
        code = str(exc).split(":", 1)[0] if ":" in str(exc) else "PLAN_INVALID"
        return ExecutionResult(False, stderr=str(exc), returncode=1, error_code=code)
    return ExecutionResult(False, stderr="Herramienta de plan desconocida", returncode=1,
                           error_code="UNAVAILABLE_TOOL")
