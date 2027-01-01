"""Qt observation callbacks around the common host execution service."""

from __future__ import annotations

import asyncio
import json

from core.agent import Agent
from .tool_presentation import present_tool


class ObservableAgent(Agent):
    """Agent subclass that emits events and enforces interactive human approval."""

    def __init__(self, context, provider_registry, policy_engine,
                 runtime_registry, secret_broker, resident_recorder=None,
                 on_event=None, on_approval=None):
        super().__init__(context, provider_registry, policy_engine,
                         runtime_registry, secret_broker, resident_recorder, on_approval=on_approval)
        self._on_event = on_event
        # Native tool cards already present status/evidence. Keep machine tool
        # summaries out of the assistant's streamed prose.
        self.emit_tool_text = False

    async def _run_turn(self, user_input):
        if getattr(self, "gus", False):
            from core.gus import coordinate
            stream = coordinate(self, user_input)
        else:
            stream = super()._run_turn(user_input)
        try:
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    def _emit(self, event: dict) -> None:
        if self._on_event is not None:
            self._on_event(event)

    async def _execute_tool(self, tool_call):
        """Observe the call and result; the core owns all authorization."""
        self._emit({
            "type": "tool_call",
            "id": str(getattr(tool_call, "id", "")),
            "tool": tool_call.name,
            "arguments": dict(tool_call.arguments or {}),
        })

        try:
            result = await super()._execute_tool(tool_call)
        except asyncio.CancelledError:
            self._emit({"type": "tool_result", "id": str(getattr(tool_call, "id", "")),
                        "tool": tool_call.name, "success": False,
                        "stdout": "", "stderr": "Herramienta detenida por el usuario.",
                        "returncode": None, "error_code": "CANCELLED", "evidence": {}})
            raise
        # A console is read from its end, and Bash already bounds what it keeps.
        shown = (24_000, 24_000) if tool_call.name in {"bash", "host_bash"} or tool_call.name.startswith("local_") else (4000, 2000)
        discovery = None
        if result.success and tool_call.name in {"glob", "project_tree"}:
            try:
                view = json.loads(result.stdout)
                if isinstance(view, dict) and isinstance(view.get("entries"), list):
                    discovery = {"entries": len(view["entries"]), "truncated": view.get("truncated", False),
                                 "path": view.get("path", "."), "version": view.get("version", "")}
            except (ValueError, TypeError):
                pass
        # UI-only copy of the evidence: a whole-file write shows what it
        # replaced, read back from the proposal record on disk. The result
        # the model receives keeps the lean receipt, never the old text.
        evidence = dict(result.evidence or {})
        proposal = evidence.get("proposal")
        if result.success and tool_call.name == "write" and isinstance(proposal, dict):
            try:
                record = self.tool_execution.proposals.inspect(str(proposal.get("proposal_id") or ""))
            except Exception:
                record = {}
            if isinstance(record.get("before"), str) and record["before"]:
                evidence = {**evidence, "proposal": {**proposal, "before": record["before"]}}
        self._emit({
            "type": "tool_result",
            "id": str(getattr(tool_call, "id", "")),
            "tool": tool_call.name,
            "arguments": dict(tool_call.arguments or {}),
            "success": bool(result.success),
            "stdout": (result.stdout or "")[:shown[0]],
            "stderr": (result.stderr or "")[:shown[1]],
            "stdout_truncated": len(result.stdout or "") > shown[0],
            "stderr_truncated": len(result.stderr or "") > shown[1],
            "returncode": result.returncode,
            "error_code": result.error_code,
            "evidence": evidence,
            "project_view": discovery,
            "presentation": present_tool(tool_call.name, tool_call.arguments, {
                "success": result.success, "stdout": result.stdout, "stderr": result.stderr, "evidence": evidence,
                "returncode": result.returncode, "error_code": result.error_code}),
        })
        return result
