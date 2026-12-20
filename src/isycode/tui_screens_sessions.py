"""Session, search, question, and backlog modals.

Moved verbatim from tui.py. isycode.tui re-exports these names.
"""
from __future__ import annotations

import shlex

from textual.binding import Binding
from textual.widgets import Button, Input, OptionList, Static
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets.option_list import Option
from rich.box import Box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
import time as _time
from isycode.tui_theme import CYAN, MUTED, TEXT, _fit_cells, ascii_only
from isycode.tui_widgets import Collapsible, ChatArea, SelectableText
from isycode.tui_screens_approval import DeleteSessionScreen
from isycode.localization import tr
from isycode.tui_dialog import Dialog, DialogAction




_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_date(timestamp: float) -> str:
    """Month, day and time in the UI language (strftime's %b is always English here)."""
    import time as _clock

    moment = _clock.localtime(timestamp)
    return tr("{month} {day} {time}", month=tr(_MONTHS[moment.tm_mon - 1]),
              day=f"{moment.tm_mday:02d}", time=_clock.strftime("%H:%M", moment))


class IdeaNoteScreen(ModalScreen):
    """Scrollable live view of the full idea note."""

    CSS = """
    IdeaNoteScreen { align: center middle; background: #000000 58%; }
    #idea-note-card { width: 84; max-width: 95%; height: auto; min-height: 9; max-height: 88%; padding: 1 2; border: solid #718291; background: #000000; }
    #idea-note-heading { height: 1; color: #edf1f5; text-style: bold; }
    #idea-note-scroll { height: auto; min-height: 3; max-height: 40vh; margin: 1 0; border-top: solid #3f4d59; }
    #idea-note-content { height: auto; }
    #idea-note-close { width: 16; }
    """
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, note: str):
        super().__init__()
        self.note = note

    def compose(self):
        with Vertical(id="idea-note-card", classes="isy-dialog"):
            yield Static(tr("Idea box · full note"), id="idea-note-heading", classes="isy-dialog-title")
            with VerticalScroll(id="idea-note-scroll", classes="isy-dialog-body"):
                yield SelectableText(Text(self.note), selection_text=self.note, id="idea-note-content")
            yield Button(tr("Close · Esc"), id="idea-note-close")

    def action_close(self):
        self.dismiss()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "idea-note-close":
            self.dismiss()


_ACTIVE_JOB = {"queued", "running", "stopping"}


def shell_job_active(job: dict) -> bool:
    return job["status"] in _ACTIVE_JOB and not job["task"].done()


def _script_label(argv: list[str], *, inline: bool = True) -> str:
    """Display a basename only. Never run, expand or reconstruct a shell command."""
    def name(arg: str) -> str:
        base = arg.replace("\\", "/").rsplit("/", 1)[-1]
        return "".join(c if c.isprintable() else " " for c in base).strip()

    if not argv:
        return ""
    program = name(argv[0])
    interpreter = program.lower().removesuffix(".exe")
    shell = interpreter in {"bash", "sh", "dash", "zsh", "ksh", "fish"}
    python = interpreter.startswith("python") and not interpreter[6:].strip("0123456789.")
    if not (shell or python or interpreter in {"node", "ruby", "perl", "pwsh", "powershell"}):
        return program
    for i, arg in enumerate(argv[1:], 1):
        if not arg.startswith("-"):
            return name(arg) or program
        if arg == "--" or (python and arg == "-m") or arg.lower() == "-file":
            return (name(argv[i + 1]) or program) if i + 1 < len(argv) else program
        if shell and "c" in arg[1:] and not arg.startswith("--"):
            if not inline or i + 1 >= len(argv) or len(argv[i + 1]) > 4096:
                return program
            try:
                words = shlex.split(argv[i + 1])
            except ValueError:
                return program
            if len(words) >= 3 and words[0] == "cd" and words[2] == "&&":
                words = words[3:]
            if not words or any(c in words[0] for c in "=$();|&<> "):
                return program
            return _script_label(words, inline=False) or program
        # Skip only switches known to have no operand. In particular, never
        # show source code passed to python -c, node -e or PowerShell -Command.
        if not ((shell and arg in {"-e", "-u", "-x", "-l"}) or
                (python and arg[1:] and not arg[1:].strip("IBuOEsSqv")) or
                arg.lower() in {"-noprofile", "-noninteractive"}):
            return program
    return program


def _can_stop(job: dict) -> bool:
    # The final status notification runs inside the task, before task.done().
    return job["status"] in {"queued", "running"} and not job["task"].done()


def _job_mark(job: dict) -> str:
    from isycode.tui_theme import ascii_only
    ascii_mode = ascii_only()
    if job["status"] in _ACTIVE_JOB:
        return "*" if ascii_mode else "●"
    if job["status"] == "completed" and job.get("exit_code") in (0, None):
        return "-" if ascii_mode else "○"
    return "x" if ascii_mode else "■"


