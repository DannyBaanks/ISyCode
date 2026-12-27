import pytest

from isycode.config import load_api_key
from isycode.providers import (
    PRESETS, Provider, model_context_limit, model_slot, record_model_metadata,
    save_model_slot, save_provider_selection,
)


@pytest.mark.parametrize(("name", "base_url", "key_env"), [
    ("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    ("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    ("adaption", "https://api.prod.adaptionlabs.ai/api/v1", "ADAPTION_API_KEY"),
])
def test_added_cloud_provider_preset_and_env_key(monkeypatch, tmp_path,
                                                name, base_url, key_env):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(key_env, "test-provider-key")

    preset = PRESETS[name]
    provider = Provider(name=name, model="example/model", api_key="test-provider-key")

    assert preset["base_url"] == base_url
    assert preset["key_env"] == key_env
    assert provider.configured()
    assert provider.base_url == base_url
    assert load_api_key(name) == "test-provider-key"


def test_adaption_preset_applies_default_max_tokens_cap(monkeypatch):
    import asyncio

    from isycode import chat_transport

    seen = {}

    async def fake_stream(base_url, api_key, model, messages, **kwargs):
        seen["max_tokens"] = kwargs.get("max_tokens")
        seen["messages"] = messages
        return {"text": "OK", "tool_calls": []}

    monkeypatch.setattr(chat_transport, "async_stream_complete", fake_stream)
    provider = Provider(name="adaption", model="deepseek-v4-flash", api_key="test-key")
    original = [
        {"role": "system", "content": "Base prompt."},
        {"role": "system", "content": "Workspace notes."},
        {"role": "user", "content": "hi"},
    ]
    asyncio.run(chat_transport.provider_complete(provider, original))
    assert seen["max_tokens"] == 16384
    assert seen["messages"] == [
        {"role": "system", "content": "Base prompt.\n\nWorkspace notes."},
        {"role": "user", "content": "hi"},
    ]
    assert len(original) == 3  # caller list is not mutated


def test_adaption_qwen38_reasoning_levels_and_max_input_tokens(monkeypatch, tmp_path):
    from isycode import reasoning_options as reasoning

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    assert reasoning.reasoning_levels("adaption", "qwen3.8-27b") == ("none", "low", "medium", "xhigh")
    assert reasoning.clamp_effort("max", reasoning.reasoning_levels("adaption", "qwen3.8-27b"),
                                  reasoning.model_overrides("qwen3.8-27b")) == "xhigh"
    record_model_metadata("adaption", "qwen3.8-27b", {"max_input_tokens": 262_144})
    assert model_context_limit("adaption", "qwen3.8-27b") == (262_144, "live-catalog")


def test_qwen38_effort_preserves_other_providers(monkeypatch):
    from isycode.reasoning_options import effective_reasoning

    monkeypatch.setenv("ISYCODE_REASONING_EFFORT", "xhigh")
    assert effective_reasoning("adaption", "qwen3.8-27b") == "xhigh"
    assert effective_reasoning("nvidia", "qwen3.8-27b") == "max"


def test_provider_screen_lists_wired_presets_and_unwired_names():
    from isycode.providers import CUSTOM_PROVIDER_MENU_KEY, PRESETS, PROVIDER_SCREEN

    groups = [group for group, _key, _label, _blurb in PROVIDER_SCREEN]
    assert groups[0] == "popular"
    assert "providers" in groups
    wired = {key for _group, key, _label, _blurb in PROVIDER_SCREEN if key}
    assert {"nvidia", "openai", "xai", "deepseek", "opencode"} <= wired
    # The OpenAI-compatible dialog entry is a menu key, not a preset.
    assert CUSTOM_PROVIDER_MENU_KEY in wired
    wired_presets = wired - {CUSTOM_PROVIDER_MENU_KEY}
    assert wired_presets <= set(PRESETS)
    assert set(PRESETS) - wired_presets == {"chatgpt"}
    for key in wired_presets:
        preset = PRESETS[key]
        assert preset.get("base_url")
        # nvidia and nebius already fall back to DEFAULT_MODEL. New rows must name one.
        assert key in {"nvidia", "nebius",
                       CUSTOM_PROVIDER_MENU_KEY} or preset.get("default_model")
    # Unwired rows are gone: every listed provider is selectable.
    assert [key for _group, key, _label, _blurb in PROVIDER_SCREEN
            if not key and _label] == []


def test_register_custom_provider_persisters_and_hydrates(monkeypatch, tmp_path):
    from isycode.providers import (
        CUSTOM_PROVIDER_PREFIX, PRESETS, Provider, custom_providers,
        provider_credential_state, register_custom_provider, remove_custom_provider,
    )

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("isycode.providers._SESSION_KEYS", {})
    # Deterministic vault: a machine whose keyring is broken reports
    # "unavailable", which is not what this test is about.
    monkeypatch.setattr("isycode.credentials.CredentialVault", lambda: object())
    monkeypatch.setattr("isycode.credentials.saved_secret_exists", lambda name: False)
    key = None
    try:
        key = register_custom_provider("KiosAPI", "https://kiosapi.com/v1")
        assert key.startswith(CUSTOM_PROVIDER_PREFIX)
        assert PRESETS[key]["base_url"] == "https://kiosapi.com/v1"
        assert PRESETS[key]["label"] == "KiosAPI"
        assert PRESETS[key].get("custom") is True
        assert provider_credential_state(key) == "missing"
        provider = Provider(name=key, model="glm-5.3-flash", api_key="sk-test")
        assert provider.configured() and provider.supports_tools
        assert provider.base_url == "https://kiosapi.com/v1"

        # Same name and URL re-registers the same key instead of duplicating.
        assert register_custom_provider("KiosAPI", "https://kiosapi.com/v1") == key
        assert custom_providers() == {key: {"label": "KiosAPI", "base_url": "https://kiosapi.com/v1"}}

        # Bad input is rejected without touching the preferences.
        with pytest.raises(ValueError):
            register_custom_provider("  ", "https://kiosapi.com/v1")
        with pytest.raises(ValueError):
            register_custom_provider("KiosAPI", "kiosapi.com/v1")
    finally:
        if key is not None:
            remove_custom_provider(key)
        PRESETS.pop("custom-kiosapi", None)
    assert custom_providers() == {}


def test_custom_provider_survives_provider_selection_roundtrip(monkeypatch, tmp_path):
    from isycode.providers import (
        PRESETS, custom_providers, register_custom_provider,
        remove_custom_provider, save_provider_selection, selected_provider_name,
    )

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    key = register_custom_provider("Mi Gateway", "https://api.example.com/v1")
    try:
        monkeypatch.setenv("ISYCODE_PROVIDER", key)
        save_provider_selection(key, "some-model")
        assert selected_provider_name() == key
        assert custom_providers()[key]["base_url"] == "https://api.example.com/v1"
        assert PRESETS[key]["base_url"] == "https://api.example.com/v1"
    finally:
        remove_custom_provider(key)
        monkeypatch.delenv("ISYCODE_PROVIDER", raising=False)


def test_custom_provider_rejects_plain_http_remote_and_builtin_names(monkeypatch, tmp_path):
    from isycode.providers import PRESETS, register_custom_provider

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    # Remote plain-HTTP endpoints are refused by the transport contract.
    with pytest.raises(ValueError):
        register_custom_provider("Inseguro", "http://api.example.com/v1")
    key = register_custom_provider("Local UI", "http://127.0.0.1:8000/v1")
    try:
        assert key
        # A label colliding with a builtin never overwrites the builtin preset.
        assert "custom-openai" not in PRESETS
        registered = register_custom_provider("OpenAI", "https://api.openai.com/v1")
        assert registered != "custom-openai" and PRESETS["openai"]["base_url"] == "https://api.openai.com/v1"
        from isycode.providers import remove_custom_provider
        remove_custom_provider(registered)
    finally:
        PRESETS.pop(key, None)
        from isycode.providers import remove_custom_provider as remove
        try:
            remove(key)
        except ValueError:
            pass


def test_openrouter_does_not_advertise_model_agnostic_tool_support():
    provider = Provider(name="openrouter", model="example/model", api_key="test")
    assert provider.supports_tools is False


def test_model_dependent_presets_send_tools_only_after_an_explicit_opt_in(monkeypatch):
    from isycode.providers import provider_supports_tools

    monkeypatch.delenv("ISYCODE_TOOL_CALLS", raising=False)
    assert provider_supports_tools("ollama")  # the preset declares the protocol
    assert not provider_supports_tools("openrouter") and not provider_supports_tools("cerebras")
    monkeypatch.setenv("ISYCODE_TOOL_CALLS", "1")
    assert provider_supports_tools("openrouter") and provider_supports_tools("cerebras")
    assert Provider(name="openrouter", model="example/model", api_key="test").supports_tools
    assert not provider_supports_tools("not-a-provider")


def test_small_model_slot_is_typed_private_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    save_model_slot("small", "openai", "gpt-5.6-mini")

    assert model_slot("small") == {"provider": "openai", "model": "gpt-5.6-mini"}
    assert model_slot("chat") is None
    with pytest.raises(ValueError):
        save_model_slot("admin", "openai", "gpt-5.6-mini")
    with pytest.raises(ValueError):
        save_model_slot("small", "missing-provider", "x")


def test_live_model_context_window_survives_model_selection_without_accepting_bad_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    record_model_metadata("openai", "gpt-example", {"context_length": 200_000})
    assert model_context_limit("openai", "gpt-example") == (200_000, "live-catalog")
    save_provider_selection("openai", "gpt-example")
    assert model_context_limit("openai", "gpt-example") == (200_000, "live-catalog")
    record_model_metadata("openai", "gpt-example", {"context_length": True})
    assert model_context_limit("openai", "gpt-example") == (200_000, "live-catalog")


def test_nvidia_accepts_nvidia_api_key_alias_with_nim_precedence(monkeypatch, tmp_path):
    from isycode.config import credential_state
    from isycode.credentials import set_saved_secret_reader
    from isycode.diagnostics import collect_diagnostics
    from isycode.platform_storage import storage
    from isycode.providers import load_provider_key, provider_credential_state, provider_key_envs

    set_saved_secret_reader(None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ISYCODE_PROVIDER", "nvidia")
    for var in ("NVIDIA_NIM_API_KEY", "NVIDIA_API_KEY", "ISYMOTRON_API_KEY", "ISYMOTRON_API_KEY_FILE", "ISYMOTRON_KEY_STORE"):
        monkeypatch.delenv(var, raising=False)

    assert provider_key_envs("nvidia") == ("NVIDIA_NIM_API_KEY", "NVIDIA_API_KEY")
    assert load_api_key("nvidia") == ""
    assert credential_state("nvidia") == "missing"

    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-alias-key")
    assert load_api_key("nvidia") == "nvapi-alias-key"
    assert load_provider_key("nvidia") == "nvapi-alias-key"
    assert credential_state("nvidia") == "environment"
    assert provider_credential_state("nvidia") == "environment"
    assert Provider(name="nvidia").configured() is True
    assert collect_diagnostics(tmp_path)["provider"]["credential"] == "environment-present"

    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "nvapi-primary-key")
    assert load_api_key("nvidia") == "nvapi-primary-key"
    assert load_provider_key("nvidia") == "nvapi-primary-key"

    # Also accepted in keys.env when env vars are unset.
    monkeypatch.delenv("NVIDIA_NIM_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    store = tmp_path / "cfg" / "isymotron" / "keys.env"
    storage.ensure_directory(store.parent)
    store.write_text("NVIDIA_API_KEY=nvapi-stored-alias\n", encoding="utf-8")
    assert load_api_key("nvidia") == "nvapi-stored-alias"
    assert credential_state("nvidia") == "stored"
