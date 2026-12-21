"""Focused Sello shortcuts do not intercept the composer or bypass copy ownership."""
import asyncio
import pytest
from isycode.tui import TUIApp
from isycode.tui_widgets import CommandOutputCard
from test_daily_tui import configure

@pytest.mark.parametrize('size', [(80, 24), (120, 40)])
def test_focused_sello_enter_and_copy_keep_composer_typing(tmp_path, monkeypatch, size):
    configure(tmp_path, monkeypatch)
    copies = []
    async def scenario():
        app = TUIApp()
        async def copy(text, source):
            copies.append((text, source))
        app._request_clipboard_copy = copy
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            card = CommandOutputCard('ziggrep -n foo .', argv=('ziggrep','-n','foo','.'))
            await app.query_one('ChatArea').mount(card)
            card.finish('Completed', output='  a.py:2:foo\n\tbar  \n')
            card.focus()
            await pilot.press('enter')
            assert card.expanded
            await pilot.press('enter')
            assert not card.expanded
            card._body.focus()
            await pilot.press('c')
            await pilot.pause()
            assert copies == [('  a.py:2:foo\n\tbar  \n', 'content_box')]
            composer = app.query_one('#prompt-input')
            composer.focus()
            await pilot.press('c', 'space')
            assert composer.text.endswith('c ')
            assert not card.expanded
            assert len(copies) == 1
    asyncio.run(scenario())

def test_sello_copy_declined_permission_never_reaches_clipboard(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    prompts, writes = [], []
    async def scenario():
        app = TUIApp()
        async def decline(screen):
            prompts.append(type(screen).__name__)
            return False
        app._await_screen = decline
        app._copy_through_owner = lambda *args: writes.append(args)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            card = CommandOutputCard('ziggrep foo .', argv=('ziggrep','foo','.'))
            await app.query_one('ChatArea').mount(card)
            card.finish('Completed', output='retained output')
            card.focus()
            await pilot.press('c')
            # The copy worker resolves workspace state (filesystem I/O) before
            # asking; on Windows that I/O can outlast pilot.pause()'s CPU-idle
            # heuristic, so wait for the worker to report instead of on one pause.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 10
            while not prompts and loop.time() < deadline:
                await pilot.pause()
            assert prompts == ['ConfirmScreen']
            assert writes == []
    asyncio.run(scenario())
