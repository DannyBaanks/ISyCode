"""Human-owned local Cases browser, also used for the security-only audit view."""
from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from isycode.cases import Case, CaseStore
from isycode.localization import tr


def _literal(value: str) -> str:
    """Never allow imported content to introduce terminal control or bidi directives."""
    return "".join(char for char in value if char in "\n\t" or (
        unicodedata.category(char) not in {"Cc", "Cs"}
        and char not in "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    ))


def _kind_labels() -> dict[str, str]:
    return {
        "security": tr("Security finding"),
        "regression": tr("Regression"),
        "hypothesis": tr("Hypothesis"),
    }


def _status_label(value: str) -> str:
    return {
        "open": tr("Open"),
        "fix_proposed": tr("Fix proposed"),
        "pr_linked": tr("PR linked"),
        "merged_elsewhere": tr("Merged outside main"),
        "main_review_pending": tr("Reported on main · review pending"),
        "verified": tr("Verification recorded"),
        "verified_historical": tr("Historical verification"),
        "confirmed": tr("Confirmed"),
        "refuted": tr("Refuted"),
        "inconclusive": tr("Inconclusive"),
        "reopened": tr("Reopened"),
    }.get(value, value)


class CaseScreen(ModalScreen[None]):
    """A view over a user-local project ledger; opening it authorizes nothing else."""

    BINDINGS = [Binding("escape", "close", "Close", show=False)]
    CSS = """
    CaseScreen { align: center middle; background: #000000 58%; }
    #case-card {
        width: 100; max-width: 96%; height: 88%; padding: 0 1;
        border: solid #718291; background: #000000; color: #edf1f5;
    }
    #case-heading { height: 1; text-style: bold; }
    #case-filter { height: 3; }
    #case-search { width: 1fr; height: 3; }
    #case-kind { width: 25; height: 3; margin-left: 1; }
    #case-body { height: 1fr; }
    #case-list { width: 2fr; height: 1fr; border: none; background: #000000; }
    #case-list > .option-list--option-highlighted { background: #03252d; color: #38e1ee; }
    #case-detail {
        width: 3fr; height: 1fr; padding: 0 1; border-left: solid #3f4d59;
        scrollbar-size-vertical: 1; background: #000000;
    }
    #case-detail:focus { border-left: solid #38e1ee; }
    #case-detail-text { height: auto; }
    #case-note { height: 1; color: #a9b5c2; text-overflow: ellipsis; }
    #case-actions { height: 3; align-horizontal: right; }
    #case-actions Button { height: 3; width: auto; min-width: 1; }
    """

    def __init__(
        self,
        store: CaseStore,
        *,
        kind: str | None = None,
        current_sha: str = "",
        memory_callback: Callable[[Case], str] | None = None,
        open_source_callback: Callable[[str, int | None], None] | None = None,
    ) -> None:
        super().__init__()
        self.store = store
        self.kind = kind
        self.current_sha = current_sha
        self.memory_callback = memory_callback
        self.open_source_callback = open_source_callback
        self._rows: list[Case] = []
        self._visible: list[Case] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="case-card", classes="isy-dialog"):
            heading = tr("Audit · security cases") if self.kind == "security" else tr("Project cases")
            yield Static(heading, id="case-heading", markup=False, classes="isy-dialog-title")
            with Horizontal(id="case-filter"):
                yield Input(placeholder=tr("Filter this list…"), id="case-search")
                if self.kind is None:
                    yield Select(
                        [(tr("All case types"), ""), *[(label, kind) for kind, label in _kind_labels().items()]],
                        value="", allow_blank=False, id="case-kind",
                    )
            with Horizontal(id="case-body"):
                yield OptionList(id="case-list")
                with VerticalScroll(id="case-detail"):
                    yield Static("", id="case-detail-text", markup=False)
            yield Static(tr("Tab move · Enter inspect · Esc back"), id="case-note", markup=False)
            with Horizontal(id="case-actions", classes="isy-dialog-actions"):
                yield Button(tr("New case"), id="case-new")
                yield Button(tr("Import JSON"), id="case-import")
                yield Button(tr("Add record"), id="case-add-record", disabled=True)
                if self.memory_callback is not None:
                    yield Button("ISyMem", id="case-memory", disabled=True)
                yield Button(tr("Close"), id="case-close")

    def on_mount(self) -> None:
        self._reload()
        self.query_one("#case-search", Input).focus()

    @property
    def visible_cases(self) -> tuple[Case, ...]:
        return tuple(self._visible)

    def _selected(self) -> Case | None:
        index = self.query_one("#case-list", OptionList).highlighted
        return self._visible[index] if index is not None and 0 <= index < len(self._visible) else None

    def _note(self, value: str) -> None:
        self.query_one("#case-note", Static).update(Text(value))

    def _reload(self, selected_id: str = "") -> None:
        try:
            self._rows = self.store.list_cases(kind=self.kind)
        except (ValueError, OSError, sqlite3.Error):
            self._rows = []
            self._note(tr("Could not open the private case store."))
        self._refilter(selected_id)

    def _refilter(self, selected_id: str = "") -> None:
        previous = self._selected()
        selected_id = selected_id or (previous.id if previous else "")
        search = self.query_one("#case-search", Input).value
        selected_kind = self.query_one("#case-kind", Select).value if self.kind is None else self.kind
        labels = _kind_labels()
        words = search.casefold().split()
        self._visible = [
            case for case in self._rows
            if (not selected_kind or case.kind == selected_kind)
            and all(word in " ".join((case.title, case.summary, case.source, case.source_id,
                                      case.kind, labels[case.kind], case.severity, case.id)).casefold()
                    for word in words)
        ]
        options = self.query_one("#case-list", OptionList)
        options.clear_options()
        for case in self._visible:
            label = " · ".join(value for value in (case.severity, case.title) if value)
            options.add_option(Option(Text(" ".join(_literal(label).split()), no_wrap=True, overflow="ellipsis")))
        if self._visible:
            options.highlighted = next((index for index, case in enumerate(self._visible)
                                        if case.id == selected_id), 0)
        else:
            options.add_option(Option(Text(tr("No matching cases")), disabled=True))
        self._paint_detail()

    def _paint_detail(self) -> None:
        case = self._selected()
        root = self.query_one("#case-detail", VerticalScroll)
        detail = self.query_one("#case-detail-text", Static)
        self.query_one("#case-add-record", Button).disabled = case is None
        if self.memory_callback is not None:
            self.query_one("#case-memory", Button).disabled = case is None
        if case is None:
            detail.update(Text(tr("Create a case or paste a report.")))
            return

        title = Text(_literal(case.title), style="bold #edf1f5")
        status = case.status_at(self.current_sha or None)
        title.append("\n" + _kind_labels()[case.kind] + " · " + _status_label(status), style="#a9b5c2")
        if case.severity:
            title.append(" · " + _literal(case.severity))
        if case.source:
            title.append("\n" + _literal(" / ".join(value for value in (case.source, case.source_id) if value)))
        title.append("\n" + tr("Case ID: {id}", id=case.id), style="#a9b5c2")
        if case.summary:
            title.append("\n\n" + _literal(case.summary))

        def section(label: str, rows: list[str]) -> None:
            title.append("\n\n" + label, style="bold #edf1f5")
            title.append("\n" + "\n\n".join(map(_literal, rows)) if rows else "\n" + tr("None recorded"))

        evidence: list[str] = []
        for entry in case.evidence:
            location = entry.path + (f":{entry.line}" if entry.path and entry.line else "")
            evidence.append("\n".join(value for value in (location, entry.sha, entry.text) if value))
        section(tr("Evidence"), evidence)
        section(tr("Fixes"), [
            "\n".join(value for value in (item.text, item.pr_url, item.target_ref, item.merge_sha) if value)
            for item in case.fixes
        ])
        section(tr("Verdicts"), [
            "\n".join(value for value in (_status_label(item.outcome), item.sha, item.text) if value)
            for item in reversed(case.verdicts)
        ])
        if case.kind == "security" and not self.current_sha:
            title.append("\n\n" + tr("Current main has not been checked here."), style="#a9b5c2")
        detail.update(title)
        root.scroll_home(animate=False, immediate=True)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "case-search":
            self._refilter()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "case-search":
            self.query_one("#case-list", OptionList).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "case-kind":
            self._refilter()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "case-list":
            self._paint_detail()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "case-list" and self._selected() is not None:
            self.query_one("#case-detail", VerticalScroll).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        action = event.button.id
        selected = self._selected()
        if action == "case-close":
            self.action_close()
        elif action == "case-new":
            self.app.push_screen(_CaseForm(self.store, "new", kind=self.kind), self._after_edit)
        elif action == "case-import":
            self.app.push_screen(_CaseForm(self.store, "import"), self._after_edit)
        elif action == "case-add-record" and selected is not None:
            choices = [
                ("evidence", tr("Add evidence")),
                ("fix", tr("Add fix")),
                ("verdict", tr("Record verdict")),
            ]
            if self.open_source_callback is not None and any(item.path for item in selected.evidence):
                choices.append(("source", tr("Open working tree source")))
            self.app.push_screen(
                _CaseChoices(tr("Case records"), choices),
                lambda choice: self._record_choice(selected, choice),
            )
        elif action == "case-memory" and selected is not None and self.memory_callback is not None:
            try:
                preview = self.memory_callback(selected)
            except (ValueError, OSError):
                self._note(tr("Could not prepare the ISyMem summary."))
                return
            if preview:
                self.app.push_screen(_MemoryPreview(_literal(preview)))

    def _record_choice(self, selected: Case, choice: str | None) -> None:
        if choice in {"evidence", "fix", "verdict"}:
            self.app.push_screen(_CaseForm(self.store, choice, case=selected), self._after_edit)
        elif choice == "source" and self.open_source_callback is not None:
            sources = list(dict.fromkeys((item.path, item.line) for item in selected.evidence if item.path))
            choices = [
                (str(index), path + (f":{line}" if line is not None else ""))
                for index, (path, line) in enumerate(sources)
            ]

            def open_chosen(key: str | None) -> None:
                if key is not None and self.open_source_callback is not None:
                    self.open_source_callback(*sources[int(key)])

            self.app.push_screen(_CaseChoices(tr("Open working tree source"), choices), open_chosen)

    def _after_edit(self, changed: list[Case] | None) -> None:
        if changed is not None:
            self.query_one("#case-search", Input).value = ""
            if self.kind is None:
                self.query_one("#case-kind", Select).value = ""
            self._reload(changed[0].id if changed else "")
            self._note(tr("Saved to this project's local case store."))
        self.query_one("#case-search", Input).focus()

    def action_close(self) -> None:
        self.dismiss(None)


_FORM_CSS = """
    _CaseForm, _MemoryPreview, _CaseChoices { align: center middle; background: #000000 58%; }
    .case-form-card {
        width: 84; max-width: 94%; height: auto; min-height: 10; max-height: 90%;
        border: solid #718291; padding: 0 1; background: #000000; color: #edf1f5;
    }
    .case-form-help { height: auto; max-height: 3; color: #a9b5c2; }
    .case-form-card Input, .case-form-card Select { height: 3; }
    .case-form-row { height: 3; }
    .case-form-row Input { width: 1fr; }
    .case-form-editor { height: 5; border: solid #718291; background: #000000; }
    .case-form-editor:focus { border: solid #38e1ee; }
    #case-form-error { height: auto; min-height: 1; max-height: 2; color: #f7888e; }
    .case-form-actions { height: 3; align-horizontal: right; }
    .case-form-actions Button { width: auto; min-width: 6; height: 3; }
"""


class _CaseChoices(ModalScreen[str | None]):
    CSS = _FORM_CSS + """
        #case-choice-list { height: auto; min-height: 3; max-height: 48vh; border: none; }
        #case-choice-list > .option-list--option-highlighted {
            background: #03252d; color: #38e1ee;
        }
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, heading: str, choices: list[tuple[str, str]]) -> None:
        super().__init__()
        self.heading, self.choices = heading, choices

    def compose(self) -> ComposeResult:
        with Vertical(classes="isy-dialog case-form-card"):
            yield Static(self.heading, markup=False, classes="isy-dialog-title")
            options = [Option(Text(_literal(label)), id=key) for key, label in self.choices]
            yield OptionList(*options, id="case-choice-list")
            with Horizontal(classes="isy-dialog-actions case-form-actions"):
                yield Button(tr("Cancel"), id="case-choice-cancel")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel()

    def action_cancel(self) -> None:
        self.dismiss(None)


class _CaseForm(ModalScreen[list[Case] | None]):
    """Only explicit UI saves write the ledger. Strings never become actions."""

    CSS = _FORM_CSS
    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(
        self, store: CaseStore, operation: str, *, kind: str | None = None, case: Case | None = None,
    ) -> None:
        super().__init__()
        self.store, self.operation, self.kind, self.case = store, operation, kind, case

    def compose(self) -> ComposeResult:
        with Vertical(classes="isy-dialog case-form-card"):
            if self.operation == "import":
                yield Static(tr("Import JSON"), markup=False, classes="isy-dialog-title")
                yield Static(tr("Paste a version 1 case report. It stays in this project."),
                             markup=False, classes="case-form-help")
                yield TextArea(id="case-form-text", classes="case-form-editor", placeholder='{"version":1,"cases":[]}')
            elif self.operation == "new":
                yield Static(tr("New case"), markup=False, classes="isy-dialog-title")
                if self.kind is None:
                    yield Select(
                        [(label, key) for key, label in _kind_labels().items()],
                        value="regression", allow_blank=False, id="case-form-select",
                    )
                yield Input(placeholder=tr("Case title"), id="case-form-title", max_length=200)
                yield TextArea(id="case-form-text", classes="case-form-editor", placeholder=tr("Case summary"))
            elif self.operation == "evidence":
                yield Static(tr("Add evidence"), markup=False, classes="isy-dialog-title")
                with Horizontal(classes="case-form-row"):
                    yield Input(placeholder=tr("Repository-relative path"), id="case-form-path")
                    yield Input(placeholder=tr("Line number"), id="case-form-line", max_length=10)
                yield Input(placeholder=tr("Full commit SHA"), id="case-form-sha", max_length=64)
                yield TextArea(id="case-form-text", classes="case-form-editor", placeholder=tr("Evidence"))
            elif self.operation == "fix":
                yield Static(tr("Add fix"), markup=False, classes="isy-dialog-title")
                yield Input(placeholder=tr("PR URL"), id="case-form-pr")
                with Horizontal(classes="case-form-row"):
                    yield Input(placeholder=tr("Target branch"), id="case-form-target")
                    yield Input(placeholder=tr("Reported merge SHA"), id="case-form-sha", max_length=64)
                yield TextArea(id="case-form-text", classes="case-form-editor", placeholder=tr("Fix summary"))
            elif self.case is not None:
                yield Static(tr("Record verdict"), markup=False, classes="isy-dialog-title")
                security = self.case.kind == "security"
                outcomes = ("verified", "reopened") if security else ("confirmed", "refuted", "inconclusive", "reopened")
                yield Static(
                    tr("Manual record only. Check main and record the commit and your evidence.")
                    if security else tr("Record your conclusion and the evidence behind it."),
                    markup=False, classes="case-form-help",
                )
                yield Select([(_status_label(item), item) for item in outcomes], value=outcomes[0],
                             allow_blank=False, id="case-form-select")
                yield Input(placeholder=tr("Full commit SHA"), id="case-form-sha", max_length=64)
                yield TextArea(id="case-form-text", classes="case-form-editor", placeholder=tr("Evidence for this verdict"))
            yield Static("", id="case-form-error", markup=False)
            with Horizontal(classes="isy-dialog-actions case-form-actions"):
                yield Button(tr("Cancel"), id="case-form-cancel")
                yield Button(tr("Save"), id="case-form-save", variant="primary")

    def on_mount(self) -> None:
        if self.operation == "new":
            self.query_one("#case-form-title", Input).focus()
        elif self.operation in {"import", "evidence", "fix"}:
            self.query_one("#case-form-text", TextArea).focus()

    def _error(self, text: str) -> None:
        self.query_one("#case-form-error", Static).update(Text(text))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id != "case-form-save":
            self.action_cancel()
            return
        body = self.query_one("#case-form-text", TextArea).text
        try:
            if self.operation == "import":
                changed = self.store.import_json(body)
            elif self.operation == "new":
                title = self.query_one("#case-form-title", Input).value
                kind = self.kind or str(self.query_one("#case-form-select", Select).value)
                changed = [self.store.add_case(kind=kind, title=title, summary=body)]
            elif self.operation == "evidence" and self.case is not None:
                path = self.query_one("#case-form-path", Input).value
                line_text = self.query_one("#case-form-line", Input).value.strip()
                sha = self.query_one("#case-form-sha", Input).value
                changed = [self.store.add_evidence(self.case.id, text=body, path=path,
                                                   line=int(line_text) if line_text else None, sha=sha)]
            elif self.operation == "fix" and self.case is not None:
                pr = self.query_one("#case-form-pr", Input).value
                sha = self.query_one("#case-form-sha", Input).value
                target_ref = self.query_one("#case-form-target", Input).value
                changed = [self.store.add_fix(self.case.id, text=body, pr_url=pr,
                                              merge_sha=sha, target_ref=target_ref)]
            elif self.case is not None:
                outcome = str(self.query_one("#case-form-select", Select).value)
                sha = self.query_one("#case-form-sha", Input).value
                changed = [self.store.record_verdict(self.case.id, outcome=outcome, text=body, sha=sha)]
            else:
                return
        except ValueError:
            errors = {
                "import": tr("Invalid case report. Check the JSON and required fields."),
                "new": tr("Invalid case. Add a title and keep the summary within its limit."),
                "verdict": tr("Invalid verdict. Check the evidence and full commit SHA."),
                "evidence": tr("Invalid evidence. Check the text, relative path, line and commit SHA."),
                "fix": tr("Invalid fix. Check the text, PR URL, target and merge SHA."),
            }
            self._error(errors[self.operation])
            return
        except (OSError, sqlite3.Error):
            self._error(tr("Could not save to the private case store."))
            return
        self.dismiss(changed)

    def action_cancel(self) -> None:
        self.dismiss(None)


class _MemoryPreview(ModalScreen[None]):
    CSS = _FORM_CSS + """
        #case-memory-preview { height: auto; min-height: 3; max-height: 38vh; }
        #case-memory-summary { height: auto; }
    """
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def __init__(self, summary: str) -> None:
        super().__init__()
        self.summary = summary

    def compose(self) -> ComposeResult:
        with Vertical(classes="isy-dialog case-form-card"):
            yield Static(tr("ISyMem · review summary"), markup=False, classes="isy-dialog-title")
            yield Static(tr("Nothing is shared automatically. Paste into the intended project in ISyMem."),
                         markup=False, classes="case-form-help")
            with VerticalScroll(id="case-memory-preview"):
                yield Static(Text(self.summary), markup=False, id="case-memory-summary")
            with Horizontal(classes="isy-dialog-actions case-form-actions"):
                yield Button(tr("Close"), id="case-memory-close")
                yield Button(tr("Copy summary"), id="case-memory-copy")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "case-memory-copy":
            copy = self.app._request_clipboard_copy
            self.dismiss(None)
            self.app.run_worker(copy(self.summary, "case-memory"), group="clipboard-user")
        else:
            self.action_close()

    def action_close(self) -> None:
        self.dismiss(None)
