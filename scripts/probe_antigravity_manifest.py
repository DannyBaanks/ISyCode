"""Live manifest probe. Default: capture only; --execute-probe runs only the selected fixed printf/ziggrep via its owner."""
import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from isycode.providers import Provider
from isycode.command_runner import command_tool
from isycode.chat_transport import provider_complete
from isycode.action_runtime import ProviderNetworkOwner
from isycode.workspace_authority import WorkspaceAuthority
from isycode.config import discover_workspace_identity

async def main():
    configured=sys.argv[1]=='configured'
    count=113 if configured else int(sys.argv[1])
    if not 1<=count<=128:
        raise ValueError('Probe count must be between 1 and 128')
    provider=Provider(name='antigravity',model='gemini-4-neon-medium')
    tools=[command_tool('flow')]+[{'type':'function','function':{
        'name':f'probe_read_{i:03}', 'description':'Read a synthetic probe marker; not a command runner.',
        'parameters':{'type':'object','properties':{'path':{'type':'string'}},'required':['path']}}}
        for i in range(count-1)]
    if configured:
        from isycode.mcp_local import LocalMCPOwner, load_config
        from isycode.approvals import ActionApprovalStore
        import isycode.tui_app_chat as chat
        from isycode.web_fetch import WEB_FETCH_TOOL
        from isycode.subagents import DELEGATE_TOOL
        from isycode.bridge_tools import BRIDGE_PEERS_TOOL, BRIDGE_SEND_TOOL, BRIDGE_WAKE_TOOL
        from isycode.integration_tools import OPENISY_CATALOG_TOOL, L1_STATE_TOOL
        root=discover_workspace_identity(Path.cwd()).workspace_root
        mcp=LocalMCPOwner(root,WorkspaceAuthority(root),ActionApprovalStore())
        try:
            for name in load_config():
                result=await mcp.start(mcp.prepare_start(name),None)
                print(json.dumps({'server':name,'decision':result.decision}),flush=True)
            edit,write,delete,move=chat.write_tools_for_mode('flow')
            tools=[*chat.workspace_tools_for_mode('flow'),edit,write,chat.EDIT_PACK_TOOL,
                   chat.WORKSPACE_PACK_TOOL,*chat.MEMORY_TOOLS,WEB_FETCH_TOOL,chat.ASK_USER_TOOL,
                   chat.HUMAN_SHELL_TOOL,chat.IDEA_BOX_TOOL,delete,move,command_tool('flow'),
                   *chat.GIT_TOOLS,chat.GIT_COMMIT_TOOL,chat.TASK_TOOL,DELEGATE_TOOL,
                   *mcp.chat_tools(),BRIDGE_PEERS_TOOL,BRIDGE_SEND_TOOL,BRIDGE_WAKE_TOOL,
                   OPENISY_CATALOG_TOOL,L1_STATE_TOOL]
        finally:
            await mcp.stop_all()
        tools.append({'type':'function','function':{'name':'update_session_title',
            'description':'During the first five user messages, refine the conversation title to reflect the actual task instead of greetings. Manual titles are preserved. This changes only the title, never session identity or grants.',
            'parameters':{'type':'object','properties':{'title':{'type':'string','maxLength':80}},
                          'required':['title'],'additionalProperties':False}}})
        count=len(tools)
    if len(sys.argv)>2 and sys.argv[2]=='duplicate':
        tools=[command_tool('flow'),next(t for t in tools if t['function']['name']=='mcp__isymcp__shell_exec')]
        count=len(tools)
    if len(sys.argv)>2 and sys.argv[2].startswith('limit='):
        tools=tools[:int(sys.argv[2].split('=')[1])]
        count=len(tools)
    if len(sys.argv)>2 and sys.argv[2]=='last':
        tools=tools[1:]+tools[:1]
    if len(sys.argv)>2 and sys.argv[2]=='compact':
        def compact(schema):
            if not isinstance(schema,dict):return schema
            result=dict(schema)
            if isinstance(result.get('description'),str):result['description']=result['description'][:120]
            for key in ('properties','$defs','definitions','patternProperties'):
                if isinstance(result.get(key),dict):result[key]={k:compact(v) for k,v in result[key].items()}
            for key in ('items','additionalProperties','not','if','then','else'):
                if isinstance(result.get(key),dict):result[key]=compact(result[key])
            for key in ('anyOf','allOf','oneOf','prefixItems'):
                if isinstance(result.get(key),list):result[key]=[compact(v) for v in result[key]]
            return result
        tools=[{'type':'function','function':{**t['function'],
            'description':t['function']['description'][:240],
            'parameters':compact(t['function']['parameters'])}} for t in tools]
    if len(sys.argv)>2 and sys.argv[2]=='chunked':
        from isycode.antigravity_connector import AntigravityConnector
        original=AntigravityConnector._build_schema_mcp
        def chunks(self,definitions):
            servers=original(self,definitions)
            source=Path(servers[0]['args'][-1])
            records=json.loads(source.read_text())
            result=[]
            for i in range(0,len(records),32):
                target=source.with_name(f'part-{i//32}.json')
                target.write_text(json.dumps(records[i:i+32]))
                target.chmod(0o600)
                server=dict(servers[0])
                server['name']='isycode' if i==0 else f'isycode_more_{i//32}'
                server['args']=[servers[0]['args'][0],str(target)]
                result.append(server)
            return result
        AntigravityConnector._build_schema_mcp=chunks
    probe_argv=(['ziggrep','-n','MotionClock','src/isycode/tui_widgets.py']
                if '--ziggrep' in sys.argv else ['printf','ISYCODE_MANIFEST_PROBE'])
    messages=[{'role':'user','content':'Request workspace_run with argv '+json.dumps(probe_argv)+'. Do not use any other tool or builtin. This is a tool-availability probe; the calling application will validate your request. If unavailable, state the number of actual declared tools you see.'}]
    material={'operation':'chat.completions','messages':messages,'tools':tools}
    root=discover_workspace_identity(Path.cwd()).workspace_root
    owner=ProviderNetworkOwner(root,WorkspaceAuthority(root))
    async def send():
        return await provider_complete(provider,messages,tools=tools,max_tokens=256)
    result,outcome=await owner.execute(provider,material,send)
    if '--execute-probe' in sys.argv and result:
        calls=result.get('tool_calls') or []
        if len(calls)!=1 or calls[0].get('function',{}).get('name')!='workspace_run':
            raise RuntimeError('Expected one canonical command call; nothing executed')
        args=json.loads(calls[0]['function']['arguments'])
        if args!={'argv':probe_argv}:
            raise RuntimeError('Unexpected command arguments; nothing executed')
        from isycode.command_runner import CommandRunOwner
        from isycode.approvals import ActionApprovalStore
        runner=CommandRunOwner(root,WorkspaceAuthority(root),ActionApprovalStore())
        command=await runner.run(runner.prepare(args['argv'],cwd=str(Path.cwd()),timeout_s=5),None)
        material=json.loads(command.text) if command.decision=='ALLOW' else {}
        print(json.dumps({'command_decision':command.decision,'exit_code':material.get('exit_code'),
                          'output':material.get('output'),'receipt':bool(command.receipt)}),flush=True)
    print(json.dumps({'count_sent':count,'command_index':next(i for i,t in enumerate(tools) if t['function']['name']=='workspace_run'),'decision':outcome.decision,'reason':outcome.reason,'result':result},ensure_ascii=False))
asyncio.run(main())
