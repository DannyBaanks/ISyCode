"""Terminal geometry and exact answers, using the shipped stylesheets."""
import pytest
from textual.app import App
from textual.geometry import Region
from textual.widgets import Button

from isycode.agent_questions import MAX_CHOICE_CHARS, validate_question
from isycode.folder_screens import AddWorkspaceFolderScreen, AutomaticEditsWarningScreen
from isycode.provider_auth_screens import SubscriptionLoginScreen
from isycode.rtk_tui import RTKRawOutputScreen
from isycode.tui import TUIApp
from isycode.tui_screens_approval import DeleteSessionScreen, ReviewConsentScreen
from isycode.tui_screens_gus import GusProviderPickerScreen
from isycode.tui_screens_harness import HarnessComposeScreen, HarnessRepairConfirmScreen
from isycode.tui_screens_sessions import AgentQuestionScreen, SessionSearchScreen
from isycode.work_list import SessionMessageScreen


class Host(App):
    VERTICAL_BREAKPOINTS = TUIApp.VERTICAL_BREAKPOINTS
    CSS_PATH = TUIApp.CSS_PATH


def test_answers_keep_the_distinguishing_suffix():
    prefix = "Compare the local files with the saved originals before continuing the next batch, then "
    choices = [prefix + "pause", prefix + "continue"]
    assert validate_question({"question": "Which?", "choices": choices})["choices"] == choices
    with pytest.raises(ValueError, match="at most"):
        validate_question({"question": "Which?", "choices": ["x" * (MAX_CHOICE_CHARS + 1)]})


@pytest.mark.asyncio
async def test_answers_reflow_as_literal_text_and_keep_keyboard_selection(monkeypatch):
    monkeypatch.setattr("isycode.tui_screens_sessions.ascii_only", lambda: False)
    choice = "[test] " + "比较文件 " * 18 + "revisión manual"
    screen = AgentQuestionScreen("How should we proceed?", ["Cancel the batch", choice, "Resume"])
    results = []
    async with Host().run_test(size=(152, 40)) as pilot:
        await pilot.app.push_screen(screen, results.append)
        await pilot.pause()
        card = screen.query_one("#agent-question-card")
        assert card.region.height < 25
        assert card.max_scroll_y == 0
        await pilot.press("down")
        selected = screen.query_one("#ask-choice-1", Button)
        assert selected.has_focus
        for width, height in [(80, 24), (140, 40)]:
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            rows = selected.render_lines(Region(0, 0, selected.size.width, selected.size.height))
            assert rows[0].text.strip() == "┌" + " " * (selected.size.width - 2) + "┐"
            assert rows[-1].text.strip() == "└" + " " * (selected.size.width - 2) + "┘"
            rendered = "".join(row.text for row in rows[1:-1])
            assert "› 02" in rendered
            assert "".join(choice.split()) in "".join(rendered.split())
            assert card.region.contains_region(screen.query_one("#ask-cancel").region)
            assert selected.has_focus
        assert results == []
        await pilot.press("up", "down", "enter")
        await pilot.pause()
        assert results == [{"status": "answered", "choice": choice}]


@pytest.mark.asyncio
async def test_short_terminal_scrolls_long_choices_while_cancel_stays_visible(monkeypatch):
    monkeypatch.setattr("isycode.tui_screens_sessions.ascii_only", lambda: True)
    choices = [f"Option {n} " + ("details " * 20) + "end" for n in range(4)]
    screen = AgentQuestionScreen("Continue?", choices)
    results = []
    async with Host().run_test(size=(60, 18)) as pilot:
        await pilot.app.push_screen(screen, results.append)
        await pilot.press("up")
        await pilot.pause(0.35)
        last = screen.query_one("#ask-choice-3")
        assert last.has_focus
        assert screen.query_one("#ask-body").region.contains_region(last.region)
        assert screen.region.contains_region(screen.query_one("#ask-cancel").region)
        rows = last.render_lines(Region(0, 0, last.size.width, last.size.height))
        assert rows[0].text.startswith("+") and rows[-1].text.endswith("+")
        assert "> 04" in rows[1].text and "end" in rows[-2].text
        await pilot.press("escape")
        await pilot.pause()
        assert results == [{"status": "cancelled"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(80, 24), (100, 30), (152, 40), (180, 56)])
