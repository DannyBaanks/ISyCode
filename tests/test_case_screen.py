"""Keyboard and state paths through the local case board at 80x24."""
import json

import pytest
from textual.app import App
from textual.containers import VerticalScroll
from textual.widgets import Input, OptionList, Select, Static, TextArea

from isycode.case_screen import CaseScreen
from isycode.cases import CaseStore
from isycode.localization import configure_locale, current_locale


class CaseTestApp(App):
    def __init__(self):
        super().__init__()
        self.clipboard_requests = []

    async def _request_clipboard_copy(self, text, source):
        self.clipboard_requests.append((text, source))


async def _until(pilot, condition, *, attempts=100):
    """Screen pushes and pops settle over several frames on slow runners (Windows CI)."""
    for _ in range(attempts):
        await pilot.pause(0.02)
        if condition():
            return
    assert condition()


@pytest.fixture(autouse=True)
def english_locale():
    was = current_locale()
    configure_locale("en")
    try:
        yield
    finally:
        configure_locale(was)


@pytest.fixture
def store(tmp_path):
    return CaseStore(tmp_path / "private" / "cases.sqlite3", project="test-project")


def _detail(screen):
    return str(screen.query_one("#case-detail-text", Static).content)


@pytest.mark.asyncio
async def test_cases_filter_and_audit_scope_render_literal_text_at_80x24(store):
    first = store.add_case(kind="security", title="[bold] Durable finding", source="report",
                           source_id="A-1")
    store.add_evidence(first.id, text="[link=https://example.com] Evidence",
                       path="src/example.py", line=42)
    store.add_case(kind="regression", title="Window test")
    app = CaseTestApp()
    async with app.run_test(size=(80, 24)) as pilot:
        board = CaseScreen(store)
        await app.push_screen(board)
        await pilot.pause()
        assert len(board.visible_cases) == 2
        board.query_one("#case-kind", Select).value = "regression"
        await pilot.pause()
        assert [case.kind for case in board.visible_cases] == ["regression"]
        board.query_one("#case-kind", Select).value = ""
        board.query_one("#case-search", Input).value = "Durable"
        await pilot.pause()
        assert [case.id for case in board.visible_cases] == [first.id]
        assert "[bold] Durable finding" in _detail(board)
        assert "[link=https://example.com] Evidence" in _detail(board)
        assert "src/example.py:42" in _detail(board)
        assert all(button.region.bottom <= 24 for button in board.query("Button"))
        await pilot.press("enter")
        assert board.focused is board.query_one("#case-list", OptionList)
        await pilot.press("enter")
        assert board.focused is board.query_one("#case-detail", VerticalScroll)
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is not board
        audit = CaseScreen(store, kind="security")
        await app.push_screen(audit)
        await pilot.pause()
        assert [case.id for case in audit.visible_cases] == [first.id]
        assert not audit.query("#case-kind")


@pytest.mark.asyncio
async def test_import_and_manual_verdict_are_explicit_local_actions(store):
    app = CaseTestApp()
    async with app.run_test(size=(80, 24)) as pilot:
        board = CaseScreen(store, kind="security")
        await app.push_screen(board)
        await pilot.pause()
        await pilot.click("#case-import")
        await pilot.pause()
        form = app.screen
        editor = form.query_one(TextArea)
        editor.load_text("not JSON")
        await pilot.click("#case-form-save")
        assert "Invalid case report" in str(form.query_one("#case-form-error", Static).content)
        assert store.list_cases() == []
        await pilot.pause(0.25)
        editor.load_text(json.dumps({"version": 1, "cases": [{
            "kind": "security", "title": "Control review", "source": "report", "source_id": "42",
            "fixes": [{"text": "Candidate", "target_ref": "main", "merge_sha": "a" * 40}],
        }]}))
        await pilot.click("#case-form-save")
        await pilot.pause()
        assert app.screen is board
        assert "review pending" in _detail(board)
        item = board.visible_cases[0]
        assert item.verdicts == ()
        await pilot.click("#case-add-record")
        await pilot.pause()
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        form = app.screen
        form.query_one("#case-form-sha", Input).value = "a" * 40
        form.query_one(TextArea).load_text("Reviewed the defensive check on main.")
        await pilot.click("#case-form-save")
        await pilot.pause()
        assert app.screen is board
        assert "Historical verification" in _detail(board)
        assert "Current main has not been checked here." in _detail(board)
        assert store.get_case(item.id).verdicts[-1].sha == "a" * 40


@pytest.mark.asyncio
async def test_new_hypothesis_and_memory_preview_never_share_implicitly(store):
    app = CaseTestApp()
    async with app.run_test(size=(80, 24)) as pilot:
        board = CaseScreen(store, memory_callback=lambda case: f"Case {case.id}")
        await app.push_screen(board)
        await pilot.pause()
        await pilot.click("#case-new")
        await pilot.pause()
        app.screen.query_one("#case-form-select", Select).value = "hypothesis"
        app.screen.query_one("#case-form-title", Input).value = "A tentative idea"
        await pilot.click("#case-form-save")
        await pilot.pause()
        assert app.screen is board
        case = board.visible_cases[0]
        assert case.kind == "hypothesis"
        await pilot.click("#case-memory")
        await _until(pilot, lambda: app.screen is not board)
        assert "Nothing is shared automatically" in str(app.screen.query_one(".case-form-help", Static).content)
        assert app.clipboard_requests == []
        await pilot.press("escape")
        await _until(pilot, lambda: app.screen is board)
        assert app.clipboard_requests == []
        # Button ignores a click while its press effect (-active) is still showing.
        await _until(pilot, lambda: not board.query_one("#case-memory").has_class("-active"))
        await pilot.click("#case-memory")
        await _until(pilot, lambda: app.screen is not board)
        await pilot.click("#case-memory-copy")
        await _until(pilot, lambda: bool(app.clipboard_requests))
        assert app.clipboard_requests == [(f"Case {case.id}", "case-memory")]
        assert app.screen is board


@pytest.mark.asyncio
async def test_existing_case_accepts_manual_evidence_fix_and_open_callback(store):
    item = store.add_case(kind="regression", title="Compact screen")
    opened = []
    app = CaseTestApp()
    async with app.run_test(size=(80, 24)) as pilot:
        board = CaseScreen(store, open_source_callback=lambda path, line: opened.append((path, line)))
        await app.push_screen(board)
        await pilot.pause()

        await pilot.click("#case-add-record")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        form = app.screen
        form.query_one(TextArea).load_text("Normal 80x24 layout check")
        form.query_one("#case-form-path", Input).value = "src/screen.py"
        form.query_one("#case-form-line", Input).value = "8"
        await pilot.click("#case-form-save")
        await pilot.pause()
        assert "src/screen.py:8" in _detail(board)
        assert opened == []

        await pilot.click("#case-add-record")
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        form = app.screen
        form.query_one(TextArea).load_text("Use bounded preview")
        form.query_one("#case-form-pr", Input).value = "https://example.com/org/repo/pull/154"
        await pilot.click("#case-form-save")
        await pilot.pause()
        assert "PR linked" in _detail(board)
        assert store.get_case(item.id).fixes[0].text == "Use bounded preview"

        await pilot.click("#case-add-record")
        await pilot.pause()
        await pilot.press("down", "down", "down", "enter")
        await pilot.pause()
        assert opened == []
        await pilot.press("enter")
        await pilot.pause()
        assert opened == [("src/screen.py", 8)]
        assert app.screen is board
