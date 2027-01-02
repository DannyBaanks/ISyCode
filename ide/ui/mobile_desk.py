"""The window as the phone needs it: running turns, open questions, and a way to start, steer and stop.

Requests arrive in the threads of ``core.mobile_link``. Everything that touches the window crosses to
its thread here, one call at a time, so the phone and the person at the desk always see the same state.
"""
from __future__ import annotations

import json
import subprocess
import threading
from concurrent.futures import CancelledError, Future, TimeoutError as Late
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal

from core import mobile_tailscale as tailscale
from core.attachment_router import stage_attachment
from core.conversations import ConversationStore
from core.mobile_api import MobileApi
from core.mobile_link import Devices, LinkError, MobileLink
from core.mode import ModeController
from core.ui_preferences import UiPreferences

from .thread import AgentWorker
from .tool_presentation import present_tool, tool_prefix

DOING = {"provider_wait": "Esperando al modelo", "project": "Viendo el proyecto", "provider_activity": "Pensando",
         "tool_arguments": "Preparando una acción", "text": "Escribiendo", "reasoning": "Pensando",
         "finalizing": "Cerrando la respuesta", "approval": "Esperando tu permiso", "retrying": "Reintentando",
         "compacting": "Resumiendo la conversación", "stopping": "Deteniendo"}
KINDS = {"gus_model": "GUS · ¿Quién hace esta tarea?", "bash": "Ejecutar en Bash", "share_output": "Compartir esta salida con el modelo", "command": "Ejecutar comando",
         "browser": "Navegador del agente", "iphone": "iPhone del agente", "subagent": "Subagente",
         "mcp": "Herramienta de ISyMCP", "memory_disclosure": "Compartir memoria con el modelo", "plan": "Cambiar el plan"}


