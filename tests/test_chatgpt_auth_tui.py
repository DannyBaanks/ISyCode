import asyncio
import pytest
from isycode.tui import TUIApp
from test_daily_tui import configure


@pytest.fixture(autouse=True)
def _trust_fake_provider_executables(monkeypatch):
    monkeypatch.setattr("isycode.provider_executable._path_is_os_protected", lambda path: True)


def test_openai_menu_has_separate_subscription_methods(tmp_path, monkeypatch, capsys):
    configure(tmp_path,monkeypatch)
    async def run():
        app=TUIApp()
        async with app.run_test() as p:
            await p.pause()
            app._select_menu_entry(app._entry('OpenAI','provider','openai'))
            assert app._menu_mode == 'provider_auth_methods'
            assert {'auth_api_key','auth_browser','auth_device'}.issubset({e['kind'] for e in app._menu_entries})
    with capsys.disabled(): asyncio.run(run())

def test_chatgpt_active_provider_opens_scoped_models(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    monkeypatch.setenv('ISYCODE_PROVIDER', 'chatgpt')
    async def run():
        app = TUIApp()
        async with app.run_test() as p:
            await p.pause()
            # 1. When chatgpt is active, selecting 'openai' (which represents the active connection) opens chatgpt models
            app._select_menu_entry(app._entry('OpenAI', 'provider', 'openai'))
            assert app._menu_mode == 'branch'
            assert app._models_scope == 'chatgpt'

            # 2. Connection methods entry is available and opens provider_auth_methods
            app._open_provider_menu()
            assert any(e['kind'] == 'provider_auth_methods' for e in app._menu_entries)
            app._select_menu_entry(app._entry('OpenAI & ChatGPT · choose connection method…', 'provider_auth_methods', 'openai'))
            assert app._menu_mode == 'provider_auth_methods'

            # 3. Using saved auth also scopes models to chatgpt
            app._select_menu_entry(app._entry('Use saved ChatGPT sign-in', 'auth_saved'))
            assert app._models_scope == 'chatgpt'
            from isycode.providers import selected_provider_name
            assert selected_provider_name() == 'chatgpt'
    with capsys.disabled(): asyncio.run(run())

@pytest.mark.parametrize('cancel',[False,True])
def test_native_subscription_login_and_cancel_never_save_challenge(tmp_path,monkeypatch,capsys,cancel):
    configure(tmp_path,monkeypatch)
    import isycode.provider_auth as auth
    executable=tmp_path/'codex';executable.write_text('#!/bin/sh\nexit 0\n');executable.chmod(0o700)
    monkeypatch.setenv('ISYCODE_CODEX_EXECUTABLE',str(executable))
    class Peer:
        def __init__(self,*a,**k): self.closed=False
        async def __aenter__(self): return self
        async def __aexit__(self,*args): await self.close()
        async def start_login(self,method): return {'method':method,'login_id':'private-id','url':'https://auth.openai.com/device','user_code':'PRIVATE-CODE'}
        async def wait_login(self,login_id):
            if cancel: await asyncio.Event().wait()
            await asyncio.sleep(.05);return True
        async def account(self): return {'authenticated':True,'method':'chatgpt','plan':'plus'}
        async def rate_limits(self): return None
        async def close(self): self.closed=True
    monkeypatch.setattr('isycode.codex_connector.CodexConnector',Peer)
    async def run():
        from isycode.tui import ConfirmScreen
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        app=TUIApp()
        async with app.run_test(size=(80,24)) as p:
            await p.pause()
            task=asyncio.create_task(app._connect_chatgpt('device'))
            for _ in range(100):
                await p.pause(.01)
                if isinstance(app.screen,ConfirmScreen): break
            assert isinstance(app.screen,ConfirmScreen)
            await p.press('tab','enter')
            if cancel:
                for _ in range(100):
                    await p.pause(.01)
                    if isinstance(app.screen,SubscriptionLoginScreen): break
                assert isinstance(app.screen,SubscriptionLoginScreen)
                await p.press('escape')
            await asyncio.wait_for(task,10)
            from isycode.providers import selected_provider_name
            assert selected_provider_name() == ('openai' if cancel else 'chatgpt')
            assert all('PRIVATE-CODE' not in m['content'] for m in app._history)
            for path in (tmp_path/'state').rglob('*'):
                # Lock files hold no content and Windows keeps them locked while in use.
                if path.is_file() and path.suffix != '.lock': assert b'PRIVATE-CODE' not in path.read_bytes()
    with capsys.disabled(): asyncio.run(run())


def test_slash_catalog_cannot_spawn_connector_without_grants(tmp_path,monkeypatch,capsys):
    root=configure(tmp_path,monkeypatch)
    executable=tmp_path/'codex';executable.write_text('#!/bin/sh\nexit 0\n');executable.chmod(0o700)
    monkeypatch.setenv('ISYCODE_CODEX_EXECUTABLE',str(executable))
    monkeypatch.setenv('ISYCODE_PROVIDER','chatgpt')
    calls=[]
    monkeypatch.setattr('isycode.providers.Provider.models',lambda self: calls.append('unowned') or ['model'])
    async def run():
        app=TUIApp()
        async with app.run_test() as p:
            await p.pause()
            from isycode.workspace_authority import WorkspaceAuthority
            WorkspaceAuthority(root).set_grant('provider.request',enabled=False)
            await app._load_account_models()
            assert calls==[]
    with capsys.disabled(): asyncio.run(run())


def test_providers_opens_the_selector_and_keys_reports_grouped_credentials(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.tui_app_providers.provider_credential_state",
                        lambda name: "saved" if name == "nvidia" else "missing")

    async def run():
        app = TUIApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            _, command, arg = app._plugins.route("/providers")
            await command.handler(app, arg)
            assert app._menu_mode == "providers"
            assert app._menu_title == "Select provider"
            assert not any("Provider catalog" in str(child) for child in app.query_one("#chat").children)

            lines = []
            original = app._append
            app._append = lambda value, *_args, **_kwargs: lines.append(str(value))
            _, command, arg = app._plugins.route("/keys")
            await command.handler(app, arg)
            app._append = original
            from isycode.tui import ExpandableBox
            boxes = list(app.query_one("#chat").query(ExpandableBox))
            assert any("Configured" in str(box.title) for box in boxes)
            assert app._plugins.route("/provider")[1] is None
            assert app._plugins.route("/model")[1] is None
            assert app._plugins.route("/models")[1] is not None
            assert any("/providers to choose" in line for line in lines)

    with capsys.disabled():
        asyncio.run(run())


def test_subscription_login_opens_valid_wrapped_url_without_closing_screen(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    url = 'https://auth.openai.com/oauth/authorize?' + 'scope=' + ('long-value-' * 24)
    opened = []
    monkeypatch.setattr(TUIApp, 'open_url', lambda self, value, **kwargs: opened.append((value, kwargs)))

    async def run():
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = SubscriptionLoginScreen({'url': url, 'user_code': 'PRIVATE-CODE'})
            await app.push_screen(screen)
            await pilot.pause()
            button = screen.query_one('#subscription-open-link')
            assert button.region.bottom <= 24
            assert not button.disabled
            assert url in str(screen.query_one('#subscription-url').render())
            await pilot.click('#subscription-open-link')
            assert opened == [(url, {'new_tab': True})]
            assert app.screen is screen  # opening the browser does not cancel polling
            await pilot.click('#subscription-cancel')
            assert app.screen is not screen
            assert all('PRIVATE-CODE' not in item['content'] for item in app._history)

    with capsys.disabled():
        asyncio.run(run())


def test_subscription_login_disables_unapproved_browser_destinations(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    opened = []
    monkeypatch.setattr(TUIApp, 'open_url', lambda self, value, **kwargs: opened.append(value))

    async def run():
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = SubscriptionLoginScreen({'url': 'https://evil.example/login'})
            await app.push_screen(screen)
            await pilot.pause()
            button = screen.query_one('#subscription-open-link')
            assert button.disabled
            assert 'failed safety validation' in str(screen.query_one('#subscription-url').render()).lower()
            await pilot.click('#subscription-open-link')
            assert opened == []

    with capsys.disabled():
        asyncio.run(run())


@pytest.mark.parametrize('scenario', ['switch', 'expired', 'start_failed', 'cancel'])
def test_browser_recovery_closes_old_login_and_requires_new_consent(tmp_path, monkeypatch, capsys, scenario):
    from isycode.localization import configure_locale
    from isycode.provider_auth_screens import SubscriptionLoginScreen
    from isycode.tui import ConfirmScreen

    configure(tmp_path, monkeypatch)
    executable = tmp_path / 'codex'
    executable.write_text('#!/bin/sh\nexit 0\n')
    executable.chmod(0o700)
    monkeypatch.setenv('ISYCODE_CODEX_EXECUTABLE', str(executable))
    events = []

    class Peer:
        def __init__(self, *args, **kwargs):
            self.method = None

        async def __aenter__(self):
            return self

        async def start_login(self, method):
            self.method = method
            events.append(('start', method))
            if method == 'browser' and scenario == 'start_failed':
                raise OSError()
            return {'method': method, 'login_id': 'private-id', 'url': 'https://auth.openai.com/device'}

        async def wait_login(self, login_id):
            if self.method == 'browser' and scenario == 'expired':
                raise TimeoutError()
            await asyncio.Event().wait()

        async def close(self):
            events.append(('close', self.method))

    monkeypatch.setattr('isycode.codex_connector.CodexConnector', Peer)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready(timeout=30)
            configure_locale('es')

            async def wait_screen(cls, previous=None):
                for _ in range(200):
                    await pilot.pause(.02)
                    if isinstance(app.screen, cls) and app.screen is not previous:
                        return app.screen
                raise AssertionError(type(app.screen).__name__)

            task = asyncio.create_task(app._connect_chatgpt('browser', slot='pro2'))
            initial = await wait_screen(ConfirmScreen)
            await pilot.press('y')
            if scenario in ('switch', 'cancel'):
                browser = await wait_screen(SubscriptionLoginScreen)
                await asyncio.wait_for(browser.ready.wait(), 10)  # mounted, not only pushed
                assert browser.slot == 'pro2'
                assert browser.query_one('#subscription-cancel').region.right <= 80
                if scenario == 'cancel':
                    await pilot.press('escape')
                    await asyncio.wait_for(task, 10)
                    assert events == [('start', 'browser'), ('close', 'browser')]
                    return
                # Mount precedes layout. Wait until the device button has a
                # real hit target before Pilot computes its click coordinates.
                button = browser.query_one('#subscription-device')
                for _ in range(100):
                    await pilot.pause(.02)
                    if button.region and app.get_widget_at(*button.region.offset)[0] is button:
                        break
                else:
                    raise AssertionError(f'Device button not clickable: {button.region}')
                assert await pilot.click(button)
            await wait_screen(ConfirmScreen, initial)
            assert events == [('start', 'browser'), ('close', 'browser')]
            if scenario == 'expired':
                await pilot.press('escape')
                await asyncio.wait_for(task, 10)
                assert len(events) == 2
                return
            await pilot.press('y')
            device = await wait_screen(SubscriptionLoginScreen)
            await asyncio.wait_for(device.ready.wait(), 10)
            assert device.slot == 'pro2' and device.challenge['method'] == 'device'
            assert not device.query('#subscription-device')
            await pilot.press('escape')
            await asyncio.wait_for(task, 10)
            assert events[2:] == [('start', 'device'), ('close', 'device')]

    with capsys.disabled():
        asyncio.run(run())