async def test_cards_fit_content_and_keep_controls_inside(size, tmp_path):
    long_text = "sample line\n" * 100
    async with Host().run_test(size=size) as pilot:
        for screen in (
            AgentQuestionScreen("Continue?", ["Yes", "No"]),
            AgentQuestionScreen("Name?", []),
            AddWorkspaceFolderScreen(tmp_path, tmp_path / "project"),
            AutomaticEditsWarningScreen(tmp_path),
            SessionMessageScreen("Ready"),
            SessionSearchScreen([]),
            SubscriptionLoginScreen({"provider": "chatgpt", "method": "browser"}),
            GusProviderPickerScreen([{"label": "Local", "key": "local"}]),
            HarnessComposeScreen("Draft"),
            HarnessRepairConfirmScreen([], "Nothing to repair"),
            RTKRawOutputScreen("a" * 64, "ok"),
            DeleteSessionScreen("Sample"),
            ReviewConsentScreen("Draft"),
            SessionMessageScreen(long_text),
            HarnessComposeScreen(long_text),
            RTKRawOutputScreen("b" * 64, long_text),
            ReviewConsentScreen(long_text),
        ):
            await pilot.app.push_screen(screen)
            await pilot.pause()
            card = screen.children[0]
            assert screen.region.contains_region(card.region), (screen, card.region)
            assert card.max_scroll_y == 0, (screen, card.region, card.max_scroll_y)
            for button in screen.query(Button):
                if button.display:
                    assert card.region.contains_region(button.region), (screen, card.region, button.region)
            if size[1] == 40:
                assert card.region.height < 34, (screen, card.region)
            await pilot.press("escape")
            await pilot.pause()
            assert pilot.app.screen is not screen


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(80, 24), (188, 40)])
async def test_question_minimizes_over_scrollable_chat_and_restores_answer(size, tmp_path, monkeypatch):
    from textual.events import MouseScrollUp
    from isycode.tui_widgets import ChatArea, SelectableText
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    results = []
    async with app.run_test(size=size) as pilot:
        await app.wait_for_ready()
        app._mount_user_turn("Review")
        chat = app.query_one(ChatArea)
        await chat.mount(SelectableText("\n".join(f"Row {n}" for n in range(80)), classes="assistant-turn"))
        chat.resume_tail()
        await pilot.pause()
        screen = AgentQuestionScreen("Is the description accurate?", ["Yes", "No"])
        await app.push_screen(screen, results.append)
        await pilot.press("down")
        assert screen.query_one("#ask-choice-1").has_focus
        await pilot.click("#ask-minimize")
        await pilot.pause()
        assert not screen.query_one("#agent-question-card").display
        assert screen.query_one("#ask-resume").has_focus
        assert screen.styles.background.a == 0
        bottom = chat.scroll_y
        await pilot.press("pageup")
        assert chat.scroll_y < bottom
        previous = chat.scroll_y
        screen.post_message(MouseScrollUp(screen, 5, 5, 0, -1, 0, False, False, False))
        await pilot.pause()
        assert chat.scroll_y < previous
        await pilot.press("pagedown", "down")
        assert chat.scroll_y == bottom
        await pilot.click("#ask-resume")
        await pilot.pause()
        assert screen.query_one("#ask-choice-1").has_focus
        assert results == []
        await pilot.press("enter")
        assert results == [{"status": "answered", "choice": "No"}]

        screen = AgentQuestionScreen("What should I change?", [])
        await app.push_screen(screen, results.append)
        await pilot.pause()
        field = screen.query_one("#ask-text")
        field.value = "draft"
        await pilot.press("f3")
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert screen.query_one("#ask-resume").has_focus
        await pilot.press("escape")
        assert field.has_focus and field.value == "draft"
        assert len(results) == 1
        await pilot.press("f3", "f3", "enter")
        assert results[-1] == {"status": "answered", "text": "draft"}
