"""The product command path opens one local inbox with two scopes."""

import pytest

from isycode.case_screen import CaseScreen
from isycode.tui import PromptArea, TUIApp
from test_daily_tui import configure


@pytest.mark.asyncio
async def test_slash_commands_open_cases_and_security_view(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready()
        prompt = app.query_one(PromptArea)
        for command, kind in (("/audit", "security"), ("/cases", None)):
            prompt.load_text(command)
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause()
                if isinstance(app.screen, CaseScreen):
                    break
            assert isinstance(app.screen, CaseScreen)
            assert app.screen.kind == kind
            assert not app.screen.store.path.exists()  # Opening is read-only.
            assert app._loop_task is None  # No model or tool turn.
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, CaseScreen)
            assert app.focused is prompt
    assert not list((tmp_path / "state" / "cases").glob("*/cases.sqlite3"))
    assert not (root / "cases.sqlite3").exists()


@pytest.mark.asyncio
async def test_case_source_preview_uses_existing_workspace_reader(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    # A real ancestor .isyroot must not redirect this fixture's file preview.
    (root / ".isyroot").touch()
    opened = []

    async def preview(_, path, *, location=None):
        opened.append((path, location.line if location else None))
        return True

    monkeypatch.setattr(TUIApp, "_open_sidebar_document", preview)
    app = TUIApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready()
        from isycode.tui_app_menu import _audit_cmd

        await _audit_cmd(app, "")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, CaseScreen)
        callback = screen.open_source_callback
        await pilot.press("escape")
        callback("../outside.py", 5)
        callback("other:stream", 5)
        await pilot.pause()
        assert opened == []
        callback("src/component.py", 17)
        for _ in range(10):
            await pilot.pause()
            if opened:
                break
        assert opened == [(str(root / "src" / "component.py"), 17)]
