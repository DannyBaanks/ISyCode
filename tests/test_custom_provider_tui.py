"""The OpenAI-compatible provider entry: dialog, registration and selection."""
import asyncio
from pathlib import Path
from typing import ClassVar

from textual.app import App
from textual.widgets import Input

from isycode.providers import PRESETS, custom_providers, remove_custom_provider
from isycode.tui import TUIApp
from isycode.tui_screens_grants import CustomOpenAIProviderScreen
from test_daily_tui import configure

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "isycode"


class Host(App):
    CSS_PATH: ClassVar[list[Path]] = [PACKAGE / "isycode.tcss", PACKAGE / "design.tcss"]


def test_provider_menu_drops_unwired_rows_and_offers_the_compatible_entry(
        tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._open_provider_menu()
            kinds = [entry["kind"] for entry in app._menu_entries]
            assert "provider_unwired" not in kinds
            entry = next(entry for entry in app._menu_entries
                         if entry["kind"] == "custom_openai")
            assert "OpenAI API compatible" in entry["label"]

    with capsys.disabled():
        asyncio.run(run())


def test_selecting_the_compatible_entry_opens_the_dialog(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._open_provider_menu()
            app._select_menu_entry(app._entry(
                "OpenAI API compatible", "custom_openai", ""))
            for _ in range(20):
                await pilot.pause()
                if isinstance(app.screen, CustomOpenAIProviderScreen):
                    break
            assert isinstance(app.screen, CustomOpenAIProviderScreen)
            await pilot.press("escape")
            for _ in range(20):
                await pilot.pause()
                if not isinstance(app.screen, CustomOpenAIProviderScreen):
                    break
            assert not isinstance(app.screen, CustomOpenAIProviderScreen)

    with capsys.disabled():
        asyncio.run(run())


def test_the_dialog_validates_before_dismissing(capsys):
    async def run():
        app = Host()
        async with app.run_test(size=(100, 30)) as pilot:
            results = []
            screen = CustomOpenAIProviderScreen()
            app.push_screen(screen, results.append)
            await pilot.pause()
            await pilot.press("enter")  # empty name
            await pilot.pause()
            assert app.screen is screen and results == []
            screen.query_one("#custom-provider-name", Input).value = "KiosAPI"
            await pilot.press("enter")  # bad URL
            await pilot.pause()
            assert app.screen is screen and results == []
            screen.query_one("#custom-provider-url", Input).value = "kiosapi.com/v1"
            await pilot.press("enter")  # still no key
            await pilot.pause()
            assert app.screen is screen and results == []
            screen.query_one("#custom-provider-url", Input).value = "https://kiosapi.com/v1"
            secret_field = screen.query_one("#custom-provider-secret", Input)
            secret_field.value = "sk-fixture-only"
            secret_field.focus()
            await pilot.press("enter")
            for _ in range(20):
                await pilot.pause()
                if results:
                    break
            assert results and results[0]["name"] == "KiosAPI"
            assert results[0]["base_url"] == "https://kiosapi.com/v1"
            assert results[0]["secret"] == "sk-fixture-only"
            assert secret_field.value == ""

    with capsys.disabled():
        asyncio.run(run())


def test_completing_the_dialog_registers_the_provider_and_selects_it(
        tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.tui_app_providers.keyring_available", lambda: True)
    saved = []

    async def save(self, service, secret, *, select_chat=True):
        saved.append((service, secret))
        from isycode.providers import use_session_key
        use_session_key(service, secret)
        return True

    monkeypatch.setattr(TUIApp, "_save_key_flow", save)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._open_provider_menu()
            app._select_menu_entry(app._entry(
                "OpenAI API compatible", "custom_openai", ""))
            for _ in range(20):
                await pilot.pause()
                if isinstance(app.screen, CustomOpenAIProviderScreen):
                    break
            assert isinstance(app.screen, CustomOpenAIProviderScreen)
            screen = app.screen
            screen.query_one("#custom-provider-name", Input).value = "KiosAPI"
            screen.query_one("#custom-provider-url", Input).value = "https://kiosapi.com/v1"
            secret_input = screen.query_one("#custom-provider-secret", Input)
            secret_input.value = "sk-fixture-only"
            secret_input.focus()
            await pilot.press("enter")
            for _ in range(20):
                await pilot.pause()
                if not isinstance(app.screen, CustomOpenAIProviderScreen):
                    break
            await pilot.pause()
            service = saved[0][0]
            assert service.startswith("custom-") and service != "custom-openai"
            assert saved[0][1] == "sk-fixture-only"
            assert PRESETS[service]["base_url"] == "https://kiosapi.com/v1"
            assert app._models_scope == service and app._menu_mode == "branch"
            # The registered endpoint reappears in the provider menu as a
            # normal selectable provider.
            app._open_provider_menu()
            registered = [entry for entry in app._menu_entries
                          if entry["kind"] == "provider" and entry["value"] == service]
            assert registered and "KiosAPI" in registered[0]["label"]

    with capsys.disabled():
        asyncio.run(run())

    # Cleanup: private test state lives under tmp_path, but PRESETS and the
    # in-memory session keys are global.
    from isycode.providers import _SESSION_KEYS
    for key in list(_SESSION_KEYS):
        if key.startswith("custom-"):
            _SESSION_KEYS.pop(key, None)
    for key in list(custom_providers()):
        try:
            remove_custom_provider(key)
        except ValueError:
            PRESETS.pop(key, None)


def test_an_endpoint_with_credentials_or_query_is_refused():
    """The address is saved in plain preferences: a key inside it would be too."""
    from isycode.providers import _valid_base_url
    assert _valid_base_url("https://example.invalid/v1")
    for url in ("https://user:pass@example.invalid/v1", "https://example.invalid/v1?key=x",
                "https://example.invalid/v1#x", "https:///v1", "ftp://example.invalid"):
        assert not _valid_base_url(url)
