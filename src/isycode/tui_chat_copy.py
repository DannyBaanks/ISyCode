"""Select from a stable snapshot of the foreground transcript for /copy."""
from __future__ import annotations

from dataclasses import dataclass

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Button, OptionList, Static

from isycode.clipboard_owner import MAX_COPY_BYTES
from isycode.conversation_lane import ConversationLane
from isycode.localization import tr
from isycode.tui_dialog import Dialog, DialogAction
from isycode.tui_theme import CYAN, GREEN, MUTED, TEXT, ascii_only


@dataclass(frozen=True)
class CopyEntry:
    role: str
    text: str


def copy_entries(lane: ConversationLane) -> list[CopyEntry]:
    """Mirror the chat's order, independent of folding, scrolling and widget lifetime."""
    from isycode.tui_app_sessions import (
        _saved_call_detail, _tool_note_line, _weave_restored_tools,
    )

    rows = []

    def tool(title: str, *details: str) -> None:
        rows.append(CopyEntry("tool", "\n".join(part for part in (title, *details) if part)))

    for kind, text, extra, *_ in _weave_restored_tools(list(lane.lines), lane.tool_history):
        if kind == "pending_user" and extra.get("responding"):
            kind = "user"
        if kind == "interrupted_user":
            kind = "user"
        if kind in ("user", "assistant") and text:
            rows.append(CopyEntry(kind, text))
        elif kind == "tool":
            card = extra.get("command_card")
            output = card.copy_text() if card is not None else ""
            if extra.get("sello") is not None:
                output = extra.get("raw") or ""
            diffs = [shown["diff"] for shown in extra.get("applied_diffs") or ()]
            tool(extra.get("label") or text, extra.get("notes"), *diffs, output)
        elif kind == "restored_sello":
            call = extra["restored_call"]
            tool(call.title, call.raw)
        elif kind in ("restored_tools", "restored_legacy_tools"):
            for index, event in extra.get("events") or extra.get("entries", ()):
                call = extra.get("restored", {}).get(index)
                if call is not None:
                    tool(call.title, call.raw)
                else:
                    tool(_tool_note_line(index, event), _saved_call_detail(event))
    if lane.partial:
        rows.append(CopyEntry("assistant", lane.partial))
    return rows


