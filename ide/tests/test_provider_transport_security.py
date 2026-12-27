"""Provider transport validation rejects plaintext credentials and remote transcripts."""

from __future__ import annotations

import asyncio

import pytest
import yaml

from core.agent.provider_screen import ProviderWizard, ProviderWizardState
from core.agent.providers.base import ProviderConfig
from core.agent.providers.registry import DEFAULT_ENDPOINTS, ProviderRegistry, validate_config
from core.provider_service import PRESETS, ProviderService


def _config(
    endpoint: str,
    auth: str = "api_key",
    provider: str = "openai-compatible",
) -> dict:
    return {"provider": provider, "model": "fixture-model", "endpoint": endpoint, "auth": auth}


@pytest.mark.parametrize("endpoint", [
    "http://provider.example/v1",
    "http://localhost:8080/v1",
    "http://127.0.0.1.example/v1",
])
def test_api_keys_require_https_off_loopback(endpoint):
    with pytest.raises(ValueError, match="HTTPS"):
        validate_config("fixture", _config(endpoint))


def test_subscriptions_always_require_https():
    with pytest.raises(ValueError, match="HTTPS"):
        validate_config(
            "fixture",
            _config("http://provider.example/v1", "subscription", "codex-subscription"),
        )


@pytest.mark.parametrize("endpoint", [
    "http://provider.example/v1",
    "http://localhost:8080/v1",
    "http://127.0.0.1.example/v1",
    "http://2130706433/v1",
])
def test_anonymous_http_rejects_nonliteral_loopback(endpoint):
    with pytest.raises(ValueError, match="loopback"):
        validate_config("fixture", _config(endpoint, "none"))


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:8080/v1",
    "http://127.255.255.254:8080/v1",
    "http://[::1]:8080/v1",
])
def test_anonymous_literal_loopback_remains_supported(endpoint):
    assert validate_config("fixture", _config(endpoint, "none"))["endpoint"] == endpoint


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:3001/v1",
    "http://[::1]:3001/v1",
])
def test_api_key_on_literal_loopback_stays_on_this_machine(endpoint):
    # A local router (FreeLLMAPI) holds its own local key; it never leaves
    # the machine, unlike remote HTTP or a resolvable "localhost" name.
    assert validate_config("fixture", _config(endpoint))["endpoint"] == endpoint


def test_authenticated_https_remains_supported():
    endpoint = "https://provider.example/v1"
    assert validate_config("fixture", _config(endpoint))["endpoint"] == endpoint


def test_local_defaults_use_literal_loopback():
    assert DEFAULT_ENDPOINTS["ollama"] == "http://127.0.0.1:11434"
    for preset in PRESETS:
        if preset.endpoint.startswith("http://"):
            config = _config(preset.endpoint, preset.auth, preset.protocol)
            assert validate_config(preset.id, config)["endpoint"] == preset.endpoint


def test_insecure_existing_config_is_rejected_on_use(tmp_path):
    path = tmp_path / "config.yaml"
    document = {"providers": {"legacy": _config("http://provider.example/v1")}}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    registry = ProviderRegistry(object(), config_path=path)

    with pytest.raises(ValueError, match="HTTPS"):
        registry.get_config("legacy")


def test_client_factory_revalidates_captured_config(tmp_path):
    registry = ProviderRegistry(object(), config_path=tmp_path / "config.yaml")
    config = ProviderConfig(
        "captured", "openai", "fixture-model", "http://provider.example/v1", auth="api_key",
    )

    with pytest.raises(ValueError, match="HTTPS"):
        registry.from_config(config)


def test_model_discovery_revalidates_existing_config(tmp_path):
    path = tmp_path / "config.yaml"
    document = {"providers": {
        "legacy": _config("http://provider.example/v1", provider="openai"),
    }}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    class NoPlaintextCredentials:
        def inject_into_headers(self, *args):
            pytest.fail("insecure discovery must stop before credential injection")

    broker = NoPlaintextCredentials()
    wizard = ProviderWizard(ProviderRegistry(broker, config_path=path), broker)
    wizard.selected_provider = "legacy"
    wizard.provider_type = "openai"

    asyncio.run(wizard._discover_models())

    assert wizard.state is ProviderWizardState.ERROR
    assert "HTTPS" in wizard.error_message


def test_draft_inspection_revalidates_transport():
    config = ProviderConfig(
        "draft", "openai", "fixture-model", "http://provider.example/v1", auth="api_key",
    )
    service = ProviderService(object())

    with pytest.raises(ValueError, match="HTTPS"):
        asyncio.run(service.inspect_config(config, key="fixture-key"))