class ShellProcessesScreen(ModalScreen):
    """Inspect session-owned sandbox jobs without entering a host shell."""
    CSS = """
    ShellProcessesScreen { align: center middle; background: #000000 60%; }
    #shell-card { width: 88; max-width: 95%; height: auto; min-height: 12; max-height: 88%; border: solid #718291; padding: 1 2; background: #000000; }
    #shell-processes { height: auto; min-height: 3; max-height: 8; border: none; text-wrap: nowrap; text-overflow: ellipsis; }
    #shell-processes:focus > .option-list--option-highlighted { color: #38e1ee; background: #03252d; }
    #shell-output { height: auto; min-height: 4; max-height: 16; scrollbar-size-vertical: 1;
        border-top: solid #3f4d59; border-title-color: #a9b5c2; }
    #shell-text { height: auto; }
    #shell-actions { height: 3; }
    #shell-actions Button { width: auto; height: 3; margin-right: 1; }
    """
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def __init__(self, *, background_only: bool = False) -> None:
        super().__init__()
        self.background_only = background_only

    def _jobs(self) -> dict:
        return self.app._background_shell_jobs() if self.background_only else self.app._shell_jobs

    def compose(self):
        title = tr("Background shells") if self.background_only else tr("ShellBox · sandbox processes · session lifetime")
        with Vertical(id="shell-card", classes="isy-dialog"):
            yield Static(title, classes="isy-dialog-title")
            yield OptionList(id="shell-processes", classes="isy-dialog-body", markup=False)
            with ChatArea(id="shell-output", classes="isy-dialog-body"):
                yield Static(tr("Select a process to inspect its output."), id="shell-text", markup=False)
            with Horizontal(id="shell-actions", classes="isy-dialog-actions"):
                yield Button(tr("Live output"), id="shell-open", variant="primary", disabled=True)
                yield Button(tr("Stop selected"), id="shell-stop", variant="warning", disabled=True)
                yield Button(tr("Close"), id="shell-close")
            yield Static(tr("↑↓ move · Enter live output · Esc back"), classes="isy-dialog-hint")

    def on_mount(self):
        self._selected_job = None
        self._known_jobs = ()
        self._labels = {}
        listeners = getattr(self.app, "_shell_list_listeners", None)
        if listeners is None:
            listeners = self.app._shell_list_listeners = []
        listeners.append(self.refresh_jobs)
        self.set_interval(0.5, self.refresh_jobs)
        self.refresh_jobs()
        self.query_one("#shell-processes", OptionList).focus()

    def on_unmount(self):
        listeners = getattr(self.app, "_shell_list_listeners", [])
        if self.refresh_jobs in listeners:
            listeners.remove(self.refresh_jobs)

    def on_resize(self, event):
        self._fit_job_views(event.size.height)

    def _fit_job_views(self, height: int) -> None:
        # Reserve the frame, title, actions and keyboard hint even with a
        # long output buffer. Both the list and preview can scroll.
        room = max(7, int(height * 0.88) - 10)
        rows = min(8, max(3, len(self._known_jobs)), room // 2)
        self.query_one("#shell-processes").styles.max_height = rows
        self.query_one("#shell-output").styles.max_height = min(16, room - rows)

    def refresh_jobs(self):
        jobs = self._jobs()
        ids = tuple(jobs)
        try:
            options = self.query_one("#shell-processes", OptionList)
        except Exception:  # screen is closing
            return
        if ids != self._known_jobs:
            # A finished sibling must not shift Stop or Enter to another job.
            previous = options.highlighted or 0
            if self._selected_job not in jobs:
                if self._selected_job and self.query_one("#shell-stop").has_focus:
                    options.focus()
                self._selected_job = ids[min(previous, len(ids) - 1)] if ids else None
            self._labels = {key: _script_label(job.get("argv") or []) or key
                            for key, job in jobs.items()}
            with options.prevent(OptionList.OptionHighlighted):
                options.clear_options()
                for job_id, label in self._labels.items():
                    options.add_option(Option(label, id=job_id))
                if self._selected_job:
                    options.highlighted = ids.index(self._selected_job)
            self._known_jobs = ids
            self._fit_job_views(self.size.height)
        if not self.background_only:
            for index, (job_id, job) in enumerate(jobs.items()):
                status = job.get("display_status") or job["status"]
                prompt = f"{_job_mark(job)} {job_id} · {status} · {self._labels[job_id]}"
                if options.get_option_at_index(index).prompt != prompt:
                    options.replace_option_prompt_at_index(index, prompt)
        output = self.query_one("#shell-output", ChatArea)
        if self._selected_job in jobs:
            job = jobs[self._selected_job]
            if self.background_only:
                state = {"running": tr("Running"), "queued": tr("Queued"), "stopping": tr("Stopping command…")}
                output.border_title = f"{self._selected_job} · {state[job['status']]}"
            self.query_one("#shell-text", Static).update(job["output"] or tr("Waiting for output…"))
            self.query_one("#shell-stop", Button).disabled = not _can_stop(job)
            self.query_one("#shell-open", Button).disabled = False
        else:
            output.border_title = ""
            self.query_one("#shell-stop", Button).disabled = True
            self.query_one("#shell-open", Button).disabled = True
            self.query_one("#shell-text", Static).update(
                tr("No background shells.") if self.background_only else tr("No session processes."))

    def on_option_list_option_highlighted(self, event):
        if (event.option_list.id == "shell-processes" and event.option.id in self._jobs()
                and event.option_list.highlighted == event.option_index):
            self._selected_job = event.option.id
            self.refresh_jobs()

    def on_option_list_option_selected(self, event):
        if event.option_list.id == "shell-processes" and event.option.id in self._jobs():
            event.stop()
            self.app.push_screen(LiveShellOutputScreen(event.option.id))

    def on_button_pressed(self, event):
        if event.button.id == "shell-close":
            self.dismiss()
        elif event.button.id == "shell-open" and self._selected_job in self._jobs():
            self.app.push_screen(LiveShellOutputScreen(self._selected_job))
        elif event.button.id == "shell-stop" and self._selected_job:
            job = self.app._shell_jobs[self._selected_job]
            if _can_stop(job):
                job["task"].cancel()
                job["status"] = "stopping"
                job["display_status"] = "stopping"
                self.app._notify_shell_job(job, None)
                self.app._paint_shell_box()

    def action_close(self):
        self.dismiss()


class LiveShellOutputScreen(Dialog):
    """Real-time output of one shell: new chunks arrive as the process writes them."""

    dialog_width = "wide"
    dialog_height = "fill"
    dialog_tone = "plain"
    dialog_cancel_result = None
    DEFAULT_CSS = """
    LiveShellOutputScreen #live-shell-status { height: auto; margin-bottom: 1; color: #a9b5c2; }
    LiveShellOutputScreen #live-shell-scroll { height: 1fr; min-height: 4; border: round #414650; padding: 0 1; background: #000000; }
    LiveShellOutputScreen #live-shell-scroll:focus { border: round #00d7ff; }
    LiveShellOutputScreen #live-shell-output { height: auto; width: 100%; color: #ffffff; }
    LiveShellOutputScreen .isy-dialog-body { overflow-y: hidden; }
    """

    def __init__(self, job_id: str) -> None:
        super().__init__()
        self.job_id = job_id
        self._text = ""
        self._subscribed_job = None

    def _job(self):
        return self.app._shell_jobs.get(self.job_id)

    def dialog_heading(self) -> str:
        job = self.app._shell_jobs.get(self.job_id) if self.is_attached else None
        command = (job or {}).get("command", "")
        return f"{self.job_id} · {command[:80]}" if command else self.job_id

    def dialog_hint(self) -> str:
        return tr("Live output · Esc back")

    def compose_body(self):
        yield Static("", id="live-shell-status", markup=False)
        with ChatArea(id="live-shell-scroll"):
            yield SelectableText(Text(tr("Waiting for output…"), style="#a9b5c2"),
                                 id="live-shell-output", markup=False)

    def dialog_actions(self):
        return (DialogAction("live-shell-stop", tr("Stop process"), variant="warning"),
                DialogAction("live-shell-copy", tr("Copy output")),
                DialogAction("live-shell-close", tr("Back"), focused=True))

    def on_mount(self) -> None:
        job = self._job()
        if job is None:
            return
        self._text = job.get("output") or ""
        self._paint_output(follow=True)
        self._paint_status()
        job.setdefault("listeners", []).append(self._on_job_event)
        self._subscribed_job = job
        self.query_one("#live-shell-scroll").focus()
        for title in self.query(".isy-dialog-title").results(Static):
            title.update(self.dialog_heading())

    def on_unmount(self) -> None:
        job = self._subscribed_job
        if job is not None and self._on_job_event in job.get("listeners", []):
            job["listeners"].remove(self._on_job_event)

    def _paint_output(self, *, follow: bool) -> None:
        output = self.query_one("#live-shell-output", SelectableText)
        scroll = self.query_one("#live-shell-scroll", ChatArea)
        if self._text:
            output.set_selectable_content(Text(self._text), self._text)
        if follow:
            scroll.scroll_end(animate=False)
            self.call_after_refresh(scroll.scroll_end, animate=False)

    def _paint_status(self) -> None:
        job = self._job()
        if job is None:
            return
        label = job.get("display_status") or job["status"]
        self.query_one("#live-shell-status", Static).update(f"{_job_mark(job)} {label}")
        self.query_one("#live-shell-stop", Button).disabled = not _can_stop(job)

    def _on_job_event(self, chunk, job) -> None:
        if not self.is_mounted or getattr(self.app, "_shutting_down", False):
            return
        scroll = self.query_one("#live-shell-scroll", ChatArea)
        follow = scroll.max_scroll_y == 0 or scroll.scroll_y >= scroll.max_scroll_y - 1
        if chunk is not None:
            self._text = (self._text + chunk)[-262144:]
        else:
            final = job.get("output") or ""
            if final and final != self._text:
                self._text = final
        self._paint_output(follow=follow)
        self._paint_status()

    def dismiss_action(self, action_id: str) -> None:
        job = self._job()
        if action_id == "live-shell-stop" and job is not None:
            if _can_stop(job):
                job["task"].cancel()
                job["status"] = "stopping"
                job["display_status"] = "stopping"
                self.app._notify_shell_job(job, None)
                self.app._paint_shell_box()
            return
        if action_id == "live-shell-copy":
            self.app.run_worker(self.app._request_clipboard_copy(self._text, "shell_output"),
                                group="clipboard-user")
            return
        self.dismiss(None)


class PastedTextScreen(ModalScreen):
    """Review exactly what readable paste references will send."""
    CSS = """
    PastedTextScreen { align: center middle; background: #000000 58%; }
    #paste-review-card { width: 88; max-width: 95%; height: auto; min-height: 9; max-height: 88%; border: solid #718291; padding: 1 2; background: #000000; }
    #paste-review-scroll { height: auto; min-height: 3; max-height: 40vh; }
    .paste-full-text { height: auto; }
    """
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, prompt, items):
        super().__init__()
        self.prompt, self.items = prompt, items

    def compose(self):
        with Vertical(id="paste-review-card", classes="isy-dialog"):
            yield Static(Text(tr("Attachments · review before sending"), style=f"bold {TEXT}"), classes="isy-dialog-title")
            with VerticalScroll(id="paste-review-scroll", classes="isy-dialog-body"):
                for index, (label, text) in enumerate(self.items):
                    with Collapsible(title=tr("{label} · {count} characters", label=label, count=len(text)), collapsed=False):
                        yield SelectableText(Text(text), selection_text=text, classes="paste-full-text")
                        yield Button(tr("Remove from draft"), id=f"paste-remove-{index}")
            yield Button(tr("Close · Esc"), id="paste-review-close")

    def action_close(self):
        self.dismiss()

    def on_button_pressed(self, event):
        if event.button.id == "paste-review-close":
            self.dismiss()
        elif event.button.id and event.button.id.startswith("paste-remove-"):
            index = int(event.button.id.rsplit("-", 1)[1])
            label, _ = self.items[index]
            self.prompt.load_text(self.prompt.text.replace(label, ""))
            event.button.disabled = True
            event.button.label = tr("Removed")