class ChatCopyScreen(Dialog):
    dialog_title = "Copy messages"
    dialog_width = "wide"
    dialog_height = "fill"
    BINDINGS = [
        Binding("space", "mark", show=False),
        Binding("a", "start", show=False),
        Binding("b", "finish", show=False),
        Binding("t", "tools", show=False),
        Binding("ctrl+a", "all", show=False),
        Binding("c", "copy", show=False),
    ]

    def __init__(self, rows: list[CopyEntry]) -> None:
        super().__init__()
        self.rows = rows
        self._tools = False
        self._visible: list[int] = []
        self._checked: set[int] = set()
        self._anchor: int | None = None
        self._list = OptionList(id="copy-list", markup=False)
        self._roles = {"user": tr("You"), "assistant": "ISyCode", "tool": tr("Tool")}

    def compose_body(self) -> ComposeResult:
        with Horizontal(id="copy-controls"):
            yield Button(id="copy-tools")
            yield Button(id="copy-all")
            yield Button(tr("A Start"), id="copy-start")
            yield Button(tr("B End"), id="copy-finish")
        yield self._list
        yield Static(id="copy-preview", markup=False)
        yield Static(id="copy-status", markup=False)

    def dialog_hint(self) -> str:
        return tr("Space select · A/B range · T tools · C copy")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (DialogAction("copy-cancel", tr("Cancel")),
                DialogAction("copy-ok", tr("Copy"), "primary", disabled=True))

    def on_mount(self) -> None:
        self._filter()
        self.call_after_refresh(self._list.focus)

    def _marker(self, checked: bool) -> str:
        if ascii_only():
            return "[x]" if checked else "[ ]"
        return "✓" if checked else "○"

    def _prompt(self, key: int) -> Text:
        row = self.rows[key]
        checked = key in self._checked
        line = Text(no_wrap=True, overflow="ellipsis")
        line.append(self._marker(checked), style=GREEN if checked else MUTED)
        line.append(" A " if key == self._anchor else "   ", style=f"bold {CYAN}")
        line.append(self._roles[row.role].ljust(8), style=CYAN if row.role == "user" else MUTED)
        line.append(" ".join(row.text[:256].split()), style=TEXT)
        return line

    def _current(self) -> int | None:
        pos = self._list.highlighted
        return None if pos is None else self._visible[pos]

    def _filter(self) -> None:
        current = self._current()
        self._visible = [i for i, row in enumerate(self.rows) if self._tools or row.role != "tool"]
        self._checked.intersection_update(self._visible)
        if self._anchor not in self._visible:
            self._anchor = None
        self._list.set_options(self._prompt(i) for i in self._visible)
        if self._visible:
            self._list.highlighted = (len(self._visible) - 1 if current is None else
                                      min(range(len(self._visible)), key=lambda p: abs(self._visible[p] - current)))
            self.call_after_refresh(self._list.scroll_to_highlight)
        self.query_one("#copy-tools", Button).label = self._marker(self._tools) + " " + tr("Include tools")
        self._refresh_controls()
        self.on_option_list_option_highlighted()

    def on_option_list_option_highlighted(self) -> None:
        key = self._current()
        preview = tr("No messages to copy.") if key is None else self.rows[key].text[:512]
        self.query_one("#copy-preview", Static).update(Text(preview, style=MUTED))

    def _refresh_controls(self) -> None:
        count = len(self._checked)
        size = 2 * max(0, count - 1)
        for key in self._checked:
            size += len(self.rows[key].text.encode("utf-8"))
            if size > MAX_COPY_BYTES:
                break
        over = size > MAX_COPY_BYTES
        status = (tr("Over 1 MiB · select fewer messages") if over else
                  tr("{count} of {total} selected", count=count, total=len(self._visible)))
        self.query_one("#copy-status", Static).update(Text(status, style=CYAN))
        self.query_one("#copy-ok", Button).disabled = not count or over
        self.query_one("#copy-start", Button).disabled = not self._visible
        self.query_one("#copy-finish", Button).disabled = self._anchor is None
        select_all = self.query_one("#copy-all", Button)
        select_all.disabled = not self._visible
        select_all.label = tr("Clear") if count and count == len(self._visible) else tr("All")

    def _redraw(self, keys: set[int]) -> None:
        for pos, key in enumerate(self._visible):
            if key in keys:
                self._list.replace_option_prompt_at_index(pos, self._prompt(key))
        self._refresh_controls()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_mark()

    def action_mark(self) -> None:
        key = self._current()
        if key is not None:
            self._checked.symmetric_difference_update({key})
            self._redraw({key})

    def action_start(self) -> None:
        key = self._current()
        if key is not None:
            old, self._anchor = self._anchor, key
            self._redraw({key} if old is None else {old, key})

    def action_finish(self) -> None:
        key = self._current()
        if key is not None and self._anchor is not None:
            lo, hi = sorted((key, self._anchor))
            span = {i for i in self._visible if lo <= i <= hi}
            self._checked.update(span)
            self._anchor = None
            self._redraw(span)

    def action_tools(self) -> None:
        self._tools = not self._tools
        self._filter()

    def action_all(self) -> None:
        self._anchor = None
        self._checked = set() if len(self._checked) == len(self._visible) else set(self._visible)
        self._redraw(set(self._visible))

    def action_copy(self) -> None:
        if not self.query_one("#copy-ok", Button).disabled:
            self.dismiss("\n\n".join(self.rows[i].text for i in self._visible if i in self._checked))

    def dismiss_action(self, action_id: str) -> None:
        if action_id == "copy-ok":
            self.action_copy()
        elif action_id == "copy-cancel":
            self.action_cancel()
        else:
            {"copy-tools": self.action_tools, "copy-all": self.action_all,
             "copy-start": self.action_start, "copy-finish": self.action_finish}[action_id]()
            self._list.focus()
