"""One in-process turn per conversation.

Switching the visible chat parks the previous lane. It does not cancel that
turn, and it does not add an authority owner. The ContextVar is set before
asyncio.create_task so the turn and the tasks it starts keep writing to the
lane they began on.
"""
from __future__ import annotations

import time
import uuid
from contextvars import ContextVar

from isycode.localization import tr
from isycode.session_context import fresh_session_context_key
from isycode.throughput import ThroughputMeter
from isycode.usage import UsageLedger


conversation_lane_context: ContextVar = ContextVar("isycode_conversation_lane", default=None)
MAX_OPERATIONAL_EVENTS = 200


class TurnFollowup(str):
    """Typed in the composer. Other queue sources must wait for a new turn."""


class ConversationLane:
    """Transcript, queue, and live turn for one conversation."""

    @property
    def turn_scope(self) -> str:
        return f"chat-{self.session_id}" if self.session_id else self.temporary_scope

    def __init__(self, key: str):
        self.key = key
        # Human-only, in-memory delegation. Never copy this into saved state.
        self.full_access_scope = None
        self.session_id = None if str(key).startswith("memory") else key
        self.history: list = []
        self.tool_history: list = []
        self.persisted_messages: int = 0
        self.turn_message_anchor: int | None = None
        self.conversation_summary = ""
        self.open_user_prompt: str | None = None
        self.conversation_recent_context = ""
        self.usage = UsageLedger()
        self.last_context_input_tokens = None
        self.last_request_chars = None
        self.last_output_tokens = 0
        self.last_usage_model = None
        self.active_context_messages = None
        self.throughput = ThroughputMeter()
        self.queued_messages: list = []
        self.pending_steering: list = []
        self.loop_task = None
        self.chat_turn_task = None
        self.chat_request_task = None
        self.retry_prompt = None
        self.interrupted_turn = None
        self.idea_box = ""
        self.draft_text = ""
        self.persisted_state_snapshot: str | None = None
        self.steering_try_active = False
        self.pending_user_sent_at = None
        self.session_save_warned = False
        # Set once the user was asked about a divergence of this saved conversation.
        self.divergence_prompted = False
        self.agent_tasks: list = []
        self.active_chat_provider = None
        self.session_context_key = self.session_id or fresh_session_context_key()
        self.session_context_initialized = False
        self.session_context_digest = ""
        self.temporary_scope = f"lane-{uuid.uuid4().hex}"
        self.steering_restore_positions: dict = {}
        self.selected_queued_message = None
        self.idea_nudge_due = False
        self.activity_message = tr("Chat ready")
        self.activity_color = None
        self.turn_started_at = None
        self.operation_started_at = None
        self.operation_label = ""
        self.operation_kind = ""
        # Presentation only. Never save arguments or replay a tool for the animation.
        self.cat_cue: tuple[str, float] | None = None
        # ("user"|"note"|"assistant", text, sent_at or color); answers add their role name
        self.lines: list = []
        # Operational events stay out of the transcript; /log shows them on demand.
        self.operational_log: list[tuple[float, str]] = []
        self.partial = ""
        self.partial_reason = ""
        self.partial_reason_chunks: list[str] = []
        self.stream_widget = None
        self.stream_block = None
        # Role of the answer streaming in this lane, kept to repaint its color.
        self.stream_role = None
        # (provider, model) this lane always uses, or None for the app's selected model.
        self.model_override = None
        # Set only by native ISHYP. Tool owners bind this lane to its isolated
        # job worktree instead of the visible window's workspace.
        self.workspace_root_override = None
        self.ishyp_role = None
        self.ishyp_flow = False
        self.live_command: dict | None = None

    def record_operational(self, text: str) -> None:
        """Keep one bounded, non-transcript event for /log."""
        self.operational_log.append((time.time(), text.strip()))
        del self.operational_log[:-MAX_OPERATIONAL_EVENTS]


LANE_FIELDS = (
    ("_history", "history"),
    ("_tool_history", "tool_history"),
    ("_conversation_summary", "conversation_summary"),
    ("_conversation_recent_context", "conversation_recent_context"),
    ("_usage", "usage"),
    ("_last_context_input_tokens", "last_context_input_tokens"),
    ("_last_request_chars", "last_request_chars"),
    ("_last_output_tokens", "last_output_tokens"),
    ("_last_usage_model", "last_usage_model"),
    ("_active_context_messages", "active_context_messages"),
    ("_throughput", "throughput"),
    ("_queued_messages", "queued_messages"),
    ("_pending_steering", "pending_steering"),
    ("_loop_task", "loop_task"),
    ("_chat_turn_task", "chat_turn_task"),
    ("_chat_request_task", "chat_request_task"),
    ("_retry_prompt", "retry_prompt"),
    ("_interrupted_turn", "interrupted_turn"),
    ("_idea_box", "idea_box"),
    ("_draft_text", "draft_text"),
    ("_steering_try_active", "steering_try_active"),
    ("_pending_user_sent_at", "pending_user_sent_at"),
    ("_session_save_warned", "session_save_warned"),
    ("_divergence_prompted", "divergence_prompted"),
    ("_agent_tasks", "agent_tasks"),
    ("_active_chat_provider", "active_chat_provider"),
    ("_steering_restore_positions", "steering_restore_positions"),
    ("_selected_queued_message", "selected_queued_message"),
    ("_idea_nudge_due", "idea_nudge_due"),
    ("_session_context_key", "session_context_key"),
    ("_session_context_initialized", "session_context_initialized"),
    ("_session_context_digest", "session_context_digest"),
)


def lane_property(field: str) -> property:
    """Route one TUI attribute to whichever lane is running this task."""

    def getter(self):
        return getattr(self._active_lane(), field)

    def setter(self, value) -> None:
        setattr(self._active_lane(), field, value)

    return property(getter, setter)


def fresh_memory_key(app) -> str:
    if "memory" not in app._lanes:
        return "memory"
    number = 2
    while f"memory-{number}" in app._lanes:
        number += 1
    return f"memory-{number}"


def rekey_lane(app, lane: ConversationLane, new_id) -> None:
    """Point a memory lane at a saved id without replacing the lane object."""
    if new_id == "":
        new_id = None
    if new_id == lane.session_id and (new_id is None or lane.key == new_id):
        lane.session_id = new_id
        return
    if lane.session_id or not new_id:
        lane.full_access_scope = None
    if not new_id:
        lane.session_id = None
        if str(lane.key).startswith("memory"):
            return
        old = lane.key
        if app._lanes.get(old) is lane:
            del app._lanes[old]
        fresh = fresh_memory_key(app)
        lane.key = fresh
        app._lanes[fresh] = lane
        if app._foreground_key == old:
            app._foreground_key = fresh
        return
    other = app._lanes.get(new_id)
    if other is not None and other is not lane:
        lane.session_id = new_id
        return
    old = lane.key
    if app._lanes.get(old) is lane:
        del app._lanes[old]
    lane.key = new_id
    lane.session_id = new_id
    if not getattr(lane, "session_context_initialized", False):
        lane.session_context_key = new_id
    app._lanes[new_id] = lane
    if app._foreground_key == old:
        app._foreground_key = new_id


def open_lane(app, session_id: str | None) -> ConversationLane:
    """Return the lane for a saved id, or a new unsaved conversation."""
    if session_id and session_id in app._lanes:
        return app._lanes[session_id]
    key = fresh_memory_key(app) if not session_id or session_id == "memory" else session_id
    if key in app._lanes:
        key = fresh_memory_key(app)
    lane = ConversationLane(key)
    app._lanes[key] = lane
    return lane
