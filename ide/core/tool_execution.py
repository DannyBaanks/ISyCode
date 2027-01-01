"""Host authority shared by agent transports and explicit editor actions."""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path

from core import desktop_tools as desktop
from core import isycompact
from core.browser_snapshot import BROWSER_TOOLS
from core.iphone_gate import IPHONE_TOOLS
from core.subagents import SUBAGENT_TOOLS
from core.plan_queue import PLAN_TOOLS, PlanQueueStore
from core.policy import PolicyDecision, RuntimeLayer
from core.proposals import ProposalError, ProposalService
from core.resident import ResidentReader, SelfScanner
from core.runtime.base import ExecutionResult, ToolCall
from core.sensitive_paths import has_sensitive_path_part
from core.tool_settings import ToolSettings
from core.command_grants import GrantStore
from core.runtime.linux import CommandError
from core.isycode_tools import (
    ISyMemAccess,
    MUTATING_ISYCODE_TOOLS,
    READONLY_ISYCODE_TOOLS,
    execute_isycode_mcp_tool,
    execute_isycode_mutating_tool,
    execute_isycode_readonly_tool,
    isymem_root_candidates,
    normalize_isymem_request,
    preview_isycode_mutating_tool,
    resolve_isymem_root,
)


#: (folder, conversation, provider) that may read the shared memory until the IDE closes.
_MEMORY_GRANTS: set[tuple[str, str, str]] = set()


def describe_chain(arguments) -> str:
    """What an ExecuteChain will read, step by step, for the approval card."""
    steps = arguments.get("steps") if isinstance(arguments.get("steps"), list) else []
    lines, number = [], 0
    for group in steps:
        parallel = isinstance(group, list)
        for step in group if parallel else [group]:
            number += 1
            step = step if isinstance(step, dict) else {}
            values = json.dumps(step.get("arguments") or {}, ensure_ascii=False)
            lines.append(f"{number}. {step.get('server', '?')} · {step.get('tool', '?')}{'  (en paralelo)' if parallel else ''}")
            if values != "{}":
                lines.append("   " + (values if len(values) <= 300 else values[:300] + "…"))
    return f"Cadena de {number} lectura{'s' if number != 1 else ''} por ISyMCP:\n" + "\n".join(lines)


