"""ISyMCP transport envelopes are presentation data, never executable identity."""
import json
import pytest
import isycode.tool_presentation as tp
from isycode.tool_presentation.render import render_collapsed, render_expanded


def shell(**changes):
    data = dict(ok=True, command='ziggrep -n MotionClock src/isycode/tui_widgets.py',
                cwd='/workspace/project', requested_cwd='/workspace/project',
                effective_cwd='/workspace/project', executed=True, exit_code=0,
                stdout='534: class MotionClock:\n585: clock = MotionClock(app)\n',
                stderr='', duration_ms=15, timed_out=False)
    return dict(data, **changes)


def present(payload, failed=False, truncated=False):
    found = tp.identify_call('mcp__isymcp__shell_exec', {})
    raw = json.dumps(dict(server='isymcp', tool='shell_exec', is_error=failed,
                          truncated=truncated, text=json.dumps(payload)))
    return tp.present_call(found, raw)


def test_shell_envelope_is_readable_without_changing_its_mcp_identity():
    p = present(shell())
    expanded = render_expanded(p, ascii_only=False).plain
    collapsed = render_collapsed(p, ascii_only=False).plain
    assert p.identification.identity.key == 'mcp'
    assert p.exit_code == 0 and p.outcome == 'ok'
    assert 'exit code 0' in collapsed and '15 ms' in collapsed
    assert 'ziggrep -n MotionClock' in collapsed
    assert '534: class MotionClock:' in expanded
    assert '585: clock = MotionClock(app)' in expanded
    assert 'stdout' not in expanded and 'requested_cwd' not in expanded
    assert '\\n' not in expanded and '"ok"' not in expanded


@pytest.mark.parametrize('change,outer_error,outcome', [
    ({'exit_code': 2, 'ok': False, 'stderr': 'not found'}, False, 'error'),
    ({'timed_out': True, 'exit_code': None}, False, 'timed_out'),
    ({'executed': False, 'exit_code': None}, False, 'unknown'),
    ({'exit_code': None}, False, 'unknown'),
    ({}, True, 'error'),
])
def test_transport_success_never_overrides_the_command_outcome(change, outer_error, outcome):
    p = present(shell(**change), failed=outer_error)
    assert p.outcome == outcome
    if change.get('stderr'):
        assert 'not found' in render_expanded(p, ascii_only=False).plain


def test_other_json_results_are_fields_not_an_escaped_blob():
    p = present({'ok': True, 'services': [{'name': 'bridge', 'state': 'down'}],
                 'detail': 'first line\nsecond line'})
    text = render_expanded(p, ascii_only=False).plain
    assert 'bridge' in text and 'down' in text and 'second line' in text
    assert '\\n' not in text and '{"' not in text


def test_nested_standard_mcp_content_and_bounds():
    found = tp.identify_call('mcp__isymcp__shell_exec', {})
    wrapped = {'content': [{'type': 'text', 'text': json.dumps(shell(stdout='row\n' * 500))}]}
    p = tp.present_call(found, json.dumps(wrapped))
    assert p.exit_code == 0
    assert sum(len(g.lines) for g in p.groups) <= 40
    assert any(g.hidden_lines for g in p.groups)
    assert present(shell(), truncated=True).output_truncated


def test_outer_mcp_error_is_preserved_for_nested_browser_read_payload():
    found = tp.identify_call('mcp__isymcp__browser_read', {})
    payload = {'browser_read': True, 'content': 'page text', 'is_error': False}
    envelope = {'isError': True, 'content': [
        {'type': 'text', 'text': json.dumps(payload)}]}

    p = tp.present_call(found, json.dumps(envelope))

    assert p.outcome == 'error'
    assert 'page text' in render_expanded(p, ascii_only=False).plain


def test_mcp_content_items_over_parser_bound_are_reported_as_hidden_and_truncated():
    found = tp.identify_call('mcp__example__list', {})
    wrapped = {'content': [{'type': 'image'} for _ in range(201)]}
    p = tp.present_call(found, json.dumps(wrapped))
    assert p.output_truncated
    # One item exceeds the parser's 200-item bound; the remaining displayed
    # rows are also counted when the common group renderer applies its 40-row cap.
    assert p.groups[0].hidden_lines == 161
    assert p.notes


def test_output_controls_and_markup_are_inert():
    p = present(shell(stdout='\x1b]52;c;c2VjcmV0\x07\x1b[31m[bold]literal[/bold]\u202e'))
    text = render_expanded(p, ascii_only=False).plain
    assert '\x1b' not in text and '\u202e' not in text
    assert '[bold]literal[/bold]' in text

@pytest.mark.parametrize('size', [(80, 24), (120, 40)])
def test_native_mcp_card_uses_readable_views_and_retains_exact_result(tmp_path, monkeypatch, size):
    import asyncio
    from isycode.tui import TUIApp
    from isycode.tui_widgets import CommandOutputCard
    from test_daily_tui import configure
    configure(tmp_path, monkeypatch)
    payload = json.dumps(dict(server='isymcp', tool='shell_exec', is_error=False,
                              truncated=False, text=json.dumps(shell())))
    async def dispatch(self, call, lane=None):
        return call['id'], payload
    monkeypatch.setattr(TUIApp, '_dispatch_chat_tool_impl', dispatch)
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            workers = tuple(w for w in app.workers if w.group == 'workspace-startup')
            if workers:
                await app.workers.wait_for_complete(workers)
            answer = await app._dispatch_chat_tool({'id':'mcp1', 'function':{
                'name':'mcp__isymcp__shell_exec', 'arguments':'{}'}})
            await pilot.pause()
            card = app.query_one(CommandOutputCard)
            assert answer == ('mcp1', payload)  # the model's result stays byte-for-byte identical
            assert card.copy_text() == payload
            assert 'exit code 0' in card._body.selection_text
            assert '"is_error"' not in card._body.selection_text
            card.focus()
            await pilot.press('enter')
            assert card.view == 'structured'
            assert '534: class MotionClock:' in card._body.selection_text
            assert 'requested_cwd' not in card._body.selection_text
            import os
            captures = os.environ.get('SELLO_SCREENSHOT_DIR')
            if captures:
                app.save_screenshot(f'mcp-readable-{size[0]}x{size[1]}.svg', path=captures)
            await pilot.press('space')
            assert card.view == 'raw'
            assert card._body.selection_text.startswith(payload)
            restored = tp.restore_note({'name':'mcp__isymcp__shell_exec', 'arguments':'{}',
                                        'result':payload})
            assert restored.presentation.exit_code == 0
            assert restored.raw == payload
    asyncio.run(scenario())