class QueuedMessagesScreen(ModalScreen):
    CSS = """
    QueuedMessagesScreen { align: center middle; background: #000000 58%; }
    #queue-card { width: 84; max-width: 95%; height: auto; min-height: 9; max-height: 88%; padding: 1 2; border: solid #718291; background: #000000; }
    #queue-scroll { height: auto; min-height: 3; max-height: 40vh; }
    .queue-message { height: auto; }
    """
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, app):
        super().__init__()
        self.host = app
        self.messages = list(app._queued_messages)

    def compose(self):
        with Vertical(id="queue-card", classes="isy-dialog"):
            yield Static(Text(tr("Pending messages"), style=f"bold {TEXT}"), classes="isy-dialog-title")
            with VerticalScroll(id="queue-scroll", classes="isy-dialog-body"):
                if not self.messages:
                    yield Static(tr("No pending messages."))
                for index, text in enumerate(self.messages):
                    with Collapsible(title=f"{index + 1} · " + _fit_cells(" ".join(text.split()), 60), collapsed=True):
                        yield Static(Text(text), classes="queue-message")
                        yield Button(tr("Remove pending message"), id=f"queue-remove-{index}")
            yield Button(tr("Close · Esc"), id="queue-close")

    def action_close(self):
        self.dismiss()

    def on_button_pressed(self, event):
        if event.button.id == "queue-close":
            self.dismiss()
        elif event.button.id and event.button.id.startswith("queue-remove-"):
            text = self.messages[int(event.button.id.rsplit("-", 1)[1])]
            if text in self.host._queued_messages:
                self.host._queued_messages.remove(text)
                self.host._paint_queued_messages()
            event.button.disabled = True
            event.button.label = tr("Removed")


