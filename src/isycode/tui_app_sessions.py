"""Session, idea, queue, and harness methods for the ISyCode TUI.

Moved verbatim from tui.py. TUIApp inherits SessionMixin.
"""
from __future__ import annotations

import os
import asyncio
from datetime import datetime
import json
import re
import time
from pathlib import Path
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from isycode.tui import TUIApp
from rich.cells import cell_len
from isycode.config import ConfigurationError
from isycode.chat_sessions import ChatSessionStore
from isycode.session_context import SessionContextFile, fresh_session_context_key
from isycode.session_owner import MAX_MESSAGE_BYTES
from isycode.work_list import (
    WorkList,
    age_label,
    clock_label,
    context_badge,
    fit_heading,
    preview_line,
)
from isycode.harness_graph import (
    CATALOG_IDS,
    copyable_default_model,
    present_by_semantic,
)
from isycode.hive import HiveMessage
from isycode.harness_probe import (
    probe_catalog,
    probe_catalog_entry,
    unlock_dotfolder,
    verify_probe,
)
from isycode.harness_readers import read_harness_root
from isycode.harness_readers.transcript import (
    TranscriptCopy,
    read_transcript,
    transcript_candidates,
)
from isycode.harness_copy import copy_default_model_selection
from isycode.throughput import ThroughputMeter
from isycode.usage import UsageLedger
from isycode.catalog import (
    ISYCODE_AGENTS,
    ISYCODE_SUBAGENTS,
    ISYCO_MOTORS,
)
from isycode.workspace_authority import (
    OneShotActionAuthority,
    WorkspaceAuthority,
    WorkspaceAuthorityError,
)
from isycode.file_picker import (
    FilePickerUnavailable,
    choose_harness_folder,
)
from isycode.harness_store import HarnessStore
from isycode.harness_probe import validate_picked_root
from isycode.action_runtime import SessionDeleteOwner
from isycode.idea_box import (
    IDEA_BOX_TOOL_NAME,
    IDEA_NUDGE_PREFIX,
    idea_nudge,
)
from isycode.authority_view import displayed_on
from isycode.security import ActionRequest
from textual.app import ScreenStackError
from textual.css.query import NoMatches
from textual.dom import NoScreen
from textual.widgets import (
    Static,
    Button,
    OptionList,
)
from textual.widgets.option_list import Option
from rich.text import Text
from isycode.terminal_links import rich_markdown
from isycode.providers import (
    PRESETS,
    ProviderError,
    resolved_chat_model,
    selected_provider_name,
)
import time as _time
from isycode.tui_theme import (
    TEXT,
    MUTED,
    GREEN,
    YELLOW,
    CYAN,
    _fit_cells,
    _elapsed_label,
)
from isycode.conversation_lane import (
    ConversationLane,
    TurnFollowup,
    conversation_lane_context,
    lane_property,
    LANE_FIELDS,
    open_lane,
    rekey_lane,
)
from isycode.tui_diff import applied_diff_card
from isycode.tui_widgets import (
    Collapsible,
    ChatArea,
    CommandOutputCard,
    SelectableText,
    ThoughtBlock,
    ToolActivityGroup,
    motion_tick,
)
from isycode.tui_composer import (
    QueuedBox,
    PromptArea,
)
from isycode.tui_screens_approval import (
    ApprovalScreen,
    ContextAccessScreen,
    DeleteSessionScreen,
    ConfirmScreen,
)
from isycode.tui_screens_harness import (
    HarnessFolderConfirmScreen,
    HarnessModelConfirmScreen,
    HarnessTranscriptConfirmScreen,
    HarnessRepairConfirmScreen,
    MultiHarnessScreen,
)
from isycode.tui_screens_sessions import (
    IdeaNoteScreen,
    AgentQuestionScreen,
    SessionDivergedScreen,
    SessionSearchScreen,
)
from isycode.localization import tr


def _bounded_note(value: object, limit: int) -> str:
    """Preview of a stale tool note; the full result stays in tool_history."""
    text = str(value if value is not None else "")
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n… ({len(text) - limit} more chars in history, not shown)"


MAX_RESTORED_SELLO_CARDS = 24


def _restored_sello_notes(tool_history: list) -> dict:
    """{1-based note index: RestoredCall} for the latest notes of ISyCo integrations."""
    from isycode.command_runner import COMMAND_TOOL_NAME
    from isycode.tool_presentation import restore_note
    found = {}
    for index in range(len(tool_history), 0, -1):
        if len(found) >= MAX_RESTORED_SELLO_CARDS:
            break
        try:
            restored_call = restore_note(tool_history[index - 1], command_tool=COMMAND_TOOL_NAME)
        except Exception:  # a display bug never hides the generic history
            restored_call = None
        if restored_call is not None:
            found[index] = restored_call
    return dict(sorted(found.items()))


def _tool_note_line(index: int, event: dict) -> str:
    """One semantic line per earlier tool; raw JSON never renders."""
    from isycode.integration_tools import canonical_integration_name
    name = canonical_integration_name(str(event.get("name", "tool")))
    target = ""
    try:
        arguments = json.loads(str(event.get("arguments", "") or "{}"))
        if isinstance(arguments, dict):
            target = " · ".join(str(arguments[key])[:80] for key in ("path", "query", "pattern", "to")
                                if isinstance(arguments.get(key), str))
    except ValueError:
        target = ""
    result_text = str(event.get("result", "") or "")
    summary = ""
    try:
        material = json.loads(result_text)
    except ValueError:
        material = None
    if isinstance(material, dict):
        if isinstance(material.get("entries"), list):
            summary = f"{len(material['entries'])} entries"
        elif isinstance(material.get("matches"), list):
            scanned = material.get("files_scanned") or material.get("directories_scanned")
            summary = f"{len(material['matches'])} matches" + (
                f" in {scanned} files" if scanned else "")
        elif isinstance(material.get("changes"), list):
            summary = f"{len(material['changes'])} changes on {material.get('branch', '?')}"
        elif isinstance(material.get("text"), str):
            summary = f"{len(material['text'])} chars"
        elif isinstance(material.get("output"), str):
            summary = f"output {len(material['output'])} chars"
        elif isinstance(material.get("status"), str):
            summary = str(material["status"]).lower()
        elif material.get("error"):
            summary = "error"
    if not summary:
        single_line = " ".join(result_text.split())
        summary = f"{len(result_text)} chars" if len(single_line) > 100 else (single_line or "no output")
    from isycode.operation_style import operation_icon
    from isycode.tui_theme import ascii_only
    head = f"{index}. {operation_icon(name, ascii_only=ascii_only())} {name}"
    return f"{head} · {target} · {summary}" if target else f"{head} · {summary}"


def _saved_call_detail(event: dict) -> str:
    """The same bounded, already redacted session note for display and copy."""
    result = str(event.get("result") or "")
    try:
        decoded = json.loads(result)
    except (ValueError, RecursionError):
        decoded = None
    if isinstance(decoded, dict):
        for key in ("output", "text", "error"):
            if isinstance(decoded.get(key), str) and decoded[key]:
                result = decoded[key]
                break
    return _bounded_note(result, 8192) or tr("No output.")


def _saved_call(index: int, event: dict) -> Collapsible:
    detail = _saved_call_detail(event)
    return Collapsible(SelectableText(detail, classes="tool-activity-body"),
                       title=_tool_note_line(index, event), collapsed=True, classes="tool-activity")


def _restored_tool_line_entries(bucket: list[tuple[int, dict]], restored: dict) -> list[tuple]:
    """Turn one ordered slice of saved tool notes into timeline entries in sequence."""
    out: list[tuple] = []
    pending_generic: list[tuple[int, dict]] = []
    for index, event in bucket:
        if index in restored:
            if pending_generic:
                out.append(("restored_tools", "", {"events": pending_generic}))
                pending_generic = []
            out.append(("restored_sello", "", {"restored_call": restored[index]}))
        else:
            pending_generic.append((index, event))
    if pending_generic:
        out.append(("restored_tools", "", {"events": pending_generic}))
    return out


_CTX_TURN_RE = re.compile(r"^## Turn — (\d{4}-\d{2}-\d{2}T[^\s]+) \[user\]")
_CTX_TOOL_RE = re.compile(r"^### Tool `([^`]+)` \((\d{4}-\d{2}-\d{2}T[^)]+)\)$")
_CTX_ASST_RE = re.compile(r"^### Assistant \((\d{4}-\d{2}-\d{2}T[^)]+)\)")
_CTX_INTR_RE = re.compile(r"^### Interrupted \((\d{4}-\d{2}-\d{2}T[^\s)]+)")
_CTX_HEADER_MARKER = "<!-- isycode-session-turns -->"
_UNVERIFIED_TOOL_PREFIX = "Tool attempt started; completion unverified."
_MAX_LEGACY_CONTEXT_BYTES = 4 * 1024 * 1024