class ToolExecutionService:
    def __init__(self, workspace, policy, runtimes):
        self.workspace = Path(workspace).resolve()
        self.policy = policy
        self.runtimes = runtimes
        self.desktop_enabled = False
        # Navegador embebido: solo el host Qt con WebEngine lo enciende e
        # inyecta el panel como browser_host (core nunca importa Qt).
        self.browser_enabled = False
        self.browser_host = None
        self._browser_snapshots = {}  # por pestaña: refs/generation no se mezclan
        # iPhone real: solo el host Qt lo enciende e inyecta el panel/host
        # (core nunca importa Qt); la sesión la inicia el humano.
        # La terminal de la persona: el host la inyecta; el agente solo puede dejar un pedido.
        self.terminal_host = None
        self.iphone_enabled = False
        self.iphone_host = None
        # Subagentes: solo el host IDE lo enciende e inyecta manager+runner;
        # el hijo nace con esto apagado (profundidad 1).
        self.subagents_enabled = False
        self.subagent_host = None
        self.plan_enabled = False
        self.plan_queue_store = PlanQueueStore(self.workspace)
        self.settings = ToolSettings(self.workspace)
        self.proposals = ProposalService(self.workspace)
        self.on_event = None
        self._event_error = False
        self.grants = GrantStore(self.workspace)
        self.conversation = ""  # whose compacted text may be read back

    def _own_text(self, name, arguments):
        """The numbered text that compaction kept of THIS conversation, or None.

        The host's folder is closed to agent tools. This is its only opening: read-only,
        one conversation, one file name, no links. Without it the checkpoint cites lines
        that the model can never open.
        """
        raw = arguments.get("path")
        if name not in {"read", "grep"} or not self.conversation or not isinstance(raw, str):
            return None
        folder = self.workspace / ".isycode-ide" / "isycompact"
        text = None if folder.is_symlink() else isycompact.read_full_text(
            str(folder), self.conversation, os.path.abspath(self.workspace / raw))
        if text is None:
            return None
        if name == "read":
            return ExecutionResult(True, stdout=text)
        wanted = str(arguments.get("pattern") or "").casefold()
        if not wanted:
            return self._deny("PATTERN_REQUIRED", "Falta la palabra que quieres buscar.")
        found = [f"{number}: {line[:400]}" for number, line in enumerate(text.splitlines(), 1) if wanted in line.casefold()]
        more = f"\n[{len(found) - 80} líneas más; busca algo más preciso]" if len(found) > 80 else ""
        return ExecutionResult(True, stdout="\n".join(found[:80]) + more if found else "Sin coincidencias.")

    def _emit(self, kind, **metadata):
        if self.on_event is not None:
            try:
                self.on_event({"type": kind, **metadata})
            except Exception:
                # An event failure cannot turn an applied receipt into 'failed'.
                self._event_error = True

    def _deny(self, code, message, **evidence):
        return ExecutionResult(False, stderr=message, returncode=1,
                               error_code=code, evidence=evidence)

    @staticmethod
    def _requests_shared_memory(name, arguments):
        return (
            name == "isycode_isymem_recall"
            or (
                name == "isycode_motor"
                and str(arguments.get("motor", "")).strip().lower() == "historian"
            )
        )

    def _selected_isymem_root(self):
        candidates = isymem_root_candidates(self.workspace)
        return next(
            (memory_root for candidate in candidates
             if (memory_root := resolve_isymem_root(candidate)) is not None),
            None,
        )

    async def _authorize_shared_memory(self, name, arguments, call_id, actor,
                                       approve, provider_recipient):
        recall_arguments = arguments
        if name == "isycode_motor":
            recall_arguments = {
                "query": str(arguments.get("query", "")).strip() or self.workspace.name,
                "limit": 6,
            }
        try:
            query, project, limit = normalize_isymem_request(recall_arguments)
        except (TypeError, ValueError):
            return self._deny(
                "INVALID_ARGUMENTS",
                "La consulta de memoria contiene filtros no válidos.",
            )
        from core import isymem_cli
        shared = isymem_cli.command() is not None
        memory_root = None if shared else self._selected_isymem_root()
        if not shared:
            if memory_root is None:
                return None
            try:
                memory_root.relative_to(self.workspace)
                return None
            except ValueError:
                pass
        if actor != "AGENT":
            return self._deny(
                "MEMORY_ACCESS_DENIED",
                "El banco externo solo puede leerse para un provider aprobado del agente.",
            )
        recipient = str(provider_recipient or "").strip()
        if (
            not recipient
            or len(recipient) > 128
            or any(ord(character) < 32 for character in recipient)
        ):
            return self._deny(
                "MEMORY_PROVIDER_REQUIRED",
                "La memoria externa requiere identificar el provider destinatario.",
            )
        grant = (str(self.workspace), self.conversation, recipient)
        if shared and self.conversation and grant in _MEMORY_GRANTS:
            return ISyMemAccess(self.workspace, None, recipient, query, project, limit)
        if approve is None:
            return self._deny(
                "APPROVAL_REQUIRED",
                "La memoria externa requiere aprobación para este proyecto, banco y provider.",
            )
        preview = ToolCall(name, copy.deepcopy(arguments), call_id)
        preview.approval_kind = "memory_disclosure"
        preview.prepared_diff = (
            "Compartir extractos de memoria externa:\n"
            f"  workspace: {json.dumps(str(self.workspace), ensure_ascii=False)}\n"
            f"  memory_root: {json.dumps(str(memory_root), ensure_ascii=False)}\n"
            f"  provider: {json.dumps(recipient, ensure_ascii=False)}\n"
            f"  query: {json.dumps(query, ensure_ascii=False)}\n"
            f"  project: {json.dumps(project, ensure_ascii=False)}\n"
            f"  limit: {limit}"
        )
        if shared:
            asked = str(recall_arguments.get("slug") or query or project or "lista de proyectos")
            preview.prepared_diff = (
                f"Dejar que {recipient} lea tu memoria compartida (ISyMem)"
                + (" en esta conversación, sin volver a preguntar:\n" if self.conversation else ":\n")
                + f"  proyecto abierto: {json.dumps(str(self.workspace), ensure_ascii=False)}\n"
                f"  primera consulta: {json.dumps(asked[:300], ensure_ascii=False)}")
        if await approve(preview) is not True:
            return self._deny(
                "USER_REJECTED",
                "El operador rechazó compartir memoria externa con este provider.",
            )
        if shared:
            if self.conversation:
                _MEMORY_GRANTS.add(grant)
            return ISyMemAccess(self.workspace, None, recipient, query, project, limit)
        current_root = self._selected_isymem_root()
        if current_root != memory_root:
            return self._deny(
                "MEMORY_ROOT_CHANGED",
                "El banco de memoria cambió después de la aprobación.",
            )
        return ISyMemAccess(
            self.workspace, memory_root, recipient, query, project, limit,
        )

    def _gate(self, name, arguments, mode, actor, plan):
        if name in BROWSER_TOOLS:
            if not self.browser_enabled or self.browser_host is None or actor != "AGENT":
                return self._deny("UNAVAILABLE_TOOL",
                                  "Navegador disponible solo en la IDE con QtWebEngine.")
            if mode not in {"plan", "coder"}:
                return self._deny("INVALID_MODE", "El modo del agente no es válido.")
            from core.isycode_tools import MUTATING_ISYCODE_TOOLS as _MUT
            if mode == "plan" and name in _MUT:
                return self._deny("PLAN_MODE_WRITE_DENIED",
                                  "PLAN no abre, actúa, captura ni cierra en el navegador; "
                                  "leer/estado solo sobre página ya aprobada.")
            if not self.settings.enabled(name):
                return self._deny("TOOL_DISABLED",
                                  "La herramienta está desactivada en este proyecto.")
            # Red explícita y acotada: la policy genérica NETWORK sigue denegada;
            # la única salida es este navegador efímero con grant por origen +
            # aprobación por acción (core/browser_gate.py) y recibos.
            return PolicyDecision(True, RuntimeLayer.LAYER_A,
                                  "Navegador embebido: origen concedido + aprobación por acción")
        if name in IPHONE_TOOLS:
            if not self.iphone_enabled or self.iphone_host is None or actor != "AGENT":
                return self._deny("UNAVAILABLE_TOOL",
                                  "iPhone disponible solo en la IDE con panel iPhone.")
            if mode not in {"plan", "coder"}:
                return self._deny("INVALID_MODE", "El modo del agente no es válido.")
            from core.isycode_tools import MUTATING_ISYCODE_TOOLS as _MUT_IPHONE
            if mode == "plan" and name in _MUT_IPHONE:
                return self._deny("PLAN_MODE_WRITE_DENIED",
                                  "PLAN no captura ni actúa en el iPhone; "
                                  "estado/elementos solo con grant ya concedido.")
            if not self.settings.enabled(name):
                return self._deny("TOOL_DISABLED",
                                  "La herramienta está desactivada en este proyecto.")
            # Salida acotada al iPhone vía hub ISyMCP: sesión humana + grant
            # por conversación + aprobación por acción (core/iphone_gate.py).
            return PolicyDecision(True, RuntimeLayer.LAYER_A,
                                  "iPhone: sesión humana + grant + aprobación por acción")
        if name == "isycode_terminal_request":
            if self.terminal_host is None or actor != "AGENT":
                return self._deny("UNAVAILABLE_TOOL", "La terminal de la persona solo está en la IDE.")
            if mode != "coder":
                return self._deny("PLAN_MODE_WRITE_DENIED", "PLAN no pide comandos; escribe en el plan qué habría que correr.")
            if not self.settings.enabled(name):
                return self._deny("TOOL_DISABLED", "La herramienta está desactivada en este proyecto.")
            return PolicyDecision(True, RuntimeLayer.LAYER_A, "Pedido a la terminal de la persona: no ejecuta nada")
        if name in SUBAGENT_TOOLS:
            if not self.subagents_enabled or self.subagent_host is None or actor != "AGENT":
                return self._deny("UNAVAILABLE_TOOL",
                                  "Subagentes disponibles solo en la IDE.")
            if mode not in {"plan", "coder"}:
                return self._deny("INVALID_MODE", "El modo del agente no es válido.")
            from core.isycode_tools import MUTATING_ISYCODE_TOOLS as _MUT_SUB
            if mode == "plan" and name == "isycode_subagent_cancel":
                return self._deny("PLAN_MODE_WRITE_DENIED",
                                  "PLAN no cancela subagentes; lanzar solo en modo plan.")
            if not self.settings.enabled(name):
                return self._deny("TOOL_DISABLED",
                                  "La herramienta está desactivada en este proyecto.")
            return PolicyDecision(True, RuntimeLayer.LAYER_A,
                                  "Subagentes: aprobación por lanzamiento + límites + recibos")
        if name in PLAN_TOOLS:
            if not self.plan_enabled or actor != "AGENT" or not self.conversation:
                return self._deny("PLAN_SESSION_REQUIRED",
                                  "Plan disponible solo en una conversación guardada de la IDE.")
            if mode not in {"plan", "coder"}:
                return self._deny("INVALID_MODE", "El modo del agente no es válido.")
            if not self.settings.enabled(name):
                return self._deny("TOOL_DISABLED",
                                  "La herramienta está desactivada en este proyecto.")
            # Proponer no ejecuta nada y actualizar exige plan aprobado por el
            # humano (core/plan_queue.py): no hay tarjeta porque no hay efecto
            # fuera del panel; la aprobación vive en Plan y cola.
            return PolicyDecision(True, RuntimeLayer.LAYER_A,
                                  "Plan visible: borrador del agente, aprobación humana")
        if name in {"isycode_mcp_execute", "isycode_mcp_chain", "isycode_mcp_discover", "isycode_mcp_describe"}:
            from core.managers import mcp_denied, mcp_targets
            # One rule for the server of the call and for each step it carries, at any depth.
            for server, tool in mcp_targets(arguments):
                if any(part is not None and not isinstance(part, str) for part in (server, tool)):
                    return self._deny("MCP_TARGET_INVALID", "server y tool deben ir escritos en cada paso, no como referencia.")
                if mcp_denied(self.workspace, server or ""):
                    return self._deny("MCP_PERMISSION_DENIED",
                                      f"El servidor MCP '{server}' está bloqueado en este proyecto (ISyMCP → Servidores MCP).")
                if name in {"isycode_mcp_execute", "isycode_mcp_chain"} and (
                        str(server or "").strip().casefold() == "iphone"
                        or str(tool or "").strip().casefold().startswith("iphone_")):
                    # The hub would skip the session, the grant and the list of private apps.
                    return self._deny("IPHONE_GATE_REQUIRED",
                                      "El iPhone solo se usa con la raíz iphone "
                                      "(sesión humana, grant y aprobación por acción).")
            if name == "isycode_mcp_execute" and str(arguments.get("tool") or "").strip().casefold() == "executechain":
                return self._deny("CHAIN_REQUIRED", "Para encadenar usa isymcp(accion='cadena', args={'steps':[...],'select':{...}}).")
        if name in {desktop.CI, desktop.BASH} or name.startswith("local_"):
            if not self.desktop_enabled or actor != "AGENT" or mode not in {"plan", "coder"}:
                return self._deny("UNAVAILABLE_TOOL", "Disponible solo en el IDE.")
            if mode != "coder" and name != desktop.CI:
                return self._deny("PLAN_MODE_WRITE_DENIED", "Bash y las herramientas locales requieren Coder.")
        if actor == "AGENT":
            if mode not in {"plan", "coder"}:
                return self._deny("INVALID_MODE", "El modo del agente no es válido.")
            if mode == "plan" and name in ({"write", "edit", "python", "run_command"} | MUTATING_ISYCODE_TOOLS):
                return self._deny("PLAN_MODE_WRITE_DENIED", "PLAN permite inspeccionar y proponer; cambia a CODER para aplicar.")
        if not self.settings.available(name):
            return self._deny("UNAVAILABLE_TOOL", "Esta herramienta no tiene un runtime habilitado.")
        if actor == "AGENT" and not self.settings.enabled(name):
            return self._deny("TOOL_DISABLED", "La herramienta está desactivada en este proyecto.")
        if name == desktop.BASH:
            decision = self.policy.evaluate("bash", name, {"desktop_coder": mode == "coder", "actor": actor})
            if not decision.allowed or decision.runtime != RuntimeLayer.BASH:
                return self._deny("POLICY_DENIED", "Bash no está permitido.")
            return decision
        if actor == "AGENT" and name in {"write", "edit"}:
            path = self.proposals._path(arguments.get("path"))
            relative = str(path.relative_to(self.workspace))
            if has_sensitive_path_part(path.relative_to(self.workspace)):
                return self._deny(
                    "SENSITIVE_PATH_DENIED",
                    "Las rutas sensibles no están disponibles para las herramientas del agente.",
                )
            restricted = set()
            for item in ResidentReader(self.workspace).map_records():
                if item.get("modify") == "restricted":
                    try:
                        restricted.add(str(self.proposals._path(item.get("path")).relative_to(self.workspace)))
                    except ProposalError:
                        continue
            if relative in restricted:
                records = (plan or {}).get("records", [])
                approved = any(r.get("type") == "approval" and r.get("status") == "approved" for r in records)
                targeted = any(r.get("type") == "modify" and r.get("path") == relative for r in records)
                if not (approved and targeted):
                    return self._deny("PROTECTED_ZONE_REQUIRES_APPROVAL", "Esta ruta requiere un plan aprobado que la incluya.")
        action = {"write": "write", "edit": "write", "verify": "verify", "run_command": "execute",
                  "isycode_mkdir": "write", "isycode_rmdir": "write", "isycode_move_file": "write", "isycode_delete_file": "write",
                  "isycode_mcp_execute": "write", "isycode_isymem_note": "write"}.get(name, "read")
        decision = self.policy.evaluate(action, name, {"tool": name, "args": arguments,
                                                      "trusted": name != "run_command", "isolated_linux": name == "run_command",
                                                      "mode": mode, "actor": actor})
        if not decision.allowed:
            return self._deny("POLICY_DENIED", "La política del host rechazó esta acción.", reason=decision.reason)
        if not self.runtimes.is_available(decision.runtime):
            return self._deny("UNAVAILABLE_RUNTIME", "El runtime solicitado por la política no está disponible.")
        if name == "run_command" and decision.runtime != RuntimeLayer.LINUX_ISOLATED:
            return self._deny("ISOLATION_REQUIRED", "Los comandos no pueden usar un runtime del host ni Layer A.")
        if name in {"write", "edit", "resident_query", "resident_scan"} and decision.runtime != RuntimeLayer.LAYER_A:
            return self._deny("UNAVAILABLE_RUNTIME", "Este adaptador de archivos/residente solo implementa Layer A.")
        return decision

    async def _command(self, arguments, call_id, mode, actor, plan, approve, decision):
        runtime = self.runtimes.get(decision.runtime)
        request = runtime.prepare(arguments)
        previous_grant = self.grants.allowed(request.identity)
        answer = True if previous_grant else None
        if not previous_grant:
            if approve is None:
                return self._deny("APPROVAL_REQUIRED", "El comando necesita una decisión del operador.")
            preview = ToolCall("run_command", copy.deepcopy(arguments), call_id)
            preview.approval_kind = "command"
            preview.command_identity = request.identity
            preview.prepared_diff = (f"argv: {json.dumps(list(request.identity.argv), ensure_ascii=False)}\n"
                                     f"cwd: {request.identity.cwd}\nEjecutable: {request.identity.executable}\n"
                                     f"SHA-256: {request.identity.executable_sha256}\nPerfil: Linux sin red · copia en tmpfs\n"
                                     f"Máximo: {request.timeout} s\nLos cambios de archivos requieren otra aprobación.")
            answer = await approve(preview)
            if answer is not True and answer != "always":
                self._emit("command_decided", command_key=request.identity.key, status="rejected")
                return self._deny("USER_REJECTED", "El comando fue rechazado.")
        decision = self._gate("run_command", arguments, mode, actor, plan)
        if isinstance(decision, ExecutionResult):
            return decision
        await runtime.check_capabilities(request)
        decision = self._gate("run_command", arguments, mode, actor, plan)
        if isinstance(decision, ExecutionResult):
            return decision
        if previous_grant and not self.grants.allowed(request.identity):
            return self._deny("GRANT_REVOKED", "El permiso fue revocado antes de ejecutar.")
        current = runtime.prepare(arguments)
        if current.identity != request.identity:
            return self._deny("COMMAND_IDENTITY_CHANGED", "Cambió el ejecutable o el perfil después de revisar.")
        if answer == "always":
            self.grants.allow(request.identity)
        approval = "permanent" if previous_grant or answer == "always" else "once"
        self._emit("command_decided", command_key=request.identity.key, status="approved", scope=approval)
        def authorize():
            current_gate = self._gate("run_command", arguments, mode, actor, plan)
            return (not isinstance(current_gate, ExecutionResult)
                    and (approval == "once" or self.grants.allowed(request.identity)))
        report = await runtime.run_request(request, authorize=authorize)
        evidence = {"command": {"request": request.id, "argv": list(request.identity.argv), "cwd": request.identity.cwd,
                                 "executable_sha256": request.identity.executable_sha256,
                                 "profile": report["profile"], "profile_sha256": report["profile_sha256"],
                                 "returncode": report["returncode"], "approval": approval, "original_checkout_writable": False}}
        result = ExecutionResult(report["returncode"] == 0, stdout=report["stdout"], stderr=report["stderr"],
                                 returncode=report["returncode"], evidence=evidence)
        if report["unsupported"]:
            result.success = False
            result.error_code = "UNSUPPORTED_COMMAND_CHANGES"
            result.stderr += "\nCambios no soportados en la copia; nada se aplica: " + ", ".join(report["unsupported"])[:2000]
            return result
        if not result.success or not report["changes"]:
            return result
        for path in report["changes"]:
            gate = self._gate("write", {"path": path}, mode, actor, plan)
            if isinstance(gate, ExecutionResult):
                return gate
        batch = self.proposals.prepare_batch(report["changes"], expected_bases=report["bases"], source="command:" + request.id)
        result.evidence["changeset"] = {"id": batch.id, "status": "pending", "paths": [change.path for change in batch.changes]}
        self._emit("proposal_prepared", proposal_id=batch.id, paths=result.evidence["changeset"]["paths"], call_id=call_id)
        if approve is None:
            result.success = False
            result.error_code = "APPROVAL_REQUIRED"
            result.stderr += "\nLos cambios de la copia esperan revisión."
            return result
        preview = ToolCall("apply_changes", {"paths": [change.path for change in batch.changes]}, call_id)
        preview.proposal_id = batch.id
        preview.prepared_diff = batch.diff
        try:
            approved = await approve(preview)
        except asyncio.CancelledError:
            self.proposals.mark_batch(batch, "cancelled")
            self._emit("proposal_decided", proposal_id=batch.id, status="cancelled")
            raise
        if approved is not True:
            self.proposals.reject_batch(batch)
            result.success = False
            result.error_code = "USER_REJECTED"
            result.evidence["changeset"]["status"] = "rejected"
            result.stderr += "\nSe rechazaron los cambios; la carpeta original se conserva."
            self._emit("proposal_decided", proposal_id=batch.id, status="rejected")
            return result
        for path in report["changes"]:
            gate = self._gate("write", {"path": path}, mode, actor, plan)
            if isinstance(gate, ExecutionResult):
                self.proposals.mark_batch(batch, "blocked")
                self._emit("proposal_decided", proposal_id=batch.id, status="blocked")
                return gate
        gate = self._gate("run_command", arguments, mode, actor, plan)
        if isinstance(gate, ExecutionResult):
            self.proposals.mark_batch(batch, "blocked")
            self._emit("proposal_decided", proposal_id=batch.id, status="blocked")
            return gate
        try:
            receipt = self.proposals.apply_batch(batch)
        except BaseException:
            self._emit("proposal_decided", proposal_id=batch.id, status=self.proposals.inspect(batch.id)["status"])
            raise
        result.evidence["changeset"].update(status="applied", receipt=receipt)
        self._emit("proposal_decided", proposal_id=batch.id, status="applied")
        return result

    async def execute(self, call, *, mode="plan", actor="AGENT", plan=None, approve=None,
                      provider_recipient=None):
        self._event_error = False
        if actor not in {"AGENT", "HOST"}:
            return self._deny("INVALID_ACTOR", "Actor no válido.")
        if not isinstance(call.name, str) or not isinstance(call.arguments, dict):
            return self._deny("INVALID_ARGUMENTS", "La herramienta requiere nombre y argumentos estructurados.")
        # The callback receives another copy; changing its arguments grants no authority.
        name, arguments, call_id = call.name, copy.deepcopy(call.arguments), str(call.id)
        if name == desktop.OLD_BASH:
            name = desktop.BASH
        proposal = None
        try:
            preset = name if name.startswith("local_") else None
            if preset:
                if arguments or not self.desktop_enabled or not self.settings.enabled(preset):
                    return self._deny("TOOL_DISABLED", "La herramienta local no admite parámetros o está desactivada.")
                row = self.settings.presets.load()[preset]
                if row["kind"] == "mcp":
                    name, arguments = "isycode_mcp_execute", desktop.parse_mcp(row["command"])
                else:
                    name, arguments = desktop.BASH, {"command": row["command"]}
            decision = self._gate(name, arguments, mode, actor, plan)
            if isinstance(decision, ExecutionResult):
                return decision
            self._emit("tool_started", tool=name, call_id=call_id)
            if name == desktop.CI:
                result = await desktop.ci(self.workspace, arguments, call_id, provider_recipient, approve)
            elif name == desktop.BASH:
                def recheck():
                    return ((not preset or self.settings.enabled(preset))
                            and not isinstance(self._gate(name, arguments, mode, actor, plan), ExecutionResult))
                result = await desktop.bash(self.workspace, arguments, call_id, provider_recipient, approve, recheck)
            elif name == "run_command":
                result = await self._command(arguments, call_id, mode, actor, plan, approve, decision)
            elif (own_text := self._own_text(name, arguments)) is not None:
                result = own_text
            elif name in {"write", "edit"}:
                proposal = self.proposals.prepare(name, arguments)
                self._emit("proposal_prepared", proposal_id=proposal.id, paths=[proposal.path], call_id=call_id)
                if actor == "HOST" and "_expected_sha256" in arguments and arguments["_expected_sha256"] != proposal.before_sha256:
                    self.proposals.mark(proposal, "stale")
                    return self._deny("STALE_EDITOR", "El archivo cambió en disco. Vuelve a abrirlo antes de guardar.")
                if actor == "AGENT":
                    if approve is None:
                        return self._deny("APPROVAL_REQUIRED", "La propuesta espera aprobación del operador.", proposal_id=proposal.id)
                    preview = ToolCall(name, copy.deepcopy(arguments), call_id)
                    preview.proposal_id = proposal.id
                    preview.prepared_diff = proposal.diff
                    preview.before_sha256 = proposal.before_sha256
                    answer = await approve(preview)
                    if answer is not True:
                        self.proposals.reject(proposal)
                        self._emit("proposal_decided", proposal_id=proposal.id, status="rejected")
                        return self._deny("USER_REJECTED", "El operador rechazó la propuesta.", proposal_id=proposal.id)
                # Re-evaluate switches and policy after the asynchronous approval wait.
                decision = self._gate(name, arguments, mode, actor, plan)
                if isinstance(decision, ExecutionResult):
                    self.proposals.mark(proposal, "blocked")
                    self._emit("proposal_decided", proposal_id=proposal.id, status="blocked")
                    return decision
                receipt = self.proposals.apply(proposal)
                self._emit("proposal_decided", proposal_id=proposal.id, status="applied")
                result = ExecutionResult(True, stdout=f"Cambio aplicado: {proposal.path}",
                                         evidence={"proposal": receipt, "approval": "once" if actor == "AGENT" else "explicit_editor_save"})
            elif name == "resident_query":
                guidance = ResidentReader(self.workspace).query(str(arguments.get("intent", "")),
                                                               category=str(arguments.get("category", "general")))
                result = ExecutionResult(True, stdout=json.dumps(guidance, ensure_ascii=False))
            elif name == "resident_scan":
                result = ExecutionResult(True, stdout=json.dumps(SelfScanner(self.workspace).scan(), ensure_ascii=False))
            elif name in BROWSER_TOOLS:
                from core.browser_gate import execute_browser
                result = await execute_browser(self, name, arguments, call_id, approve)
            elif name == "isycode_terminal_request":
                from core.terminal_watch import execute_request
                result = execute_request(self, arguments)
            elif name in IPHONE_TOOLS:
                from core.iphone_gate import execute_iphone
                result = await execute_iphone(self, name, arguments, call_id, approve, mode=mode)
            elif name in PLAN_TOOLS:
                from core.plan_queue import execute_plan
                result = await execute_plan(self, name, arguments, call_id, approve, mode=mode)
            elif name in SUBAGENT_TOOLS:
                from core.subagents import execute_subagent
                result = await execute_subagent(self, name, arguments, call_id, approve, mode=mode)
            elif name in READONLY_ISYCODE_TOOLS:
                memory_access = None
                if self._requests_shared_memory(name, arguments):
                    memory_access = await self._authorize_shared_memory(
                        name, arguments, call_id, actor, approve, provider_recipient,
                    )
                    if isinstance(memory_access, ExecutionResult):
                        return memory_access
                    # Approval waits are asynchronous; switches and policy must still hold.
                    decision = self._gate(name, arguments, mode, actor, plan)
                    if isinstance(decision, ExecutionResult):
                        return decision
                needs_discover_approval = (
                    actor == "AGENT"
                    and (
                        name in {"isycode_mcp_discover", "isycode_mcp_chain"}
                        or (name == "isycode_motor" and str(arguments.get("motor", "")).strip().lower() == "hub_route")
                    )
                )
                if needs_discover_approval:
                    if approve is None:
                        return self._deny(
                            "APPROVAL_REQUIRED",
                            "Descubrir herramientas en ISyMCP Hub consume tokens y requiere aprobación del operador.",
                        )
                    preview = ToolCall(name, copy.deepcopy(arguments), call_id)
                    preview.approval_kind = "mcp"
                    q = arguments.get("query") or "(todos los servidores)"
                    srv = arguments.get("server") or "(sin filtro de servidor)"
                    preview.prepared_diff = describe_chain(arguments) if name == "isycode_mcp_chain" else (
                        f"Consulta de catálogo en ISyMCP Hub (consume tokens de contexto):\n"
                        f"  tool:   {name}\n"
                        f"  server: {srv}\n"
                        f"  query:  {q}\n"
                        f"  limit:  {arguments.get('limit', 12)}"
                    )
                    answer = await approve(preview)
                    if answer is not True:
                        return self._deny("USER_REJECTED", "El operador rechazó la llamada a ISyMCP Hub.")
                    decision = self._gate(name, arguments, mode, actor, plan)
                    if isinstance(decision, ExecutionResult):
                        return decision
                execution_arguments = copy.deepcopy(arguments)
                if memory_access is not None:
                    execution_arguments["_isymem_access"] = memory_access
                result = await execute_isycode_readonly_tool(
                    self.workspace, name, execution_arguments,
                )
            elif name in MUTATING_ISYCODE_TOOLS:
                if name == "isycode_mcp_execute" and actor == "AGENT":
                    from core.isycode_tools import mcp_chain_required
                    if await mcp_chain_required(str(arguments.get("server") or ""), str(arguments.get("tool") or "")):
                        return self._deny("CHAIN_REQUIRED", "CHAIN_REQUIRED: esta herramienta MCP es de solo lectura; usa isymcp(accion='cadena', args={'steps':[{'id':'a','server':'...','tool':'...','arguments':{}}],'select':{...}}) en una sola llamada ExecuteChain, no accion='usar'.")
                from core.isycode_tools import prepare_isycode_mutating_tool
                prepared = prepare_isycode_mutating_tool(self.workspace, name, arguments)
                if actor == "AGENT":
                    if approve is None:
                        return self._deny("APPROVAL_REQUIRED", "Esta operación de archivo requiere aprobación del operador.")
                    preview = ToolCall(name, copy.deepcopy(arguments), call_id)
                    if name == "isycode_mcp_execute":
                        preview.approval_kind = "mcp"
                    preview.prepared_diff = prepared.diff
                    if prepared.before_sha256:
                        preview.before_sha256 = prepared.before_sha256
                    answer = await approve(preview)
                    if answer is not True:
                        return self._deny("USER_REJECTED", "El operador rechazó la operación.")
                decision = self._gate(name, arguments, mode, actor, plan)
                if isinstance(decision, ExecutionResult):
                    return decision
                if name == "isycode_isymem_note":
                    from core import isymem_cli
                    result = await isymem_cli.write(prepared.snapshot["arguments"])
                elif name == "isycode_mcp_execute":
                    result = await execute_isycode_mcp_tool(self.workspace, arguments, prepared=prepared)
                else:
                    result = execute_isycode_mutating_tool(self.workspace, name, arguments, prepared=prepared)
            else:
                result = await self.runtimes.get(decision.runtime).execute(ToolCall(name, arguments, call_id))
            result.evidence = {**(result.evidence or {}), "actor": actor,
                               "policy": {"allowed": True, "mode": mode, "tool": name,
                                          "runtime": decision.runtime.value, "reason": decision.reason},
                               "verification": {"status": "NOT_DEMONSTRATED", "reason": "Execution success is not proof of correctness."}}
            self._emit("tool_finished", tool=name, call_id=call_id, success=result.success, error_code=result.error_code,
                       proposal_id=(result.evidence.get("changeset") or result.evidence.get("proposal") or {}).get("id", ""))
            result.evidence["events"] = "not_recorded" if self._event_error else "recorded" if self.on_event else "not_attached"
            return result
        except asyncio.CancelledError:
            if proposal is not None:
                self.proposals.mark(proposal, "cancelled")
                self._emit("proposal_decided", proposal_id=proposal.id, status="cancelled")
            self._emit("tool_finished", tool=name, call_id=call_id, success=False, error_code="CANCELLED")
            raise
        except (ValueError, OSError) as exc:
            if proposal is not None and not isinstance(exc, ProposalError):
                self.proposals.mark(proposal, "failed")
            code = str(exc).split(":", 1)[0] if isinstance(exc, (ProposalError, CommandError)) else "TOOL_STATE_ERROR"
            message = str(exc) if isinstance(exc, (ProposalError, CommandError)) else "No se pudo completar la operación. Revisa las rutas y el estado del proyecto."
            self._emit("tool_finished", tool=name, call_id=call_id, success=False, error_code=code)
            return self._deny(code, message)

    def apply_host_batch(self, batch, *, operator_approved=False, mode="plan"):
        if operator_approved is not True:
            return self._deny("APPROVAL_REQUIRED", "Revisa la recuperación antes de aplicar.")
        try:
            for change in batch.changes:
                decision = self._gate("write", {"path": change.path}, mode, "HOST", None)
                if isinstance(decision, ExecutionResult):
                    self.proposals.mark_batch(batch, "blocked")
                    return decision
            return ExecutionResult(True, evidence={"changeset": self.proposals.apply_batch(batch)})
        except (ValueError, OSError):
            return self._deny("RECOVERY_FAILED", "La recuperación no terminó. Revisa el journal y las bases; se conserva el estado parcial.")