class IdeaBacklogScreen(QueuedMessagesScreen):
    def __init__(self, app):
        super().__init__(app)
        self.messages = list(app._idea_backlog)

    def compose(self):
        with Vertical(id="queue-card", classes="isy-dialog"):
            yield Static(Text(tr("Idea backlog · captured ideas are not instructions"), style=f"bold {TEXT}"), classes="isy-dialog-title")
            with VerticalScroll(id="queue-scroll", classes="isy-dialog-body"):
                for index, text in enumerate(self.messages):
                    with Collapsible(title=_fit_cells(" ".join(text.split()), 60), collapsed=True):
                        yield Static(Text(text), classes="queue-message")
                        yield Button(tr("Promote to message queue"), id=f"idea-promote-{index}")
                        yield Button(tr("Discard idea"), id=f"idea-discard-{index}")
                if not self.messages:
                    yield Static(tr("No captured ideas."))
            yield Button(tr("Close · Esc"), id="queue-close")

    def on_button_pressed(self, event):
        # Textual dispatches Button.Pressed through every class in the MRO, so
        # QueuedMessagesScreen.on_button_pressed also runs and closes the
        # screen. Handling "queue-close" here too would pop it twice.
        button_id = event.button.id or ""
        if button_id.startswith(("idea-promote-", "idea-discard-")):
            text = self.messages[int(button_id.rsplit("-", 1)[1])]
            if text not in self.host._idea_backlog:
                return
            if button_id.startswith("idea-promote-"):
                if len(self.host._queued_messages) >= 8:
                    self.host.notify(tr("Message queue is full"), severity="warning")
                    return
                self.host._queued_messages.append(text)
                self.host.notify(tr("Idea promoted · queued for the next turn"))
            self.host._idea_backlog.remove(text)
            event.button.disabled = True
            event.button.label = tr("Processed")


# Only the four corners are inked. Rich measures both the frame and the
# wrapped label in terminal cells, including full-width characters.
_ANSWER_CORNERS = Box("┌  ┐\n    \n    \n    \n    \n    \n    \n└  ┘\n")
_ASCII_CORNERS = Box("+  +\n    \n    \n    \n    \n    \n    \n+  +\n", ascii=True)


class AnswerChoice(Button):
    """A single clickable answer with a stable gutter across wrapped lines."""

    def __init__(self, index: int, choice: str) -> None:
        super().__init__(Text(choice), id=f"ask-choice-{index}")
        self.number = index + 1

    def render(self) -> Panel:
        accent = CYAN if self.has_focus or self.mouse_hover else MUTED
        line = Table.grid(expand=True, padding=(0, 1))
        line.add_column(width=4)
        line.add_column(ratio=1, overflow="fold")
        marker = (">" if ascii_only() else "›") if self.has_focus else " "
        line.add_row(Text(f"{marker} {self.number:02}", style="bold " + accent),
                     Text(self.label.plain, style=TEXT, overflow="fold"))
        return Panel(line, box=_ASCII_CORNERS if ascii_only() else _ANSWER_CORNERS,
                     style=self.rich_style, border_style=accent, padding=(0, 1))

    def on_focus(self) -> None:
        self.call_after_refresh(self._reveal)

    def on_resize(self) -> None:
        if self.has_focus:
            self.call_after_refresh(self._reveal)

    def _reveal(self) -> None:
        if self.has_focus:
            self.scroll_visible(animate=False, immediate=True)

    def key_down(self, event) -> None:
        event.stop()
        self.screen.focus_next(AnswerChoice)

    def key_up(self, event) -> None:
        event.stop()
        self.screen.focus_previous(AnswerChoice)


