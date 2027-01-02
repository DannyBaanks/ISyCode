import asyncio, json
import core.browser_gate as gate
from core.runtime.base import ExecutionResult
PNG=b"\x89PNG\r\n\x1a\n"+b"x"*100
class Host:
    def state(self,c): return {"active_tab":"t1","stopped":False,"tabs":[{"id":"t1","url":"https://example.test/x","title":"X","generation":1,"takeover":False}]}
    def has_grant(self,c,t,o): return True
    async def screenshot(self,c,t): return {"png":PNG,"width":800,"height":600,"masked":0,"url":"https://example.test/x","title":"X"}
class Svc:
    def __init__(self,ws): self.browser_host=Host(); self.conversation="c"; self.workspace=ws
    def _deny(self,code,msg,**k): return ExecutionResult(False,stderr=msg,error_code=code)
async def approve(p): return True
def test_capture_goes_flowsight_not_raw_provider(tmp_path,monkeypatch):
    seen={}
    async def fake(ws,*,path="",**kw):
        seen["path"]=path; seen["exists"]=__import__("pathlib").Path(path).is_file()
        return ExecutionResult(True,stdout="FLOWSIGHT OCR Daybreak Findings")
    monkeypatch.setattr(gate,"see_image_with_flowsight",fake,raising=False)
    r=asyncio.run(gate.execute_browser(Svc(tmp_path),"isycode_browser_screenshot",{},"x",approve))
    assert r.success and not getattr(r,"images",None), r
    assert "FLOWSIGHT OCR" in r.stdout and seen["exists"]
    assert not list(tmp_path.rglob("*.png"))
    receipt=(tmp_path/".isycode-ide"/"browser-receipts.jsonl").read_text()
    assert "base64" not in receipt and "flowsight" in receipt.lower()
def test_capture_flowsight_unavailable_no_raw_fallback(tmp_path,monkeypatch):
    async def fake(ws,*,path="",**kw): return ExecutionResult(False,stderr="FLOWSIGHT_UNAVAILABLE: no",error_code="FLOWSIGHT_UNAVAILABLE")
    monkeypatch.setattr(gate,"see_image_with_flowsight",fake,raising=False)
    r=asyncio.run(gate.execute_browser(Svc(tmp_path),"isycode_browser_screenshot",{},"x",approve))
    assert not getattr(r,"images",None)
    assert "FLOWSIGHT_UNAVAILABLE" in (r.stdout+r.stderr)

def test_vision_rejection_is_not_transient():
    from core.agent.providers.base import ProviderConfig
    from core.agent.providers.failures import http_failure, retry_wait
    cfg=ProviderConfig("Adaption","openai-compatible","qwen4-35b-a3b","https://api.prod.adaptionlabs.ai/api/v1")
    exc=http_failure(cfg,400,{},b'{"error":{"message":"image_url not supported by this model"}}')
    assert exc.kind=="vision" and retry_wait(exc,0) is None

def test_retry_degrades_ephemeral_image_once(tmp_path):
    import json as _json
    from core.agent.providers.base import CompletionResponse, ProviderConfig, ProviderEvent
    from core.agent.providers.failures import http_failure
    from tests.test_swarm2_core import _collect,_make_agent,_SequenceProvider
    cfg=ProviderConfig("Adaption","openai","qwen4-35b-a3b","https://api.prod.adaptionlabs.ai/api/v1")
    class Script(_SequenceProvider):
        def __init__(self): super().__init__([]); self.config=cfg; self.n=0
        async def stream_completion(self,messages,tools=None):
            self.seen_messages.append(_json.loads(_json.dumps(messages))); self.n+=1
            if self.n==1: raise http_failure(cfg,503,{},b"")
            yield ProviderEvent("text","listo")
            yield ProviderEvent("completed",response=CompletionResponse("listo",None,"stop"))
    img={"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,AAAA"}}]}
    provider=Script(); agent=_make_agent(tmp_path,provider,history=[img])
    assert asyncio.run(_collect(agent.run("mira")))=="listo"
    assert provider.n==2
    assert "base64,AAAA" in _json.dumps(provider.seen_messages[0])
    assert "base64,AAAA" not in _json.dumps(provider.seen_messages[1])
