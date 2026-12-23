from isycode.tui import plain_text
import asyncio
import html
import json
import os
import re
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual.widgets import Button, Collapsible as TextualCollapsible, Static

from isycode.tui import ChatArea, SidePanel, TUIApp, ConfirmScreen
from isycode.tui_widgets import RailHeader
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure
from isycode.terminal_art import QUADRANT_GLYPHS


def _art_cells(line):
    """Cells of the landscape picture in one painted line."""
    return sum(char in QUADRANT_GLYPHS for char in line)


async def _wait_for_header_to_fit(pilot, header):
    deadline = asyncio.get_running_loop().time() + 10.0
    while True:
        if header.content_size.width and cell_len(plain_text(header)) <= header.content_size.width:
            return
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise AssertionError("rail header did not fit after sidebar layout")
        header.paint()
        await pilot.pause(min(0.05, remaining))


def test_narrow_sidebar_files_tab_is_visible_and_clickable(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        startup = app._startup_workspace

        async def no_startup():
            return None

        app._startup_workspace = no_startup
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app._startup_workspace = startup
            assert not app.query_one(SidePanel).display
            app.action_toggle_sidebar()
            await pilot.pause()
            files = app.query_one('#show-files', Button)
            tabs = app.query_one('#rail-tabs')
            assert tabs.region.contains_region(files.region)
            await pilot.resize_terminal(90, 26)
            await pilot.pause()
            assert app.query_one(SidePanel).display
            await pilot.click('#show-files')
            await pilot.pause()
            assert app.query_one('#files-view').display
            assert not app.query_one('#overview-view').display

    with capsys.disabled():
        asyncio.run(scenario())


def test_long_workspace_header_keeps_status_and_path_end(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    project = root / ('workspace-' + 'x' * 90) / '日本語-project'
    project.mkdir(parents=True)
    monkeypatch.chdir(project)

    async def scenario():
        app = TUIApp()
        startup = app._startup_workspace

        async def no_startup():
            return None

        app._startup_workspace = no_startup
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app._startup_workspace = startup
            if isinstance(app.screen, ConfirmScreen):
                await pilot.press("escape")
                await pilot.pause()
            # No header row on top: the mode is a chip by Settings and the
            # wordmark and folder head the rail, keeping the path's end.
            assert not app.query('#banner')
            mode = str(app.query_one('#mode-button').label)
            assert 'Classic' in mode or 'Security' in mode
            app.action_toggle_sidebar()
            await pilot.pause()
            header = app.query_one(RailHeader)
            await _wait_for_header_to_fit(pilot, header)
            text = plain_text(header)
            assert text.startswith(':3_ ISYCODE') and text.endswith('-project')

    with capsys.disabled():
        asyncio.run(scenario())


def test_settings_groups_integrations_and_returns_without_actions(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app._open_settings_menu()
            entry = next(e for e in app._menu_entries if e['kind'] == 'integrations_open')
            assert not any(e['kind'] == 'bridge_settings' for e in app._menu_entries)
            app._select_menu_entry(entry)
            assert any(e['kind'] == 'bridge_settings' for e in app._menu_entries)
            assert any(e['kind'] == 'mobile_host_status' for e in app._menu_entries)
            app._select_menu_entry(next(e for e in app._menu_entries if e['kind'] == 'settings_back'))
            assert app._menu_mode == 'settings'
            assert not app._bridge_enabled

    with capsys.disabled():
        asyncio.run(scenario())


def test_owned_read_keeps_receipt_in_expandable_detail(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    (root / 'file.py').write_text('value = 1\n')

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            _, result = await app._dispatch_chat_tool({'id': 'read', 'function': {
                'name': 'workspace_read', 'arguments': json.dumps({'path': 'file.py'})}})
            await pilot.pause()
            assert 'value = 1' in result
            assert not app.query('.tool-receipt')
            leaf = next(row for row in app.query_one(ChatArea).query(TextualCollapsible)
                        if 'workspace_read' in str(row.title))
            leaf.collapsed = False
            await pilot.pause()
            assert any('rcpt_' in app._render_searchable_text(row) for row in leaf.query(Static))

    with capsys.disabled():
        asyncio.run(scenario())


def test_idle_board_landscape_is_aligned_and_provider_list_keeps_unwired_rows_quiet(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            widget = app.query_one("#idle-board")

            def board_fits():
                board_text = plain_text(widget)
                return (widget._painted_width == widget.content_size.width
                        and all(cell_len(line) <= widget.content_size.width
                                for line in board_text.splitlines()))

            for _ in range(100):
                if board_fits():
                    break
                await pilot.pause(0.05)
            board = plain_text(widget)
            assert "LSPs" in board and "MCPs" in board and "Skills" in board
            assert any(_art_cells(line) for line in board.splitlines())
            assert "╱" not in board
            assert "|##|" not in board
            assert not list(app.query("#open-idle-art"))
            assert all(cell_len(line) <= widget.content_size.width for line in board.splitlines()), (
                widget._painted_width,
                widget.content_size.width,
                [(cell_len(line), line[:70]) for line in board.splitlines()
                 if cell_len(line) > widget.content_size.width],
            )
            await pilot.resize_terminal(80, 24)
            for _ in range(100):
                if board_fits():
                    break
                await pilot.pause(0.05)
            narrow = plain_text(widget)
            assert any(_art_cells(line) for line in narrow.splitlines()) or "ISYCODE" in narrow
            assert "LSPs" in narrow
            assert "╱" not in narrow
            assert all(cell_len(line) <= widget.content_size.width for line in narrow.splitlines())
            app._open_provider_menu()
            assert app._menu_title == "Select provider"
            assert any(entry["kind"] == "section" and entry["label"] == "Popular"
                       for entry in app._menu_entries)
            assert any(entry["kind"] == "provider" and "xAI Grok" in entry["label"]
                       for entry in app._menu_entries)
            unwired = next(entry for entry in app._menu_entries
                           if entry["kind"] == "provider_unwired" and entry["value"] == "GitHub Copilot")
            before_provider = os.environ.get("ISYCODE_PROVIDER")
            app._select_menu_entry(unwired)
            assert app._menu_mode == "providers"
            assert os.environ.get("ISYCODE_PROVIDER") == before_provider
            chat = "\n".join(plain_text(widget) for widget in app.query_one(ChatArea).query(Static))
            assert "no transport" not in chat.casefold()
            assert "GitHub Copilot" not in chat
            assert app._activity_message == "No transport"
            detail = plain_text(app.query_one("#action-detail"))
            assert "GitHub Copilot" in detail
            assert "no transport" in detail.casefold()

    with capsys.disabled():
        asyncio.run(scenario())


def test_blocked_menu_choices_stay_out_of_the_chat(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()

            def chat_text():
                return "\n".join(plain_text(widget) for widget in app.query_one(ChatArea).query(Static))

            before = chat_text()
            app._select_menu_entry({
                "kind": "info",
                "label": "rust-analyzer · Installed Unavailable",
                "value": "",
                "detail": "Detected executable only; no safe LSP execution adapter is connected for this server.",
            })
            assert chat_text() == before
            assert app._activity_message == "Nothing ran"
            assert "Detected executable only" in plain_text(app.query_one("#action-detail"))
            app._select_menu_entry({
                "kind": "authority_toggle",
                "label": "Read workspace files",
                "value": "workspace_read",
                "enabled": True,
            })
            assert chat_text() == before
            assert app._activity_message == "Included in Classic"
            assert "Switch this workspace to Security" in plain_text(app.query_one("#action-detail"))

    with capsys.disabled():
        asyncio.run(scenario())


def test_image_failure_retries_the_question_as_text(tmp_path, monkeypatch, capsys):
    from isycode.image_attachments import record_image_result
    from isycode.streaming import StreamError
    configure(tmp_path, monkeypatch)
    png = __import__("base64").b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")
    calls = []

    async def complete(provider, messages, **kwargs):
        user = next(item for item in messages if item.get("role") == "user")
        calls.append(user["content"])
        if isinstance(user["content"], list):
            raise StreamError("provider closed an incomplete completion stream")
        return {"text": "The question, as text.", "tool_calls": [],
                "usage": {"completion_tokens": 3}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            label = app._image_attachments.capture("image/png", png)
            await app._run_chat(f"{label} puedes ver la imagen?")
            chat = "\n".join(plain_text(widget) for widget in app.query_one(ChatArea).query(Static))
            answer = app._history[-1]["content"]
        assert len(calls) == 2
        assert isinstance(calls[0], list)
        assert any(isinstance(part, dict) and part.get("type") == "image_url" for part in calls[0])
        assert any(
            isinstance(part, dict) and part.get("type") == "text"
            and "[LOCAL IMAGE PATHS & FLOWSIGHT]" in str(part.get("text") or "")
            and "path=" in str(part.get("text") or "")
            for part in calls[0]
        )
        assert isinstance(calls[1], str) and "image_url" not in calls[1] and "path=" in calls[1]
        assert answer == "The question, as text."
        assert "Picture not accepted" not in chat
        assert "stream failed before an answer" not in chat

    with capsys.disabled():
        asyncio.run(scenario())

    calls.clear()
    record_image_result("openai", "gpt-6-luna", False)

    async def blind():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            label = app._image_attachments.capture("image/png", png)
            await app._run_chat(f"{label} puedes ver la imagen?")
            chat = "\n".join(plain_text(widget) for widget in app.query_one(ChatArea).query(Static))
            answer = app._history[-1]["content"]
        assert len(calls) == 1
        assert isinstance(calls[0], str) and "image_url" not in calls[0] and "path=" in calls[0]
        assert answer == "The question, as text."
        assert "Picture not sent" not in chat

    with capsys.disabled():
        asyncio.run(blind())


def test_startup_splash_remains_in_chat_and_scrolls_away(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            board = app.query_one("#idle-board")
            assert app._idle_mounted()
            # The board fills the idle chat, so how far the first turn
            # overflows depends on how many startup notices sit beside it.
            # A turn taller than one notice line keeps this about following
            # the tail on every host, not about the notices' length.
            app._mount_user_turn("hola\n" + "\n".join(f"línea {n}" for n in range(1, 7)))
            await pilot.pause()
            assert app.query_one("#idle-board") is board
            assert board.has_class("startup-archived")
            assert not app._idle_mounted()
            chat = app.query_one(ChatArea)
            # The archived board is repainted and measured after the mount;
            # Windows CI can observe the frame before follow_tail scrolls it.
            for _ in range(100):
                await pilot.pause(0.05)
                if chat.scroll_y > 0:
                    break
            assert chat.scroll_y > 0

    with capsys.disabled():
        asyncio.run(scenario())


def test_splash_archived_before_its_first_measured_frame_still_paints(tmp_path, monkeypatch, capsys):
    """A slow host (Windows CI) can run every queued paint before layout has
    measured the board, then archive it with the first turn. The archived
    board must still get its first frame, or it stays blank and never scrolls."""
    configure(tmp_path, monkeypatch)
    original = TUIApp._paint_idle

    def unmeasured_until_archived(self, archived=False):
        board = self.query_one("#idle-board")
        if not board.has_class("startup-archived"):
            return
        original(self, archived)

    monkeypatch.setattr(TUIApp, "_paint_idle", unmeasured_until_archived)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            board = app.query_one("#idle-board")
            assert board._painted_width == 0
            # Taller than one line: whether a one-line turn overflows the chat
            # depends on how many startup notices sit beside the board.
            app._mount_user_turn("hola\n" + "\n".join(f"línea {n}" for n in range(1, 7)))
            chat = app.query_one(ChatArea)
            for _ in range(100):
                await pilot.pause(0.05)
                if chat.scroll_y > 0:
                    break
            assert board._painted_width > 0
            assert chat.scroll_y > 0

    with capsys.disabled():
        asyncio.run(scenario())


def test_splash_shows_its_first_frame_before_layout_measures_it(tmp_path, monkeypatch, capsys):
    """On a slow host the first paint can run while the board still measures
    0 cells wide. It must still show the picture instead of staying blank."""
    from textual.geometry import Size
    from isycode.tui_widgets import IdleBoard
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(IdleBoard, "on_resize", lambda self, event: None)
    original = TUIApp._paint_idle

    def unmeasured(self, archived=False):
        board = self.query_one("#idle-board", IdleBoard)
        measured = IdleBoard.content_size
        IdleBoard.content_size = property(lambda widget: Size(0, 0))
        try:
            original(self, archived)
        finally:
            IdleBoard.content_size = measured
        assert board._painted_width > 0

    monkeypatch.setattr(TUIApp, "_paint_idle", unmeasured)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            board = app.query_one("#idle-board", IdleBoard)
            # The first paint is queued; a slow host may not have run it yet.
            # Nothing else can fill the board here, so waiting hides no bug.
            for _ in range(100):
                if board._painted_width:
                    break
                await pilot.pause(0.05)
            assert plain_text(board).strip(), "the splash must not stay blank"

    with capsys.disabled():
        asyncio.run(scenario())


def test_composer_help_is_visible_without_covering_input_or_navigation(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            hint = app.query_one('#composer-hint')
            prompt = app.query_one('#prompt-input')
            bar = app.query_one('#command-bar')
            assert app.screen.region.contains_region(hint.region)
            assert not hint.region.overlaps(prompt.region)
            assert not hint.region.overlaps(bar.region)
            from rich.cells import cell_len
            assert cell_len(hint.render().plain.splitlines()[0]) <= hint.content_size.width

    with capsys.disabled():
        asyncio.run(scenario())


def test_panoramic_header_fills_chat_and_leaves_composer_visible(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(200, 60)) as pilot:
            # F-01: startup keeps the app busy; wait for it before resizing.
            await app.wait_for_ready()
            await pilot.pause()
            for width, height in [(200, 60), (120, 40), (80, 24), (200, 60)]:
                await pilot.resize_terminal(width, height)
                board = app.query_one('#idle-board')
                if height <= 28:
                    composer = app.query_one('#composer')
                    chat = app.query_one(ChatArea)
                    # The resize and the app's post-layout repaint are separate
                    # refreshes on some Textual/platform combinations. Assert
                    # only after the current layout settles: either the compact
                    # board, or (since the startup notice is one short line) a
                    # whole picture that still leaves nothing to scroll.
                    def settled():
                        lines = plain_text(board).splitlines()
                        compact = len(lines) <= 2 and "ISYCODE" in plain_text(board)
                        whole = (any(_art_cells(line) for line in lines)
                                 and chat.max_scroll_y == 0)
                        return composer.region.bottom <= height and (compact or whole)
                    for _ in range(100):
                        await pilot.pause(0.05)
                        if settled():
                            break
                    assert settled()
                    continue
                # Resize dispatch and the app's post-layout repaint are separate
                # refreshes on some Textual/platform combinations. Assert only
                # after the current layout has a matching panorama.
                lines = []
                for _ in range(100):
                    await pilot.pause(0.05)
                    lines = [line for line in plain_text(board).splitlines() if _art_cells(line)]
                    if lines and all(_art_cells(line) == board.content_size.width for line in lines):
                        break
                assert lines
                assert all(_art_cells(line) == board.content_size.width for line in lines)
                assert len(lines) <= 36
                if height == 60:
                    assert len(lines) == 36
                composer = app.query_one('#composer')
                chat = app.query_one(ChatArea)
                board_lines = plain_text(board).splitlines()
                assert composer.region.bottom <= height
                assert board.region.y + len(lines) <= composer.region.y
                assert board.region.y + len(board_lines) - 1 < composer.region.y
                lsp = next(index for index, line in enumerate(board_lines) if 'LSPs' in line)
                assert chat.region.y <= board.region.y + lsp < chat.region.bottom
            screenshot = tmp_path / 'isycode-header-tui.svg'
            app.save_screenshot(str(screenshot))
            assert screenshot.is_file()

    with capsys.disabled():
        asyncio.run(scenario())


def test_windows_terminal_size_watchdog_repaints_idle_board(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr('isycode.tui._IS_WINDOWS', True)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            monkeypatch.setattr('isycode.tui._terminal_grid_size', lambda: (100, 30))
            app._sync_terminal_size()
            board = app.query_one('#idle-board')
            lines = []
            for _ in range(100):
                await pilot.pause(0.05)
                lines = [line for line in plain_text(board).splitlines() if _art_cells(line)]
                fits = all(_art_cells(line) == board.content_size.width for line in lines)
                if app.size.width == 100 and app.size.height == 30 and lines and fits:
                    break
            assert (app.size.width, app.size.height) == (100, 30)
            assert board._painted_width == board.content_size.width
            assert lines and all(_art_cells(line) == board.content_size.width for line in lines)
            assert len(lines) <= 36

    with capsys.disabled():
        asyncio.run(scenario())


def test_external_stylesheet_is_packaged_and_applied(tmp_path, monkeypatch):
    from isycode.tui import TUIApp
    assert (Path(__file__).resolve().parents[1] / "src" / "isycode" / "isycode.tcss").is_file()

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            sources = {str(path) for path in app.stylesheet.source}
            assert any("isycode.tcss" in path for path in sources)
            prompt = app.query_one("#prompt-input")
            assert prompt.styles.background.hex == "#000000"

    asyncio.run(scenario())


@pytest.mark.parametrize("locale", ["en", "es", "zh"])
def test_files_rail_actions_show_whole_labels_at_80x24(tmp_path, monkeypatch, capsys, locale):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(locale=locale)

    async def scenario():
        app = TUIApp()
        startup = app._startup_workspace

        async def no_startup():
            return None

        app._startup_workspace = no_startup
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app._startup_workspace = startup
            app.action_toggle_sidebar()
            await pilot.press("f6")
            await pilot.pause()
            panel = app.query_one(SidePanel).region
            # What the terminal shows, after layout, padding and clipping.
            screen = html.unescape("".join(re.findall(r">([^<]*)<", app.export_screenshot())))
            screen = screen.replace("\xa0", " ")
            for row in ("#file-controls", "#file-actions"):
                buttons = list(app.query_one(row).query(Button))
                for button in buttons:
                    label = str(button.label)
                    assert label in screen, (locale, label)
                    assert panel.contains_region(button.region), (locale, label)
                for left, right in zip(buttons, buttons[1:]):
                    assert left.region.right < right.region.x, (locale, str(left.label))

    with capsys.disabled():
        asyncio.run(scenario())


def test_landscape_follows_the_chat_and_leaves_when_it_cannot_be_read(tmp_path, monkeypatch, capsys):
    """Every window either shows a whole, unscrolled picture or none at all."""
    configure(tmp_path, monkeypatch)
    from isycode.startup_art import MIN_SCENE_COLUMNS, MIN_SCENE_ROWS

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            board = app.query_one('#idle-board')
            chat = app.query_one(ChatArea)
            shown = {}
            for width, height in [(160, 45), (100, 30), (60, 36), (200, 24), (60, 24),
                                  (50, 40), (40, 12), (160, 45)]:
                await pilot.resize_terminal(width, height)
                lines = art = []
                for _ in range(100):
                    await pilot.pause(0.05)
                    lines = plain_text(board).splitlines()
                    art = [line for line in lines if _art_cells(line)]
                    if (app.size.width == width and board._painted_width == board.content_size.width
                            and board._painted_rows == app._landscape_row_budget()
                            and all(cell_len(line) <= board.content_size.width for line in lines)):
                        break
                assert all(cell_len(line) <= board.content_size.width for line in lines), (width, height)
                assert app.query_one('#composer').region.bottom <= height
                shown[(width, height)] = len(art)
                if art:
                    assert len(art) >= MIN_SCENE_ROWS and _art_cells(art[0]) >= MIN_SCENE_COLUMNS
                    assert len({_art_cells(line) for line in art}) == 1
                    # The picture and its status lines fit: nothing to scroll at startup.
                    assert chat.max_scroll_y == 0, (width, height)
                else:
                    assert len(lines) <= 2 and "ISYCODE" in lines[0]
            assert shown[(160, 45)] and shown[(100, 30)] and shown[(60, 36)]
            # 200x24 shows the whole picture since the Idea panel yields its
            # rows on small terminals (finding 7). With the single short startup
            # notice, mid-size windows may fit it too; a 40x12 window never does.
            assert shown[(200, 24)]
            assert not shown[(40, 12)]

    with capsys.disabled():
        asyncio.run(scenario())


def test_archived_landscape_refits_a_narrower_window_instead_of_folding(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 44)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            board = app.query_one('#idle-board')
            app._mount_user_turn("hola")
            await pilot.pause()
            assert board.has_class("startup-archived")
            rows = len([line for line in plain_text(board).splitlines() if _art_cells(line)])
            assert rows
            for width, expect_art in [(70, True), (48, False), (140, True)]:
                await pilot.resize_terminal(width, 30 if width < 140 else 44)
                lines = []
                for _ in range(100):
                    await pilot.pause(0.05)
                    lines = plain_text(board).splitlines()
                    if (app.size.width == width and board._painted_width == board.content_size.width
                            and all(cell_len(line) <= board.content_size.width for line in lines)):
                        break
                assert all(cell_len(line) <= board.content_size.width for line in lines), width
                art = [line for line in lines if _art_cells(line)]
                assert bool(art) == expect_art, width
                if art:
                    assert len(art) <= rows
                    assert all(_art_cells(line) == board.content_size.width for line in art)

    with capsys.disabled():
        asyncio.run(scenario())


def test_ascii_only_display_drops_the_block_picture_and_the_braille_cat(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    from isycode.tui_theme import set_ascii_only

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            board = app.query_one('#idle-board')
            status = app.query_one('#activity-status')
            assert any(_art_cells(line) for line in plain_text(board).splitlines())
            app._menu_ascii_toggle({})
            await pilot.pause()
            assert plain_text(board).isascii() or "·" in plain_text(board)
            assert not any(_art_cells(line) for line in plain_text(board).splitlines())
            assert plain_text(status).isascii()
            app._menu_ascii_toggle({})
            await pilot.pause()
            assert any(_art_cells(line) for line in plain_text(board).splitlines())

    try:
        with capsys.disabled():
            asyncio.run(scenario())
    finally:
        set_ascii_only(False)


def test_window_growing_back_from_a_tiny_size_keeps_the_app_alive(tmp_path, monkeypatch, capsys):
    """The prompt passed through zero width for a frame and Textual could not wrap its placeholder."""
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            for width, height in [(40, 12), (160, 45), (20, 8), (120, 40)]:
                await pilot.resize_terminal(width, height)
                for _ in range(6):
                    await pilot.pause(0.05)
                assert app.query_one('#prompt-input').content_size.width > 0
            assert app.is_running

    with capsys.disabled():
        asyncio.run(scenario())