def _parse_iso_ts(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _infer_legacy_anchors_from_context(
    messages: list[dict],
    tool_history: list,
    context_markdown: str,
) -> dict[int, int]:
    """Infer 1-based ``after_message`` anchors for legacy tool notes from SessionContextFile.

    Display only: returns ``{}`` whenever the on-disk session context does not
    strictly match the unanchored tool sequence, so nothing is ever guessed.
    """
    if not tool_history or not context_markdown:
        return {}
    unanchored = [
        (idx, ev)
        for idx, ev in enumerate(tool_history, start=1)
        if not (isinstance(ev, dict) and type(ev.get("after_message")) is int and ev["after_message"] >= 0)
    ]
    if not unanchored:
        return {}
    body = context_markdown
    if _CTX_HEADER_MARKER in body:
        _, _, body = body.partition(_CTX_HEADER_MARKER)
    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    want_preview = False
    for line in body.splitlines():
        match = _CTX_TURN_RE.match(line)
        if match:
            ts = _parse_iso_ts(match.group(1))
            if ts is None:
                return {}
            cur = {"user_ts": ts, "preview": "", "tools": [], "end": None}
            blocks.append(cur)
            want_preview = True
            continue
        match = _CTX_TOOL_RE.match(line)
        if match:
            if cur is not None:
                cur["tools"].append(match.group(1))
            want_preview = False
            continue
        if _CTX_ASST_RE.match(line):
            if cur is not None:
                cur["end"] = "assistant"
            want_preview = False
            continue
        if _CTX_INTR_RE.match(line):
            if cur is not None:
                cur["end"] = "interrupted"
            want_preview = False
            continue
        if want_preview and cur is not None:
            stripped = line.strip()
            if stripped:
                cur["preview"] = stripped[:80]
                want_preview = False
    if not blocks:
        return {}
    msg_ts = [_parse_iso_ts(m.get("sent_at")) if isinstance(m, dict) else None for m in messages]
    last_persisted = 0
    md_tools: list[tuple[str, int]] = []
    for block in blocks:
        bts = block["user_ts"]
        preview = block["preview"]
        is_completed = block["end"] == "assistant"
        matched_user: int | None = None
        for idx in range(last_persisted, len(messages)):
            msg = messages[idx]
            if not isinstance(msg, dict) or msg.get("role") != "user":
                continue
            content_head = str(msg.get("content") or "").strip()[:80]
            preview_match = (
                bool(preview) and bool(content_head)
                and (content_head.startswith(preview[:40]) or preview.startswith(content_head[:40]))
            )
            mts = msg_ts[idx]
            if mts is not None:
                delta = bts - mts
                if is_completed:
                    if -2.0 <= delta <= 15.0 or (preview_match and -2.0 <= delta <= 60.0):
                        matched_user = idx + 1
                        break
                elif abs(delta) <= 2.0 and preview_match:
                    matched_user = idx + 1
                    break
            elif is_completed and preview_match:
                matched_user = idx + 1
                break
        if matched_user is not None:
            anchor = matched_user
            last_persisted = matched_user
            if is_completed:
                while (last_persisted < len(messages)
                       and isinstance(messages[last_persisted], dict)
                       and messages[last_persisted].get("role") == "user"):
                    last_persisted += 1
                if (last_persisted < len(messages)
                        and isinstance(messages[last_persisted], dict)
                        and messages[last_persisted].get("role") == "assistant"):
                    last_persisted += 1
        else:
            while (last_persisted < len(messages)
                   and msg_ts[last_persisted] is not None
                   and msg_ts[last_persisted] <= bts - 2.0):
                last_persisted += 1
            anchor = last_persisted
        for tool_name in block["tools"]:
            md_tools.append((tool_name, anchor))
    if not md_tools:
        return {}
    if (len(md_tools) >= len(unanchored)
            and all(isinstance(ev, dict) and md_tools[k][0] == ev.get("name")
                    for k, (_, ev) in enumerate(unanchored))):
        return {unanchored[k][0]: md_tools[k][1] for k in range(len(unanchored))}
    inferred: dict[int, int] = {}
    m_pos = 0
    for note_idx, ev in unanchored:
        if not isinstance(ev, dict):
            return {}
        if m_pos < len(md_tools) and md_tools[m_pos][0] == ev.get("name"):
            inferred[note_idx] = md_tools[m_pos][1]
            m_pos += 1
        elif str(ev.get("result") or "").startswith(_UNVERIFIED_TOOL_PREFIX):
            fallback = md_tools[m_pos][1] if m_pos < len(md_tools) else md_tools[-1][1]
            inferred[note_idx] = fallback
        else:
            return {}
    return inferred


def _weave_restored_tools(
    lines: list,
    tool_history: list,
    *,
    inferred_anchors: dict[int, int] | None = None,
    interrupted=None,
) -> list:
    """Place saved tool notes in their chronological turn slots instead of at the bottom.

    Notes carrying ``after_message`` (or inferred from ``SessionContextFile``)
    appear right after that message (after the triggering user prompt, before
    the assistant reply). Legacy notes without any anchor stay collapsed in a
    single header at the top when messages exist, so reopening a conversation
    never floods the bottom below the latest answer.

    ``interrupted`` is the saved turn that stopped before its answer. When its
    prompt was saved early it is already in ``lines`` and is not drawn again;
    otherwise it is shown after the saved messages, followed by the tools that
    turn ran.
    """
    if any(entry[0] in {"tool", "restored_sello", "restored_tools", "restored_legacy_tools"}
           for entry in lines):
        return lines
    open_prompts: list[str] = []
    turn_start = None
    if interrupted is not None:
        raw_prompts = [item for item in (interrupted.prompt, *(interrupted.followups or ()))
                       if isinstance(item, str) and item]
        # A prompt saved early (before the turn stopped) is already in `lines`;
        # don't draw it a second time from the resume snapshot.
        saved_user = {entry[1] for entry in lines if entry[0] in {"user", "pending_user"}}
        open_prompts = [p for p in raw_prompts if p not in saved_user]
        start = interrupted.tool_history_start
        if raw_prompts and type(start) is int and 0 <= start <= len(tool_history):
            turn_start = start
    tail = [("interrupted_user", prompt, None) for prompt in open_prompts]
    if not tool_history:
        return [*lines, *tail]
    restored = _restored_sello_notes(tool_history)
    turn_tools: list[tuple[int, dict]] = []
    total_messages = sum(1 for entry in lines if entry[0] in {"user", "assistant"})
    anchored: dict[int, list[tuple[int, dict]]] = {}
    unanchored: list[tuple[int, dict]] = []
    for index, event in enumerate(tool_history, start=1):
        if turn_start is not None and index > turn_start:
            turn_tools.append((index, event))
            continue
        pos = event.get("after_message") if isinstance(event, dict) else None
        if not (type(pos) is int and pos >= 0) and inferred_anchors:
            pos = inferred_anchors.get(index)
        if type(pos) is int and pos >= 0:
            anchored.setdefault(min(pos, total_messages), []).append((index, event))
        else:
            unanchored.append((index, event))
    woven: list = []
    if unanchored:
        if total_messages > 0:
            woven.append(("restored_legacy_tools", "", {"entries": unanchored, "restored": restored}))
        else:
            woven.extend(_restored_tool_line_entries(unanchored, restored))
    if 0 in anchored:
        woven.extend(_restored_tool_line_entries(anchored[0], restored))
    msg_idx = 0
    for entry in lines:
        woven.append(entry)
        if entry[0] in {"user", "assistant"}:
            msg_idx += 1
            if msg_idx in anchored:
                woven.extend(_restored_tool_line_entries(anchored[msg_idx], restored))
    woven.extend(tail)
    if turn_tools:
        woven.extend(_restored_tool_line_entries(turn_tools, restored))
    return woven


class SessionMixin:
    """Chat sessions, the queue, the idea box, and harness import."""

    @staticmethod
    def _user_card(text, pending=None):
        card = SelectableText(Text(text, style=TEXT), selection_text=text, classes="user-turn")
        if pending is not None:
            pending["card"] = card
            if not pending.get("responding"):
                card.add_class("pending")
                card.border_subtitle = tr("Pending")
        return card

    def _update_followups(self, instructions, *, status: Literal["responding", "accepted", "returned"]):
        """Show receipt immediately, retaining rollback state until the step succeeds."""
        lines = self._active_lane().lines
        remaining = list(instructions)
        removed = []
        for index, line in enumerate(lines):
            if not remaining:
                break
            if line[0] != "pending_user" or line[1] not in remaining:
                continue
            _, text, state = line
            remaining.remove(text)
            card = state.get("card")
            if status == "returned":
                removed.append(index)
                if card is not None and card.is_attached:
                    card.remove()
                continue
            if status == "accepted":
                lines[index] = ("user", text, None)
            else:
                state["responding"] = True
            if card is not None and card.has_class("pending"):
                card.border_subtitle = ""
                card.remove_class("pending")
        for index in reversed(removed):
            lines.pop(index)

    def _take_turn_followups(self) -> bool:
        """Move typed messages into the current request in FIFO order at a safe boundary."""
        queue = self._queued_messages
        if not queue or not isinstance(queue[0], TurnFollowup):
            return False
        from isycode.reasoning_options import steering_support
        if steering_support(*self._steering_target()) is False:
            return False
        taken = 0
        while queue and isinstance(queue[0], TurnFollowup) and len(self._pending_steering) < 8:
            text = str(queue.pop(0))
            self._steering_restore_positions.setdefault(text, []).append(0)
            self._pending_steering.append(text)
            self._mount_user_turn(text, pending=True)
            taken += 1
        if taken:
            self._steering_try_active = True
            self._paint_queued_messages()
        return bool(taken)

    def _paint_queued_messages(self):
        if (not self._lane_on_screen() or not self.is_mounted
                or not self.screen_stack or getattr(self, "_shutting_down", False)):
            return
        if self._selected_queued_message not in self._queued_messages:
            self._selected_queued_message = None
        try:
            base = self.screen_stack[0]
            base.query_one("#queued-row").display = bool(self._queued_messages)
            box = base.query_one("#queued-box", QueuedBox)
            selected = self._selected_queued_message
            preview = selected or (self._queued_messages[0] if self._queued_messages else "")
            if not self._queued_messages:
                base.query_one("#queue-notice").display = False
            box.set_queue_preview(len(self._queued_messages), preview)
            listing = base.query_one("#queued-options", OptionList)
            listing.clear_options()
            listing.add_options([Option(_fit_cells(" ".join(text.split()), 80), id=str(index)) for index, text in enumerate(self._queued_messages)])
        except (NoMatches, NoScreen, ScreenStackError, IndexError):
            return

    def _select_queued_message(self, index):
        if 0 <= index < len(self._queued_messages):
            self._selected_queued_message = self._queued_messages[index]
            self._paint_queued_messages()

    def _steering_target(self):
        if self._active_chat_provider is not None:
            return self._active_chat_provider
        provider = selected_provider_name()
        return provider, resolved_chat_model(provider)

    def _queue_steer_warning(self, message=None):
        if not self.is_mounted or not self.screen_stack or getattr(self, "_shutting_down", False):
            return
        if not message:
            label = self._model_display_label(*self._steering_target())
            message = tr("{model} can only receive messages after this turn.", model=label)
        if not self._queued_messages:
            self.notify(message, severity="warning", markup=False)
            return
        try:
            base = self.screen_stack[0]
            base.query_one("#queue-warning", Static).update(Text(message, style=YELLOW))
            base.query_one("#queue-notice").display = True
        except (NoMatches, NoScreen, ScreenStackError, IndexError):
            return

    def _promote_queued_message(self):
        if not self.screen_stack or getattr(self, "_shutting_down", False):
            return
        from isycode.reasoning_options import steering_support
        selected = self._selected_queued_message
        if selected is None or selected not in self._queued_messages:
            return
        prompt = self.screen_stack[0].query_one("#prompt-input", PromptArea)
        if prompt.text.strip():
            self.notify(tr("Clear the input box to send the selected message now."), severity="warning")
            return
        if self._chat_turn_task is None or self._chat_turn_task.done():
            self._undo_queued_message()
            return
        provider, model = self._steering_target()
        if steering_support(provider, model) is False:
            self._queue_steer_warning()
            return
        previous = len(self._pending_steering)
        position = self._queued_messages.index(selected)
        self._accept_prompt(prompt, "/steer " + selected)
        if len(self._pending_steering) > previous:
            self._steering_restore_positions.setdefault(selected, []).append(position)
            self._queued_messages.remove(selected)
            self._selected_queued_message = None
            if self.screen_stack:
                try:
                    self.screen_stack[0].query_one("#queue-notice").display = False
                except (NoMatches, NoScreen, ScreenStackError, IndexError):
                    pass
            self._paint_queued_messages()

    def _show_operational_log(self, arg: str = "") -> None:
        """Show recent non-transcript events for this conversation."""
        limit = 20
        if arg:
            try:
                limit = max(1, min(int(arg), 100))
            except ValueError:
                self._append("  " + tr("Usage: /log [count]"), MUTED)
                return
        entries = self._active_lane().operational_log[-limit:]
        if not entries:
            self._append("  " + tr("Operational log is empty."), MUTED)
            return
        self._append("  " + tr(
            "Operational log · last {count} events · these are not part of the conversation",
            count=len(entries)), MUTED)
        for timestamp, text in entries:
            self._append(f"  {time.strftime('%H:%M:%S', time.localtime(timestamp))} · {text}", MUTED)

    def _return_steering_to_queue(self, instructions, *, unsupported=False):
        from isycode.reasoning_options import record_steering_result
        self._update_followups(instructions, status="returned")
        for instruction in reversed(list(instructions)):
            positions = self._steering_restore_positions.get(instruction, [])
            position = positions.pop() if positions else len(self._queued_messages)
            self._queued_messages.insert(min(position, len(self._queued_messages)), instruction)
        self._steering_try_active = False
        if unsupported:
            record_steering_result(*self._steering_target(), False)
        self._paint_queued_messages()
        message = (tr("Your message is queued for the next turn.") if unsupported else
                   tr("No confirmation. Your message is back in the queue."))
        if self._lane_on_screen():
            self._queue_steer_warning(message)
        self._set_activity(message, YELLOW)
        self._append(message, YELLOW, log_only=True)

    def _undo_queued_message(self):
        if not self.screen_stack or getattr(self, "_shutting_down", False):
            return
        selected = self._selected_queued_message
        if selected is None or selected not in self._queued_messages:
            return
        prompt = self.screen_stack[0].query_one("#prompt-input", PromptArea)
        if prompt.text:
            self.notify(tr("Draft kept; queued message stays pending"), severity="warning")
            return
        self._queued_messages.remove(selected)
        self._selected_queued_message = None
        prompt.load_text(selected)
        self._paint_queued_messages()
        prompt.focus()

    def on_session_option_list_delete_requested(self, event) -> None:
        event.stop()
        session_id = str(event.session_id)
        if session_id.startswith("iteration:"):
            self.run_worker(self._delete_iteration_session(session_id.removeprefix("iteration:")),
                            group="session-delete", exclusive=True)
            return
        self.run_worker(self._delete_chat_session(session_id, allow_once=True), group="session-delete", exclusive=True)

    def _session_state(self) -> dict:
        return {"provider": selected_provider_name(), "model": resolved_chat_model(),
                "role": ({"kind": self._active_role["kind"], "name": self._active_role["name"]}
                         if self._active_role else None),
                "context_path": "AGENTS.md" if self._agent_context and self._agent_context["path"] == "AGENTS.md" else None,
                "draft": self._draft_text,
                "tool_history": self._tool_history,
                "conversation_summary": self._conversation_summary,
                "idea_box": self._idea_box,
                "usage": self._usage.to_state()}

    def _open_idea_note(self) -> None:
        self.push_screen(IdeaNoteScreen(self._idea_box or "Capture an idea · Ctrl+Shift+Enter"))

    def _begin_lane_operation(self, label: str, *, kind: str, new_turn: bool = False):
        """Track the current async operation separately from the whole turn."""
        lane = self._active_lane()
        now = _time.monotonic()
        if new_turn or lane.turn_started_at is None:
            lane.turn_started_at = now
        lane.operation_label = label
        lane.operation_kind = kind
        lane.operation_started_at = now
        self._paint_idea_box()
        return lane

    def _finish_lane_operation(self) -> None:
        lane = self._active_lane()
        lane.operation_started_at = None
        lane.operation_label = ""
        lane.operation_kind = ""
        lane.turn_started_at = None
        self._paint_idea_box()

    def _turn_busy(self) -> bool:
        """Whether a model request or a tool operation is in flight."""
        lane = self._active_lane()
        return ((self._loop_task is not None and not self._loop_task.done())
                or lane.operation_started_at is not None)

    def _paint_idea_box(self) -> None:
        if (not self._lane_on_screen() or not self.is_mounted
                or not self.screen_stack or getattr(self, "_shutting_down", False)):
            return
        for screen in self.screen_stack:
            if isinstance(screen, IdeaNoteScreen) and screen.is_mounted:
                try:
                    screen.query_one("#idea-note-content", Static).update(
                        Text(self._idea_box or tr("Capture an idea · Ctrl+Shift+Enter")))
                except (NoMatches, NoScreen, ScreenStackError):
                    pass
        try:
            box = self.screen_stack[0].query_one("#idea-box", Static)
        except (NoMatches, NoScreen, ScreenStackError, IndexError):
            return
        body = self._idea_box or tr("Capture an idea · Ctrl+Shift+Enter")
        if not box.display:
            # The panel is collapsed on small terminals; keep the captured idea
            # readable on the activity line instead of losing it.
            if self._idea_box and not self._turn_busy():
                self._set_activity(tr("Idea · {idea}", idea=self._idea_box), MUTED)
            return
        is_narrow = getattr(self, "size", None) and self.size.width < 100
        title = tr("Idea · Space") if is_narrow else tr("Idea · Space expand")
        box.border_title = " " + title + " "
        lane = self._active_lane()
        busy = self._turn_busy()
        width = box.content_size.width
        heading = Text()
        if busy:
            now = _time.monotonic()
            started_at = lane.operation_started_at
            elapsed_s = max(0, int(now - started_at)) if started_at is not None else 0
            action = lane.operation_label or tr("Thinking…")
            elapsed = _elapsed_label(elapsed_s)
            total = ""
            if lane.turn_started_at is not None:
                total = " · total " + _elapsed_label(now - lane.turn_started_at)
            if width and width < cell_len(total + elapsed) + 14:
                total = ""
            mark = "> " if self._ascii_only else "◆ "
            if width:
                action = _fit_cells(action, width - cell_len(mark + elapsed + total) - 1)
            heading.append(mark, style=CYAN)
            heading.append(action, style="bold " + TEXT)
            heading.append(" " + elapsed, style=YELLOW)
            heading.append(total, style=MUTED)
            heading.append("\n")
        # Keep model metadata off the operation clock, even during long tool runs.
        label = tr("Idea box") if not busy else ""
        heading.append(label, style="bold " + TEXT)
        joiner = " · " if label else ""
        try:
            name = selected_provider_name()
            model = resolved_chat_model(name)
            from isycode.model_presentation import model_display_name
            preset = PRESETS.get(name, {})
            preset_label = preset.get("label") or name
            model_name = model_display_name(model)
            available = width - cell_len(label + joiner)
            if is_narrow:
                if box.content_size.width and available >= 7:
                    provider_budget = min(cell_len(preset_label), max(3, min(8, available // 3)))
                    compact_provider = _fit_cells(preset_label, provider_budget)
                    model_budget = max(1, available - cell_len(compact_provider) - 1)
                    compact_model = _fit_cells(model_name, model_budget)
                    heading.append(joiner + compact_provider + "/" + compact_model, style=CYAN)
            else:
                from isycode.reasoning_options import reasoning_label
                suffix = f" / {tr(reasoning_label(name, model, preset.get('reasoning_effort')).capitalize())} · {preset_label}"
                if width and available < cell_len(suffix) + 6:
                    suffix = " · " + preset_label
                if width and available < cell_len(suffix) + 6:
                    suffix = ""
                if width:
                    model_name = _fit_cells(model_name, available - cell_len(suffix))
                heading.append(joiner + model_name, style=CYAN)
                heading.append(suffix, style=MUTED)
        except (ConfigurationError, ProviderError):
            pass
        if not heading.plain.endswith("\n"):
            heading.append("\n")
        heading.append(body, style=TEXT if self._idea_box else MUTED)
        box.update(heading)

    def _mark_idea_nudge_due(self) -> None:
        self._idea_nudge_due = True

    def _apply_idea_nudge(self, messages: list[dict], chat_tools: list[dict] | None) -> None:
        if not self._idea_nudge_due or not chat_tools:
            return
        names = {
            tool.get("function", {}).get("name")
            for tool in chat_tools if isinstance(tool, dict)
        }
        if IDEA_BOX_TOOL_NAME not in names:
            return
        messages[:] = [
            message for message in messages
            if not (message.get("role") == "system"
                    and isinstance(message.get("content"), str)
                    and message["content"].startswith(IDEA_NUDGE_PREFIX))
        ]
        messages.insert(1, {"role": "system", "content": idea_nudge(self._idea_box)})
        self._idea_nudge_due = False

    def _send_next_queued_message(self):
        if self._loop_task is not None or not self._queued_messages:
            return
        if len(self.screen_stack) > 1:
            self.set_timer(0.25, self._send_next_queued_message)
            return
        text = str(self._queued_messages[0])
        try:
            self._image_attachments.prepare([{"role": "user", "content": text}], selected_provider_name(), resolved_chat_model(selected_provider_name()))
        except ValueError as exc:
            self.notify(tr("Queue paused · {text}", text=str(exc)), severity="warning")
            return
        self._queued_messages.pop(0)
        self._paint_queued_messages()
        prompt = self.query_one("#prompt-input", PromptArea)
        current_draft = prompt.text
        self._accept_prompt(prompt, text)
        if current_draft and not prompt.text:
            prompt.load_text(current_draft)

    def _sessions_enabled(self) -> bool:
        """Saving needs a recurring workspace owner plus both session grants."""
        if self._chat_session_owner is None:
            return False
        try:
            grants = WorkspaceAuthority(self._workspace_root).effective_policy().get("grants", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        return all(displayed_on(action, grants.get(action, {}))
                   for action in ("session.create", "session.resume"))

    def _show_chat_again(self) -> None:
        self.query_one("#work-list").display = False
        runner = getattr(self, "_ishyp_runner", None)
        host_key = getattr(self, "_ishyp_host_lane_key", None)
        host_sid = getattr(self, "_ishyp_host_session_id", None)
        host_lane = getattr(self, "_ishyp_host_lane", None)
        fg_key = getattr(self, "_foreground_key", None)
        fg_lane = self._foreground_lane() if hasattr(self, "_foreground_lane") else None
        # _active_chat_session_id follows the saved-session bookkeeping, not the
        # lane on screen: after [Abrir] it still named the host session, so the
        # dashboard was re-shown and the worker conversation never appeared.
        active_sid = (getattr(fg_lane, "session_id", None) if fg_lane is not None
                      else getattr(self, "_active_chat_session_id", None))
        on_host_with_ishyp = bool(
            runner is not None and runner.running
            and (
                (host_lane is not None and fg_lane is host_lane)
                or (host_key is not None and fg_key == host_key)
                or (host_sid is not None and active_sid == host_sid)
            )
        )
        try:
            stage = self.query_one("#ishyp-stage")
        except NoMatches:
            stage = None
        if on_host_with_ishyp and stage is not None:
            if not list(stage.children):
                from isycode.ishyp_screen import IshypPanel
                stage.mount(IshypPanel(runner))
            stage.display = True
            self.query_one("#chat").display = False
        else:
            if stage is not None:
                stage.display = False
            self.query_one("#chat").display = True

    def _conversation_row(self, session, limits: dict | None = None) -> dict[str, Any]:
        """One list row from a SessionSummary (or, from older owners, a ChatSession)."""
        if hasattr(session, "last_content"):
            content, sent, role = session.last_content, session.last_sent_at, session.last_role
            model, provider = session.model, session.provider
            count, chars, truncated = session.message_count, session.context_chars, session.last_truncated
        else:
            last = session.messages[-1] if session.messages else {}
            last = last if isinstance(last, dict) else {}
            content, sent, role = str(last.get("content", "")), last.get("sent_at"), str(last.get("role") or "")
            model = str(session.state.get("model") or "")
            provider = str(session.state.get("provider") or "")
            count, truncated = len(session.messages), False
            chars = sum(len(str(item.get("content") or "")) for item in session.messages if isinstance(item, dict))
        limits = {} if limits is None else limits
        if (provider, model) not in limits:
            from isycode.providers import model_context_limit
            limits[(provider, model)] = model_context_limit(provider, model)[0] if provider and model else None
        context, percent = context_badge(chars, limits[(provider, model)])
        row = {
            "id": session.session_id,
            "workspace": self._workspace_root.name,
            "title": session.title,
            "preview": preview_line(content),
            "detail": str(content),
            "last_role": role,
            "messages": count,
            "context": context,
            "context_percent": percent,
            "model": model,
            "provider": provider,
            "age": age_label(sent or session.updated_at),
            "status": "idle",
        }
        if truncated:
            row["load_detail"] = lambda sid=session.session_id: self._load_last_message(sid)
        return row

    def _load_last_message(self, session_id: str) -> str | None:
        """The whole last message of a saved conversation, through the owner (worker thread)."""
        owner = self._chat_session_owner
        if owner is None:
            return None
        outcome, session, _revision = owner.review(session_id)
        if outcome.decision != "ALLOW" or session is None or not session.messages:
            return None
        return str(session.messages[-1].get("content") or "")

    def action_open_session_search(self) -> None:
        """Cross-session search (Ctrl+Shift+F); resumes the chosen conversation."""
        owner = self._chat_session_owner
        if owner is None or not self._sessions_enabled():
            self.notify(tr("Saving conversations is off · turn it on in Settings → Authority."),
                        severity="warning")
            return
        outcome, sessions = owner.list_conversations()
        if outcome.decision != "ALLOW":
            self.notify(tr("Conversations unavailable · {value}", value=outcome.reason[:120]),
                        severity="warning")
            return
        self.push_screen(SessionSearchScreen(sessions), self._session_search_result)

    def _session_search_result(self, session_id: str | None) -> None:
        if session_id:
            self.run_worker(self._resume_chat_session(session_id),
                            exclusive=True, group="session-resume")

    async def _show_chat_sessions(self) -> None:
        self.query_one("#chat").display = False
        try:
            self.query_one("#ishyp-stage").display = False
        except NoMatches:
            pass
        self.query_one("#work-list", WorkList).display = True
        await self._refresh_work_list()
        self.query_one("#work-conversations", OptionList).focus()

    def _harness_store(self) -> HarnessStore:
        return HarnessStore()

    async def _choose_harness_root(self, harness_id: str) -> bool:
        if harness_id not in CATALOG_IDS:
            return False
        label = harness_id.title()
        try:
            candidate = await choose_harness_folder(
                Path.home(), title=f"Choose the folder for {label}")
            if candidate is None:
                return False
            safe_root = validate_picked_root(candidate)
        except (FilePickerUnavailable, OSError, ValueError) as exc:
            self._set_activity(tr("Folder selection for {label} failed · {value}", label=label, value=str(exc)[:120]), YELLOW)
            return False
        if not await self._await_screen(HarnessFolderConfirmScreen(harness_id, safe_root)):
            return False
        try:
            await asyncio.to_thread(self._harness_store().set_root, harness_id, safe_root)
        except (OSError, ValueError) as exc:
            self._set_activity(tr("Multi Harness folder not saved · {value}", value=str(exc)[:120]), YELLOW)
            return False
        self._set_activity(tr("Multi Harness · {label} folder saved", label=label), GREEN)
        return True

    async def _copy_harness_default_model(self, provider_id: str, model_id: str) -> bool:
        if not copyable_default_model(provider_id, model_id, preset_ids=set(PRESETS)):
            return False
        if not await self._await_screen(HarnessModelConfirmScreen(provider_id, model_id)):
            return False
        try:
            provider, model = await asyncio.to_thread(
                copy_default_model_selection, provider_id, model_id)
        except (OSError, ValueError):
            self._set_activity(tr("Multi Harness model selection was not saved"), YELLOW)
            return False
        self._provider_env_override = True
        self._model_env_override = True
        if self.screen_stack:
            self._paint_idea_box()
        self._set_activity(tr("Model selection saved · {model_display_label}", model_display_label=self._model_display_label(provider, model)), GREEN)
        return True

    async def _import_harness_transcript(
            self, harness_id: str, root: Path, relative_path: str) -> bool:
        if self._loop_task is not None and not self._loop_task.done():
            self._set_activity(tr("Still working · finish or cancel the current reply first."), YELLOW)
            return False
        if harness_id not in CATALOG_IDS:
            return False
        if not await self._await_screen(HarnessTranscriptConfirmScreen(harness_id, relative_path)):
            return False
        try:
            transcript = await asyncio.to_thread(read_transcript, root, relative_path)
        except (OSError, ValueError) as exc:
            self._set_activity(tr("Transcript copy failed · {value}", value=str(exc)[:160]), YELLOW)
            return False
        return await self._apply_harness_transcript(harness_id, transcript)

    async def _apply_harness_transcript(
            self, harness_id: str, transcript: TranscriptCopy) -> bool:
        label = harness_id.title()
        copied_label = (
            f"Copied transcript from {label}. This is a copy of text, not the same process "
            "and not the same agent."
        )
        messages = ({"role": "user", "content": copied_label}, *transcript.messages)
        saving = self._sessions_enabled()
        owner = self._chat_session_owner if saving else None
        if saving and owner is None:
            self._set_activity(tr("Transcript copy could not access the conversation owner."), YELLOW)
            return False

        for item in messages:
            role = item.get("role")
            content = item.get("content")
            if role not in {"user", "assistant"} or not isinstance(content, str):
                continue
            content = ChatSessionStore._sanitize_text(content)
            self._history.append({"role": role, "content": content})
            if role == "user":
                self._mount_user_turn(content)
            else:
                chat = self.query_one(ChatArea)
                chat.mount(SelectableText(
                    rich_markdown(content, root=self._workspace_root),
                    selection_text=content,
                ))
                record = getattr(self, "_record_conversation_files", None)
                if callable(record):
                    record(content)
                chat.follow_tail()

            if not saving:
                continue
            outcome, session_id = owner.record(
                self._active_chat_session_id, role, content, state=None)
            if outcome.decision != "ALLOW":
                self._set_activity(tr("Transcript copy stopped · {value}", value=outcome.reason[:160]), YELLOW)
                return False
            if session_id is None:
                self._set_activity(tr("Transcript copy stopped · session id was not returned."), YELLOW)
                return False
            self._active_chat_session_id = session_id
            self._active_lane().persisted_messages += 1

        self._set_activity(
            tr("Copied transcript from {label} · {len} messages", label=label, len=len(transcript.messages)), GREEN)
        return True

    async def _multi_harness_snapshot(self) -> tuple[list[dict[str, Any]], int]:
        probes = await probe_catalog()
        roots: dict[str, Path] = {}
        automatic_roots: dict[str, bool] = {}
        try:
            picked_roots = self._harness_store().roots()
        except (OSError, ValueError):
            picked_roots = {}
        for harness_id in CATALOG_IDS:
            result = probes[harness_id]
            root = None
            automatic = True
            picked = picked_roots.get(harness_id)
            if picked is not None:
                try:
                    root = validate_picked_root(picked)
                    automatic = False
                except ValueError:
                    root = None
            if root is None:
                root = unlock_dotfolder(result)
                automatic = True
            if root is None:
                continue
            roots[harness_id] = root
            automatic_roots[harness_id] = automatic

        read_results: dict[str, tuple[list[Any], list[Any]]] = {}
        transcript_results: dict[str, list[str]] = {}
        if roots:
            harness_ids = list(roots)
            values = await asyncio.gather(*(
                asyncio.to_thread(
                    read_harness_root, harness_id, roots[harness_id],
                    automatic=automatic_roots[harness_id])
                for harness_id in harness_ids
            ), return_exceptions=True)
            for harness_id, value in zip(harness_ids, values):
                if not isinstance(value, Exception):
                    read_results[harness_id] = value
            transcript_values = await asyncio.gather(*(
                asyncio.to_thread(transcript_candidates, harness_id, roots[harness_id])
                for harness_id in harness_ids
            ), return_exceptions=True)
            for harness_id, value in zip(harness_ids, transcript_values):
                if not isinstance(value, Exception):
                    transcript_results[harness_id] = value

        all_settings = [
            setting
            for settings, _ in read_results.values()
            for setting in settings
        ]
        present = present_by_semantic(all_settings)
        sections: list[dict[str, Any]] = []
        for harness_id in CATALOG_IDS:
            probe = probes[harness_id]
            settings, skipped = read_results.get(harness_id, ([], []))
            rendered = []
            for setting in settings:
                rendered.append({
                    "semantic_id": setting.semantic_id,
                    "pointer": setting.pointer,
                    "edge": setting.edge,
                    "display_value": setting.display_value,
                    "n": len(present.get(setting.semantic_id, set())) if setting.semantic_id else 0,
                    "counts_toward_n": setting.counts_toward_n,
                    "provider_id": setting.provider_id,
                    "model_id": setting.model_id,
                    "copyable": (
                        not automatic_roots.get(harness_id, True)
                        and
                        setting.semantic_id == "default_model"
                        and setting.edge == "same"
                        and copyable_default_model(
                            setting.provider_id, setting.model_id, preset_ids=set(PRESETS))
                    ),
                })
            sections.append({
                "harness_id": harness_id,
                "checking": False,
                "unlocked": harness_id in roots and harness_id in read_results,
                "automatic": automatic_roots.get(harness_id, True),
                "root": str(roots[harness_id]) if harness_id in roots else "",
                "version_line": probe.version_line,
                "executable": str(probe.executable) if probe.executable is not None else "",
                "settings": rendered,
                "skipped_count": len(skipped),
                "transcript_sources": transcript_results.get(harness_id, []),
            })

        transcript_count = 0
        owner = self._chat_session_owner
        if owner is not None and self._sessions_enabled():
            outcome, sessions = await asyncio.to_thread(owner.list_conversations)
            if outcome.decision == "ALLOW":
                transcript_count = len(sessions)
        return sections, transcript_count

    async def _show_multi_harness(self) -> None:
        while True:
            screen = MultiHarnessScreen()

            async def load() -> None:
                try:
                    sections, transcript_count = await self._multi_harness_snapshot()
                except (OSError, RuntimeError, ValueError):
                    sections = [
                        {"harness_id": harness_id, "checking": False,
                         "unlocked": False, "settings": []}
                        for harness_id in CATALOG_IDS
                    ]
                    transcript_count = 0
                screen.update_snapshot(sections, transcript_count)

            loader = asyncio.create_task(load())
            try:
                selected = await self._await_screen(screen)
            finally:
                if not loader.done():
                    loader.cancel()
                await asyncio.gather(loader, return_exceptions=True)
            if selected is None:
                return
            if selected.startswith("compose:"):
                from isycode.harness_graph import repair_compose, repair_compose_all, repair_targets
                semantic_id = selected.removeprefix("compose:")
                if semantic_id == "all":
                    rows = screen._gap_rows()
                    brief = repair_compose_all(rows)
                    targets = repair_targets(rows)
                else:
                    row = next(item for item in screen._gap_rows() if item["semantic_id"] == semantic_id)
                    brief = repair_compose(semantic_id, row["harnesses"])
                    targets = repair_targets([row])
                action = await self._await_screen(HarnessRepairConfirmScreen(targets, brief))
                if action == "lane":
                    await self._launch_repair_conversation(brief)
                elif action == "hive":
                    await self._launch_hive_agent(brief)
                continue
            if selected.startswith("verify:"):
                harness_id = selected.removeprefix("verify:")
                if harness_id in CATALOG_IDS:
                    # Explicit user action: run the `--version` probe for this
                    # harness's resolved executable, then refresh the screen.
                    result = await asyncio.to_thread(
                        probe_catalog_entry, harness_id, timeout=3.0)
                    if result.executable is not None:
                        verified = await asyncio.to_thread(verify_probe, result, timeout=3.0)
                        self._set_activity(tr(
                            "{harness} version · {line}",
                            harness=harness_id,
                            line=verified.version_line or tr("no version answer")), GREEN)
                    else:
                        self._set_activity(
                            tr("{harness} · executable not found on PATH", harness=harness_id), YELLOW)
                continue
            if selected.startswith("copy:"):
                harness_id = selected.removeprefix("copy:")
                identity = screen.copyable_models.get(harness_id)
                if identity is not None:
                    await self._copy_harness_default_model(*identity)
                continue
            if selected.startswith("transcript:"):
                harness_id = selected.removeprefix("transcript:")
                source = screen.transcript_sources.get(harness_id)
                if source is not None:
                    root, relative_path = source
                    await self._import_harness_transcript(harness_id, Path(root), relative_path)
                continue
            await self._choose_harness_root(selected)

    async def _launch_repair_conversation(self, brief: str) -> None:
        """Open a fresh conversation lane and post the repair compose to it.

        The new lane runs in the current workspace's mode (Classic by default
        for new folders), so the model that answers is bound by the same
        Sentinel / Authority gates as any other turn. The compose is a review
        proposal, not execution authority: the model still needs per-action
        approval.
        """
        if not brief.strip():
            self._append("  " + tr("Repair compose is empty."), YELLOW)
            return
        self._capture_running_session()
        lane = open_lane(self, None)
        self._show_lane(lane)
        self._append("  " + tr("Repair conversation opened · running the compose in the background."), CYAN)
        status = self._post_user_text(lane, brief)
        if status == "full":
            self._append("  " + tr("Repair lane is busy; the compose is queued."), YELLOW)
        elif status == "queued":
            self._append("  " + tr("Repair compose queued behind the current turn."), YELLOW)
        self.run_worker(self._refresh_work_list(), group="work-list")

    async def _launch_hive_agent(self, brief: str) -> None:
        """Compatibility route: repairs run through the existing authorized lane."""
        if not brief.strip():
            self._append("  " + tr("Repair compose is empty."), YELLOW)
            return
        self._append("  " + tr("External Hive launch is unavailable; opening an ISyCode repair conversation with the current model."), YELLOW)
        await self._launch_repair_conversation(brief)

    def _conversation_status(self) -> str:
        if isinstance(self.screen, (ApprovalScreen, ContextAccessScreen, AgentQuestionScreen)):
            return "waiting"
        return "generating" if self._loop_task and not self._loop_task.done() else "idle"

    def _paint_work_status(self) -> None:
        # The list describes the screen, so it reads the lane on screen. A refresh
        # worker started inside a background turn inherits that turn's pinned lane;
        # read through it, the hidden conversation looked current and "generating".
        token = conversation_lane_context.set(None)
        try:
            self._paint_work_status_on_screen()
        finally:
            conversation_lane_context.reset(token)

    def _paint_work_status_on_screen(self) -> None:
        if not self.screen_stack:
            return  # the 1 s timer can still tick while the app shuts down
        self._sync_terminal_title()
        if self._throughput.tick(_time.monotonic()):
            self._refresh_usage()
        if self._loop_task is not None and not self._loop_task.done():
            self._paint_idea_box()
        try:
            panel = self.screen_stack[0].query_one("#work-list", WorkList)
            if not panel.display:
                return
            for row in self._work_rows:
                row["current"] = row["id"] == (self._active_chat_session_id or "memory")
                if row.get("session_kind") != "iterative":
                    if row["current"]:
                        row["status"] = self._conversation_status()
                    else:
                        other = self._lanes.get(row["id"])
                        live = other is not None and other.loop_task is not None and not other.loop_task.done()
                        # Running in a lane that is not on screen: dash-style "background".
                        row["status"] = "background" if live else "idle"
            rows = list(self._work_rows)
            if self._subagent_running:
                rows.append({"id": "child", "workspace": self._workspace_root.name,
                             "title": self._child_title or "Child", "preview": preview_line(self._child_task),
                             "age": "now", "status": "generating", "current": False})
            idle = sum(row["status"] == "idle" for row in rows)
            working = sum(row["status"] == "generating" for row in rows)
            background = sum(row["status"] == "background" for row in rows)
            waiting = sum(row["status"] == "waiting" for row in rows)
            tail = f"{idle} idle" + (f" · {working} working" if working else "") + (
                f" · {background} background" if background else "") + (
                f" · {waiting} needs input" if waiting else "")
            panel.show_rows(rows, heading=fit_heading(str(self._workspace_root), tail,
                                                      self._idle_content_width()))
        except (NoMatches, NoScreen):
            return

    async def _refresh_work_list(self) -> None:
        # A second caller used to return while the first was still loading, so the
        # list stayed idle or empty. The waiter marks another pass; the holder runs it.
        self._work_refresh_again = True
        async with self._work_refresh_lock:
            while self._work_refresh_again:
                self._work_refresh_again = False
                self._reviewed_session_title = None  # titles may have changed
                sessions = []
                owner = self._chat_session_owner
                if owner is not None and self._sessions_enabled():
                    # Summaries skip parsing transcripts that did not change; owners
                    # without them (older or test doubles) list full transcripts.
                    lister = getattr(owner, "list_conversation_summaries", None) or owner.list_conversations
                    outcome, sessions = await asyncio.to_thread(lister)
                    if outcome.decision != "ALLOW":
                        self._set_activity(tr("Conversations unavailable · {value}", value=outcome.reason[:100]), YELLOW)
                limits: dict = {}
                self._work_rows = [self._conversation_row(session, limits) for session in sessions]
                if self._sessions_enabled():
                    try:
                        iterations = await asyncio.to_thread(self._iteration_owner().list_sessions)
                        for item in iterations:
                            self._work_rows.append({"id": "iteration:" + item["iteration_session_id"],
                                "title": item["title"], "session_kind": "iterative",
                                "model": item["participants"][0]["model"] if item["participants"] else "",
                                "provider": item["participants"][0]["provider"] if item["participants"] else "",
                                "workspace": self._workspace_root.name,
                                "status": "generating" if item["status"] == "RUNNING" else "waiting" if item["status"] == "WAITING_FOR_HUMAN" else "idle",
                                "age": age_label(item["created_at"]),
                                "detail": " → ".join(self._model_display_label(p["provider"], p["model"]) for p in item["participants"]) + "\n" + item["status"] + "\n\n" + (item["turns"][-1]["content"] if item["turns"] else "")})
                    except (OSError, RuntimeError, ValueError):
                        self._set_activity(tr("Iteration sessions unavailable; ordinary sessions preserved."), YELLOW)
                if not self._active_chat_session_id:
                    self._work_rows.insert(0, {"id": "memory", "workspace": self._workspace_root.name,
                                              "title": "Current conversation", "preview": "",
                                              "age": "", "status": "idle"})
                self._annotate_ishyp_work_rows(self._work_rows)
                self._paint_work_status()

    def _annotate_ishyp_work_rows(self, rows: list[dict[str, Any]]) -> None:
        """Tag the conversation hosting an active /ishyp runner so it stands out in the list and side detail."""
        runner = getattr(self, "_ishyp_runner", None)
        if runner is None or not getattr(runner, "running", False):
            return
        workers, _ = runner.snapshot()
        alive = [w for w in workers if w.get("state") != "stopped"]
        if not alive:
            return
        working = [w for w in alive if w.get("state") in {"working", "closing"}]
        fixers = [w for w in alive if w.get("role") != "audit"]
        has_orq = len(fixers) != len(alive)
        head = (f"ORQ + {len(fixers)} sub-agentes" if has_orq else f"{len(fixers)} workers")
        if working:
            active_jobs = ", ".join(f"{w['title']}:{w['job_label']}" if w.get("job_label") else w["title"] for w in working)
            summary = f"{head} · trabajando ({active_jobs})"
        else:
            summary = f"{head} · esperando PRs"
        host_sid = getattr(self, "_ishyp_host_session_id", None)
        host_key = getattr(self, "_ishyp_host_lane_key", None)
        for row in rows:
            row_id = row.get("id")
            is_host = (
                (host_sid is not None and row_id == host_sid)
                or (host_sid is None and row_id == "memory")
                or (host_key is not None and row_id == host_key)
            )
            if is_host:
                row["ishyp_badge"] = "ISHYP"
                row["ishyp_summary"] = summary
                if working and row.get("status") == "idle":
                    row["status"] = "background"
                break

    async def _legacy_chat_sessions_menu(self) -> None:
        owner = self._chat_session_owner
        if owner is None:
            self._append("  " + tr("Only recurring workspaces keep conversations; this run stays in memory."),
                         MUTED)
            return
        if not self._sessions_enabled():
            self._append("  " + tr("Saving conversations is off · turn it on in Settings → Authority."), MUTED)
            return
        outcome, sessions = await asyncio.to_thread(owner.list_conversations)
        if outcome.decision != "ALLOW":
            self._append("  " + tr("Conversations unavailable · {value}", value=outcome.reason[:180]), YELLOW)
            return
        entries = [self._entry("Start a new conversation", "chat_session_new", "")]
        for session in sessions[:50]:
            when = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(session.updated_at))
            if session.session_id == self._active_chat_session_id:
                label = tr("{title} · {count} messages · {when} · current",
                           title=session.title, count=len(session.messages), when=when)
            else:
                label = tr("{title} · {count} messages · {when}",
                           title=session.title, count=len(session.messages), when=when)
            entries.append(self._entry(
                label, "chat_session_resume", session.session_id, translate=False))
        if not sessions:
            entries.append(self._entry("No saved conversations yet", "info"))
        entries.append(self._entry("Back", "settings_back", ""))
        self._menu_stack = []
        self._render_menu("chat_sessions", "Conversations", entries)

    def _clear_open_conversation(self) -> None:
        """Drop the open chat. Does not create or delete a saved session."""
        lane = self._foreground_lane()
        lane.full_access_scope = None
        lane.interrupted_turn = None
        self._paint_workspace_chrome()
        self.query_one("#prompt-input", PromptArea).load_text("")
        self._draft_text = ""
        self._retry_prompt = None
        self._history = []
        self._tool_history = []
        lane.persisted_messages = 0
        lane.turn_message_anchor = None
        lane.open_user_prompt = None
        self._idea_box = ""
        self._idea_nudge_due = False
        self._paint_idea_box()
        self._usage = UsageLedger()
        self._last_context_input_tokens = self._last_request_chars = None
        self._last_usage_model = self._active_context_messages = None
        self._last_output_tokens = 0
        self._throughput = ThroughputMeter()
        self._refresh_usage()
        self._conversation_summary = ""
        self._conversation_recent_context = ""
        self._show_agent_tasks([])
        self._active_chat_session_id = None
        self._session_save_warned = False
        lane.session_context_key = fresh_session_context_key()
        lane.session_context_initialized = False
        lane.session_context_digest = ""
        lane.lines.clear()
        lane.partial = ""
        lane.partial_reason = ""
        lane.partial_reason_chunks = []
        lane.stream_widget = None
        lane.stream_block = None
        self.query_one(ChatArea).remove_children()
        self._show_chat_again()
        self._mount_idle_board()
        self._sync_terminal_title("")

    def _start_new_conversation(self) -> None:
        self.call_after_refresh(self.query_one("#prompt-input", PromptArea).focus)
        current = self._foreground_lane()
        busy = current.loop_task is not None and current.loop_task is not asyncio.current_task() and not current.loop_task.done()
        if not busy and not current.history and not current.lines and not current.session_id:
            reset_files = getattr(self, "_reset_conversation_files", None)
            if callable(reset_files):
                reset_files()
            self._show_chat_again()
            self._append("  " + tr("New conversation."), MUTED)
            if self._sessions_enabled() and self._chat_session_owner is not None:
                outcome, sid = self._chat_session_owner.manage(
                    "state", None, json.dumps(self._session_state()))
                if outcome.decision == "ALLOW":
                    self._active_chat_session_id = sid
            self.run_worker(self._refresh_work_list(), group="work-list")
            return
        self._capture_running_session()
        self._show_lane(open_lane(self, None))
        reset_files = getattr(self, "_reset_conversation_files", None)
        if callable(reset_files):
            reset_files()
        self._append("  " + tr("New conversation."), MUTED)
        if self._sessions_enabled() and self._chat_session_owner is not None:
            outcome, sid = self._chat_session_owner.manage("state", None, json.dumps(self._session_state()))
            if outcome.decision == "ALLOW":
                self._active_chat_session_id = sid
        self.run_worker(self._refresh_work_list(), group="work-list")

    async def _resume_chat_session(self, session_id: str) -> None:
        if session_id.startswith("iteration:"):
            try:
                state = await asyncio.to_thread(self._iteration_owner().inspect, session_id.removeprefix("iteration:"))
                self._show_chat_again()
                self._show_iteration_state(state)
            except (OSError, RuntimeError, ValueError):
                self._append(tr("Iteration unavailable or denied."), YELLOW)
            return
        owner = self._chat_session_owner
        if owner is None or not self._sessions_enabled():
            self._append("  " + tr("Saving conversations is off; nothing was resumed."), MUTED)
            return
        current_id = self._active_chat_session_id or self._foreground_key
        if session_id == current_id:
            self._show_chat_again()
            return
        existing = self._lanes.get(session_id)
        if existing is not None and (
            (existing.loop_task is not None and not existing.loop_task.done())
            or existing.lines or existing.history
        ):
            self._capture_running_session()
            self._show_lane(existing)
            await self._refresh_work_list()
            return
        self._capture_running_session()
        outcome, session = await asyncio.to_thread(owner.resume, session_id)
        if outcome.decision != "ALLOW" or session is None:
            self._append("  " + tr("Conversation not resumed · {value}", value=outcome.reason[:180]), YELLOW)
            return
        await self._load_session_into_lane(open_lane(self, session.session_id), session)

    def _capture_lane_ui_state(self) -> dict:
        try:
            provider = selected_provider_name()
            model = resolved_chat_model(provider)
        except (ConfigurationError, ProviderError):
            provider, model = None, None
        return {
            "provider": provider,
            "model": model,
            "role": dict(self._active_role) if self._active_role else None,
            "context": dict(self._agent_context) if self._agent_context else None,
        }

    def _remember_lane_ui_state(self, lane) -> None:
        lane._isycode_ui_state = self._capture_lane_ui_state()

    def _restore_lane_ui_state(self, lane) -> bool:
        state = getattr(lane, "_isycode_ui_state", None)
        if not isinstance(state, dict):
            return False
        if state.get("provider") and not self._provider_env_override:
            os.environ["ISYCODE_PROVIDER"] = state["provider"]
        if (state.get("model") and not self._model_env_override
                and not self._provider_env_override):
            os.environ["ISYCODE_MODEL"] = state["model"]
        role = state.get("role")
        context = state.get("context")
        self._active_role = dict(role) if isinstance(role, dict) else None
        self._agent_context = dict(context) if isinstance(context, dict) else None
        return True

    def _legacy_context_anchors(self, lane, session) -> dict[int, int]:
        """Recover display-only per-turn anchors from SessionContextFile for legacy notes."""
        if not lane.tool_history:
            return {}
        if all(isinstance(ev, dict) and type(ev.get("after_message")) is int and ev["after_message"] >= 0
               for ev in lane.tool_history):
            return {}
        ctx_file = self._session_context_file(lane=lane)
        try:
            stat = ctx_file.path.stat()
            if stat.st_size <= 0 or stat.st_size > _MAX_LEGACY_CONTEXT_BYTES:
                return {}
            raw = ctx_file.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return {}
        return _infer_legacy_anchors_from_context(session.messages, lane.tool_history, raw)

    async def _load_session_into_lane(self, lane, session) -> None:
        """Replace a lane's transcript, notes and draft with exactly this saved session."""
        lane.full_access_scope = None
        lane.interrupted_turn = None
        lane.divergence_prompted = False
        lane.history = [{"role": message["role"], "content": message["content"]}
                        for message in session.messages]
        lane.persisted_messages = len(session.messages)
        # An unanswered prompt at the tail is the message a retry or resume answers.
        lane.open_user_prompt = (
            session.messages[-1].get("content")
            if session.messages and session.messages[-1].get("role") == "user" else None)
        lane.turn_message_anchor = None
        lane.session_save_warned = False
        state = session.state if isinstance(session.state, dict) else {}
        lane.tool_history = list(state.get("tool_history", []))
        lane.conversation_summary = state.get("conversation_summary", "")
        lane.conversation_recent_context = ""
        lane.idea_box = state.get("idea_box", "")
        lane.usage = UsageLedger.from_state(state["usage"]) if "usage" in state else UsageLedger()
        if "usage" not in state and session.messages:
            lane.usage.record(None)
        try:
            previous_provider = selected_provider_name()
            previous_model = resolved_chat_model(previous_provider)
        except (ConfigurationError, ProviderError):
            previous_provider, previous_model = None, None
        lane.throughput = ThroughputMeter()
        lane.retry_prompt = None
        lane.draft_text = state.get("draft", "")
        lane.partial = ""
        lane.partial_reason = ""
        lane.partial_reason_chunks = []
        lane.stream_widget = None
        lane.stream_block = None
        lane.session_context_key = session.session_id
        lane.session_context_initialized = True
        attachments = getattr(self, "_image_attachments", None)
        if attachments is not None:
            attachments.reserve_labels(session.messages)
        inferred = self._legacy_context_anchors(lane, session)
        base_lines = []
        for message in session.messages:
            if message["role"] == "user":
                base_lines.append(("user", message["content"], message.get("sent_at")))
            elif message["role"] == "assistant":
                base_lines.append(("assistant", message["content"], message.get("sent_at")))
        ctx_file = self._session_context_file(lane=lane)
        ctx_file.seed_from_messages(session.messages)
        lane.session_context_digest = ctx_file.file_digest()
        try:
            from isycode.turn_resume import load_interrupted
            lane.interrupted_turn = load_interrupted(
                ctx_file.resume_path,
                lane.persisted_messages,
                text_path=ctx_file.resume_text_path,
            )
        except (OSError, ValueError, TypeError):
            lane.interrupted_turn = None
        lane.lines = _weave_restored_tools(base_lines, lane.tool_history, inferred_anchors=inferred,
                                           interrupted=lane.interrupted_turn)
        self._show_lane(lane)
        if state.get("provider") and not self._provider_env_override:
            os.environ["ISYCODE_PROVIDER"] = state["provider"]
        if state.get("model") and not self._model_env_override and not self._provider_env_override:
            os.environ["ISYCODE_MODEL"] = state["model"]
        self._paint_idea_box()
        self._refresh_model_button()
        self._active_role = None
        role = state.get("role")
        if role:
            catalogs = {"agents": ISYCODE_AGENTS, "subagents": ISYCODE_SUBAGENTS, "motors": ISYCO_MOTORS}
            selected = next((item for item in catalogs.get(role["kind"], ())
                             if item.get("name") == role["name"]), None)
            if selected:
                self._active_role = {**selected, "kind": role["kind"]}
        self.query_one("#role-button", Button).label = self._role_button_label()
        self._agent_context = None
        self.query_one("#context-button", Button).label = tr("Context")
        if state.get("context_path"):
            await self._load_project_context()
        self.query_one("#context-button", Button).label = self._context_button_label()
        try:
            active_provider = selected_provider_name()
            active_model = resolved_chat_model(active_provider)
        except (ConfigurationError, ProviderError):
            active_provider, active_model = None, None
        if ((active_provider, active_model) != (previous_provider, previous_model)
                and active_provider and active_model):
            self._append(
                "  " + tr("Selected for this session · {model_display_label}",
                          model_display_label=self._model_display_label(active_provider, active_model)),
                MUTED)
        self._remember_lane_ui_state(lane)
        self._append("  " + tr("Conversation reopened · {title} · {len} messages", title=session.title, len=len(session.messages)), GREEN)
        if lane.interrupted_turn is not None:
            self._append(
                "  " + tr("Interrupted turn restored · write to continue it or use /resume"),
                CYAN,
            )
        self._sync_terminal_title(session.title)
        if self._foreground_lane() is lane:
            lane.persisted_state_snapshot = json.dumps(self._session_state(), sort_keys=True)
        await self._refresh_work_list()

    async def _delete_chat_session(self, session_id: str, *, allow_once: bool = False) -> None:
        owner = self._chat_session_owner
        if owner is None:
            return
        # Review without re-basing: an open, diverged continuity must stay diverged.
        outcome, session, reviewed = owner.review(session_id)
        if session is None:
            message = tr("Conversation unavailable · {value}", value=outcome.reason[:160])
            if session_id == self._active_chat_session_id:
                self._set_activity(message, YELLOW)
            self._append(message, YELLOW, log_only=True)
            return
        authority = WorkspaceAuthority(self._workspace_root)
        grant = authority.effective_policy().get("grants", {}).get("session.delete", {})
        if not allow_once and (not grant.get("enabled") or session_id not in grant.get("targets", [])):
            message = tr("Enable Delete current conversation in Settings → Authority first.")
            if session_id == self._active_chat_session_id:
                self._set_activity(message, YELLOW)
                self.notify_semantic(message, "warning")
            self._append(message, YELLOW, log_only=True)
            return
        if not await self._await_screen(DeleteSessionScreen(session.title)):
            message = tr("Conversation kept.")
            if session_id == self._active_chat_session_id:
                self._set_activity(message, MUTED)
            self._append(message, MUTED, log_only=True)
            return
        request = ActionRequest("session.delete", self._workspace_root, session_id,
                                {"session_id": session_id, "title": session.title[:80]},
                                execution_owner="session_delete")
        approval = self._action_approvals.issue(request, ttl_seconds=30)
        if not grant.get("enabled") or session_id not in grant.get("targets", []):
            authority = OneShotActionAuthority(authority, request)
        delete_owner = SessionDeleteOwner(self._workspace_root, authority, owner.store, self._action_approvals)
        # Writes this window made since the review (draft, notes) are not another
        # continuity: when it tracks this conversation, its own base is the reference.
        expected = reviewed
        if not owner.is_diverged(session_id) and owner.base_revision(session_id):
            expected = owner.base_revision(session_id)
        result = delete_owner.delete(session_id, session.title, approval, expected_revision=expected)
        message = tr("Conversation deletion · {decision} · {value}",
                     decision=result.decision, value=result.reason[:160])
        if result.decision == "ALLOW":
            from isycode.turn_resume import clear_interrupted
            ctx_del = SessionContextFile(self._workspace_root, session_id)
            clear_interrupted(ctx_del.resume_path, ctx_del.resume_text_path)
            if self._active_chat_session_id == session_id:
                lane = self._foreground_lane()
                task = lane.chat_turn_task if lane.chat_turn_task is not None and not lane.chat_turn_task.done() else lane.loop_task
                lane.loop_task = None
                lane.chat_turn_task = None
                lane.chat_request_task = None
                if task is not None and not task.done():
                    task.cancel()
                self._clear_open_conversation()
                self._set_activity(message, GREEN)
            else:
                self._drop_background_lane(session_id)
            self.run_worker(self._refresh_work_list(), group="work-list")
        elif session_id == self._active_chat_session_id:
            self._set_activity(message, YELLOW)
        self._append(message, MUTED, log_only=True)

    async def _delete_iteration_session(self, session_id: str) -> None:
        """Remove one iteration ledger after the same one-use session.delete gate."""
        from isycode.iteration import IterationLedger
        row = next((item for item in getattr(self, "_work_rows", [])
                    if item.get("id") == "iteration:" + session_id), None)
        title = str((row or {}).get("title") or "Iteration")
        if not await self._await_screen(DeleteSessionScreen(title, kind="iteration")):
            self._append("  " + tr("Iteration kept."), MUTED)
            return
        authority = WorkspaceAuthority(self._workspace_root)
        grant = authority.effective_policy().get("grants", {}).get("session.delete", {})
        shown = title[:80]
        request = ActionRequest("session.delete", self._workspace_root, session_id,
                                {"session_id": session_id, "title": shown},
                                execution_owner="session_delete")
        approval = self._action_approvals.issue(request, ttl_seconds=30)
        if not grant.get("enabled") or session_id not in grant.get("targets", []):
            authority = OneShotActionAuthority(authority, request)
        ledger = IterationLedger(self._iteration_owner())
        delete_owner = SessionDeleteOwner(
            self._workspace_root, authority, ledger, self._action_approvals)
        result = delete_owner.delete(session_id, shown, approval)
        reason = ledger.error or result.reason
        message = tr("Iteration deletion · {decision} · {value}",
                     decision=result.decision, value=reason[:160])
        self._set_activity(message, GREEN if result.decision == "ALLOW" else YELLOW)
        self._append(message, MUTED, log_only=True)
        if result.decision == "ALLOW":
            self.run_worker(self._refresh_work_list(), group="work-list")

    def _sessions_persisting(self) -> bool:
        return bool(
            self._chat_session_owner is not None
            and self._sessions_enabled()
            and not self._session_is_diverged(self._active_chat_session_id)
        )

    def _tool_history_anchor(self) -> int:
        """Persisted message index right before the currently running tool's reply."""
        lane = self._active_lane()
        if lane.turn_message_anchor is not None:
            return lane.turn_message_anchor
        if self._sessions_persisting():
            return lane.persisted_messages
        return len(self._history)

    def _prompt_already_saved(self, text: str) -> bool:
        """True when this exact prompt is the saved conversation's open message.

        A turn stopped before its answer already stored the prompt; resuming or
        retrying answers that message instead of appending a duplicate.
        """
        lane = self._active_lane()
        return bool(self._sessions_persisting() and lane.open_user_prompt == text)

    def _persist_chat_message(self, role: str, content: str, *, sent_at: str | None = None) -> None:
        """Save one message through the owner when this workspace saves conversations."""
        owner = self._chat_session_owner
        if owner is None or not self._sessions_enabled():
            return
        if self._session_is_diverged(self._active_chat_session_id):
            return  # this window keeps the turn in memory; the saved one is not touched
        lane = self._active_lane()
        state = self._session_state()
        outcome, session_id = owner.record(
            self._active_chat_session_id, role, content, state=state, sent_at=sent_at)
        if outcome.decision == "ALLOW":
            lane.persisted_messages += 1
            lane.persisted_state_snapshot = json.dumps(state, sort_keys=True)
        self._apply_persisted_message(outcome, session_id)

    async def _persist_chat_message_async(self, role: str, content: str, *,
                                          sent_at: str | None = None) -> None:
        """``_persist_chat_message`` with the journaled write off the UI thread.

        Callers await it in order, so a turn's messages keep their sequence.
        """
        owner = self._chat_session_owner
        if owner is None or not self._sessions_enabled():
            return
        if self._session_is_diverged(self._active_chat_session_id):
            return
        lane = self._active_lane()
        state = self._session_state()
        snapshot = json.dumps(state, sort_keys=True)
        target = self._active_chat_session_id

        def apply(result) -> None:
            outcome, _ = result
            if outcome.decision == "ALLOW":
                lane.persisted_messages += 1
                lane.persisted_state_snapshot = snapshot
            if self._active_chat_session_id == target:  # else they switched; keep theirs
                self._apply_persisted_message(*result)

        await self._journal_off_ui(apply, owner.record, target, role, content,
                                   state=state, sent_at=sent_at)

    def _apply_persisted_message(self, outcome, session_id) -> None:
        if self._session_is_diverged(session_id):
            self._session_diverged_found(session_id)
            return
        if session_id is not None:
            self._active_chat_session_id = session_id
            self._sync_terminal_title()
        if outcome.decision != "ALLOW" and not self._session_save_warned:
            self._session_save_warned = True
            self._append("  " + tr("Conversation not saved · {value}", value=outcome.reason[:160]), YELLOW)

    async def _manage_sessions(self, argument: str) -> None:
        """Lifecycle UI through typed slash commands; no unowned filesystem export."""
        operation, _, data = argument.strip().partition(" ")
        if not operation or operation == "list":
            await self._show_chat_sessions()
            return
        if operation == "new":
            self._start_new_conversation()
            return
        owner = self._chat_session_owner
        if owner is None or not self._sessions_enabled():
            self._append("  " + tr("Session management needs a recurring workspace and session permissions."), YELLOW)
            return
        sid = self._active_chat_session_id
        if operation == "resume":
            await self._resume_chat_session(data.strip())
            return
        if operation == "diverged":
            if sid and owner.is_diverged(sid):
                await self._resolve_session_divergence(sid)
            else:
                self._append("  " + tr("This conversation has not diverged; it saves normally."), MUTED)
            return
        if operation == "search":
            outcome, sessions = owner.list_conversations()
            if outcome.decision == "ALLOW":
                terms = data.casefold().split()
                for session in sessions:
                    haystack = (session.title + " " + " ".join(m["content"] for m in session.messages)).casefold()
                    if all(term in haystack for term in terms):
                        self._append(f"  {session.session_id} · {session.title}", MUTED)
            else:
                self._append("  " + tr("Search unavailable · {value}", value=outcome.reason[:160]), YELLOW)
            return
        if operation == "export" and sid:
            outcome, serialized = owner.export(sid)
            if serialized is not None:
                self._append("  " + tr("Portable session JSON · common secret patterns redacted; review before sharing:"), YELLOW)
                self._append(serialized, MUTED)
            else:
                self._append("  " + tr("Export denied · {value}", value=outcome.reason[:160]), YELLOW)
            return
        if operation == "delete" and sid:
            await self._delete_chat_session(sid)
            return
        if operation in {"rename", "fork", "import"} and (sid or operation == "import"):
            outcome, changed = owner.manage(operation, sid if operation != "import" else None, data)
            if changed and outcome.decision == "ALLOW":
                self._append("  " + tr("Session {operation} completed · {changed}", operation=operation, changed=changed), GREEN)
                if operation == "rename":
                    self._sync_terminal_title(data.strip())
                    self.run_worker(self._refresh_work_list(), group="work-list")
                elif operation in {"fork", "import"}:
                    await self._resume_chat_session(changed)
            else:
                self._append("  " + tr("Session unchanged · {value}", value=outcome.reason[:180]), YELLOW)
            return
        self._append("  " + tr("/sessions list|new|resume ID|search TEXT|rename TITLE|fork|export|import JSON|delete|diverged"), MUTED)

    def _session_is_diverged(self, session_id) -> bool:
        check = getattr(self._chat_session_owner, "is_diverged", None)
        return bool(session_id) and callable(check) and check(session_id)

    def _session_diverged_found(self, session_id: str) -> None:
        """Another continuity changed this saved conversation: ask once, then stay read-only."""
        lane = self._lanes.get(session_id)
        if lane is None or lane.divergence_prompted:
            return
        lane.divergence_prompted = True
        self._append("  " + tr("Session changed elsewhere · this window stopped saving to it; nothing was merged or overwritten."), YELLOW)
        self.run_worker(self._resolve_session_divergence(session_id), group="session-divergence")

    async def _resolve_session_divergence(self, session_id: str) -> None:
        owner = self._chat_session_owner
        lane = self._lanes.get(session_id)
        if owner is None or lane is None or not owner.is_diverged(session_id):
            return
        lane.divergence_prompted = True
        title=tr("this conversation")
        _, saved, _ = owner.review(session_id)
        if saved is not None:
            title = saved.title
        choice = await self._await_screen(SessionDivergedScreen(title))
        busy = ((lane.loop_task is not None and not lane.loop_task.done())
                or (lane.chat_turn_task is not None and not lane.chat_turn_task.done()))
        if choice == "fork":
            messages = [{"role": item["role"], "content": item["content"]}
                        for item in lane.history
                        if item.get("role") in {"user", "assistant"} and isinstance(item.get("content"), str)]
            state = {key: value for key, value in self._session_state().items()} \
                if self._foreground_lane() is lane else {"usage": lane.usage.to_state()}
            outcome, new_id = owner.save_continuity_as_new(session_id, messages, state, title)
            if outcome.decision != "ALLOW" or not new_id:
                self._append("  " + tr("Not saved as a new conversation · {value}", value=outcome.reason[:160]), YELLOW)
                lane.divergence_prompted = False
                return
            lane.usage = owner.saved_usage(new_id)
            lane.persisted_messages = len(messages)
            rekey_lane(self, lane, new_id)
            if self._foreground_lane() is lane:
                self._refresh_usage()
            lane.divergence_prompted = False
            self._append("  " + tr("Saved this window's continuity as a new conversation · {value} · the other one stays as it was.", value=new_id[:8]), GREEN)
            await self._refresh_work_list()
            return
        if choice == "reload":
            if busy:
                self._append("  " + tr("A turn is still running here; stop it (Esc) before opening the saved version."), YELLOW)
                lane.divergence_prompted = False
                return
            if not await self._await_screen(ConfirmScreen(
                    "Discard what exists only in this window?",
                    "Messages, draft and notes from this window that are not in the saved "
                    "conversation will be lost. The saved version opens exactly as it is.",
                    "Discard and open saved")):
                lane.divergence_prompted = False
                self._append("  " + tr("Kept this window as it is · still not saving · /sessions diverged to choose again."), YELLOW)
                owner.keep_unsaved(session_id)
                return
            outcome, saved = owner.reload_saved(session_id)
            if outcome.decision != "ALLOW" or saved is None:
                self._append("  " + tr("Saved version not opened · {value}", value=outcome.reason[:160]), YELLOW)
                return
            await self._load_session_into_lane(lane, saved)
            return
        owner.keep_unsaved(session_id)
        self._append("  " + tr("Continuing without saving · this conversation is not written by this window until you choose · closing ISyCode discards what exists only here · /sessions diverged to choose again."), YELLOW)

    def _install_conversation_lanes(self) -> None:
        if getattr(self, "_lanes", None):
            return
        self._lanes = {"memory": ConversationLane("memory")}
        self._foreground_key = "memory"

    def _foreground_lane(self):
        lane = self._lanes.get(self._foreground_key)
        if lane is None:
            lane = ConversationLane(self._foreground_key)
            self._lanes[self._foreground_key] = lane
        return lane

    def _active_lane(self):
        pinned = conversation_lane_context.get()
        if pinned is not None:
            return pinned
        return self._foreground_lane()

    def _session_context_file(self, *, lane=None) -> SessionContextFile:
        """Return the single canonical live session context file for a lane."""
        target_lane = lane if lane is not None else self._active_lane()
        key = (
            getattr(target_lane, "session_context_key", None)
            or getattr(target_lane, "session_id", None)
        )
        if not key:
            key = fresh_session_context_key()
            target_lane.session_context_key = key
        mode = self._workspace_mode() if hasattr(self, "_workspace_mode") else "classic"
        return SessionContextFile(self._workspace_root, key, mode=mode)

    def _lane_on_screen(self) -> bool:
        if not getattr(self, "_lanes", None):
            return True
        return self._active_lane().key == self._foreground_key

    @property
    def _active_chat_session_id(self):
        if not getattr(self, "_lanes", None):
            return None
        return self._active_lane().session_id

    @_active_chat_session_id.setter
    def _active_chat_session_id(self, value) -> None:
        if not getattr(self, "_lanes", None):
            return
        rekey_lane(self, self._active_lane(), value)

    def _pin_task(self, coroutine, lane=None):
        lane = lane or self._foreground_lane()
        token = conversation_lane_context.set(lane)
        try:
            return asyncio.create_task(coroutine)
        finally:
            conversation_lane_context.reset(token)

    def _start_background_turn(self, lane, text: str, *, resume=None) -> None:
        coroutine = self._run_chat(text) if resume is None else self._run_chat(text, resume=resume)
        task = self._pin_task(coroutine, lane)
        lane.loop_task = task
        lane.activity_message = "Chat · working"
        lane.activity_color = CYAN
        self._begin_lane_operation(tr("Thinking…"), kind="turn", new_turn=True)
        task.add_done_callback(self._operation_finished)

    def _copy_composer_draft(self) -> None:
        try:
            prompt = self.query_one("#prompt-input", PromptArea)
        except (NoMatches, NoScreen):
            return
        text = prompt.text
        pasted = getattr(prompt, "pasted_text", None)
        if pasted is not None:
            text = pasted.expand(text)
        self._foreground_lane().draft_text = text

    def _ensure_lane_session(self) -> None:
        if self._active_chat_session_id or not self._sessions_enabled() or self._chat_session_owner is None:
            return
        try:
            outcome, sid = self._chat_session_owner.manage(
                "state", None, json.dumps(self._session_state()))
        except (OSError, ValueError):
            return
        self._adopt_lane_session(outcome, sid)

    async def _ensure_lane_session_async(self) -> None:
        """Same as ``_ensure_lane_session``; the journaled create runs off the UI thread."""
        if self._active_chat_session_id or not self._sessions_enabled() or self._chat_session_owner is None:
            return
        state = json.dumps(self._session_state())

        def adopt(result) -> None:
            if not self._active_chat_session_id:  # nobody adopted one meanwhile
                self._adopt_lane_session(*result)

        try:
            await self._journal_off_ui(adopt, self._chat_session_owner.manage, "state", None, state)
        except (OSError, ValueError):
            return

    def _journal_off_ui(self, apply, func, *args, **kwargs):
        """Run one journaled session write (it ends in fsync) on a worker thread.

        ``apply`` runs on the UI loop as soon as the write lands, even when the
        awaiting turn was cancelled meanwhile: a session that reached disk is
        always adopted, never orphaned.
        """
        work = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))

        def landed(future) -> None:
            if not future.cancelled() and future.exception() is None:
                apply(future.result())

        work.add_done_callback(landed)
        return asyncio.shield(work)

    def _adopt_lane_session(self, outcome, sid) -> None:
        if getattr(outcome, "decision", None) == "ALLOW" and sid:
            self._active_chat_session_id = sid
            if getattr(self, "is_running", False):
                self.run_worker(self._refresh_work_list(), group="work-list")

    def _cancel_draft_timer(self) -> None:
        timer = getattr(self, "_draft_timer", None)
        if timer is not None:
            timer.stop()
            self._draft_timer = None

    def _capture_running_session(self) -> None:
        self._cancel_draft_timer()
        self._copy_composer_draft()
        lane = self._foreground_lane()
        if lane.loop_task is not None and not lane.loop_task.done():
            self._ensure_lane_session()
        self._save_draft()

    def _show_lane(self, lane) -> None:
        self._cancel_draft_timer()
        current = self._foreground_lane()
        if current is not lane:
            self._remember_lane_ui_state(current)
            self._copy_composer_draft()
            current.stream_widget = None
            current.stream_block = None
            self._foreground_key = lane.key
            lane.last_context_input_tokens = None
            restored_ui = self._restore_lane_ui_state(lane)
        else:
            restored_ui = False
        self._show_chat_again()
        self._paint_workspace_chrome()
        self._repaint_conversation()
        try:
            prompt = self.query_one("#prompt-input", PromptArea)
            prompt.load_text(lane.draft_text or "")
        except (NoMatches, NoScreen):
            pass
        self._paint_idea_box()
        if restored_ui:
            self._refresh_model_button()
            self.query_one("#role-button", Button).label = self._role_button_label()
            self.query_one("#context-button", Button).label = self._context_button_label()
        self._refresh_usage()
        self._paint_queued_messages()
        self._sync_terminal_title()
        self._show_agent_tasks(list(lane.agent_tasks))
        self._sync_visible_activity(lane)

    def _sync_visible_activity(self, lane) -> None:
        live = (lane.loop_task is not None and not lane.loop_task.done()) or self._ishyp_working()
        if live:
            self._activity_label = lane.activity_message or "Chat · working"
            self._activity_frame = getattr(self, "_activity_frame", 0)
            if (not self._reduced_motion
                    and getattr(self, "_activity_timer", None) is None):
                self._activity_timer = motion_tick(self, self._animate_activity)
            self._animate_activity()
            return
        timer = getattr(self, "_activity_timer", None)
        if timer is not None:
            timer.stop()
            self._activity_timer = None
        if getattr(self, "_idea_nudge_timer", None) is not None:
            self._idea_nudge_timer.stop()
            self._idea_nudge_timer = None
        self._set_activity(lane.activity_message or "Chat ready", lane.activity_color or MUTED)

    def _repaint_conversation(self) -> None:
        try:
            chat = self.query_one(ChatArea)
        except (NoMatches, NoScreen):
            return
        chat.remove_children()
        lane = self._foreground_lane()
        partial_reason = "".join(lane.partial_reason_chunks) or lane.partial_reason
        if not lane.lines and not lane.partial and not partial_reason and not lane.tool_history:
            self._mount_idle_board()
            return
        entries = _weave_restored_tools(list(lane.lines), lane.tool_history)
        index = 0
        while index < len(entries):
            kind, text, extra, *role = entries[index]
            if kind == "restored_sello" and isinstance(extra, dict) and extra.get("restored_call") is not None:
                restored_call = extra["restored_call"]
                card = CommandOutputCard(restored_call.title,
                                         identification=restored_call.identification)
                card.add_class("sello-restored")
                chat.mount_history(card, 1)
                card.finish("Earlier · not run again", output=restored_call.raw,
                            presentation=restored_call.presentation)
                index += 1
                continue
            if kind == "restored_tools" and isinstance(extra, dict):
                events = extra.get("events") or []
                if events:
                    box = Collapsible(
                        *(_saved_call(idx, ev) for idx, ev in events),
                        title=tr("Earlier tools · {len} · not run again", len=len(events)),
                        collapsed=False, classes="tool-history saved-calls")
                    box._title.display = False
                    chat.mount_history(box, len(events))
                index += 1
                continue
            if kind == "restored_legacy_tools" and isinstance(extra, dict):
                legacy_entries = extra.get("entries") or []
                restored_map = extra.get("restored") or {}
                if legacy_entries:
                    children = []
                    sello_to_finish = []
                    for idx, ev in legacy_entries:
                        if idx in restored_map:
                            rc = restored_map[idx]
                            card = CommandOutputCard(rc.title, identification=rc.identification)
                            card.add_class("sello-restored", "work-command")
                            children.append(card)
                            sello_to_finish.append((card, rc))
                        else:
                            children.append(_saved_call(idx, ev))
                    box = Collapsible(
                        *children,
                        title=tr("Earlier tools · {len} · not run again", len=len(legacy_entries)),
                        collapsed=True,
                        classes="tool-history",
                    )
                    chat.mount(box)
                    for card, rc in sello_to_finish:
                        card.finish("Earlier · not run again", output=rc.raw,
                                    presentation=rc.presentation)
                index += 1
                continue
            if kind == "tool" and isinstance(extra, dict) and extra.get("sello") is not None:
                # Sello card of a native ISyCo call: rebuilt from the retained
                # identity, result and parse (in memory only; never authority).
                card = CommandOutputCard(extra["sello"].subject, identification=extra["sello"])
                card.notes = str(extra.get("notes") or "")
                extra["card"] = card
                chat.mount_call(card, extra)
                if extra.get("state") != "Running":
                    card.finish(str(extra.get("state") or "Completed"), output=str(extra.get("raw") or ""),
                                presentation=extra.get("presentation"))
                index += 1
                continue
            if kind == "tool":
                operation = str(extra.get("operation") or "tool")
                run = []
                while index < len(entries):
                    next_kind, next_text, next_event, *_ = entries[index]
                    if (next_kind != "tool" or not isinstance(next_event, dict)
                            or next_event.get("sello") is not None
                            or str(next_event.get("operation") or "tool") != operation):
                        break
                    run.append((next_text, next_event))
                    index += 1
                    if chat.in_turn:
                        break
                cards = []
                for base_label, event in run:
                    notes = str(event.get("notes") or "")
                    rich_notes = event.get("rich_notes")
                    content = rich_notes.copy() if rich_notes is not None else Text(notes, style=MUTED)
                    body = SelectableText(content, selection_text=notes, classes="tool-activity-body")
                    running = event.get("state") == "Running"
                    base_label = str(event.get("base_label") or base_label)
                    label = base_label + " · Running" if running else str(event.get("label") or base_label)
                    # Live, each diff is mounted at the top of the leaf, so the
                    # newest comes first; repaint keeps that order.
                    details = [applied_diff_card(shown)
                               for shown in reversed(event.get("applied_diffs") or ())]
                    old = event.get("command_card")
                    if old is not None:
                        output = CommandOutputCard(old.command, identification=old.identification)
                        output.finish(old.status, output=old.output, receipt=old.receipt,
                                      truncated=old.output_truncated, presentation=old.presentation)
                        output._started = old._started
                        output._duration = old._duration
                        event["command_card"] = output
                        details.append(output)
                    card = Collapsible(
                        *details, body, title=label, collapsed=True,
                        collapsed_symbol="", expanded_symbol="", classes="tool-activity-leaf")
                    cards.append((event, card, base_label, body))
                first_card, first_label = cards[0][1:3]
                group = ToolActivityGroup(
                    operation, first_card, first_label,
                    additional_leaves=[(card, label) for _, card, label, _ in cards[1:]])
                for event, card, _, body in cards:
                    event["body"] = body
                    event["card"] = card
                    event["group"] = group
                chat.mount_call(group, extra)
                for event, card, _, _ in cards:
                    if event.get("state") != "Running":
                        group.finish_leaf(card, str(event.get("label") or card.title))
                continue
            index += 1
            if kind in {"user", "pending_user", "interrupted_user"}:
                if kind == "user" and clock_label(extra):
                    chat.mount(Static(Text(clock_label(extra), style=MUTED), classes="message-clock"))
                card = self._user_card(text, extra if kind == "pending_user" else None)
                if kind == "interrupted_user":
                    # Asked before the turn stopped; saved once the turn finishes.
                    card.add_class("interrupted")
                    card.border_subtitle = tr("Interrupted")
                chat.mount(card)
            elif kind == "assistant":
                role_name = role[0] if role else None
                if clock_label(extra):
                    chat.mount(self._assistant_clock(clock_label(extra), role_name))
                answer = SelectableText(
                    rich_markdown(text or "", root=self._workspace_root), selection_text=text or "",
                    classes="assistant-turn")
                self._paint_role_turn(answer, role_name)
                chat.mount(answer)
                record = getattr(self, "_record_conversation_files", None)
                if callable(record) and text:
                    record(text)
            elif kind == "reasoning":
                block = ThoughtBlock()
                block.set_text(text)
                block.collapse_to(float(extra or 0))
                chat.mount(block)
            elif kind == "note":
                chat.mount(SelectableText(Text(text, style=extra or TEXT), selection_text=text))
        if partial_reason:
            lane.partial_reason = partial_reason
            block = ThoughtBlock()
            block.set_text(partial_reason)
            chat.mount(block)
            lane.stream_block = block
        else:
            lane.stream_block = None
        if lane.partial:
            widget = SelectableText(
                rich_markdown(lane.partial, root=self._workspace_root), selection_text=lane.partial,
                classes="assistant-turn")
            self._paint_role_turn(widget, lane.stream_role)
            chat.mount(widget)
            lane.stream_widget = widget
        else:
            lane.stream_widget = None
        chat.follow_tail()

    def _drop_background_lane(self, session_id: str) -> None:
        lane = self._lanes.get(session_id)
        if lane is None or lane.key == self._foreground_key:
            return
        task = lane.chat_turn_task if lane.chat_turn_task is not None and not lane.chat_turn_task.done() else lane.loop_task
        lane.loop_task = None
        lane.chat_turn_task = None
        lane.chat_request_task = None
        if task is not None and not task.done():
            task.cancel()
        self._lanes.pop(lane.key, None)

    def _session_message_rows(self, sessions) -> list[dict]:
        rows = []
        seen = set()
        for session in sessions:
            rows.append({"id": session.session_id, "title": session.title or session.session_id,
                         "session": session})
            seen.add(session.session_id)
        for key, lane in self._lanes.items():
            ident = lane.session_id or key
            if ident in seen:
                continue
            quiet = (lane.session_id is None and not lane.history and not lane.lines
                     and (lane.loop_task is None or lane.loop_task.done()))
            if quiet:
                continue
            rows.append({"id": ident, "title": ident, "session": None})
            seen.add(ident)
        return rows

    def _match_session_message(self, rows: list[dict], argument: str):
        hits = []
        for row in rows:
            labels = []
            title=tr(" ").join(str(row["title"]).split())
            ident = str(row["id"])
            if title:
                labels.append(title)
            if ident and ident.casefold() != title.casefold():
                labels.append(ident)
            for label in labels:
                head, tail = argument[:len(label)], argument[len(label):]
                if head.casefold() != label.casefold():
                    continue
                if tail and not tail[0].isspace():
                    continue
                hits.append((len(label), row, tail.strip()))
        if not hits:
            return None, "", []
        best = max(item[0] for item in hits)
        chosen = [item for item in hits if item[0] == best]
        ids = {item[1]["id"] for item in chosen}
        if len(ids) != 1:
            return None, "", [item[1] for item in chosen]
        return chosen[0][1], chosen[0][2], []

    def _restore_message_draft(self, text: str) -> None:
        try:
            prompt = self.query_one("#prompt-input", PromptArea)
        except (NoMatches, NoScreen):
            return
        if not prompt.text.strip():
            prompt.load_text(text)

    def _list_message_targets(self, rows: list[dict], heading: str) -> None:
        self._append(heading, YELLOW)
        current = self._active_chat_session_id or self._foreground_key
        if not rows:
            self._append("  " + tr("No other conversation is open."), MUTED)
            return
        for row in rows:
            mark = " · on screen" if row["id"] == current else ""
            self._append(f"  {row['title']} · {row['id']}{mark}", MUTED)
        self._append("  " + tr("/msg <name or id> <message>"), MUTED)

    def _adopt_saved_conversation(self, session):
        lane = open_lane(self, session.session_id)
        live = lane.loop_task is not None and not lane.loop_task.done()
        if live or lane.history or lane.lines:
            return lane
        lane.history = [{"role": message["role"], "content": message["content"]}
                        for message in session.messages
                        if message.get("role") in {"user", "assistant"}]
        lane.persisted_messages = len(session.messages)
        lane.turn_message_anchor = None
        state = session.state if isinstance(session.state, dict) else {}
        lane.tool_history = list(state.get("tool_history", []))
        lane.conversation_summary = state.get("conversation_summary", "") or ""
        lane.conversation_recent_context = ""
        lane.idea_box = state.get("idea_box", "") or ""
        lane.usage = UsageLedger.from_state(state["usage"]) if "usage" in state else UsageLedger()
        # Silent adoption: this lane answers in the background; /msg must not move the screen.
        lane.throughput = ThroughputMeter()
        lane.retry_prompt = None
        lane.draft_text = state.get("draft", "") or ""
        lane.partial = ""
        lane.partial_reason = ""
        lane.partial_reason_chunks = []
        lane.stream_widget = None
        lane.stream_block = None
        lane.session_context_key = session.session_id
        try:
            from isycode.turn_resume import load_interrupted
            ctx_file = self._session_context_file(lane=lane)
            lane.interrupted_turn = load_interrupted(
                ctx_file.resume_path,
                lane.persisted_messages,
                text_path=ctx_file.resume_text_path,
            )
        except (OSError, ValueError, TypeError):
            lane.interrupted_turn = None
        attachments = getattr(self, "_image_attachments", None)
        if attachments is not None:
            attachments.reserve_labels(session.messages)
        inferred = self._legacy_context_anchors(lane, session)
        base_lines = []
        for message in session.messages:
            if message.get("role") == "user":
                base_lines.append(("user", message.get("content", ""), message.get("sent_at")))
            elif message.get("role") == "assistant":
                base_lines.append(("assistant", message.get("content", ""), message.get("sent_at")))
        lane.lines = _weave_restored_tools(base_lines, lane.tool_history, inferred_anchors=inferred,
                                           interrupted=lane.interrupted_turn)
        return lane

    def _post_user_text(self, lane, text: str) -> str:
        live = lane.loop_task is not None and not lane.loop_task.done()
        if live:
            if text in lane.queued_messages:
                return "duplicate"       # the same brief twice is never two turns
            if len(lane.queued_messages) >= 8:
                return "full"
            lane.queued_messages.append(text)
            if lane.key == self._foreground_key:
                self._paint_queued_messages()
            return "queued"
        self._start_background_turn(lane, text)
        return "started"

    async def _deliver_session_message(self, raw: str) -> None:
        """Put the user's words on another conversation and let that one answer."""
        argument = raw.removeprefix("/msg").strip()
        sessions = []
        owner = self._chat_session_owner
        if owner is not None and self._sessions_enabled():
            try:
                outcome, sessions = await asyncio.to_thread(owner.list_conversations)
            except (OSError, ValueError):
                outcome, sessions = None, []
            if outcome is not None and outcome.decision != "ALLOW":
                sessions = []
                if not argument:
                    self._append("  " + tr("Conversations unavailable · {value}", value=outcome.reason[:160]), YELLOW)
        rows = self._session_message_rows(sessions)
        if not argument:
            self._list_message_targets(rows, "  Name the conversation, then the message.")
            return
        row, body, ambiguous = self._match_session_message(rows, argument)
        if ambiguous:
            self._restore_message_draft(raw)
            self._list_message_targets(ambiguous, "  Several conversations match. Use the id.")
            return
        if row is None:
            self._restore_message_draft(raw)
            self._list_message_targets(rows, "  No conversation matched that name.")
            return
        current = self._active_chat_session_id or self._foreground_key
        if row["id"] == current or row["id"] == self._foreground_key:
            self._restore_message_draft(raw)
            self._append("  " + tr("That conversation is on screen. Type the message here."), YELLOW)
            return
        if not body:
            self._restore_message_draft(raw)
            self._append("  " + tr("Write the message after the name. /msg <name or id> <message>"), YELLOW)
            return
        if len(body.encode("utf-8")) > MAX_MESSAGE_BYTES:
            self._restore_message_draft(raw)
            self._append("  " + tr("That message is too large."), YELLOW)
            return
        session = row.get("session")
        lane = self._lanes.get(row["id"])
        if session is not None:
            lane = self._adopt_saved_conversation(session)
        if lane is None:
            self._restore_message_draft(raw)
            self._append("  " + tr("That conversation is not open."), YELLOW)
            return
        status = self._post_user_text(lane, body)
        title = row["title"]
        if status == "full":
            self._restore_message_draft(raw)
            self._append("  " + tr("{title} already has 8 messages waiting. Draft kept.", title=title), YELLOW)
            return
        if status == "queued":
            self._append("  " + tr("Queued for {title}. It answers after the current reply.", title=title), CYAN)
        else:
            self._append("  " + tr("Sent to {title}. It answers there as your message.", title=title), GREEN)
        if getattr(self, "is_running", False):
            self.run_worker(self._refresh_work_list(), group="work-list")

    async def _activate_hive_agent_message(self, agent_id: str, message: HiveMessage) -> None:
        """Activate an ISyCode conversation turn for the recipient Hive agent."""
        lane_key = f"hive:{agent_id}"
        lane = self._lanes.get(lane_key)
        if lane is None:
            lane = open_lane(self, lane_key)

        sender = message.from_agent
        subject = message.subject or "Notification"
        body = message.body or ""
        act = message.act.value if hasattr(message.act, "value") else str(message.act)

        prompt = (
            f"[Hive message from @{sender} · {act.upper()} · {subject}]\n\n"
            f"{body}\n\n"
            f"(You are responding as Hive agent @{agent_id}. Coordinate by writing responses "
            f"to your outbox at agents/{agent_id}/outbox/ or updating your memory at agents/{agent_id}/memory.md)."
        )

        status = self._post_user_text(lane, prompt)
        if getattr(self, "is_running", False):
            self.run_worker(self._refresh_work_list(), group="work-list")
        if status == "started":
            self._append("  " + tr("[Hive] Dispatched message to agent @{agent_id} in conversation lane {lane_key}.", agent_id=agent_id, lane_key=lane_key), CYAN)
        elif status == "queued":
            self._append("  " + tr("[Hive] Queued message for agent @{agent_id} behind its current turn.", agent_id=agent_id), YELLOW)
        elif status == "full":
            self._append("  " + tr("[Hive] Agent @{agent_id} lane queue is full; message remains pending in inbox.", agent_id=agent_id), YELLOW)


for _attr, _field in LANE_FIELDS:
    setattr(SessionMixin, _attr, lane_property(_field))
