"""Interrupted turn capture, serialization, and compact raw-text resume storage."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid

from isycode.image_attachments import (
    _DATA_IMAGE_URL_RE,
    labels_in_text,
    replace_image_labels_with_paths,
)
from isycode.tool_history import sanitize_historical_text

RESUME_SCHEMA_VERSION = 1
MAX_RESUME_BYTES = 8 * 1024 * 1024  # 8 MiB
MAX_COMPACT_RESUME_INJECT_CHARS = 96_000
MAX_COMPACT_RESUME_FILE_BYTES = 1024 * 1024  # 1 MiB

_OLD_TOOL_RESULT_CHARS = 1200
_RECENT_TOOL_RESULT_CHARS = 3200
_RECENT_TOOL_KEEP_COUNT = 6
_TOOL_ARGS_CHARS = 400
_TOOL_ARG_VALUE_CHARS = 240
_HISTORY_MSG_CHARS = 8000
_PARTIAL_TEXT_CHARS = 10000
_REASONING_TAIL_CHARS = 3000
_IDEA_CHARS = 2000

_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")
_TRAILING_WS_RE = re.compile(r"[ \t]+\n")
_TOOL_IMAGE_CARRIER_RE = re.compile(
    r"^Image loaded by workspace_read_image \((.+?)\)\.(?:\s*\(earlier image(?: #\d+)?, not attached here\))?\s*$"
)
_PRIORITY_ARG_KEYS = (
    "path",
    "folder",
    "repository",
    "argv",
    "command",
    "cwd",
    "query",
    "question",
    "title",
    "url",
    "pattern",
    "target",
    "source",
    "destination",
    "name",
)


@dataclass
class InterruptedTurn:
    """Snapshot of a conversation turn interrupted by transport, user, or model error."""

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
    compact_resume_text: str = ""
    compact_resume_path: str = ""
    image_paths: dict[str, str] = field(default_factory=dict)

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
            "compact_resume_text": self.compact_resume_text,
            "compact_resume_path": self.compact_resume_path,
            "image_paths": dict(self.image_paths),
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
        compact_resume_text = data.get("compact_resume_text", "")
        if not isinstance(compact_resume_text, str):
            return None
        compact_resume_path = data.get("compact_resume_path", "")
        if not isinstance(compact_resume_path, str):
            return None
        raw_image_paths = data.get("image_paths", {})
        if not isinstance(raw_image_paths, dict):
            return None
        image_paths: dict[str, str] = {}
        for key, value in raw_image_paths.items():
            if not isinstance(key, str) or not isinstance(value, str):
                return None
            image_paths[key] = value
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
            compact_resume_text=compact_resume_text,
            compact_resume_path=compact_resume_path,
            image_paths=image_paths,
        )


def extract_all_image_labels(*sources: Any) -> list[str]:
    """Collect unique canonical [IMAGE#n] labels from strings, messages, or mappings."""
    found: list[str] = []
    seen: set[str] = set()

    def _visit(obj: Any) -> None:
        if isinstance(obj, str):
            for label in labels_in_text(obj):
                if label not in seen:
                    seen.add(label)
                    found.append(label)
        elif isinstance(obj, Mapping):
            for key, value in obj.items():
                if isinstance(key, str):
                    _visit(key)
                _visit(value)
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                _visit(item)

    for source in sources:
        _visit(source)
    return found


def _sanitize_text_block(value: str) -> str:
    raw = str(value or "")
    if not raw:
        return ""
    stripped = raw.strip()
    if stripped.startswith(("{", "[")):
        try:
            json.loads(stripped)
            return sanitize_historical_text(stripped)
        except ValueError:
            pass
    return "\n".join(sanitize_historical_text(line) for line in raw.splitlines())


def _clean_text(value: str, image_paths: Mapping[str, str]) -> str:
    raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    raw = _DATA_IMAGE_URL_RE.sub("[image data omitted]", raw)
    raw = _sanitize_text_block(raw)
    raw = replace_image_labels_with_paths(raw, image_paths)
    raw = _TRAILING_WS_RE.sub("\n", raw)
    raw = _EXCESS_BLANK_LINES_RE.sub("\n\n", raw)
    return raw.strip()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 16:
        return text[:limit]
    return text[: limit - 12].rstrip() + "…[truncated]"


def _clip_head_tail(text: str, limit: int, *, head: int = 800) -> str:
    if len(text) <= limit:
        return text
    marker = "\n…[omitted]…\n"
    head_len = max(0, min(head, limit - len(marker)))
    tail_len = max(0, limit - head_len - len(marker))
    if head_len == 0:
        return _clip_tail(text, limit)
    if tail_len == 0:
        return _clip(text, limit)
    return f"{text[:head_len].rstrip()}{marker}{text[-tail_len:].lstrip()}"


def _clip_tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "…[earlier omitted]…\n"
    tail_len = max(1, limit - len(marker))
    return f"{marker}{text[-tail_len:].lstrip()}"


def _collapse_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _message_text(content: Any, image_paths: Mapping[str, str]) -> str:
    if isinstance(content, str):
        return _clean_text(content, image_paths)
    if isinstance(content, list):
        parts: list[str] = []
        first_text = ""
        for idx, part in enumerate(content):
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                chunk = str(part.get("text") or "").strip()
                if not chunk:
                    continue
                if idx > 0 and re.fullmatch(r"\[IMAGE#\d+\]", chunk, re.IGNORECASE) and chunk in first_text:
                    continue
                if not first_text:
                    first_text = chunk
                parts.append(chunk)
        return _clean_text("\n".join(parts), image_paths)
    return ""


def _format_tool_args(raw_args: str, image_paths: Mapping[str, str]) -> str:
    cleaned = _DATA_IMAGE_URL_RE.sub("[image data omitted]", str(raw_args or "").strip())
    if not cleaned:
        return ""
    sanitized = _sanitize_text_block(cleaned)
    sanitized = replace_image_labels_with_paths(sanitized, image_paths)
    try:
        parsed = json.loads(sanitized)
    except (ValueError, TypeError):
        return _clip(_collapse_inline(sanitized), _TOOL_ARGS_CHARS)
    if not isinstance(parsed, dict) or not parsed:
        return ""
    ordered_keys = [k for k in _PRIORITY_ARG_KEYS if k in parsed] + [
        k for k in parsed if k not in _PRIORITY_ARG_KEYS
    ]
    pieces: list[str] = []
    for key in ordered_keys:
        val = parsed[key]
        if val is None or val == "":
            continue
        if isinstance(val, str):
            val_str = _clip(_collapse_inline(val), _TOOL_ARG_VALUE_CHARS)
        elif isinstance(val, (list, dict)):
            val_str = _clip(json.dumps(val, ensure_ascii=False, separators=(",", ":")), _TOOL_ARG_VALUE_CHARS)
        else:
            val_str = str(val)
        pieces.append(f"{key}={val_str}")
    return _clip(", ".join(pieces), _TOOL_ARGS_CHARS)


def _format_tool_result(
    tool_name: str,
    raw_result: str,
    image_paths: Mapping[str, str],
    limit: int,
) -> str:
    cleaned = _DATA_IMAGE_URL_RE.sub("[image data omitted]", str(raw_result or "").strip())
    if not cleaned:
        return "ok"
    sanitized = _sanitize_text_block(cleaned)
    sanitized = replace_image_labels_with_paths(sanitized, image_paths)
    try:
        parsed = json.loads(sanitized)
    except (ValueError, TypeError):
        return _clip(_clean_text(sanitized, image_paths), limit)

    prefix = ""
    data: Any = parsed
    if isinstance(parsed, dict) and parsed.get("v") == "isycode.tool.v1":
        ok = parsed.get("ok")
        status = str(parsed.get("status") or "")
        error = parsed.get("error")
        data = parsed.get("data")
        if ok is False:
            if isinstance(error, dict):
                code = str(error.get("code") or status or "error")
                msg = str(error.get("message") or "").strip()
                prefix = f"ERR({code}): {msg}" if msg else f"ERR({code})"
            else:
                prefix = f"ERR({status or 'error'})"

    body = ""
    if isinstance(data, dict):
        if tool_name == "workspace_read_image":
            compact_img = {
                k: v
                for k, v in data.items()
                if k not in {"note"} and v not in (None, "")
            }
            if "image_label" in compact_img:
                compact_img["image_path"] = compact_img.pop("image_label")
            body = json.dumps(compact_img, ensure_ascii=False, separators=(",", ":"))
        elif "content" in data and isinstance(data["content"], str):
            path_val = str(data.get("path") or "").strip()
            content_val = _clean_text(data["content"], image_paths)
            body = f"{path_val}: {content_val}" if path_val else content_val
        elif "text" in data and isinstance(data["text"], str) and len(data) <= 3:
            body = _clean_text(data["text"], image_paths)
        elif tool_name == "ask_user":
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        else:
            compact = {k: v for k, v in data.items() if v not in (None, "", [], {})}
            if compact:
                body = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    elif isinstance(data, str):
        body = _clean_text(data, image_paths)
    elif data is not None:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    if prefix and body:
        combined = f"{prefix} | {body}"
    else:
        combined = prefix or body or "ok"
    combined = replace_image_labels_with_paths(combined, image_paths)
    return _clip(combined, limit)


def _extract_prior_sections(prior_resume_text: str) -> tuple[list[str], list[str]]:
    """Return (prior_images, prior_interrupted_lines) from an earlier compact resume."""
    if not prior_resume_text.strip():
        return [], []
    lines = prior_resume_text.replace("\r\n", "\n").splitlines()
    prior_images: list[str] = []
    prior_interrupted: list[str] = []
    section = ""
    for line in lines:
        if line in {"TASKS:", "IDEA:", "IMAGES:", "CONVERSATION:", "INTERRUPTED_TURN:"}:
            section = line[:-1]
            continue
        if section == "IMAGES":
            stripped = line.strip()
            if stripped.startswith("- "):
                path_str = stripped[2:].strip()
                if path_str:
                    prior_images.append(path_str)
        elif section == "INTERRUPTED_TURN":
            prior_interrupted.append(line)
    return prior_images, prior_interrupted


def _extract_turn_step_lines(
    turn_messages: Sequence[dict[str, Any]],
    *,
    image_paths: Mapping[str, str],
    skip_first_user: bool,
) -> tuple[list[str], str]:
    """Convert active turn messages into compact raw-text lines plus last assistant text."""
    tool_results: dict[str, tuple[str, str]] = {}
    tool_order: list[str] = []
    for msg in turn_messages:
        if isinstance(msg, dict) and msg.get("role") == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            if call_id:
                tool_results[call_id] = (str(msg.get("name") or ""), str(msg.get("content") or ""))
                tool_order.append(call_id)

    recent_ids = set(tool_order[-_RECENT_TOOL_KEEP_COUNT:]) if tool_order else set()
    seen_tool_ids: set[str] = set()
    lines: list[str] = []
    last_assistant = ""
    skipped_first = False

    for msg in turn_messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").strip().lower()
        if role == "system":
            continue
        if role == "user":
            if skip_first_user and not skipped_first:
                skipped_first = True
                continue
            text = _message_text(msg.get("content"), image_paths)
            if not text:
                continue
            if _TOOL_IMAGE_CARRIER_RE.match(text):
                continue
            lines.append(f"U: {_clip(text, _HISTORY_MSG_CHARS)}")
        elif role == "assistant":
            text = _message_text(msg.get("content"), image_paths)
            if text:
                clipped = _clip(text, _HISTORY_MSG_CHARS)
                lines.append(f"A: {clipped}")
                last_assistant = clipped
            raw_calls = msg.get("tool_calls")
            if isinstance(raw_calls, list):
                for call in raw_calls:
                    if not isinstance(call, dict):
                        continue
                    call_id = str(call.get("id") or "")
                    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                    name = str(fn.get("name") or "tool")
                    args_str = _format_tool_args(str(fn.get("arguments") or ""), image_paths)
                    if call_id and call_id in tool_results:
                        seen_tool_ids.add(call_id)
                        _, raw_res = tool_results[call_id]
                        limit = (
                            _RECENT_TOOL_RESULT_CHARS
                            if (call_id in recent_ids or name == "ask_user")
                            else _OLD_TOOL_RESULT_CHARS
                        )
                        res_str = _format_tool_result(name, raw_res, image_paths, limit)
                    else:
                        res_str = "(pending/no result)"
                    lines.append(f"T: {name}({args_str}) -> {res_str}")
        elif role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            if call_id and call_id in seen_tool_ids:
                continue
            name = str(msg.get("name") or "tool")
            limit = (
                _RECENT_TOOL_RESULT_CHARS
                if (call_id in recent_ids or name == "ask_user")
                else _OLD_TOOL_RESULT_CHARS
            )
            res_str = _format_tool_result(name, str(msg.get("content") or ""), image_paths, limit)
            lines.append(f"T: {name}() -> {res_str}")

    return lines, last_assistant


def bound_compact_resume(
    full_text: str,
    *,
    max_chars: int = MAX_COMPACT_RESUME_INJECT_CHARS,
    resume_path: Path | str = "",
) -> str:
    """Bound a compact resume for model injection while preserving header, images, and active turn."""
    if len(full_text) <= max_chars:
        return full_text

    if max_chars <= 0:
        return ""
    if max_chars < 256:
        return full_text[:max_chars]
    header, marker, active = full_text.partition("\nINTERRUPTED_TURN:\n")
    if not marker:
        return _clip_head_tail(full_text, max_chars, head=min(1200, max_chars // 4))

    prefix, _, conversation = header.partition("\nCONVERSATION:\n")
    # Reserve space for the active turn even if tasks, paths or old chat are huge.
    prefix = _clip_head_tail(prefix, max_chars // 4, head=min(1200, max_chars // 8))
    budget = max_chars - len(prefix) - len(marker)
    if len(active) > budget:
        # Preserve the question, the audit behind a choice, and the choice itself.
        # Select whole entries before filling the remaining space with recent work.
        omitted = "[... earlier steps omitted ...]"
        blocks = re.split(r"\n(?=(?:U|A|T|A_PARTIAL|REASONING_TAIL): )",
                          active.removeprefix(omitted + "\n"))
        remaining = budget - len(omitted) - 1
        kept: dict[int, str] = {}

        def keep(index: int, limit: int) -> None:
            nonlocal remaining
            if index in kept or remaining < 32:
                return
            entry = _clip_head_tail(blocks[index], min(limit, remaining - 1), head=limit // 3)
            kept[index] = entry
            remaining -= len(entry) + 1

        keep(0, budget // 8)
        # An agent can read several files between reporting its findings and
        # asking for a choice. A tool result is not a substitute for that report.
        need_report = True
        for i in reversed(range(len(blocks))):
            if remaining <= budget // 2:
                break
            if blocks[i].startswith("T: ask_user("):
                keep(i, min(4000, budget // 8))
                need_report = True
            elif blocks[i].startswith("A: ") and need_report:
                keep(i, min(_HISTORY_MSG_CHARS + 3, budget // 6))
                need_report = False
            elif blocks[i].startswith("U: "):
                keep(i, min(_HISTORY_MSG_CHARS + 3, budget // 8))
        for i in reversed(range(len(blocks))):
            if remaining < 32:
                break
            keep(i, remaining - 1)
        active = omitted + "\n" + "\n".join(kept[i] for i in sorted(kept))

    if conversation:
        label = "\nCONVERSATION:\n"
        available = budget - len(active) - len(label)
        if available > 64:
            prefix += label + _clip_tail(conversation, available)
    return prefix + marker + active


def build_compact_resume(
    *,
    history: Sequence[dict[str, Any]],
    turn_messages: Sequence[dict[str, Any]],
    prompt: str,
    followups: Sequence[str] = (),
    partial_text: str = "",
    partial_reasoning: str = "",
    error_reason: str = "",
    kind: str = "interrupted",
    workspace_root: Path | str = "",
    mode: str = "",
    resume_path: Path | str = "",
    tasks: Sequence[dict[str, Any]] = (),
    idea_box: str = "",
    image_paths: Mapping[str, str] | None = None,
    prior_resume_text: str = "",
    new_followup: str = "",
) -> tuple[str, str]:
    """Build ``(full_file_text, model_inject_text)`` as compact raw text for an interrupted session."""
    img_map = dict(image_paths or {})
    prior_images, prior_interrupted_lines = _extract_prior_sections(prior_resume_text)

    header_lines: list[str] = []
    if resume_path:
        header_lines.append(f"RESUME_FILE: {resume_path}")
    if workspace_root:
        header_lines.append(f"WORKSPACE: {workspace_root}")
    if mode:
        header_lines.append(f"MODE: {mode}")
    reason_clean = _clip(_collapse_inline(_clean_text(error_reason, img_map)), 240) if error_reason else ""
    interrupted_label = f"{kind} ({reason_clean})" if reason_clean else str(kind or "interrupted")
    header_lines.append(f"INTERRUPTED: {interrupted_label}")

    sections: list[str] = ["\n".join(header_lines)]

    task_lines: list[str] = []
    for item in tasks or ():
        if not isinstance(item, Mapping):
            continue
        title = _clean_text(str(item.get("title") or item.get("text") or ""), img_map)
        if not title:
            continue
        status = str(item.get("status") or "pending").strip().lower()
        task_lines.append(f"- [{status}] {_clip(_collapse_inline(title), 160)}")
    if task_lines:
        sections.append("TASKS:\n" + "\n".join(task_lines))

    idea_clean = _clip(_clean_text(idea_box, img_map), _IDEA_CHARS) if idea_box else ""
    if idea_clean:
        sections.append(f"IDEA:\n{idea_clean}")

    def _label_sort_key(item: tuple[str, str]) -> tuple[int, str]:
        match = re.search(r"(\d+)", item[0])
        return (int(match.group(1)) if match else 999_999, item[0])

    dedup_paths: list[str] = []
    seen_paths: set[str] = set()
    for p in prior_images:
        if p and p not in seen_paths:
            seen_paths.add(p)
            dedup_paths.append(p)
    for _, p in sorted(img_map.items(), key=_label_sort_key):
        clean_p = str(p or "").strip()
        if clean_p and clean_p not in seen_paths:
            seen_paths.add(clean_p)
            dedup_paths.append(clean_p)
    if dedup_paths:
        sections.append("IMAGES:\n" + "\n".join(f"- {p}" for p in dedup_paths))

    conv_lines: list[str] = []
    for msg in history or ():
        if not isinstance(msg, Mapping):
            continue
        role = str(msg.get("role") or "").strip().lower()
        if role not in {"user", "assistant"}:
            continue
        text = _message_text(msg.get("content"), img_map)
        if not text:
            continue
        prefix = "U" if role == "user" else "A"
        conv_lines.append(f"{prefix}: {_clip(text, _HISTORY_MSG_CHARS)}")
    if conv_lines:
        sections.append("CONVERSATION:\n" + "\n".join(conv_lines))

    interrupted_lines: list[str] = []
    last_assistant = ""
    if prior_interrupted_lines:
        for line in prior_interrupted_lines:
            if partial_reasoning.strip() and line.startswith("REASONING_TAIL:"):
                continue
            interrupted_lines.append(line)
            if line.startswith("A: "):
                last_assistant = line[3:]
        clean_new_fu = _clean_text(new_followup, img_map) if new_followup else ""
        if clean_new_fu:
            fu_line = f"U: {_clip(clean_new_fu, _HISTORY_MSG_CHARS)}"
            if not interrupted_lines or interrupted_lines[-1] != fu_line:
                interrupted_lines.append(fu_line)
        step_lines, step_last_assistant = _extract_turn_step_lines(
            turn_messages, image_paths=img_map, skip_first_user=False
        )
        interrupted_lines.extend(step_lines)
        if step_last_assistant:
            last_assistant = step_last_assistant
    else:
        clean_prompt = _clean_text(prompt, img_map)
        if clean_prompt:
            interrupted_lines.append(f"U: {_clip(clean_prompt, _HISTORY_MSG_CHARS)}")
        for fu in followups or ():
            clean_fu = _clean_text(fu, img_map)
            if clean_fu:
                interrupted_lines.append(f"U: {_clip(clean_fu, _HISTORY_MSG_CHARS)}")
        step_lines, step_last_assistant = _extract_turn_step_lines(
            turn_messages, image_paths=img_map, skip_first_user=True
        )
        interrupted_lines.extend(step_lines)
        if step_last_assistant:
            last_assistant = step_last_assistant

    clean_partial = _clip_head_tail(_clean_text(partial_text, img_map), _PARTIAL_TEXT_CHARS) if partial_text else ""
    if clean_partial and clean_partial != last_assistant:
        partial_line = f"A_PARTIAL: {clean_partial}"
        if not interrupted_lines or interrupted_lines[-1] != partial_line:
            interrupted_lines.append(partial_line)

    clean_reasoning = _clip_tail(_clean_text(partial_reasoning, img_map), _REASONING_TAIL_CHARS) if partial_reasoning else ""
    if clean_reasoning:
        interrupted_lines.append(f"REASONING_TAIL: {clean_reasoning}")

    if interrupted_lines:
        sections.append("INTERRUPTED_TURN:\n" + "\n".join(interrupted_lines))

    full_text = "\n".join(sections).strip() + "\n"
    full_text = replace_image_labels_with_paths(full_text, img_map)
    full_text = _DATA_IMAGE_URL_RE.sub("[image data omitted]", full_text)
    inject_text = bound_compact_resume(
        full_text.rstrip("\n"),
        max_chars=MAX_COMPACT_RESUME_INJECT_CHARS,
        resume_path=resume_path,
    )
    return full_text, inject_text


def _truncate_utf8_for_file(text: str, max_bytes: int) -> bytes:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return encoded
    # Keep header (first 2 KiB) and latest tail so active turn always survives.
    marker = b"\n...[earlier resume text truncated to fit disk limit]...\n"
    head_budget = min(2048, max(0, max_bytes // 8))
    tail_budget = max(0, max_bytes - head_budget - len(marker))
    head = encoded[:head_budget].decode("utf-8", errors="ignore").encode("utf-8")
    tail = encoded[-tail_budget:].decode("utf-8", errors="ignore").encode("utf-8") if tail_budget else b""
    return head + marker + tail


def save_compact_resume(path: Path | str, text: str) -> bool:
    """Atomically write compact raw-text resume with 0600 permissions and bounded size."""
    if not isinstance(text, str) or not text.strip():
        return False
    target = Path(path)
    if len(text.encode("utf-8", errors="replace")) > MAX_COMPACT_RESUME_FILE_BYTES:
        # A subsequent interruption rebuilds from this file. Keep the section
        # boundaries and decisions even when the transcript is mostly Unicode.
        text = bound_compact_resume(text, max_chars=MAX_COMPACT_RESUME_FILE_BYTES // 4)
    encoded = _truncate_utf8_for_file(text, MAX_COMPACT_RESUME_FILE_BYTES)
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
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


def load_compact_resume(path: Path | str) -> str:
    """Bounded read of a compact raw-text resume file; returns empty string on missing/error."""
    target = Path(path)
    try:
        stat = target.stat()
        if stat.st_size <= 0 or stat.st_size > MAX_COMPACT_RESUME_FILE_BYTES + 4096:
            return ""
        with target.open("rb") as handle:
            raw = handle.read(MAX_COMPACT_RESUME_FILE_BYTES)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def remember_unsent_followup(turn: InterruptedTurn, message: str, path: Path) -> None:
    """Keep a correction made while retry setup failed, once, for the next /resume."""
    text = _clean_text(message, turn.image_paths)
    if text:
        append_compact_resume_note(turn, "U: " + _clip(text, _HISTORY_MSG_CHARS), text_path=path)


def append_compact_resume_note(
    turn: InterruptedTurn,
    note: str,
    *,
    text_path: Path | str | None = None,
) -> None:
    """Append a short note (such as a model switch) to an active compact resume."""
    clean_note = str(note or "").strip()
    if not clean_note or not turn.compact_resume_text:
        return
    updated_inject = f"{turn.compact_resume_text.rstrip()}\n{clean_note}"
    turn.compact_resume_text = bound_compact_resume(
        updated_inject,
        max_chars=MAX_COMPACT_RESUME_INJECT_CHARS,
        resume_path=turn.compact_resume_path or (str(text_path) if text_path else ""),
    )
    target = Path(text_path) if text_path else (Path(turn.compact_resume_path) if turn.compact_resume_path else None)
    if target is not None:
        existing = load_compact_resume(target)
        full = f"{existing.rstrip()}\n{clean_note}\n" if existing.strip() else f"{turn.compact_resume_text}\n"
        try:
            save_compact_resume(target, full)
        except OSError:
            pass


def save_interrupted(path: Path | str, turn: InterruptedTurn, persisted_messages: int) -> bool:
    """Atomically persist an interrupted turn beside the session context file.

    Use compact text instead of duplicate wire messages for large turns.
    Never discard a completed or denied call ID just to make a checkpoint fit.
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
    if len(encoded) > MAX_RESUME_BYTES and turn.compact_resume_text.strip():
        state = payload["turn"]
        state["messages"] = [{"role": "user", "content": turn.prompt}]
        state["partial_text"] = _clip_head_tail(turn.partial_text, _PARTIAL_TEXT_CHARS)
        state["partial_reasoning"] = ""
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_RESUME_BYTES:
            # Return a bounded replay receipt instead of executing large calls again.
            state["executed_tools"] = {
                key: value if len(value) <= _RECENT_TOOL_RESULT_CHARS else json.dumps({
                    "status": "already_executed", "output": "Result omitted from saved snapshot.",
                })
                for key, value in turn.executed_tools.items()
            }
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_RESUME_BYTES:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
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


def load_interrupted(
    path: Path | str,
    expected_persisted_messages: int,
    *,
    text_path: Path | str | None = None,
) -> InterruptedTurn | None:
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
    turn = InterruptedTurn.from_state(payload.get("turn"))
    if turn is None:
        return None
    candidate_text = Path(text_path) if text_path is not None else (
        Path(turn.compact_resume_path) if turn.compact_resume_path else None
    )
    if candidate_text is not None and candidate_text.is_file():
        if not turn.compact_resume_path:
            turn.compact_resume_path = str(candidate_text)
        if not turn.compact_resume_text:
            disk_text = load_compact_resume(candidate_text)
            if disk_text.strip():
                turn.compact_resume_text = bound_compact_resume(
                    disk_text.rstrip("\n"),
                    max_chars=MAX_COMPACT_RESUME_INJECT_CHARS,
                    resume_path=candidate_text,
                )
    return turn


def clear_interrupted(path: Path | str, text_path: Path | str | None = None) -> None:
    """Best-effort removal of saved interrupted-turn snapshot and compact resume text."""
    targets: list[Path] = [Path(path)]
    if text_path is not None:
        targets.append(Path(text_path))
    elif str(path).endswith(".resume.json"):
        targets.append(Path(str(path)[: -len(".resume.json")] + ".resume.txt"))
    for target in targets:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