class MobileDesk(QObject):
    _asked = Signal(object)
    changed = Signal()          # a phone was paired or removed, or the service went up or down

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.link: MobileLink | None = None
        self.devices = Devices()
        self.address = ""
        self._opening = threading.Lock()
        self._asked.connect(self._run, Qt.ConnectionType.QueuedConnection)

    # --- the service ------------------------------------------------------------------------------
    def open(self) -> str:
        """Start the service and give it its private address. Slow: never from the window's thread."""
        with self._opening:
            net = tailscale.look()
            if not net.ready:
                raise tailscale.TailscaleError("Conecta Tailscale en esta computadora.")
            link = self.link
            if link is None or link.owner != net.login:
                if link is not None:
                    link.stop()
                from isycode_ide import __version__
                link = MobileLink(MobileApi(self), owner=net.login, devices=self.devices, version=__version__)
                link.paired = lambda _device: self.changed.emit()
                try:
                    link.start()
                except OSError:
                    raise tailscale.TailscaleError(
                        "Otra ventana del IDE ya está atendiendo a tu teléfono. Ciérrala o usa /movil ahí.") from None
                self.link = link
            self.address = tailscale.publish(net, link.port)
        self.changed.emit()
        return self.address

    def resume(self) -> None:
        """At start: a phone that is already connected finds the IDE without typing anything again."""
        if self.link is not None or not self.devices.all():
            return

        def work():
            try:
                self.open()
            except (tailscale.TailscaleError, OSError, RuntimeError):
                pass  # the phone says that the computer does not answer; /movil says why
        threading.Thread(target=work, daemon=True, name="movil-inicio").start()

    def close(self) -> None:
        link, self.link = self.link, None
        if link is not None:
            link.stop()

    def shut(self) -> None:
        """Everything off: no phones, no service, no address."""
        for device in self.devices.all():
            self.devices.remove(device["id"])
        self.close()
        self.address = ""

        def work():
            from core.mobile_link import PORT
            try:
                tailscale.withdraw(PORT)
            except tailscale.TailscaleError:
                pass
        threading.Thread(target=work, daemon=True, name="movil-fin").start()
        self.changed.emit()

    def revoke(self, identifier: str) -> None:
        if self.link is not None:
            self.link.revoke(identifier)
        else:
            self.devices.remove(identifier)
        self.changed.emit()

    def touch(self, *_ignored) -> None:
        if self.link is not None:
            self.link.touch()

    def follow(self, worker) -> None:
        for signal in (worker.text_chunk, worker.reasoning_chunk, worker.tool_call, worker.tool_result, worker.progress,
                       worker.approval_requested, worker.session_done, worker.agent_error, worker.steer_applied,
                       worker.finished):
            signal.connect(self.touch)

    # --- crossing to the window -------------------------------------------------------------------------
    def _run(self, job) -> None:
        action, answer = job
        if not answer.set_running_or_notify_cancel():
            return  # the phone gave up waiting: nothing happens later by surprise
        try:
            answer.set_result(action())
        except BaseException as exc:
            answer.set_exception(exc)

    def _here(self, action, seconds: float = 8):
        if QThread.currentThread() is self.thread():
            return action()
        answer: Future = Future()
        self._asked.emit((action, answer))
        try:
            return answer.result(seconds)
        except (Late, CancelledError):
            answer.cancel()
            raise LinkError(503, "El IDE está ocupado. Vuelve a intentarlo en un momento.") from None

    # --- what core.mobile_api asks for ---------------------------------------------------------------------
    def folders(self) -> list[dict]:
        rows = self._here(lambda: [
            {"path": group["folder"], "label": group["label"], "repo": group["repo"], "current": group["current"],
             "sessions": group["sessions"], "running": set(group["running"])} for group in self.window._conversation_groups()])
        for row in rows:
            row["mode"] = self.mode(row["path"])
        return rows

    def mode(self, folder: str) -> str:
        return ModeController(Path(folder)).current()

    def set_mode(self, folder: str, mode: str) -> None:
        def change():
            if self.window._running_in_folder(folder):
                raise LinkError(409, "El agente está trabajando en esa carpeta. El modo se cambia cuando termine.")
            ModeController(Path(folder)).set(mode)
            self.window._update_statusbar()
        self._here(change)

    def live(self, folder: str, session: str) -> dict | None:
        def look():
            worker = self.window._running_worker(folder, session)
            trail = getattr(worker, "trail", None)
            if worker is None or trail is None or trail.closed:
                return None
            progress = trail.progress
            phase, tool = progress.get("phase", "provider_wait"), progress.get("tool", "")
            doing = self.present(tool, {}, None)["title"] if phase == "tool" and tool else DOING.get(phase, "Trabajando")
            return {"queued": worker.waiting_steers(), "turn": worker.saved_turn_id or "", "prompt": worker.prompt, "items": list(trail.items),
                    "doing": doing, "stopping": bool(worker._cancelled)}
        return self._here(look)

    @staticmethod
    def present(name: str, arguments: dict, result: dict | None) -> dict:
        shown = present_tool(name, arguments, result)
        prefix = tool_prefix(name, arguments) + " · "
        title = shown["title"].removeprefix(prefix)
        return {"title": title, "summary": shown["summary"].replace(shown["title"], title)}

    def approvals(self) -> list[dict]:
        def look():
            rows = []
            asked = [(identifier, *entry[:4]) for identifier, entry in
                     (*self.window._waiting_approvals.items(), *self.window._asking.items())]
            for identifier, owner, tool, arguments, diff in asked:
                if owner is None or not owner.isRunning():
                    continue
                kind, detail = arguments.get("approval_kind") or "files", diff
                if kind == "command":
                    argv = arguments.get("argv", arguments.get("command", ""))
                    detail = "$ " + (" ".join(map(str, argv)) if isinstance(argv, list) else str(argv))
                path = self.window._event_path(arguments)
                rows.append({"id": identifier, "folder": str(Path(owner.working_dir).resolve()), "session": owner.session_id,
                             "kind": kind, "tool": tool, "path": path,
                             "title": KINDS.get(kind) or "Editar " + (Path(path).name or "archivo"),
                             "detail": detail or json.dumps(arguments, indent=2, ensure_ascii=False, default=str)})
            return rows
        return self._here(look)

    def choose_delegate(self, identifier: str, pair: tuple) -> bool:
        from core.gus import choices
        def choose():
            entry = self.window._waiting_approvals.get(identifier)
            if not entry:
                return False
            owner, _, args, _, card = entry
            if not owner or not owner.isRunning() or args.get("approval_kind") != "gus_model":
                return False
            if pair not in choices(owner.gus_models):
                raise LinkError(422, "Ese modelo no se ofreció con ese proveedor.")
            try:
                if card is not None:
                    if card._decided:
                        return False
                    card._choose(pair)
                    return card._decided
            except RuntimeError:
                pass
            self.window._waiting_approvals.pop(identifier, None)
            return owner.resolve_approval(identifier, pair)
        return self._here(choose)

    def answer(self, identifier: str, approve: bool) -> bool:
        """The same as pressing the button of the card, once. The phone never allows "for the whole conversation"."""
        def press():
            asking = self.window._asking.get(identifier)
            if asking is not None:
                dialog = asking[4]
                (dialog.accept if approve else dialog.reject)()
                return True
            entry = self.window._waiting_approvals.get(identifier)
            if entry is None:
                return False
            if approve and entry[2].get("approval_kind") == "gus_model":
                return False
            owner, card = entry[0], entry[4]
            try:
                if card is not None and not card._decided:
                    (card.approve_button if approve else card.reject_button).click()
                    return card._decided
            except RuntimeError:
                pass  # its transcript was cleared and the card went with it
            self.window._waiting_approvals.pop(identifier, None)
            return bool(owner and owner.resolve_approval(identifier, approve))
        return self._here(press)

    def models(self) -> dict:
        def look():
            window, defaults = self.window, self.window.controller.default_models()
            rows = []
            for name, values in window.controller.providers().items():
                kind = values.get("provider", "")
                if kind == "claude":
                    continue
                models = list(dict.fromkeys(filter(None, [values.get("model"), *window._discovered_models.get(name, []),
                                                          defaults.get(name) or defaults.get(kind)])))
                rows.append({"name": name, "models": models[:400],
                             "kind": "suscripción" if values.get("auth") == "subscription" else
                                     "local" if kind == "ollama" or values.get("auth") == "none" else "API"})
            return {"connections": rows, "provider": window.provider_combo.currentData() or "",
                    "model": window.model_combo.currentText().strip()}
        return self._here(look)

    def busy(self, folder: str) -> str:
        """Why Git has to wait in that folder. Empty when it does not."""
        def look():
            if self.window._agent_busy_for(folder):
                return "El agente está trabajando en esa carpeta. Espera a que termine."
            if self.window.github_panel._writing(folder):
                return "La PC está haciendo otra operación de Git en esa carpeta."
            return ""
        return self._here(look)

    def git_changed(self, folder: str) -> None:
        def refresh():
            window = self.window
            if Path(folder).resolve() == window.controller.working_dir.resolve():
                window.workspace.refresh_git_status()
                window.changes_panel.refresh()
                window._refresh_local_git_indicator()
            window.conversations_panel.refresh()
        self._here(refresh)

    def rename(self, folder: str, session: str, title: str) -> None:
        def change():
            try:
                self.window._set_conversation_title(folder, session, title)
            except ValueError as exc:
                raise LinkError(409, str(exc)) from None
        self._here(change)

    def delete(self, folder: str, session: str) -> None:
        def change():
            try:
                self.window._forget_conversation(folder, session)
            except ValueError as exc:
                raise LinkError(409, str(exc)) from None
        self._here(change)

    def stop(self, folder: str, session: str) -> None:
        def halt():
            worker = self.window._running_worker(folder, session)
            if worker is None:
                return
            if self.window._is_current_worker(worker):
                self.window._stop_agent()
            else:
                worker.cancel()
        self._here(halt)

    def send(self, folder: str, session: str, text: str, provider: str = "", model: str = "", files=(), *, gus=False) -> str:
        return self._here(lambda: self._send(Path(folder).resolve(), session, text, provider, model, files, gus), 20)

    def _send(self, folder: Path, session: str, text: str, provider: str, model: str, files, gus=False) -> str:
        window = self.window
        if folder in {Path.home().resolve(), Path("/")}:
            raise LinkError(409, "La carpeta personal no se abre como proyecto. Elige otra en la PC.")
        running = window._running_worker(folder, session)
        if running is not None:
            if gus and getattr(running, "gus_models", None) is None:
                raise LinkError(409, "Espera al fin del turno actual o abre otro chat para usar GUS.")
            if files:
                raise LinkError(409, "Mientras el agente trabaja solo recibe texto. Manda el archivo cuando termine.")
            if not running.queue_steer(text):
                raise LinkError(409, "Ya hay 8 mensajes esperando. Espera a que el agente lea alguno.")
            if window._is_current_worker(running):
                window._sync_plan_queue_ui()
            return session
        if window.github_panel._writing(str(folder)):
            raise LinkError(409, "La PC está haciendo una operación de Git en esa carpeta. Espera a que termine.")
        here = folder == window.controller.working_dir.resolve()
        if here and window._host_tool_busy():
            raise LinkError(409, "La PC está corriendo pruebas en esa carpeta. Espera a que terminen.")
        on_screen = bool(session) and here and session == window._session_id
        store = ConversationStore(folder)
        if not provider and on_screen and not window._provider_replacement_required:
            provider, model = window.provider_combo.currentData() or "", window.model_combo.currentText().strip()
        elif not provider:
            row = next((item for item in store.list() if item["id"] == session), None) or {}
            provider, model = row.get("provider") or "", row.get("model") or ""
            if not session or not provider:
                provider, model = window.provider_combo.currentData() or "", window.model_combo.currentText().strip()
        if not provider or not model:
            raise LinkError(409, "Elige un modelo para esta conversación.")
        try:
            config = window.controller.provider_registry.get_config(provider, model)
        except ValueError:
            raise LinkError(409, f"La conexión «{provider}» ya no está en el IDE. Elige otra.") from None
        if config.provider_type == "claude":
            raise LinkError(409, "Esa conexión de Claude ya no se usa. Elige otra.")
        if on_screen:
            self._send_on_screen(text, provider, model, files, gus)
            return session
        kept = self._keep(folder, files)    # first: a file that is refused must not leave an empty conversation behind
        if not session:
            session = store.create(branch=_branch(folder))
        controller = window.controller if here else self._controller_for(folder)
        try:
            steps = int(UiPreferences().load().get("max_turns", 0) or 0)
        except (OSError, ValueError):
            steps = 0
        worker = AgentWorker(controller, text, provider, model, max_turns=steps or None, session_id=session,
            attachments=kept or None)
        if gus:
            worker.gus_models = self.models()
        window._launch_worker(worker, text, provider, model)
        window.conversations_panel.refresh()
        return session

    @staticmethod
    def _keep(folder: Path, files) -> list[str]:
        try:
            return [str(stage_attachment(folder, raw_bytes=raw, filename=name)) for name, raw in files]
        except ValueError as exc:
            raise LinkError(422, f"{exc}.") from None

    def _send_on_screen(self, text: str, provider: str, model: str, files, gus=False) -> None:
        """The conversation that is open at the desk: it goes on there, in front of the person."""
        window = self.window
        if (window.provider_combo.currentData(), window.model_combo.currentText().strip()) != (provider, model):
            index = window.provider_combo.findData(provider)
            if index < 0:
                raise LinkError(409, f"La conexión «{provider}» ya no está en el IDE. Elige otra.")
            window.provider_combo.setCurrentIndex(index)
            if window.model_combo.findText(model) < 0:
                window.model_combo.addItem(model)
            window.model_combo.setCurrentText(model)
        chat = window.chat
        # What the person was writing or attaching at the desk is not part of this message.
        draft, cursor, held = chat.input.toPlainText(), chat.input.textCursor().position(), chat._pending_attachments
        chat._pending_attachments = [{"kind": "bytes", "raw": raw, "name": name} for name, raw in files]
        try:
            window._start_agent(text, gus=gus)
        finally:
            chat._pending_attachments = held
            chat._render_attachments_strip()
            if chat.input.toPlainText() != draft:
                chat.input.setPlainText(draft)
                place = chat.input.textCursor()
                place.setPosition(min(cursor, len(draft)))
                chat.input.setTextCursor(place)
        if window._running_worker(window.controller.working_dir, window._session_id) is None:
            raise LinkError(409, "El IDE no pudo empezar ese mensaje. Revisa la conversación en la PC.")

    def _controller_for(self, folder: Path):
        """Another project, with its own history, mode and policy, and the connections that the window already has."""
        from .app import AppController
        controller, main = AppController(folder), self.window.controller
        controller.provider_registry, controller.provider_service = main.provider_registry, main.provider_service
        controller.secret_broker, controller.policy_engine = main.secret_broker, main.policy_engine
        return controller


def _branch(folder: Path) -> str:
    try:
        name = subprocess.run(["git", "-C", str(folder), "rev-parse", "--abbrev-ref", "HEAD"],
                              capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if name == "HEAD" else name
