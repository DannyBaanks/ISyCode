"""Flow is selectable and every chat turn has its own recoverable file changes."""
import asyncio
import json

import pytest
from textual.widgets import OptionList

from isycode.localization import configure_locale as set_locale
from isycode.tui import TUIApp
from isycode.tui_screens_grants import WorkspaceModeScreen
from isycode.turn_journal import TurnJournal
from isycode.workspace_authority import WorkspaceAuthority
from test_daily_tui import configure


@pytest.mark.parametrize('locale', ['en', 'es', 'zh'])
@pytest.mark.parametrize('size', [(80, 24), (100, 30), (140, 40)])
def test_flow_can_be_selected_in_onboarding_and_settings(tmp_path, monkeypatch, capsys, locale, size):
    root = configure(tmp_path, monkeypatch)
    from isycode.user_defaults import UserDefaultsStore
    UserDefaultsStore().update(locale=locale)
    set_locale(locale)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=size) as pilot:
            await app.wait_for_ready()
            chosen = []
            app.push_screen(WorkspaceModeScreen(root), chosen.append)
            await pilot.pause()
            options = app.screen.query_one('#workspace-mode-options', OptionList)
            assert options.get_option_at_index(options.highlighted or 0).id == 'classic'
            assert options.get_option('flow')
            assert options.region.bottom <= size[1]
            import os
            capture = os.environ.get('FLOW_CAPTURE_DIR')
            if capture:
                app.save_screenshot(f'flow-onboarding-{locale}-{size[0]}x{size[1]}.svg', path=capture)
            await pilot.press('down', 'enter')
            await pilot.pause()
            assert chosen == ['flow']
            app._open_workflow_menu()
            assert {e['value'] for e in app._menu_entries if e.get('kind') == 'workspace_mode'} == {'classic', 'flow', 'security'}
            await pilot.pause()
            if capture:
                app.save_screenshot(f'flow-settings-{locale}-{size[0]}x{size[1]}.svg', path=capture)
            WorkspaceAuthority(root).set_mode('flow')
            app._update_workspace_identity_ui()
            assert 'Flow' in app._root_source_label()
            app._open_authority_menu()
            assert any('Flow' in e.get('label', '') for e in app._menu_entries)

    try:
        with capsys.disabled():
            asyncio.run(scenario())
    finally:
        set_locale('en')


