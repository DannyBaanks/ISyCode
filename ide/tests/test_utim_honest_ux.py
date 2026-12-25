"""Honest UTIM connection UX: paste-and-validate, official CLI login button.

UTIM offers no sign-in for third-party apps and its terms forbid reverse
engineering the CLI, so the IDE never impersonates it: the browser button
opens utim.dev, a pasted key is validated against the official API before
anything is saved, and the CLI button only launches `utim login` intact.
"""
import asyncio, os, sys, time
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope='session')
def qapp():
    from ui import theme
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app)
    return app


class _Resp:
    def __init__(self, status): self.status_code = status


def _fake_client(monkeypatch, outcome):
    import core.provider_service as ps
    seen = {}
    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, url, headers):
            seen['url'], seen['headers'] = url, headers
            if isinstance(outcome, Exception):
                raise outcome
            return _Resp(outcome)
    monkeypatch.setattr(ps.httpx, 'AsyncClient', Client)
    return ps, seen


def test_validate_utim_key_states(monkeypatch):
    from core.provider_service import ProviderService
    service = ProviderService(object())
    ps, seen = _fake_client(monkeypatch, 200)
    assert asyncio.run(service.validate_utim_key('clave-x'))['state'] == 'ok'
    assert seen['url'] == 'https://api.utim.dev/v1/models'
    assert seen['headers']['Authorization'] == 'Bearer clave-x'
    _fake_client(monkeypatch, 401)
    result = asyncio.run(service.validate_utim_key('mala'))
    assert result['state'] == 'auth_error' and 'rechazó' in result['message']
    assert 'mala' not in result['message']
    _fake_client(monkeypatch, ps.httpx.ConnectError('sin red'))
    assert asyncio.run(service.validate_utim_key('clave-x'))['state'] == 'network_error'
    assert asyncio.run(service.validate_utim_key('  '))['state'] == 'credentials_required'


class _Broker:
    def __init__(self): self.keys = {}
    def has_key(self, name): return name in self.keys
    def remove(self, name): return bool(self.keys.pop(name, None))


class _Service:
    def __init__(self, validation): self.validation, self.validated = validation, []
    async def validate_utim_key(self, key):
        self.validated.append(key)
        return self.validation
    async def utim_account(self, name):
        return {'state': 'ok', 'plan': 'Free', 'percent_remaining': 99.0,
                'free_requests_remaining': 240, 'free_requests_limit': 250}


class _Controller:
    def __init__(self, validation):
        self.secret_broker = _Broker()
        self.provider_service = _Service(validation)
        self.saved = None
    def providers(self): return {}
    def add_provider(self, name, kind, model, **kw):
        self.saved = (name, kind, model, kw)
        if kw.get('api_key'):
            self.secret_broker.keys[name] = kw['api_key']
        return 'keyring'


def _panel(qapp, validation):
    from ui.panels.subscriptions import SubscriptionPanel, UTIM_KIND
    controller = _Controller(validation)
    panel = SubscriptionPanel(controller)
    panel.show()
    panel.kind.setCurrentIndex(panel.kind.findData(UTIM_KIND))
    qapp.processEvents()
    return controller, panel


def _drain(qapp, panel):
    deadline = time.time() + 10
    while panel._worker is not None and time.time() < deadline:
        qapp.processEvents(); time.sleep(0.01)
    qapp.processEvents()


def test_browser_button_and_honest_text(qapp, monkeypatch):
    import ui.panels.subscriptions as subs
    opened = []
    monkeypatch.setattr(subs.QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()))
    _, panel = _panel(qapp, {'state': 'ok'})
    assert 'no ofrece inicio de sesión para apps de terceros' in panel.intro.text()
    assert panel.cli_login.isVisible() and panel.cli_note.isVisible()
    assert 'inicia sesión en el CLI oficial' in panel.cli_note.text()
    panel._start(True)
    assert opened == ['https://utim.dev/']
    assert 'SIGN IN' in panel.status.text()
    panel.close()


def test_pasted_valid_key_is_validated_then_saved(qapp):
    controller, panel = _panel(qapp, {'state': 'ok', 'message': 'Clave UTIM válida.'})
    panel.key.setText('clave-pegada')
    panel._save()
    _drain(qapp, panel)
    _drain(qapp, panel)
    assert controller.provider_service.validated == ['clave-pegada']
    name, kind, model, kw = controller.saved
    assert (name, kind, kw['api_key']) == ('UTIM', 'openai-compatible', 'clave-pegada')
    assert panel.key.text() == ''
    assert 'plan Free' in panel.status.text() and '240/250' in panel.status.text()
    panel.close()


def test_pasted_invalid_key_is_never_saved(qapp):
    controller, panel = _panel(qapp, {'state': 'auth_error',
        'message': 'UTIM rechazó la clave pegada. No se guardó nada; revisa que sea la clave API de tu cuenta.'})
    controller.secret_broker.keys['UTIM'] = 'clave-anterior'
    panel.key.setText('clave-mala')
    panel._save()
    _drain(qapp, panel)
    assert controller.saved is None
    assert controller.secret_broker.keys == {'UTIM': 'clave-anterior'}
    assert 'rechazó la clave pegada' in panel.status.text()
    assert 'clave-mala' not in panel.status.text()
    panel.close()


def test_cli_login_absent_names_official_install(qapp, monkeypatch):
    import ui.panels.subscriptions as subs
    monkeypatch.setattr(subs.shutil, 'which', lambda name: None)
    _, panel = _panel(qapp, {'state': 'ok'})
    panel._utim_cli_login()
    assert 'npm install -g @emend-ai/utim' in panel.status.text()
    assert 'no lo instala por ti' in panel.status.text()
    panel.close()


def test_cli_login_present_launches_official_login_in_terminal(qapp, monkeypatch):
    import ui.panels.subscriptions as subs
    paths = {'utim': '/usr/bin/utim', 'gnome-terminal': '/usr/bin/gnome-terminal'}
    monkeypatch.setattr(subs.shutil, 'which', lambda name: paths.get(name))
    launched = []
    monkeypatch.setattr(subs.QProcess, 'startDetached',
                        staticmethod(lambda program, args: launched.append((program, args)) or True))
    _, panel = _panel(qapp, {'state': 'ok'})
    panel._utim_cli_login()
    assert launched == [('/usr/bin/gnome-terminal', ['--', '/usr/bin/utim', 'login'])]
    assert 'inicia sesión en el CLI' in panel.status.text()
    panel.close()
