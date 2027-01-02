"""Worker thread that runs the real Agent loop in its own asyncio loop.

The UI (Qt main thread) never touches asyncio. The worker emits Qt
signals with queued connections, so all painting happens in the main
thread. The Agent instance is built exactly like isyvm/agent_cli.py
builds it: same components, same order, same defaults.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
import time

from PySide6.QtCore import QThread, Signal

from core.agent import AgentContext, DEFAULT_SYSTEM_PROMPT
from core.command_grants import GrantStore
from core.conversations import ConversationService
from core.agent.diagnostics import agent_failure

from .bridge import ObservableAgent


class _AskEveryTime(GrantStore):
    """Ignore prior grants only for this worker. Leave the project store intact."""

    def allowed(self, identity):
        return False


class AgentWorker(QThread):
    approval_mode = "normal"
    text_chunk = Signal(str)
    reasoning_chunk = Signal(str)
    usage_reported = Signal(dict)
    traffic = Signal(int)
    progress = Signal(dict)
    tool_call = Signal(dict)
    tool_result = Signal(dict)
    approval_requested = Signal(str, str, dict, str)  # (approval_id, tool_name, args, diff_summary)
    agent_error = Signal(str)
    session_done = Signal(str)
    steer_applied = Signal(str)
    steer_leftover = Signal(str)

    def __init__(self, controller, prompt: str, provider: str, model: str,
                 max_turns: int | None = None, parent=None, session_id: str = "",
                 attachments: list[str] | None = None, compact_first: bool = False):
        super().__init__(parent)
        self._controller = controller
        self.prompt = prompt
        self.provider = provider
        self.model = model
        self.max_turns = max_turns
        self.attachments = list(attachments or [])
        self.compact_first = compact_first
        self._agent = None
        self.last_diagnostic: dict = {}
        self._cancelled = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._working_dir = controller.working_dir
        self._mode = controller.mode()
        self._plan_context = controller.plan_context()
        self._runtime = controller.runtime_registry
        self._resident = controller.resident_recorder
        self._provider_config = controller.provider_registry.get_config(provider, model)
        self._conversations = controller.conversations
        self._service = ConversationService(self._conversations)
        self._session_id = session_id
        self._approval_lock = threading.Lock()
        self._pending_approvals: dict[str, asyncio.Future] = {}
        self._last_progress = None
        self._progress_at = 0.0
        self._traffic_size, self._traffic_at = 0, 0.0
        self._reasoning_pending = ""
        self._reasoning_size = 0
        self._reasoning_truncated = False
        self._reasoning_handle = None
        self.allow_bash_session = False
        self._early_steers: list[str] = []
        self.gus_models = None

    def _count(self, chars: int, *, last=False) -> None:
        """Characters received, for the wave of the counter: at most twelve signals a second."""
        self._traffic_size += chars
        now = time.monotonic()
        if self._traffic_size and (last or now - self._traffic_at >= 0.08):
            self._traffic_at = now
            self.traffic.emit(self._traffic_size)
            self._traffic_size = 0

    def _on_progress(self, event: dict) -> None:
        self._count(event.get("size", 0))
        key = (event.get("phase"), event.get("step"))
        now = time.monotonic()
        if key != self._last_progress or now - self._progress_at >= 0.25:
            self._last_progress, self._progress_at = key, now
            self.progress.emit(event)

    def _flush_reasoning(self) -> None:
        if self._reasoning_handle is not None:
            self._reasoning_handle.cancel()
        self._reasoning_handle = None
        if self._reasoning_pending:
            self.reasoning_chunk.emit(self._reasoning_pending)
            self._reasoning_pending = ""

    def _on_reasoning(self, text: str) -> None:
        self._count(len(text))
        # Sin tope aqui: la burbuja muestra una ventana rodante con la cola
        # reciente; descartar en el hilo congelaba la caja a los 32 KB.
        self._reasoning_size += len(text.encode("utf-8"))
        self._reasoning_pending += text
        if self._reasoning_handle is None:
            self._reasoning_handle = self._loop.call_later(0.1, self._flush_reasoning)

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def working_dir(self):
        return self._working_dir

    @property
    def saved_turn_id(self) -> str:
        return self._service.turn_id

    def queue_steer(self, text: str, attachments=None) -> bool:
        """Steer from the GUI thread; persistente si hay sesión guardada."""
        if self._cancelled or not str(text).strip():
            return False
        if self._session_id:
            try:
                self._controller.plan_queue_store.enqueue(
                    self._session_id, str(text).strip(), kind="steer",
                    attachments=attachments)
                return True
            except ValueError:
                return False
        if self._agent is not None:
            return self._agent.queue_steer(text, attachments=attachments)
        if len(self._early_steers) >= 8:
            return False
        self._early_steers.append({"text": str(text).strip(),
                                   "attachments": list(attachments or [])})
        return True

    def waiting_steers(self) -> list[str]:
        """Instructions queued and not applied yet, to show them again on return."""
        if self._session_id:
            return [q["text"] for q in self._controller.plan_queue_store.pending(
                self._session_id, "steer")]
        return (self._agent.waiting_steers() if self._agent is not None
                else [q["text"] if isinstance(q, dict) else q for q in self._early_steers])

    def retry_now(self) -> bool:
        """Skip the reconnection wait if the provider did not ask for it."""
        agent = self._agent
        return bool(agent is not None and agent.request_retry_now())

    def cancel(self) -> None:
        with self._approval_lock:
            if self._cancelled:
                return
            self._cancelled = True
            # HostToolWorker shares cancellation but owns no chat session.
            manager = getattr(self._controller, "subagent_manager", None) if self._session_id else None
            if manager is not None:
                manager.cancel_all(parent=self._session_id)     # stopping the turn also stops what it launched
            loop = self._loop
            task = self._task
            pending = list(self._pending_approvals.values())
            if loop is not None and not loop.is_closed():
                def _cancel_all():
                    for fut in pending:
                        if not fut.done():
                            fut.cancel()
                    if task is not None and not task.done():
                        task.cancel()
                try:
                    loop.call_soon_threadsafe(_cancel_all)
                except RuntimeError:
                    pass

    def resolve_approval(self, approval_id: str, approved: bool | str) -> bool:
        """Called from Qt GUI thread to answer an approval request."""
        with self._approval_lock:
            if self._cancelled:
                return False
            loop = self._loop
            fut = self._pending_approvals.get(approval_id)
            if fut is None or loop is None or loop.is_closed() or fut.done():
                return False

            def answer():
                if not fut.done():
                    fut.set_result(approved)

            try:
                loop.call_soon_threadsafe(answer)
                return True
            except RuntimeError:
                return False

    def _on_agent_event(self, event: dict) -> None:
        if event["type"] == "tool_call":
            self.tool_call.emit(event)
        elif event["type"] == "tool_result":
            self.tool_result.emit(event)

    async def _choose_delegate(self, preview):
        from core.gus import choices
        answer = await self._handle_approval(preview)
        if self._cancelled:
            raise asyncio.CancelledError
        if answer is False:
            return None
        if not isinstance(answer, tuple) or answer not in choices(self.gus_models):
            raise ValueError("Elige un proveedor y un modelo de la lista para este encargo.")
        if self._controller.working_dir != self._working_dir or self._controller.mode() != self._mode:
            raise ValueError("Cambió el proyecto o el modo. Vuelve a proponer el encargo.")
        config = self._controller.provider_registry.get_config(*answer)
        if (config.name, config.model) != answer or config.provider_type == "claude":
            raise ValueError("El modelo elegido ya no está disponible.")
        return config

    async def _handle_approval(self, tool_call) -> bool | str | tuple:
        """Invoked by ObservableAgent when a modifying tool is proposed."""
        with self._approval_lock:
            if self._cancelled or self._loop is None or self._loop.is_closed():
                return False
            mode = getattr(self, "approval_mode", "normal")
            if getattr(tool_call, "force_ask", False):
                mode = "normal"  # subagente: tarjeta siempre, ni auto ni sesión bash
            kind = getattr(tool_call, "approval_kind", "")
            if mode == "auto":
                if kind not in {"bash", "share_output", "browser", "iphone", "subagent"}:  # navegador/iPhone/subagentes: nunca auto
                    return True
                # The switch of the Bash notice covers the command and what it prints.
                if kind in {"bash", "share_output"} and self.allow_bash_session:
                    return "conversation" if kind == "bash" else True
            if mode == "discover" and (
                tool_call.name == "isycode_mcp_discover" or (
                    tool_call.name == "isycode_motor"
                    and str(tool_call.arguments.get("motor", "")).strip().lower() == "hub_route"
                )
            ):
                return True
            # Approval identity is host-owned; provider tool ids can repeat.
            call_id = uuid.uuid4().hex
            fut = self._loop.create_future()
            self._pending_approvals[call_id] = fut

        tool_name = tool_call.name
        args = dict(tool_call.arguments or {})
        diff = getattr(tool_call, "prepared_diff", "(sin diff preparado)")
        args["proposal_id"] = getattr(tool_call, "proposal_id", "")
        args["before_sha256"] = getattr(tool_call, "before_sha256", None)
        args["approval_kind"] = getattr(tool_call, "approval_kind", "files")
        args["ask_every_time"] = mode == "ask"
        identity = getattr(tool_call, "command_identity", None)
        if identity is not None:
            args.update(argv=list(identity.argv), cwd=identity.cwd,
                        executable_sha256=identity.executable_sha256, profile_sha256=identity.profile)

        self.approval_requested.emit(call_id, tool_name, args, diff)
        self.progress.emit({"phase": "approval", "tool": tool_name})
        try:
            answer = await fut
            self.progress.emit({"phase": "tool", "tool": tool_name})
            return answer
        finally:
            with self._approval_lock:
                self._pending_approvals.pop(call_id, None)

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        with self._approval_lock:
            self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            task = loop.create_task(self._amain())
            with self._approval_lock:
                self._task = task
                cancelled = self._cancelled
            if cancelled:
                task.cancel()
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        finally:
            with self._approval_lock:
                self._loop = None
                self._task = None
                pending = list(self._pending_approvals.values())
                self._pending_approvals.clear()
            for fut in pending:
                if not fut.done():
                    fut.cancel()
            # A stream left half read closes its connection here, not on a loop that is gone.
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _amain(self) -> None:
        agent = None
        try:
            if self._cancelled:
                self.session_done.emit("")
                return
            sys_prompt = DEFAULT_SYSTEM_PROMPT
            if self.attachments:
                from core.attachment_router import build_hidden_attachment_prompt
                sys_prompt += build_hidden_attachment_prompt(self.attachments, workspace=self._working_dir)
            context = AgentContext(
                provider_name=self.provider,
                model=self.model,
                system_prompt=sys_prompt,
                working_dir=str(self._working_dir),
                max_turns=self.max_turns,
                mode=self._mode,
                plan_context=self._plan_context,
                session_id=self._session_id,
                provider_config=self._provider_config,
                compact_first=self.compact_first,
            )
            agent = ObservableAgent(
                context,
                self._controller.provider_registry,
                self._controller.policy_engine,
                self._runtime,
                self._controller.secret_broker,
                self._resident,
                on_event=self._on_agent_event,
                on_approval=self._handle_approval,
            )
            self._agent = agent
            agent.tool_execution.desktop_enabled = True
            agent.tool_execution.plan_enabled = bool(self._session_id)
            browser_host = getattr(self._controller, "browser_host", None)
            if browser_host is not None and getattr(browser_host, "available", False):
                agent.tool_execution.browser_enabled = True
                agent.tool_execution.browser_host = browser_host
            iphone_host = getattr(self._controller, "iphone_host", None)
            if iphone_host is not None and getattr(iphone_host, "available", False):
                agent.tool_execution.iphone_enabled = True
                agent.tool_execution.iphone_host = iphone_host
            agent.tool_execution.terminal_host = getattr(self._controller, "terminal_host", None)
            manager = getattr(self._controller, "subagent_manager", None)
            agent.gus = self.gus_models is not None
            if agent.gus and manager is None:
                raise ValueError("GUS necesita el servicio de subagentes del IDE.")
            if manager is not None:
                from core.subagents import SubagentHost
                from .subagent_runner import deny_approval, make_runner
                agent.tool_execution.subagents_enabled = True
                agent.tool_execution.subagent_host = SubagentHost(
                    manager=manager,
                    parent=self._session_id or agent.session_id,
                    parent_provider=self.provider, parent_model=self.model,
                    parent_mode=self._mode,
                    choose_model=self._choose_delegate if agent.gus else None,
                    runner_factory=make_runner(self._controller, deny_approval))
            if self.approval_mode == "ask":
                agent.tool_execution.grants = _AskEveryTime(self._working_dir)
            agent.on_progress = self._on_progress
            agent.on_reasoning = self._on_reasoning
            agent.on_usage = lambda event: self.usage_reported.emit(event)
            agent.steer_applied_hook = lambda text: self.steer_applied.emit(text)
            for item in self._early_steers:
                if isinstance(item, dict):
                    agent.queue_steer(item["text"], attachments=item.get("attachments"))
                else:
                    agent.queue_steer(item)
            self._early_steers = []
            stream = (self._service.run_agent(agent, self.prompt, attachments=self.attachments)
                      if self._session_id else agent.run(self.prompt))
            try:
                async for chunk in stream:
                    if self._cancelled:
                        break
                    self._count(len(chunk))
                    self.text_chunk.emit(chunk)
            finally:
                await stream.aclose()
                self._flush_reasoning()
            for text in getattr(agent, "steer_leftovers", []):
                self.steer_leftover.emit(text)
            self.session_done.emit(agent.session_id)
        except asyncio.CancelledError:
            self._flush_reasoning()
            self.session_done.emit(agent.session_id if agent else "")
        except Exception as exc:
            self._flush_reasoning()
            diagnostic = agent_failure(exc, agent)
            self.last_diagnostic = diagnostic
            if self._session_id and not getattr(exc, "isycode_recorded", False):
                try:
                    self._conversations.append_diagnostic(self._session_id, diagnostic)
                except Exception:
                    pass  # The card still names the cause; storage is best-effort here.
            self.agent_error.emit(f"{diagnostic['code']} · {diagnostic['message']} · paso {diagnostic['step']} · {diagnostic['phase']}")


class HostToolWorker(QThread):
    """Explicit host action with the same immutable approval channel as chat."""

    ready = Signal(object)
    progress = Signal(dict)
    failed = Signal(str)
    approval_requested = Signal(str, str, dict, str)
    cancel = AgentWorker.cancel
    resolve_approval = AgentWorker.resolve_approval
    _handle_approval = AgentWorker._handle_approval

    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self._session_id = ""
        self.operation = operation
        self._cancelled = False
        self._loop = self._task = None
        self._approval_lock = threading.Lock()
        self._pending_approvals = {}

    def run(self):
        loop = asyncio.new_event_loop()
        with self._approval_lock:
            self._loop = loop
        try:
            with self._approval_lock:
                if self._cancelled:
                    return
                task = loop.create_task(self.operation(self._handle_approval))
                self._task = task
            result = loop.run_until_complete(task)
            if not self._cancelled:
                self.ready.emit(result)
        except asyncio.CancelledError:
            pass
        except Exception:
            self.failed.emit("No se pudo completar la acción. Revisa el perfil aislado y el estado del proyecto.")
        finally:
            with self._approval_lock:
                self._loop = None
                self._task = None
                pending = list(self._pending_approvals.values())
                self._pending_approvals.clear()
            for fut in pending:
                if not fut.done():
                    fut.cancel()
            # A stream left half read closes its connection here, not on a loop that is gone.
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
