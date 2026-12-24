"""Composer, idea box, shell box, and the message queue.

Moved verbatim from tui.py. isycode.tui re-exports these names.
"""
from __future__ import annotations

from textual.binding import Binding
from textual.message import Message
from textual.widgets import OptionList, Static, TextArea
from rich.text import Text
from isycode.tui_widgets import BoxTitle, ExpandableBox
from isycode.tui_theme import MUTED, _fit_cells
from isycode.tui_screens_sessions import PastedTextScreen
from isycode.localization import tr
from isycode.tui_copy import open_copy_menu, remember_copy_selection



class IdeaBox(Static, inherit_bindings=False):
    can_focus = True
    BINDINGS = [Binding("space", "expand", "Expand note", show=False)]

    def on_mount(self):
        self.border_title = tr("Space expand / collapse · double-click copy")

    def on_resize(self) -> None:
        if self.id == "idea-box" and self.display:
            self.app._paint_idea_box()
            # The refreshed header may wrap differently at the new width.
            # region.height still belongs to the old text until the next layout.
            width = self.content_size.width
            if width:
                rows = self.get_content_height(self.parent.size, self.app.size, width)
                self.parent.query_one("#usage-status").set_class(rows + self.styles.gutter.height >= 5, "tall")

    def on_mouse_down(self, event):
        remember_copy_selection(self)

    async def _on_click(self, event) -> None:
        event.prevent_default()
        event.stop()
        self.focus()
        if event.chain == 2:
            whole = self.app._idea_box if self.id == "idea-box" else str(self.content)
            open_copy_menu(self, whole)

    def action_expand(self):
        self.app._open_idea_note()


class ShellBox(IdeaBox):
    def action_expand(self):
        self.app._open_shell_box()


class QueuedTitle(BoxTitle):
    BINDINGS = [Binding("space", "toggle_collapsible", "Expand", show=False),
                Binding("enter", "send_queued", "Send now", show=False),
                Binding("escape", "undo_queued", "Undo queue", show=False, priority=True)]

    async def _on_click(self, event):
        if self.app._queued_messages and self.app._selected_queued_message is None:
            self.app._select_queued_message(0)
        await super()._on_click(event)

    def action_send_queued(self):
        self.app._promote_queued_message()

    def action_undo_queued(self):
        self.app._undo_queued_message()


class QueuedBox(ExpandableBox):
    BINDINGS = [Binding("space", "toggle_box", "Expand", show=False),
                Binding("enter", "send_queued", "Send now", show=False),
                Binding("escape", "undo_queued", "Undo queue", show=False, priority=True)]

    def __init__(self, **kwargs):
        self._queue_preview = ""
        self._queue_count = 0
        super().__init__(OptionList(id="queued-options", markup=False), title=tr("Queued"), collapsed=True, **kwargs)
        self._title = QueuedTitle(label=tr("Queued"), collapsed_symbol="▶", expanded_symbol="▼", collapsed=True)

    def on_click(self, event):
        if self.app._queued_messages and self.app._selected_queued_message is None:
            self.app._select_queued_message(0)
        super().on_click(event)

    def copy_text(self):
        return "\n".join(self.app._queued_messages)

    def set_queue_preview(self, count: int, preview: str) -> None:
        self._queue_count = count
        self._queue_preview = " ".join(preview.split())
        self._paint_preview()

    def _paint_preview(self) -> None:
        title = f"{tr('Queued')} · {self._queue_count}"
        if self.collapsed and self._queue_preview:
            # Use content_size.width if available, otherwise fall back to app.size.width.
            # On some platforms (Windows) content_size.width is resolved after pilot.pause(),
            # while on others (Linux) it may still be 0. We prefer content_size.width but
            # fall back to app.size.width, and if both are 0 we use a safe default of 80.
            width = self.content_size.width or self.app.size.width or 80
            title += "   " + _fit_cells(self._queue_preview, max(8, width - 18))
        self.title = title

    def on_resize(self) -> None:
        self._paint_preview()

    def _watch_collapsed(self, collapsed: bool) -> None:
        super()._watch_collapsed(collapsed)
        if self.is_mounted:
            self._paint_preview()

    def _paint_expand_hint(self):
        self.border_subtitle = Text(tr("Enter send now · Space toggle · Esc edit"), style=MUTED) if self.has_focus or self.has_focus_within else ""

    def action_send_queued(self):
        self.app._promote_queued_message()

    def action_undo_queued(self):
        self.app._undo_queued_message()


class PromptArea(TextArea):
    """Enter sends or queues; selected queue entries can be promoted explicitly."""

    DEFAULT_PLACEHOLDER = "Describe a task, ask a question, or type / for commands..."

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("placeholder", self.DEFAULT_PLACEHOLDER)
        super().__init__(*args, **kwargs)

    BINDINGS = [
        Binding("enter", "submit_prompt", "Send", priority=True),
        Binding("up", "slash_up", show=False, priority=True),
        Binding("down", "slash_down", show=False, priority=True),
        Binding("tab", "slash_complete", show=False, priority=True),
        # Codex-style: on an empty composer the arrows open and close the sidebar.
        Binding("left", "cursor_left_or_open_sidebar", show=False, priority=True),
        Binding("right", "cursor_right_or_close_sidebar", show=False, priority=True),
        Binding("ctrl+v", "paste_clipboard", "Paste clipboard", show=False, priority=True),
        # ctrl+p belongs to the app-wide command palette (see APP_SHORTCUTS
        # and the composer hint). A focused composer must not shadow it.
        Binding("ctrl+shift+p", "review_pastes", "Review pasted text", show=False, priority=True),
        Binding("ctrl+shift+enter", "capture_idea", "Capture idea", show=False, priority=True),
        Binding("ctrl+a", "select_all", "Select all", show=False, priority=True),
        Binding("shift+enter", "insert_line_break", "New line", show=False, priority=True),
        Binding("ctrl+j", "insert_line_break", "New line", show=False, priority=True),
        Binding("alt+enter", "insert_line_break", "New line", show=False, priority=True),
        # TextArea maps pageup/pagedown to cursor_page_up/down, which only moves the
        # caret inside a (usually short) draft. The transcript is what a reader wants
        # to page through after a long reply, so page keys scroll #chat instead.
        # Home/End keep their TextArea meaning (line start / line end).
        Binding("pageup", "chat_page_up", "Chat page up", show=False, priority=True),
        Binding("pagedown", "chat_page_down", "Chat page down", show=False, priority=True),
        # TextArea's own ctrl+u only deletes to the start of the current line and
        # deletes nothing when the cursor is already at column 0, so a pasted
        # block survived it. Ours clears the whole draft from column 0.
        Binding("ctrl+u", "clear_to_line_start_or_all", "Clear line / draft", show=False, priority=True),
        Binding("escape", "escape_to_app", "Cancel / back", show=False,
                priority=True),
    ]

    def load_text(self, text: str) -> None:
        """Load a draft and leave the cursor at its end when it is not empty.

        Textual's ``load_text`` keeps the cursor at ``(0, 0)``. A restored or
        restored-and-merged draft (failed turn, lane switch, ``/retry``) then
        receives everything typed next *in front of* the old text, which is
        how queued prompts ended up glued together. An empty load keeps the
        default location, which is the only valid one.
        """
        super().load_text(text)
        if text:
            lines = self.document.lines
            self.move_cursor((len(lines) - 1, len(lines[-1])))

    def action_clear_to_line_start_or_all(self) -> None:
        """ctrl+u: clear the draft from column 0, else cut to the line start.

        From column 0 the whole draft goes, whatever its length or line count,
        so one keystroke is always enough to discard a pasted block. Anywhere
        else the text between the cursor and the start of the current line is
        removed, like TextArea's own binding.
        """
        if self.read_only:
            return
        if self.cursor_at_start_of_line:
            self.load_text("")
            return
        self.action_delete_to_start_of_line()

    class Submitted(Message):
        def __init__(self, prompt: "PromptArea", value: str) -> None:
            super().__init__()
            self.prompt = prompt
            self.value = value

    async def _on_paste(self, event) -> None:
        if self.read_only:
            return
        from isycode.pasted_text import PastedText
        if not hasattr(self, "pasted_text"):
            self.pasted_text = PastedText()
        label = self.pasted_text.capture(event.text)
        event.stop()
        if result := self._replace_via_keyboard(label, *self.selection):
            self.move_cursor(result.end_location)
            self.focus()

    def action_capture_idea(self):
        store = getattr(self, "pasted_text", None)
        text = store.expand(self.text) if store else self.text
        if text.strip():
            self.app._idea_backlog.append(text)
            self.load_text("")
            self.app.notify(tr("Idea captured · {len} pending · /ideas reviews", len=len(self.app._idea_backlog)))
        elif not self.app.query_one("#idea-box").display:
            # The Idea panel is collapsed on this terminal; an empty composer
            # opens the full note instead of doing nothing.
            self.app._open_idea_note()

    def action_paste_clipboard(self):
        self.app.run_worker(self.app._request_clipboard_paste(self), group="clipboard-user")

    def action_review_pastes(self) -> None:
        store = getattr(self, "pasted_text", None)
        active = [(label, text) for label, text in (store.items.items() if store else ()) if label in self.text]
        import hashlib
        active.extend((label, f"Image · {mime} · {len(data):,} bytes\nSHA-256: {hashlib.sha256(data).hexdigest()}\nSession-local attachment; removing this label prevents its transmission.")
                      for label, (mime, data) in self.app._image_attachments.items.items() if label in self.text)
        if active:
            self.app.push_screen(PastedTextScreen(self, active))
        else:
            self.app.notify(tr("No compacted text in this draft."))

    def action_slash_up(self) -> None:
        app = self.app
        if app._move_slash(-1):
            return
        if self.cursor_location[0] == 0:
            recalled = app._navigate_prompt_history(-1, self.text)
            if recalled is not None:
                self.load_text(recalled)
                self.move_cursor((0, len(self.document.lines[0])))
                return
        self.action_cursor_up()

    def action_slash_down(self) -> None:
        app = self.app
        if app._move_slash(1):
            return
        if self.cursor_location[0] == len(self.document.lines) - 1:
            recalled = app._navigate_prompt_history(1, self.text)
            if recalled is not None:
                self.load_text(recalled)
                self.move_cursor((len(self.document.lines) - 1, len(self.document.lines[-1])))
                return
        self.action_cursor_down()

    def action_cursor_left_or_open_sidebar(self) -> None:
        if not self.text:
            if not getattr(self.app, "_rail_visible", False):
                self.app.action_toggle_sidebar()
            return
        self.action_cursor_left()

    def action_cursor_right_or_close_sidebar(self) -> None:
        if not self.text:
            if getattr(self.app, "_rail_visible", False):
                self.app.action_toggle_sidebar()
            return
        self.action_cursor_right()

    def action_slash_complete(self) -> None:
        if not self.app._complete_slash(): self.screen.focus_next()

    def action_submit_prompt(self) -> None:
        if self.app._complete_slash(submit_exact=True):
            return
        self.post_message(self.Submitted(self, self.text))

    def action_insert_line_break(self) -> None:
        self.insert("\n")

    def action_escape_to_app(self) -> None:
        self.app.action_escape_to_chat()

    def _scroll_chat_page(self, direction: int) -> None:
        """Page the chat transcript, not the composer caret (finding 11)."""
        from isycode.tui_widgets import ChatArea
        try:
            chat = self.screen.query_one(ChatArea)
        except Exception:
            return
        if not chat.display:
            return
        if direction < 0:
            chat.action_page_up()
        else:
            chat.action_page_down()

    def action_chat_page_up(self) -> None:
        self._scroll_chat_page(-1)

    def action_chat_page_down(self) -> None:
        self._scroll_chat_page(1)



class TasksPanel(Static):
    """The agent's plan; a click folds it to one line or opens it again."""

    can_focus = True
    BINDINGS = [Binding("enter,space", "toggle_tasks", "Expand tasks", show=False)]

    def on_resize(self) -> None:
        if self.display and self.app._agent_tasks and self.app._tasks_collapsed:
            self.app._show_agent_tasks(self.app._agent_tasks)

    def action_toggle_tasks(self) -> None:
        self.app.action_toggle_tasks()

    def on_click(self) -> None:
        self.focus()
        self.app.action_toggle_tasks()


class BarSpacer(Static):
    """Empty filler in the command bar; never part of a text selection."""

    ALLOW_SELECT = False
