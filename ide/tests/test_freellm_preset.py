"""FreeLLMAPI chain preset: local router, status probe, routed-link note."""
import asyncio, json, os, sys
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from core.provider_service import PRESETS, ProviderService
_REAL_CLIENT = httpx.AsyncClient


def test_freellm_preset_is_local_chain():
    preset = next(p for p in PRESETS if p.id == "freellmapi")
    assert preset.endpoint == "http://127.0.0.1:3001/v1"
    assert preset.protocol == "openai-compatible"
    assert preset.category == "Local"


class _Broker:
    def __init__(self, key="clave-local"): self.key = key
    def get(self, name): return self.key
class _Registry:
    def __init__(self, key="clave-local"): self.secret_broker = _Broker(key)
    def active_key(self, name): return self.secret_broker.get(name)


def _client(monkeypatch, handler):
    import core.provider_service as ps
    transport = httpx.MockTransport(handler)
    real = _REAL_CLIENT
    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))


def test_freellm_status_ok_counts_models(monkeypatch):
    def handle(request):
        assert request.headers["authorization"] == "Bearer clave-local"
        return httpx.Response(200, json={"data": [{"id": "auto"}, {"id": "fusion"}, {"id": "x"}]})
    _client(monkeypatch, handle)
    result = asyncio.run(ProviderService(_Registry()).freellm_status())
    assert result == {"state": "ok", "models": 3, "auto": True}
    assert "clave-local" not in str(result)


def test_freellm_status_auth_and_network(monkeypatch):
    _client(monkeypatch, lambda r: httpx.Response(401, json={}))
    assert asyncio.run(ProviderService(_Registry()).freellm_status())["state"] == "auth_error"
    def boom(request): raise httpx.ConnectError("down", request=request)
    _client(monkeypatch, boom)
    result = asyncio.run(ProviderService(_Registry()).freellm_status())
    assert result["state"] == "network_error" and "3001" in result["message"]
    assert asyncio.run(ProviderService(_Registry(key=None)).freellm_status())["state"] == "credentials_required"


def test_routed_via_header_names_the_chain_link():
    from core.agent.providers.base import ProviderConfig
    from core.agent.providers.openai import OpenAIProvider
    class Creds:
        def get(self, name): return "fixture-key"
        def clear(self): pass
        def inject_into_headers(self, name, headers):
            return {**headers, 'Authorization': 'Bearer fixture-key'}
    async def run():
        provider = OpenAIProvider(ProviderConfig("FreeLLMAPI", "openai-compatible", "auto", "http://127.0.0.1:3001/v1"), Creds())
        await provider.client.aclose()
        frames = [{"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}]
        def handle(request):
            return httpx.Response(200, headers={"X-Routed-Via": "electronhub/gpt-5.6-luna"},
                                  text="\n\n".join("data: " + json.dumps(f) for f in frames) + "\n\ndata: [DONE]")
        provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            events = [e async for e in provider.stream_completion([{"role": "user", "content": "hi"}])]
        finally:
            await provider.close()
        notes = [e.note for e in events if e.kind == "activity" and e.note]
        assert notes == ["Respondió electronhub/gpt-5.6-luna vía la cadena"]
        assert [e.text for e in events if e.kind == "text"] == ["ok"]
    asyncio.run(run())