class AgentQuestionScreen(ModalScreen[dict]):
    """One selector or text answer. Escape cancels and grants nothing."""

    AUTO_FOCUS = "#ask-choice-0, #ask-text"

    CSS = """
    AgentQuestionScreen { align: center middle; background: #000000 68%; }
    #agent-question-card { width: 84; max-width: 94%; height: auto; min-height: 8; max-height: 90vh;
        padding: 0 2; border: solid #718291; background: #000000; }
    #ask-heading { height: 1; margin-bottom: 1; }
    #ask-title { width: 1fr; height: 1; color: #38e1ee; text-style: bold; }
    #ask-minimize { width: auto; height: 1; padding: 0 1; }
    #ask-resume { display: none; dock: bottom; width: 100%; height: 1; }
    AgentQuestionScreen.reading { background: transparent; }
    AgentQuestionScreen.reading #agent-question-card { display: none; }
    AgentQuestionScreen.reading #ask-resume { display: block; }
    #ask-body { height: auto; min-height: 1; }
    #ask-question { height: auto; color: #edf1f5; text-style: none; margin-bottom: 1; }
    #ask-body AnswerChoice { width: 100%; height: auto; padding: 0;
        text-style: none; text-align: left; content-align: left top; }
    #ask-actions { height: 3; margin-top: 0; align: right middle; }
    #ask-keys { width: 1fr; height: 3; content-align: left middle; color: #a9b5c2; }
    #ask-actions Button { width: auto; margin-left: 1; }
    """
    BINDINGS = [Binding("f3", "toggle_reading", "View chat", show=False),
                Binding("escape", "back", "Back", show=False),
                Binding("ctrl+c", "cancel_question", "Cancel", show=False)]

    def __init__(self, question: str, choices: list[str]) -> None:
        super().__init__(id="agent-question")
        self.question = question
        self.choices = choices
        self._answer_focus = None

    def compose(self) -> ComposeResult:
        with Vertical(id="agent-question-card", classes="isy-dialog"):
            mark = "?" if ascii_only() else "✦"
            with Horizontal(id="ask-heading"):
                yield Static(f"{mark}  {tr('Question')}", id="ask-title", classes="isy-dialog-title")
                minus = "-" if ascii_only() else "−"
                yield Button(f"{minus}  {tr('Minimize')}  F3", id="ask-minimize")
            with VerticalScroll(id="ask-body", classes="isy-dialog-body"):
                yield Static(self.question, id="ask-question", markup=False)
                for index, choice in enumerate(self.choices):
                    yield AnswerChoice(index, choice)
            if not self.choices:
                yield Input(placeholder=tr("Your answer"), id="ask-text", max_length=500,
                            select_on_focus=False)
            with Horizontal(id="ask-actions", classes="isy-dialog-actions"):
                if self.choices:
                    yield Static("Tab  /  Enter" if ascii_only() else "↑ ↓   ·   Tab   ·   Enter", id="ask-keys")
                yield Button(("Esc / " if ascii_only() else "Esc · ") + tr("Cancel"), id="ask-cancel")
                if not self.choices:
                    yield Button(tr("Send"), id="ask-submit", variant="primary")
        keys = "PgUp / PgDn" if ascii_only() else "↑ ↓  ·  PgUp PgDn"
        yield Button(f"{mark}  {tr('Back to question')}  F3     {keys}", id="ask-resume")

    def on_descendant_focus(self, event) -> None:
        if isinstance(event.widget, (AnswerChoice, Input)):
            self._answer_focus = event.widget

    def action_toggle_reading(self) -> None:
        # Keep the same pending modal and its controls. Only scrolling passes
        # through to the transcript, never clicks or keystrokes in the composer.
        self.toggle_class("reading")
        if self.has_class("reading"):
            self.query_one("#ask-resume").focus()
        elif self._answer_focus is not None:
            self._answer_focus.focus()

    def action_back(self) -> None:
        if self.has_class("reading"):
            self.action_toggle_reading()
        else:
            self.action_cancel_question()

    def _scroll_chat(self, event, direction: int, *, page: bool = False) -> None:
        if not self.has_class("reading"):
            return
        event.stop()
        event.prevent_default()
        chat = next(iter(self.app.screen_stack[-2].query(ChatArea)), None)
        if chat is not None and chat.max_scroll_y:
            if direction < 0:
                chat.pause_tail()
            distance = max(1, chat.scrollable_content_region.height - 1) if page else 3
            chat.scroll_relative(y=direction * distance, animate=False, immediate=True)

    def on_key(self, event) -> None:
        if event.key in ("up", "down", "pageup", "pagedown"):
            self._scroll_chat(event, -1 if event.key.endswith("up") else 1,
                              page=event.key.startswith("page"))

    def on_mouse_scroll_up(self, event) -> None:
        self._scroll_chat(event, -1)

    def on_mouse_scroll_down(self, event) -> None:
        self._scroll_chat(event, 1)

    def on_resize(self, event) -> None:
        # Reserve frame, heading and footer, plus the optional text field.
        fixed = 7 if self.choices else 10
        self.query_one("#ask-body").styles.max_height = max(1, event.size.height * 9 // 10 - fixed)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        if button_id in {"ask-minimize", "ask-resume"}:
            self.action_toggle_reading()
        elif button_id == "ask-cancel":
            self.action_cancel_question()
        elif button_id == "ask-submit":
            self._submit_text()
        elif button_id.startswith("ask-choice-"):
            index = int(button_id.removeprefix("ask-choice-"))
            self.dismiss({"status": "answered", "choice": self.choices[index]})

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "ask-text":
            event.stop()
            self._submit_text()

    def _submit_text(self) -> None:
        text = " ".join(self.query_one("#ask-text", Input).value.split())[:500].strip()
        if text:
            self.dismiss({"status": "answered", "text": text})

    def action_cancel_question(self) -> None:
        self.dismiss({"status": "cancelled"})


class BridgePresenceScreen(Dialog):
    """Opt in to one name listing. Cancel is the default."""

    dialog_title = "Read Bridge presence?"
    dialog_width = "narrow"
    dialog_tone = "approval"
    dialog_cancel_result = False

    def __init__(self) -> None:
        super().__init__(id="bridge-presence")

    def dialog_note(self) -> str:
        return tr("This lists recent agent names only. It does not connect, claim a lease, "
                  "send a message, or wake anyone. One confirmation, nothing remembered.")

    def dialog_actions(self):
        return (
            DialogAction("bridge-presence-no", tr("Cancel"), focused=True),
            DialogAction("bridge-presence-yes", tr("Read names"), "primary"),
        )

    def dismiss_action(self, action_id: str) -> None:
        self.dismiss(action_id == "bridge-presence-yes")


class ChatSessionsScreen(ModalScreen[str | None]):
    """Search, resume, rename, fork, and remove saved conversations.

    Every read and change goes through the ChatSessionOwner (Workspace
    Authority, IsySentinel, journal); the screen never touches the store.
    Not constructed by the TUI today: the Sessions button opens the WorkList.
    """

    CSS = """
    ChatSessionsScreen { align: center middle; background: #000000 58%; }
    #sessions-card { width: 84; max-width: 92%; height: 94%; padding: 0 1; border: solid #718291; background: #000000; }
    #sessions-title { height: 1; color: #edf1f5; text-style: bold; }
    #sessions-search { height: 3; margin-bottom: 1; }
    #sessions-list { height: 1fr; border: none; }
    #sessions-detail { height: 3; border-top: solid #3f4d59; color: #a9b5c2; }
    #sessions-actions { height: 3; }
    #sessions-actions Button { width: 1fr; min-width: 0; height: 3; margin-right: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, session_owner) -> None:
        super().__init__()
        self.session_owner = session_owner
        self.visible_sessions = self._sessions("")

    def _sessions(self, query: str) -> list:
        outcome, sessions = self.session_owner.list_conversations()
        if outcome.decision != "ALLOW":
            return []
        terms = query.casefold().split()
        if not terms:
            return sessions
        return [item for item in sessions
                if all(term in (item.title + " " + " ".join(
                    message["content"] for message in item.messages)).casefold()
                    for term in terms)]

    def compose(self) -> ComposeResult:
        with Vertical(id="sessions-card", classes="isy-dialog"):
            yield Static(tr("Conversations"), id="sessions-title", classes="isy-dialog-title")
            yield Input(placeholder=tr("Search titles and transcript…"), id="sessions-search")
            yield OptionList(*self._options(self.visible_sessions), id="sessions-list", classes="isy-dialog-body")
            yield Static("", id="sessions-detail", markup=False, classes="isy-dialog-hint")
            with Horizontal(id="sessions-actions", classes="isy-dialog-actions"):
                yield Button(tr("New session"), id="sessions-new", variant="primary")
                yield Button(tr("Rename"), id="sessions-rename")
                yield Button(tr("Fork"), id="sessions-fork")
                yield Button(tr("Delete"), id="sessions-delete", variant="error")
                yield Button(tr("Close"), id="sessions-close")
            yield Static(tr("↑↓ move · Enter open · Esc back"), classes="isy-dialog-hint")

    @staticmethod
    def _options(sessions) -> list[Option]:
        options = [Option(
            f"{item.title}  ·  {_short_date(item.updated_at)}",
            id=item.session_id) for item in sessions]
        return options or [Option(tr("No matching conversations"), id="empty", disabled=True)]

    def on_mount(self) -> None:
        self.query_one("#sessions-search", Input).focus()
        self._update_detail()

    def _update_detail(self) -> None:
        selected_id = self._selected_session_id()
        selected = next((item for item in self.visible_sessions if item.session_id == selected_id), None)
        if selected is None and self.visible_sessions:
            selected = self.visible_sessions[0]
        detail = (f"{selected.title}\n{len(selected.messages)} " + tr("messages")
                  if selected is not None else tr("No matching conversations"))
        self.query_one("#sessions-detail", Static).update(detail)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "sessions-list":
            self._update_detail()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "sessions-search":
            return
        self.visible_sessions = self._sessions(event.value)
        listing = self.query_one("#sessions-list", OptionList)
        listing.clear_options()
        listing.add_options(self._options(self.visible_sessions))
        self._update_detail()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "sessions-search":
            listing = self.query_one("#sessions-list", OptionList)
            if len(self.visible_sessions) == 1:
                self.dismiss(self.visible_sessions[0].session_id)
            else:
                listing.focus()

    def _selected_session_id(self) -> str | None:
        listing = self.query_one("#sessions-list", OptionList)
        index = listing.highlighted
        if index is None or index < 0:
            return None
        option = listing.get_option_at_index(index)
        return str(option.id) if option.id not in {None, "empty"} else None

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id not in {None, "empty"}:
            self.dismiss(str(event.option.id))

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "sessions-new":
            self.dismiss("__new__")
        elif event.button.id == "sessions-close":
            self.dismiss(None)
        elif event.button.id == "sessions-rename":
            session_id = self._selected_session_id()
            if session_id is None:
                return
            _, current = self.session_owner.resume(session_id)
            if current is None:
                return
            title = await self.app.push_screen_wait(SessionTitleScreen(current.title))
            if title:
                outcome, _ = self.session_owner.manage("rename", session_id, title)
                if outcome.decision == "ALLOW":
                    self._refresh()
        elif event.button.id == "sessions-fork":
            session_id = self._selected_session_id()
            if session_id is None:
                return
            outcome, child_id = self.session_owner.manage("fork", session_id)
            if outcome.decision == "ALLOW" and child_id:
                self.dismiss(child_id)
        elif event.button.id == "sessions-delete":
            session_id = self._selected_session_id()
            if session_id is None:
                return
            _, session = self.session_owner.resume(session_id)
            if session is None:
                return
            confirmed = await self.app.push_screen_wait(DeleteSessionScreen(session.title))
            if confirmed:
                self.dismiss("__delete__:" + session_id)

    def _refresh(self) -> None:
        query = self.query_one("#sessions-search", Input).value
        self.visible_sessions = self._sessions(query)
        listing = self.query_one("#sessions-list", OptionList)
        listing.clear_options()
        listing.add_options(self._options(self.visible_sessions))
        self._update_detail()


class SessionTitleScreen(ModalScreen[str | None]):
    """Capture a printable session title without touching the transcript."""

    CSS = """
    SessionTitleScreen { align: center middle; background: #000000 58%; }
    #session-title-card { width: 68; max-width: 90%; height: auto; min-height: 8; padding: 1 2; border: solid #718291; background: #000000; }
    #session-title-heading { height: 1; color: #edf1f5; text-style: bold; }
    #session-title-input { height: 3; margin-bottom: 1; }
    #session-title-actions { height: 3; align-horizontal: right; }
    #session-title-actions Button { margin-left: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str) -> None:
        super().__init__()
        self.initial_title = title

    def compose(self) -> ComposeResult:
        with Vertical(id="session-title-card", classes="isy-dialog"):
            yield Static(tr("Rename conversation"), id="session-title-heading", classes="isy-dialog-title")
            yield Input(value=self.initial_title, placeholder=tr("Conversation name"), id="session-title-input")
            with Horizontal(id="session-title-actions", classes="isy-dialog-actions"):
                yield Button(tr("Cancel"), id="session-title-cancel")
                yield Button(tr("Save name"), id="session-title-save", variant="primary")

    def on_mount(self) -> None:
        field = self.query_one("#session-title-input", Input)
        field.focus()
        field.cursor_position = len(field.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "session-title-save":
            self.dismiss(self.query_one("#session-title-input", Input).value)
        else:
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "session-title-input":
            self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class SessionSearchScreen(ModalScreen[str | None]):
    """Cross-session search over titles and transcripts; Enter resumes.

    The session list is supplied by the caller through the authority-checked
    owner path. This screen only filters and reports a choice.
    """

    CSS = """
    SessionSearchScreen { align: center middle; background: #000000 58%; }
    #session-search-card { width: 84; max-width: 92%; height: 94%; padding: 0 1; border: solid #718291; background: #000000; }
    #session-search-title { height: 1; color: #edf1f5; text-style: bold; }
    #session-search-input { height: 3; margin-bottom: 1; }
    #session-search-list { height: 1fr; border: none; }
    #session-search-detail { height: 3; color: #a9b5c2; border-top: solid #3f4d59; }
    #session-search-actions { height: 3; align-horizontal: right; }
    #session-search-actions Button { width: auto; height: 3; margin-left: 1; }
    """
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, sessions) -> None:
        super().__init__()
        self.sessions = list(sessions)
        self.visible_sessions = list(sessions)

    def compose(self) -> ComposeResult:
        with Vertical(id="session-search-card", classes="isy-dialog"):
            yield Static(tr("Search all conversations"), id="session-search-title", classes="isy-dialog-title")
            yield Input(placeholder=tr("Type terms found in any title or message…"),
                        id="session-search-input")
            yield OptionList(*self._options(self.visible_sessions), id="session-search-list", classes="isy-dialog-body")
            yield Static("", id="session-search-detail", markup=False, classes="isy-dialog-hint")
            with Horizontal(id="session-search-actions", classes="isy-dialog-actions"):
                yield Button(tr("Close"), id="session-search-close")
                yield Button(tr("Open"), id="session-search-open", variant="primary")
            yield Static(tr("↑↓ move · Enter open · Esc back"), classes="isy-dialog-hint")

    @staticmethod
    def _options(sessions) -> list[Option]:
        options = [Option(
            f"{item.title}  ·  {_short_date(item.updated_at)}",
            id=item.session_id) for item in sessions]
        return options or [Option(tr("No matching conversations"), id="empty", disabled=True)]

    @staticmethod
    def _matches(session, terms: list[str]) -> bool:
        haystack = (session.title + " " + " ".join(
            str(message.get("content", "")) for message in session.messages)).casefold()
        return all(term in haystack for term in terms)

    def _refilter(self, query: str) -> None:
        terms = query.casefold().split()
        self.visible_sessions = ([item for item in self.sessions
                                  if self._matches(item, terms)] if terms else list(self.sessions))
        listing = self.query_one("#session-search-list", OptionList)
        listing.clear_options()
        listing.add_options(self._options(self.visible_sessions))
        self._update_detail()

    def on_mount(self) -> None:
        self.query_one("#session-search-input", Input).focus()
        self._update_detail()

    def _selected_session(self):
        listing = self.query_one("#session-search-list", OptionList)
        index = listing.highlighted
        if index is not None and 0 <= index < len(self.visible_sessions):
            return self.visible_sessions[index]
        return self.visible_sessions[0] if self.visible_sessions else None

    def _update_detail(self) -> None:
        selected = self._selected_session()
        detail = (f"{selected.title}\n{len(selected.messages)} " + tr("messages")
                  if selected is not None else tr("No matching conversations"))
        self.query_one("#session-search-detail", Static).update(detail)
        self.query_one("#session-search-open", Button).disabled = selected is None

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "session-search-list":
            self._update_detail()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "session-search-close":
            self.dismiss(None)
        elif event.button.id == "session-search-open":
            selected = self._selected_session()
            if selected is not None:
                self.dismiss(selected.session_id)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "session-search-input":
            self._refilter(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "session-search-input":
            return
        if len(self.visible_sessions) == 1:
            self.dismiss(self.visible_sessions[0].session_id)
        else:
            self.query_one("#session-search-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id not in {None, "empty"}:
            self.dismiss(str(event.option.id))

    def action_close(self) -> None:
        self.dismiss(None)


class ConsoleSearchScreen(ModalScreen[None]):
    """Search the rendered transcript and navigate matching console output."""

    CSS = """
    ConsoleSearchScreen { align: right top; background: #000000 25%; }
    #console-search-card { width: 78; max-width: 94%; height: auto; max-height: 94%; margin: 1 2; padding: 0 1; border: solid #718291; background: #000000; }
    #console-search-title { height: 1; color: #edf1f5; text-style: bold; }
    #console-search-input { height: 3; margin-top: 1; }
    #console-search-count { height: 1; color: #a9b5c2; }
    #console-search-snippet { height: 2; color: #e0e0e0; }
    #console-search-actions { height: 3; align-horizontal: right; }
    #console-search-actions Button { height: 3; width: 1fr; min-width: 0; margin-left: 1; }
    """
    BINDINGS = [
        Binding("escape", "close_search", "Close search"),
        Binding("enter", "next_match", "Next match", show=False),
        Binding("shift+enter", "previous_match", "Previous match", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="console-search-card", classes="isy-dialog"):
            yield Static(tr("Find in console"), id="console-search-title", classes="isy-dialog-title")
            yield Input(placeholder=tr("Search this conversation…"), id="console-search-input")
            yield Static(tr("Type to search the current console"), id="console-search-count")
            yield Static(tr(""), id="console-search-snippet")
            with Horizontal(id="console-search-actions", classes="isy-dialog-actions"):
                yield Button(tr("↑ Previous"), id="console-search-previous")
                yield Button(tr("Next ↓"), id="console-search-next", variant="primary")
                yield Button(tr("Close"), id="console-search-close")

    def on_mount(self) -> None:
        self.query_one("#console-search-input", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "console-search-input":
            self.app._search_console(event.value, self)

    def update_results(self, index: int, total: int, snippet: str) -> None:
        if total:
            self.query_one("#console-search-count", Static).update(
                tr("{value} / {total} matches  ·  Enter next  ·  Shift+Enter previous", value=index + 1, total=total))
            self.query_one("#console-search-snippet", Static).update(snippet)
        elif self.query_one("#console-search-input", Input).value:
            self.query_one("#console-search-count", Static).update(tr("No matches"))
            self.query_one("#console-search-snippet", Static).update("")
        else:
            self.query_one("#console-search-count", Static).update(tr("Type to search the current console"))
            self.query_one("#console-search-snippet", Static).update("")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        app = self.app
        if event.button.id == "console-search-next":
            app._move_console_search(1)
        elif event.button.id == "console-search-previous":
            app._move_console_search(-1)
        elif event.button.id == "console-search-close":
            self.action_close_search()

    def action_next_match(self) -> None:
        self.app._move_console_search(1)

    def action_previous_match(self) -> None:
        self.app._move_console_search(-1)

    def action_close_search(self) -> None:
        self.app._clear_console_search()
        self.dismiss(None)


class SessionDivergedScreen(Dialog):
    """Another continuity changed this saved conversation: never pick a reality silently.

    Returns "fork", "reload" or "unsaved". Esc means "unsaved": nothing is
    written and the choice can be made later with /sessions diverged.
    """

    dialog_title = "Session changed elsewhere"
    dialog_width = "wide"
    dialog_tone = "danger"
    dialog_cancel_result = "unsaved"
    dialog_actions_vertical = True

    def __init__(self, title: str) -> None:
        self.title_text = title
        super().__init__()

    def dialog_note(self) -> str:
        return (f"“{self.title_text}” was changed by another ISyCode window or process after this "
                "one opened it. Both are valid continuities of the same conversation; nothing was "
                "merged and nothing of yours was written over it.")

    def dialog_actions(self):
        return (
            DialogAction("diverged-fork",
                         tr("Save mine as a new conversation"),
                         "primary", focused=True),
            DialogAction("diverged-reload",
                         tr("Open the saved version")),
            DialogAction("diverged-unsaved",
                         tr("Continue without saving")),
        )

    def dismiss_action(self, action_id: str) -> None:
        self.dismiss(action_id.removeprefix("diverged-"))


