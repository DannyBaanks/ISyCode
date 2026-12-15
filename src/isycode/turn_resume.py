"""Interrupted turn capture, serialization, and resume state representation."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
from typing import Any
import uuid

RESUME_SCHEMA_VERSION = 1
MAX_RESUME_BYTES = 8 * 1024 * 1024  # 8 MiB


@dataclass
class InterruptedTurn:
    """Snapshot of a conversation turn interrupted by transport or model error."""

    prompt: str
    messages: list[dict[str, Any]]
    partial_text: str = ""
    partial_reasoning: str = ""
    executed_tools: dict[str, str] = field(default_factory=dict)  # tool_call_id -> result content
    denied_tools: set[str] = field(default_factory=set)           # set of denied tool_call_ids
    created_at: float = field(default_factory=time.monotonic)
    error_reason: str = ""
    tool_history_start: int | None = None
    followups: list[str] = field(default_factory=list)

    def to_state(self) -> dict[str, Any]:
        """Serialize this interrupted turn into a JSON-compatible mapping."""
        return {
            "version": RESUME_SCHEMA_VERSION,
            "prompt": self.prompt,
            "messages": [dict(m) for m in self.messages],
            "partial_text": self.partial_text,
            "partial_reasoning": self.partial_reasoning,
            "executed_tools": dict(self.executed_tools),
            "denied_tools": sorted(self.denied_tools),
            "error_reason": self.error_reason,
            "tool_history_start": self.tool_history_start,
            "followups": list(self.followups),
        }

    @classmethod
    def from_state(cls, data: Any) -> InterruptedTurn | None:
        """Validate and reconstruct an InterruptedTurn; return None if malformed."""
        if not isinstance(data, dict):
            return None
        if "version" in data:
            version = data.get("version")
            if type(version) is not int or version != RESUME_SCHEMA_VERSION:
                return None
        prompt = data.get("prompt")
        if not isinstance(prompt, str):
            return None
        raw_messages = data.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages:
            return None
        messages: list[dict[str, Any]] = []
        for item in raw_messages:
            if not isinstance(item, dict):
                return None
            role = item.get("role")
            if not isinstance(role, str) or not role.strip():
                return None
            messages.append(dict(item))
        partial_text = data.get("partial_text", "")
        if not isinstance(partial_text, str):
            return None
        partial_reasoning = data.get("partial_reasoning", "")
        if not isinstance(partial_reasoning, str):
            return None
        raw_executed = data.get("executed_tools", {})
        if not isinstance(raw_executed, dict):
            return None
        executed_tools: dict[str, str] = {}
        for key, value in raw_executed.items():
            if not isinstance(key, str) or not isinstance(value, str):
                return None
            executed_tools[key] = value
        raw_denied = data.get("denied_tools", [])
        if not isinstance(raw_denied, (list, set)):
            return None
        denied_tools: set[str] = set()
        for item in raw_denied:
            if not isinstance(item, str):
                return None
            denied_tools.add(item)
        error_reason = data.get("error_reason", "")
        if not isinstance(error_reason, str):
            return None
        tool_history_start = data.get("tool_history_start", None)
        if tool_history_start is not None and (type(tool_history_start) is not int or tool_history_start < 0):
            return None
        raw_followups = data.get("followups", [])
        if not isinstance(raw_followups, list) or not all(isinstance(item, str) for item in raw_followups):
            return None
        return cls(
            prompt=prompt,
            messages=messages,
            partial_text=partial_text,
            partial_reasoning=partial_reasoning,
            executed_tools=executed_tools,
            denied_tools=denied_tools,
            created_at=time.monotonic(),
            error_reason=error_reason,
            tool_history_start=tool_history_start,
            followups=list(raw_followups),
        )


def save_interrupted(path: Path | str, turn: InterruptedTurn, persisted_messages: int) -> bool:
    """Atomically persist an interrupted turn beside the session context file.

    Returns False if the serialized snapshot exceeds ``MAX_RESUME_BYTES`` (removing
    any stale file at ``path``) or if inputs are invalid.
    """
    if not isinstance(turn, InterruptedTurn):
        raise TypeError("turn must be an InterruptedTurn")
    if type(persisted_messages) is not int or persisted_messages < 0:
        raise ValueError("persisted_messages must be a non-negative integer")
    payload = {
        "version": RESUME_SCHEMA_VERSION,
        "persisted_messages": persisted_messages,
        "turn": turn.to_state(),
    }
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    target = Path(path)
    if len(encoded) > MAX_RESUME_BYTES:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return True


def load_interrupted(path: Path | str, expected_persisted_messages: int) -> InterruptedTurn | None:
    """Load an interrupted turn snapshot if valid and matching ``expected_persisted_messages``."""
    if type(expected_persisted_messages) is not int or expected_persisted_messages < 0:
        return None
    target = Path(path)
    try:
        stat = target.stat()
        if stat.st_size <= 0 or stat.st_size > MAX_RESUME_BYTES:
            return None
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("version")
    if type(version) is not int or version != RESUME_SCHEMA_VERSION:
        return None
    stored_count = payload.get("persisted_messages")
    if type(stored_count) is not int or stored_count != expected_persisted_messages:
        return None
    return InterruptedTurn.from_state(payload.get("turn"))


def clear_interrupted(path: Path | str) -> None:
    """Best-effort removal of a saved interrupted-turn snapshot."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass
