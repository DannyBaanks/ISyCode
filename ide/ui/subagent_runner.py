"""Runner de un subagente: Agent real, acotado, sin grants heredados.

El hijo tiene conversación propia (grants de memoria/comandos no se mezclan
con el padre), navegador/iPhone/subagentes apagados (profundidad 1) y sus
aprobaciones van por el canal que inyecte quien lo lanzó: el padre agente
comparte su tarjeta; el lanzamiento manual del panel deniega todo.
"""
from __future__ import annotations

from core.agent import AgentContext, DEFAULT_SYSTEM_PROMPT

from .bridge import ObservableAgent

_CHILD_NOTE = (
    "\n\nEres un SUBAGENTE acotado de la IDE: una sola tarea, resultado "
    "conciso con evidencia y veredicto DEMONSTRATED/PARTIAL/NOT_DEMONSTRATED. "
    "No tienes navegador, iPhone ni subagentes. No pidas secretos. Si algo "
    "requiere aprobación y se deniega, sigue sin eso y dilo en el resultado."
)


async def deny_approval(_tool_call):
    return False


def make_runner(controller, approve):
    """runner_factory(record, approve_del_padre) -> runner async."""
    workspace = controller.working_dir.resolve()
    def factory(record, parent_approve=None, selected=None):
        approval = parent_approve if parent_approve is not None else approve

        async def runner(rec, emit):
            if controller.working_dir.resolve() != workspace:
                raise ValueError("Cambió el proyecto del subagente.")
            provider_config = selected or controller.provider_registry.get_config(
                rec.provider, rec.model)
            context = AgentContext(
                provider_name=rec.provider, model=rec.model,
                system_prompt=DEFAULT_SYSTEM_PROMPT + _CHILD_NOTE,
                working_dir=str(workspace),
                max_turns=rec.max_steps, mode=rec.mode,
                plan_context=controller.plan_context() if rec.mode == "plan" else None,
                session_id=f"subagent:{rec.id}",
                provider_config=provider_config,
            )

            async def tracked_approval(tool_call):
                emit({"kind": "approval", "tool": tool_call.name})
                # El hijo nunca se beneficia del modo auto del padre.
                tool_call.force_ask = True
                if approval is None:
                    return False
                return await approval(tool_call)

            def on_event(event):
                if event.get("type") == "tool_call":
                    emit({"kind": "tool", "tool": event.get("tool", "")})

            agent = ObservableAgent(
                context, controller.provider_registry, controller.policy_engine,
                controller.runtime_registry, controller.secret_broker,
                controller.resident_recorder, on_event=on_event,
                on_approval=tracked_approval)
            agent.tool_execution.desktop_enabled = True
            agent.tool_execution.conversation = f"subagent:{rec.id}"
            # Fail-closed explícito: nada heredado del padre.
            agent.tool_execution.browser_enabled = False
            agent.tool_execution.browser_host = None
            agent.tool_execution.iphone_enabled = False
            agent.tool_execution.iphone_host = None
            agent.tool_execution.subagents_enabled = False
            agent.tool_execution.subagent_host = None
            agent.on_progress = lambda event: emit(
                {"kind": "progress", "phase": event.get("phase", "")})
            agent.on_usage = lambda event: emit(
                {"kind": "usage", "usage": event.get("usage")})
            chunks = []
            async for chunk in agent.run(rec.task):
                chunks.append(chunk)
                emit({"kind": "text"})
            return "".join(chunks).strip()
        return runner
    return factory