def test_chat_turns_are_recorded_separately_and_undo_survives_reload(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode('flow')
    (root / 'one.txt').write_text('human before\n')
    rounds = 0
    turn_ids = []

    async def complete(provider, messages, **kwargs):
        nonlocal rounds
        active = TurnJournal.active(root)
        assert active is not None
        if rounds % 2 == 0:
            turn_ids.append(active.turn_id)
            name = 'one.txt' if rounds == 0 else 'two.txt'
            result = {'text': '', 'tool_calls': [{'id': f'write-{rounds}', 'type': 'function', 'function': {
                'name': 'workspace_write', 'arguments': json.dumps({'path': name, 'content': 'agent\n'})}}]}
        else:
            result = {'text': 'Done.', 'tool_calls': []}
        rounds += 1
        return result

    monkeypatch.setattr('isycode.tui.provider_complete', complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test() as pilot:
            await app.wait_for_ready()
            await app._run_chat('edit one')
            assert TurnJournal.active(root) is None
            assert (root / 'one.txt').read_text() == 'agent\n'
            await app._run_chat('create two')
            assert TurnJournal.active(root) is None
            assert len(set(turn_ids)) == 2
            assert (root / 'two.txt').read_text() == 'agent\n'
        # Nothing in TUI memory identifies the last turn in this new instance.
        app = TUIApp()
        async with app.run_test() as pilot:
            await app.wait_for_ready()
            await app._undo_last_change()
            assert not (root / 'two.txt').exists()
            assert (root / 'one.txt').read_text() == 'agent\n'
            await app._undo_last_change()
            assert (root / 'one.txt').read_text() == 'human before\n'

    with capsys.disabled():
        asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['storage', 'busy'])
def test_flow_journal_failure_stops_the_turn_before_provider_or_effects(tmp_path, monkeypatch, capsys, failure):
    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode('flow')
    calls = []

    async def complete(*args, **kwargs):
        calls.append(1)
        return {'text': 'must not run', 'tool_calls': []}

    def broken(*args, **kwargs):
        raise OSError('disk full')

    monkeypatch.setattr('isycode.tui.provider_complete', complete)
    active = None
    if failure == 'busy':
        active = TurnJournal.begin(root)
    else:
        monkeypatch.setattr(TurnJournal, 'begin', broken)

    async def scenario():
        app = TUIApp()
        async with app.run_test() as pilot:
            await app.wait_for_ready()
            await app._run_chat('keep this prompt')
            assert not calls
            assert app.query_one('#prompt-input').text == 'keep this prompt'
            assert TurnJournal.active(root) is active

    try:
        with capsys.disabled():
            asyncio.run(scenario())
    finally:
        if active is not None:
            active.finish()


def test_cancel_waits_for_inflight_file_write_before_closing_turn(tmp_path, monkeypatch, capsys):
    import threading
    from isycode.workspace_write import WorkspaceWriteOwner
    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode('flow')
    entered, release = threading.Event(), threading.Event()
    original = WorkspaceWriteOwner.apply

    def slow_write(owner, preview, approval):
        entered.set()
        if not release.wait(5):
            raise RuntimeError('test did not release writer')
        return original(owner, preview, approval)

    async def complete(provider, messages, **kwargs):
        return {'text': '', 'tool_calls': [{'id': 'write', 'type': 'function', 'function': {
            'name': 'workspace_write', 'arguments': json.dumps({'path': 'slow.txt', 'content': 'saved\n'})}}]}

    monkeypatch.setattr(WorkspaceWriteOwner, 'apply', slow_write)
    monkeypatch.setattr('isycode.tui.provider_complete', complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test() as pilot:
            await app.wait_for_ready()
            task = asyncio.create_task(app._run_chat('write slowly'))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                turn_id = TurnJournal.active(root).turn_id
                task.cancel()
                await asyncio.sleep(0.05)
                assert not task.done()
                assert TurnJournal.active(root) is not None
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert TurnJournal.active(root) is None
            assert TurnJournal.load(root, turn_id).changes()[0]['path'] == 'slow.txt'
            await app._undo_last_change()
            assert not (root / 'slow.txt').exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_a_typed_run_command_is_its_own_undoable_turn(tmp_path, monkeypatch, capsys):
    """/run in Flow records what the command changes, so /undo can put it back."""
    from isycode.tui_app_menu import _run_cmd
    from isycode.workspace_write import WorkspaceWriteOwner
    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode('flow')
    (root / 'notes.txt').write_text('before\n')
    seen = []

    async def scenario():
        app = TUIApp()

        async def fake_command(arguments):
            # Stands in for the sandboxed promotion: same owner path, same turn lookup.
            seen.append((arguments['argv'], TurnJournal.active(root) is not None))
            owner = WorkspaceWriteOwner(root, WorkspaceAuthority(root), app._action_approvals)
            assert owner.apply(owner.preview('notes.txt', 'after\n'), None).decision == 'ALLOW'
            return '{}'

        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            app._run_workspace_command = fake_command
            await _run_cmd(app, 'touch notes.txt')
            await pilot.pause()
            assert seen == [(['touch', 'notes.txt'], True)]
            assert TurnJournal.running(root) is None
            assert (root / 'notes.txt').read_text() == 'after\n'
            await app._undo_last_change()
            await pilot.pause()
            assert (root / 'notes.txt').read_text() == 'before\n'

    with capsys.disabled():
        asyncio.run(scenario())


def test_flow_command_tool_describes_host_computer_execution():
    from isycode.command_runner import command_tool
    text = command_tool('flow')['function']['description']
    assert 'host computer' in text and 'network' in text and 'always blocked' not in text


def test_rail_mcp_shows_configured_local_servers_even_when_gateway_not_checked(tmp_path, monkeypatch, capsys):
    import json as _json
    import sys as _sys
    from isycode.platform_storage import storage
    root = configure(tmp_path, monkeypatch)
    cfg_dir = tmp_path / "xdg-cfg" / "isycode"
    storage.ensure_directory(cfg_dir, repair=True)
    mcp_file = cfg_dir / "mcp.json"
    mcp_file.write_text(_json.dumps({"servers": {"demo": {"command": [_sys.executable, "-c", "pass"]}}}), encoding="utf-8")
    storage.protect(mcp_file)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-cfg"))

    async def scenario():
        app = TUIApp(initial_mode="flow")
        async with app.run_test(size=(110, 32)) as pilot:
            await app.wait_for_ready()
            app._refresh_local_mcp_rail()
            await pilot.pause()
            title = str(app.query_one("#rail-mcp").title)
            assert "1" in title and "MCPs" in title
            assert WorkspaceAuthority(root).mode() == "flow"

    with capsys.disabled():
        asyncio.run(scenario())


def test_opening_second_session_while_first_flow_turn_runs_sends_messages_cleanly(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode('flow')
    lane1_entered = asyncio.Event()
    lane1_release = asyncio.Event()

    async def fake_complete(provider, messages, **kwargs):
        last_user = next((m['content'] for m in reversed(messages) if m.get('role') == 'user'), '')
        if 'first session' in str(last_user):
            lane1_entered.set()
            await lane1_release.wait()
            return {'text': 'first done', 'tool_calls': []}
        kwargs.get('on_chunk', lambda *_: None)('content', 'second done')
        return {'text': 'second done', 'tool_calls': []}

    monkeypatch.setattr('isycode.tui.provider_complete', fake_complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            lane1 = app._foreground_lane()
            app._post_user_text(lane1, 'first session slow turn')
            await asyncio.wait_for(lane1_entered.wait(), 5)

            app._start_new_conversation()
            await pilot.pause()
            lane2 = app._foreground_lane()
            assert lane2 is not lane1

            await app._run_chat('Hola')
            assert any(line[0] == 'assistant' and 'second done' in line[1] for line in lane2.lines)
            assert not any('could not prepare recovery' in str(line[1]) for line in lane2.lines)

            lane1_release.set()
            await asyncio.wait_for(lane1.loop_task, 5)
            assert TurnJournal.running(root) is None

    with capsys.disabled():
        asyncio.run(scenario())


def test_flow_undo_is_scoped_to_saved_chat_after_switch_and_restart(tmp_path, monkeypatch):
    from isycode.user_defaults import UserDefaultsStore
    from isycode.tui_app_menu import _undo_cmd
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    WorkspaceAuthority(root).set_mode("flow")
    steps = iter(["a", None, "b", None])

    async def complete(provider, messages, **kwargs):
        path = next(steps)
        if path is None:
            return {"text": "Done", "tool_calls": []}
        args = json.dumps({"path": path, "content": "edited"})
        return {"text": "", "tool_calls": [{"id": path, "type": "function",
                "function": {"name": "workspace_write", "arguments": args}}]}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            await app._run_chat("create a")
            first = app._foreground_lane()
            app._start_new_conversation()
            await pilot.pause()
            await app._run_chat("create b")
            second = app._foreground_lane()
            assert first.session_id and second.session_id and first.session_id != second.session_id
            assert (root / "a").exists() and (root / "b").exists()
            app._show_lane(first)
            await pilot.pause()
            await _undo_cmd(app, "")
            assert not (root / "a").exists()
            await _undo_cmd(app, "")
            assert (root / "b").read_text() == "edited"
        reopened = TUIApp()
        async with reopened.run_test():
            await reopened.wait_for_ready()
            await reopened._resume_chat_session(second.session_id)
            await _undo_cmd(reopened, "")
            assert not (root / "b").exists()

    asyncio.run(scenario())


def test_flow_chat_prefers_direct_zigrep_when_installed(tmp_path, monkeypatch):
    import shutil

    root = configure(tmp_path, monkeypatch)
    WorkspaceAuthority(root).set_mode("flow")
    monkeypatch.delenv("ZIGGREP_RTK", raising=False)
    original = shutil.which

    def locate(name, *args, **kwargs):
        if name in ("ziggrep", "zigrep"):
            return "/bin/zigrep" if name == "zigrep" else None
        return original(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", locate)
    sent = []

    async def complete(provider, messages, **kwargs):
        sent.append((messages, kwargs["tools"]))
        return {"text": "Done", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test():
            await app.wait_for_ready()
            await app._run_chat("Find a class in src")

    asyncio.run(scenario())
    messages, tools = sent[0]
    system = " ".join(m["content"] for m in messages if m["role"] == "system")
    assert "Prefer direct zigrep via workspace_run" in system
    description = next(t["function"]["description"] for t in tools if t["function"]["name"] == "workspace_run")
    assert '"argv":["zigrep","-nH"' in description and '"cwd":"src"' in description
