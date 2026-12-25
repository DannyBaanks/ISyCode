import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.provider_service import PRESETS, ProviderService

def test_utim_preset():
    preset = next(p for p in PRESETS if p.id == "utim")
    assert preset.endpoint == "https://api.utim.dev/v1"
    assert preset.homepage == "https://utim.dev/"

class _Broker:
    def get(self, name): return "clave-de-prueba"
class _Registry:
    secret_broker = _Broker()

def test_utim_account_parses_plan_and_quota(monkeypatch):
    import core.provider_service as ps
    class Resp:
        def __init__(self, data): self._data, self.status_code = data, 200
        def json(self): return self._data
    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, url, headers):
            assert headers["X-API-Key"] == "clave-de-prueba"
            return Resp({"plan_display_name": "Free", "is_subscribed": False} if url.endswith("user-plan") else {"percent_remaining": 99.0, "free_model_requests_remaining": 240, "free_model_requests_limit": 250})
    monkeypatch.setattr(ps.httpx, "AsyncClient", Client)
    result = asyncio.run(ProviderService(_Registry()).utim_account())
    assert result == {"state": "ok", "plan": "Free", "is_subscribed": False, "percent_remaining": 99.0, "free_requests_remaining": 240, "free_requests_limit": 250}
