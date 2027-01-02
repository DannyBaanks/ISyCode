import asyncio, os, sys
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.provider_service import PRESETS, ProviderService

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope='session')
def qapp():
    from ui import theme
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app)
    return app

def test_utim_preset():
    preset = next(p for p in PRESETS if p.id == "utim")
    assert preset.endpoint == "https://api.utim.dev/v1"
    assert preset.homepage == "https://utim.dev/"

class _Broker:
    def get(self, name): return "clave-de-prueba"
class _Registry:
    secret_broker = _Broker()
    def active_key(self, name): return self.secret_broker.get(name)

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


def test_utim_account_lives_in_subscriptions_reusing_the_connection(qapp):
    from ui.panels.subscriptions import SubscriptionPanel, UTIM_KIND

    class Broker:
        def __init__(self): self.keys = {"UTIM": "clave-guardada"}
        def has_key(self, name): return name in self.keys
        def remove(self, name): return bool(self.keys.pop(name, None))

    class Service:
        async def utim_account(self, name):
            assert name == "UTIM"  # the existing connection, not a second one
            return {"state": "ok", "plan": "Free", "percent_remaining": 99.0,
                    "free_requests_remaining": 240, "free_requests_limit": 250}

    class Controller:
        secret_broker = Broker()
        provider_service = Service()
        def providers(self):
            return {"UTIM": {"provider": "openai-compatible",
                             "endpoint": "https://api.utim.dev/v1",
                             "model": "utim/deepseek-v4.1-flash-1214-free"}}
        def add_provider(self, name, kind, model, **kw):
            self.saved = (name, kind, model, kw)
            if kw.get("api_key"):
                self.secret_broker.keys[name] = kw["api_key"]
            return "keyring"

    controller = Controller()
    panel = SubscriptionPanel(controller)
    panel.show()
    panel.kind.setCurrentIndex(panel.kind.findData(UTIM_KIND))
    qapp.processEvents()
    assert panel.name.text() == "UTIM"
    assert panel.model.currentText() == "utim/deepseek-v4.1-flash-1214-free"
    assert panel.key.isVisible() and not panel.executable.isVisible()
    assert "no ofrece inicio de sesión para apps de terceros" in panel.intro.text()
    assert "ya guardada" in panel.key.placeholderText()
    # Comprobar sesión reads plan/quota of the same connection.
    panel._ready({"state": "ok", "plan": "Free", "percent_remaining": 99.0,
                  "free_requests_remaining": 240, "free_requests_limit": 250})
    assert "plan Free" in panel.status.text() and "240/250" in panel.status.text()
    # Saving without typing a key keeps the stored one, same profile.
    panel._save()
    name, kind, model, kw = controller.saved
    assert (name, kind) == ("UTIM", "openai-compatible")
    assert kw["endpoint"] == "https://api.utim.dev/v1" and kw["api_key"] is None
    assert controller.secret_broker.keys == {"UTIM": "clave-guardada"}
    panel.close()
