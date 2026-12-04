"""Flow command availability survives the Antigravity MCP naming boundary."""
import asyncio
import json
from pathlib import Path
import pytest
from isycode.tui import TUIApp
from isycode.workspace_authority import WorkspaceAuthority
from isycode.antigravity_connector import AntigravityConnector, _GUIDANCE
from test_daily_tui import configure


@pytest.mark.parametrize('revoked', [False, True])
def test_flow_catalogue_keeps_commands_unless_explicitly_revoked(tmp_path, monkeypatch, revoked):
    root = configure(tmp_path, monkeypatch)
    authority = WorkspaceAuthority(root)
    authority.set_mode('flow')
    if revoked:
        authority.set_grant('workspace.command.run', enabled=False)
    seen = []
    async def complete(provider, messages, **kwargs):
        seen.append(kwargs.get('tools') or [])
        return {'text':'Catalogue checked.', 'tool_calls':[]}
    async def no_mcps(self):
        pass
    monkeypatch.setattr('isycode.tui.provider_complete', complete)
    monkeypatch.setattr(TUIApp, '_ensure_flow_local_mcps', no_mcps)
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await app.wait_for_ready()
            await app._run_chat('Check declared tools only; do not execute anything.')
        assert seen
        names = {t['function']['name'] for t in seen[0]}
        assert ('workspace_run' in names) is not revoked
        assert 'workspace_grep' in names
        if not revoked:
            home = tmp_path/'connector-home'
            home.mkdir(mode=0o700)
            conn = AntigravityConnector('/usr/bin/false', home)
            servers = conn._build_schema_mcp(seen[0])
            definitions = json.loads(Path(servers[0]['args'][-1]).read_text())
            assert any(t['name']=='workspace_run' for t in definitions)
            conn._cleanup_ephemeral_artifacts()
    asyncio.run(scenario())


def test_connector_explains_canonical_function_aliases_without_granting_missing_tools():
    assert 'workspace_run' in _GUIDANCE
    assert 'mcp_isycode_workspace_run' in _GUIDANCE
    assert 'when declared' in _GUIDANCE
    assert 'not built-in Antigravity utilities' in _GUIDANCE
    assert 'Never invoke' in _GUIDANCE  # the built-in execution ban remains


def test_antigravity_command_alias_returns_to_isycode_for_execution(tmp_path):
    from test_antigravity_connector import _make_fake_agy
    from isycode.command_runner import command_tool
    fake = _make_fake_agy(tmp_path, 'isycode_command')
    async def scenario():
        async with AntigravityConnector(str(fake), tmp_path/'managed-home', timeout_s=10) as conn:
            result = await conn.complete('gemini-4-neon-high',
                [{'role':'user','content':'Request workspace_run; do not use a built-in command.'}],
                tools=[command_tool('flow')])
            call = result['tool_calls'][0]['function']
            assert call['name'] == 'workspace_run'
            assert json.loads(call['arguments']) == {
                'argv':['ziggrep','-n','MotionClock','src/isycode/tui_widgets.py']}
            assert conn._closed  # capture and hand off; ACP does not execute the command
    asyncio.run(scenario())
