import asyncio
import pytest
from textual.widgets import Static
from isycode.tui import SidePanel, TUIApp, QuietScrollBar, QuietVerticalScroll, plain_text
from test_daily_tui import configure


@pytest.mark.parametrize('size', [(80, 24), (100, 30), (120, 40), (140, 40)])
def test_status_flanks_idea_box_and_animation_stops(tmp_path, monkeypatch, size):
    configure(tmp_path, monkeypatch)
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            activity = app.query_one('#activity-status', Static)
            usage = app.query_one('#usage-status', Static)
            idea = app.query_one('#idea-box', Static)
            prompt = app.query_one('#prompt-input')
            if idea.display:
                assert activity.region.right <= idea.region.x
                assert idea.region.right <= usage.region.x
            else:
                # Small terminal (finding 7): the panel is collapsed, and the
                # status columns share one row instead of flanking it.
                assert not activity.region.overlaps(usage.region)
                assert activity.region.height == 1
            assert not activity.region.overlaps(prompt.region)
            assert not usage.region.overlaps(prompt.region)
            assert 'cost' not in plain_text(usage)
            assert 'req' not in plain_text(usage)
            gate = asyncio.Event()
            app._start_operation(gate.wait(), 'Chat working')
            app._animate_activity()
            first = plain_text(activity)
            app._animate_activity()
            assert plain_text(activity) != first
            gate.set()
            await pilot.pause()
            assert 'Chat ready' in plain_text(activity)
            asleep = plain_text(activity)
            app._animate_activity()
            assert plain_text(activity) == asleep
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            from rich.cells import cell_len
            assert all(cell_len(row) <= activity.content_size.width
                       for row in plain_text(activity).splitlines())
            app._animate_activity()
            assert 'Chat ready' in plain_text(activity)
            app._set_activity('Draft kept')
            kept = plain_text(activity)
            assert 'Draft kept' in kept and 'z' in kept
            app._set_activity('Interrupted')
            stopped = plain_text(activity)
            assert stopped.splitlines()[-1].lstrip().startswith('Interrupted')
            assert 'transcript' not in stopped
            if activity.content_size.width >= 15:
                assert 'z' in stopped
            bar = app.query_one('#chat').vertical_scrollbar
            assert isinstance(bar, QuietScrollBar)
            bar._direction = 1
            bar._settle()
            assert bar._direction == 0
    asyncio.run(scenario())


def test_friendly_model_stays_visible_and_startup_does_not_repeat_path(tmp_path, monkeypatch):
    check_model = TUIApp._check_model
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test-not-real")
    monkeypatch.setenv("ISYCODE_PROVIDER", "nvidia")
    monkeypatch.setenv("ISYCODE_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(180, 40)) as pilot:
            await pilot.pause()
            app._paint_idea_box()
            label = "Nemotron 3 Ultra 550b a55b / Default · NVIDIA NIM"
            assert "Idea box · " + label in plain_text(app.query_one('#idea-box'))
            assert str(app._workspace_root) not in app._idle_board_text().plain
            await check_model(app)
            assert label in app._model_line
            monkeypatch.setenv("ISYCODE_MODEL", "z-ai/glm-5.3")
            app._paint_idea_box()
            assert "GLM 5.3 / Default · NVIDIA NIM" in plain_text(app.query_one('#idea-box'))
    asyncio.run(scenario())


def test_scroll_thumb_tracks_position_and_remains_after_settle(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            # The idle board fits its chat, so the bar needs real history to appear.
            await app.query_one('#chat').mount(Static('line\n' * 80, id='chat-grow-probe'))
            bar = app.query_one('#chat').vertical_scrollbar
            for _ in range(100):
                await pilot.pause(.05)
                if bar.size.height >= 3:
                    break
            assert bar.size.height >= 3
            bar.window_virtual_size = 1000
            bar.window_size = 20
            bar.position = 0
            top = bar.render().plain.splitlines()
            bar.position = 980
            bottom = bar.render().plain.splitlines()
            assert top.index('━━━') < bottom.index('━━━')
            assert top[0] == ' ▲ ' and bottom[-1] == ' ▼ '
            bar._settle()
            assert bar.render().plain.splitlines() == bottom
    asyncio.run(scenario())


def test_overview_rail_shows_the_chat_scrollbar_only_when_it_grows(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 60)) as pilot:
            await pilot.pause()
            if not app.query_one(SidePanel).display:
                app.action_toggle_sidebar()
                await pilot.pause()
            overview = app.query_one('#overview-view')
            assert isinstance(overview, QuietVerticalScroll)
            assert overview.styles.scrollbar_size_vertical == 3
            assert overview.show_vertical_scrollbar == (
                overview.virtual_size.height > overview.size.height)
            probe = Static('line\n' * 80, id='rail-grow-probe')
            await overview.mount(probe)
            await pilot.pause()
            assert overview.virtual_size.height > overview.size.height
            assert overview.show_vertical_scrollbar
            bar = overview.vertical_scrollbar
            assert isinstance(bar, QuietScrollBar)
            assert bar.display

            async def bar_lines():
                for _ in range(50):
                    rendered = bar.render().plain.splitlines()
                    if rendered:
                        return rendered
                    await pilot.pause(0.02)
                return bar.render().plain.splitlines()

            lines = await bar_lines()
            assert lines[0] == ' ▲ ' and lines[-1] == ' ▼ '
            top = lines.index('━━━')
            overview.scroll_end(animate=False)
            # Textual scrolls after a later refresh, so on a busy machine one pause can still see the bar at the top.
            moved = await bar_lines()
            for _ in range(100):
                if overview.scroll_offset.y and moved.index('━━━') > top:
                    break
                await pilot.pause(0.02)
                moved = await bar_lines()
            assert moved.index('━━━') > top
            assert moved[0] == ' ▲ ' and moved[-1] == ' ▼ '
            await probe.remove()
            await pilot.pause()
            assert overview.show_vertical_scrollbar == (
                overview.virtual_size.height > overview.size.height)
            assert isinstance(app.query_one('#chat').vertical_scrollbar, QuietScrollBar)

    asyncio.run(scenario())


def test_active_composer_refits_without_displacing_the_transcript(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(144, 38)) as pilot:
            await app.wait_for_ready()
            app._mount_user_turn("Check the first batch")
            app._idea_box = "Long note " * 18
            app._begin_lane_operation("Comparing labels", kind="tool")
            app._tasks_collapsed = True
            app._show_agent_tasks([{"title": "Read", "status": "completed"},
                                   {"title": "Compare " * 20, "status": "in_progress"}])
            app._throughput.begin(app._effective_lane_model(), 100)
            app._throughput.observe("content", "text" * 30, 0.5)
            app._refresh_usage()
            for width, height in [(144, 38), (100, 30), (80, 24), (144, 38)]:
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                usage = app.query_one("#usage-status")
                tasks = app.query_one("#agent-tasks")
                assert app.query_one("#chat").region.height >= 10
                assert usage.region.bottom <= app.query_one("#prompt-input").region.y
                assert tasks.content_size.height == 1 and "Ctrl+T" in plain_text(tasks)
                assert app.query_one(".user-turn").content_size.height == 1
                if height >= 30:
                    idea = app.query_one("#idea-box")
                    assert usage.region.bottom == idea.region.bottom
                    assert "Comparing labels" in plain_text(idea)
                    assert "gpt" in plain_text(idea).lower()
                else:
                    assert usage.region.height == 1
    asyncio.run(scenario())
