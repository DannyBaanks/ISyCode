import asyncio
import pytest
from core.mincmd import root_schemas, translate
from ui.tool_presentation import classify_tool, compact_tool_summary, present_tool

def test_prefixes_and_one_line_summary():
    assert classify_tool('bash', {'command': 'x && y'}) == ('EXECUTE', '[>_]')
    assert classify_tool('bash', {'command': 'tools/isywatch/bash2 --stream "x && y"'}) == ('EXECUTE', '[>_2]')
    assert classify_tool('read', {})[0] == 'READ'
    assert classify_tool('edit', {}) == ('DIFF', '[|=~]')
    assert classify_tool('isycode_mcp_chain', {}) == ('CHAIN', '[o-o]')
    cards=[('bash',{'command':'true'}),('read',{}),('glob',{}),('edit',{}),('write',{}),('isycode_mcp_chain',{})]
    assert compact_tool_summary(cards) == '1 [>_] EXECUTE · 2 [O-] READ · 1 [|=+] WRITE · 1 [|=~] DIFF · 1 [o-o] CHAIN'
    assert present_tool('edit', {'path':'a.py'})['title'].startswith('[|=~] DIFF ·')

def test_bash2_mandatory_and_chain_surface():
    real,args=translate('ejecutar',{'accion':'bash2','args':{'command':'test -f a && cat a'}})
    assert real=='bash' and 'bash2' in args['command'] and '--stream' in args['command']
    with pytest.raises(ValueError, match='BASH2_REQUIRED'):
        translate('ejecutar',{'accion':'bash','args':{'command':'true'}})
    real,args=translate('isymcp',{'accion':'cadena','args':{'steps':[{'id':'a','server':'isymcp','tool':'process_top','arguments':{}}],'select':{'x':{'$ref':'a.found'}}}})
    assert real=='isycode_mcp_chain' and args['steps'][0]['id']=='a'
    schemas=root_schemas({'bash','isycode_mcp_chain','isycode_mcp_execute'})
    text=str(schemas)
    assert 'bash2' in text and 'cadena' in text and "'bash'" not in text.split('ejecutar')[1].split('isymcp')[0]

def test_chain_validation_fail_closed(tmp_path):
    from core.isycode_tools import execute_isycode_readonly_tool
    from core.proposals import ProposalError
    for bad in ({'steps':[]},{'steps':[{'id':'a'}]}):
        result=asyncio.run(execute_isycode_readonly_tool(tmp_path,'isycode_mcp_chain',bad))
        assert not result.success and 'INVALID_ARGUMENTS' in (result.stderr+result.error_code)

def test_filter_write_only(qapp=None):
    QApplication=pytest.importorskip('PySide6.QtWidgets').QApplication
    app=QApplication.instance() or QApplication([])
    from ui.panels.chat import StreamingAssistantBubble
    bubble=StreamingAssistantBubble(); bubble.show()
    bubble.add_tool_card('bash',{'command':'true && true'})
    bubble.add_tool_card('read',{'path':'a.py'})
    write=bubble.add_tool_card('edit',{'path':'a.py','old':'a','new':'b'})
    assert bubble.tools_box.isHidden()  # compact one line by default
    assert bubble.tool_filter_buttons['DIFF'].text() == '1 [|=~] DIFF'
    bubble.tool_filter_buttons['DIFF'].click()
    assert [c.kind for c in bubble._tool_cards if c.isVisible()] == ['DIFF']
    assert write.expand_button.text() == 'Ver diff ▸'
    bubble.tool_filter_buttons['DIFF'].click()
    assert bubble.tools_box.isHidden()

def test_retry_resends_same_conversation_no_fork_no_duplicate():
    from types import SimpleNamespace
    from ui.main_window import MainWindow
    sent=[]; systems=[]
    class Combo:
        def __init__(self): self.current=None
        def findData(self,x): return 0 if x=='SPUR' else -1
        def setCurrentIndex(self,i): self.current='SPUR'
        def findText(self,x): return 0
        def addItem(self,*a): pass
        def setCurrentText(self,x): self.current=x
    fake=SimpleNamespace(
        _session_id='same-session',
        _running_worker=lambda *a: None,
        chat=SimpleNamespace(message_records=lambda:[{'role':'user','content':'hazlo'},{'role':'assistant','content':'fallo'}],add_system_message=systems.append),
        controller=SimpleNamespace(working_dir='/tmp',conversations=SimpleNamespace(list=lambda:[{'id':'same-session','provider':'SPUR','model':'spur-glm-5-3'}])),
        provider_combo=Combo(),model_combo=Combo(),
        _fork_conversation=lambda *a: (_ for _ in ()).throw(AssertionError('retry must not fork')),
        _resume_session=lambda *a,**k: (_ for _ in ()).throw(AssertionError('retry must not switch conversation')),
        _start_agent=lambda prompt,resent=False: sent.append((prompt,resent)),
    )
    MainWindow._retry_from_message(fake,1)
    assert sent==[('hazlo',True)]
    assert fake._session_id=='same-session'
    assert fake.provider_combo.current=='SPUR' and fake.model_combo.current=='spur-glm-5-3'
    assert systems==[]

def test_chain_ref_normalization(monkeypatch,tmp_path):
    import core.isymcp_hub_client as hub
    seen={}
    class Client:
        async def execute_chain(self,steps,select=None):
            seen['steps']=steps;seen['select']=select;return {'ok':True,'text':'{"steps":2}'}
    monkeypatch.setattr(hub,'ISyMCPHubClient',Client)
    from core.isycode_tools import execute_isycode_readonly_tool
    steps=[{'id':'a','server':'isymcp','tool':'process_top','arguments':{}},{'id':'b','server':'isymcp','tool':'process_get','arguments':{'pid':'$ref:a.processes.0.identity.pid'}}]
    result=asyncio.run(execute_isycode_readonly_tool(tmp_path,'isycode_mcp_chain',{'steps':steps,'select':{'found':'b.found'}}))
    assert result.success
    assert seen['steps'][1]['arguments']['pid']=={'$ref':'a.processes.0.identity.pid'}
    assert seen['select']=={'found':{'$ref':'b.found'}}
