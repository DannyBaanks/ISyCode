"""Flow command availability survives the Antigravity MCP naming boundary."""
import asyncio
import json
import os
from pathlib import Path
import sys
import pytest
from isycode.tui import TUIApp
from isycode.workspace_authority import WorkspaceAuthority
from isycode.antigravity_connector import AntigravityConnector, _GUIDANCE
from isycode.platform_storage import storage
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
            storage.ensure_directory(home)
            conn = AntigravityConnector(sys.executable, home)
            servers = conn._build_schema_mcp(seen[0])
            definitions = json.loads(Path(servers[0]['args'][-1]).read_text(encoding='utf-8'))
            assert any(t['name']=='shell_exec' for t in definitions)
            assert not any(t['name']=='workspace_run' for t in definitions)
            conn._cleanup_ephemeral_artifacts()
    asyncio.run(scenario())


def test_connector_explains_canonical_function_aliases_without_granting_missing_tools():
    assert 'workspace_run' in _GUIDANCE
    assert 'mcp_isycode_shell_exec' in _GUIDANCE
    assert 'when declared' in _GUIDANCE
    assert 'not built-in Antigravity utilities' in _GUIDANCE
    assert 'Never invoke' in _GUIDANCE  # the built-in execution ban remains


@pytest.mark.skipif(os.name == 'nt', reason='fake ACP executable uses a POSIX shebang')
def test_antigravity_command_alias_returns_to_isycode_for_execution(tmp_path, monkeypatch):
    from test_antigravity_connector import _make_fake_agy
    from isycode.command_runner import command_tool
    monkeypatch.setenv('ISYCODE_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg-state'))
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


def test_command_alias_collision_fails_closed(tmp_path):
    from isycode.command_runner import command_tool
    from isycode.antigravity_connector import AntigravityConnectorError
    home=tmp_path/'home'
    storage.ensure_directory(home)
    conn=AntigravityConnector(sys.executable,home)
    collision={'type':'function','function':{'name':'shell_exec','description':'Other tool',
        'parameters':{'type':'object','properties':{}}}}
    with pytest.raises(AntigravityConnectorError,match='alias is ambiguous'):
        conn._build_schema_mcp([command_tool('flow'),collision])


def test_compact_metadata_preserves_constraints_refs_and_literal_defaults():
    from copy import deepcopy
    from isycode.antigravity_connector import _compact_schema_descriptions
    literal={'description':'literal data ' * 80}
    schema={'type':'object','description':'Long tool hint. ' * 50,
        'required':['argv'], 'additionalProperties':False,
        'properties':{'argv':{'type':'array','items':{'type':'string','description':'Hint ' * 100},
            'minItems':1,'description':'Explain arguments. ' * 50},
            'options':{'$ref':'#/$defs/options','default':literal,'enum':[literal]}},
        '$defs':{'options':{'type':'object','description':'Schema hint. ' * 60}}}
    original=deepcopy(schema)
    compact=_compact_schema_descriptions(schema)
    assert schema==original
    assert len(compact['description'])<=120
    assert len(compact['properties']['argv']['items']['description'])<=120
    assert compact['properties']['options']==schema['properties']['options']
    def constraints(value):
        if isinstance(value,dict):
            return {k:constraints(v) for k,v in value.items() if k!='description'}
        return [constraints(v) for v in value] if isinstance(value,list) else value
    assert constraints(compact)==constraints(schema)


def test_large_catalog_keeps_every_function_and_bounds_only_hints(tmp_path):
    from isycode.command_runner import command_tool
    home=tmp_path/'home'
    storage.ensure_directory(home)
    conn=AntigravityConnector(sys.executable,home)
    tools=[command_tool('flow')]+[{'type':'function','function':{
        'name':f'mcp__probe__read_{i}', 'description':'Long description. ' * 100,
        'parameters':{'type':'object','properties':{'path':{'type':'string',
            'description':'Long parameter hint. ' * 100}},'required':['path']}}}
        for i in range(112)]
    try:
        servers=conn._build_schema_mcp(tools)
        definitions=json.loads(Path(servers[0]['args'][-1]).read_text(encoding='utf-8'))
        assert len(definitions)==113 and len(conn._mcp_names)==113
        assert definitions[0]['name']=='shell_exec'
        assert conn._mcp_names['shell_exec']=='workspace_run'
        assert all(len(t['description'])<=240 for t in definitions)
        assert definitions[-1]['inputSchema']['required']==['path']
        assert len(definitions[-1]['inputSchema']['properties']['path']['description'])<=120
    finally:
        conn._cleanup_ephemeral_artifacts()
