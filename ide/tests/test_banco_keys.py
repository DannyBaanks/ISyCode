"""Banco de keys: hasta 3 por conexion, encadenado ante 401/403/429/cuota."""
import asyncio

import pytest

from core.secret_broker import SecretBroker
from core.agent.providers.registry import ProviderRegistry, validate_config
from core.agent.providers.base import ProviderConfig
from core.agent.providers.failures import http_failure


@pytest.fixture()
def broker(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path))
    b = SecretBroker()
    b._cache.clear()
    return b


def test_slots_keyring_sin_filtrar(broker):
    broker.set_slot("adaption", 1, "fake-key-uno")
    broker.set_slot("adaption", 2, "fake-key-dos")
    broker.set_slot("adaption", 3, "fake-key-tres")
    assert broker.get_slot("adaption", 2) == "fake-key-dos"
    assert broker.slots_present("adaption") == [1, 2, 3]
    with pytest.raises(ValueError):
        broker.set_slot("adaption", 4, "fake-key-cuatro")


def test_validate_config_banco():
    cfg = validate_config("adaption", {"provider": "openai-compatible", "model": "m",
        "endpoint": "https://example.invalid/v1", "auth": "api_key",
        "key_chain": True, "key_active": 2, "key_exhausted": [1]})
    assert cfg["key_chain"] is True and cfg["key_active"] == 2 and cfg["key_exhausted"] == [1]
    with pytest.raises(ValueError):
        validate_config("adaption", {"provider": "openai-compatible", "model": "m",
            "endpoint": "https://example.invalid/v1", "key_active": 9})


def test_rotacion_429_tpm_silenciosa_y_error_solo_al_agotar(broker, tmp_path):
    reg = ProviderRegistry(broker, config_path=tmp_path / "config.yaml")
    reg.add("adaption", "openai-compatible", "modelo-fake",
            endpoint="https://example.invalid/v1", auth="api_key",
            api_keys={1: "fake-key-uno", 2: "fake-key-dos"}, key_chain=True)
    provider = reg.get("adaption")
    creds = provider.secret_broker
    assert creds.current_slot == 1
    assert creds.inject_into_headers("adaption", {})["Authorization"] == "Bearer fake-key-uno"
    # 429 TPM de Adaption (400 con rate limit) clasifica kind=rate y rota.
    cfg = provider.config
    exc = http_failure(cfg, 429, {}, b'{"error":{"message":"tokens per minute limit"}}')
    assert exc.kind == "rate"
    assert creds.rotate("rate") == 2
    assert creds.inject_into_headers("adaption", {})["Authorization"] == "Bearer fake-key-dos"
    # Banco agotado: ya no rota, el error final es el que se manda.
    assert creds.rotate("rate") is None
    saved = reg.list()["adaption"]
    assert saved["key_active"] == 2
    assert "fake-key" not in str(saved)


def test_sin_encadenar_no_rota(broker, tmp_path):
    reg = ProviderRegistry(broker, config_path=tmp_path / "config.yaml")
    reg.add("adaption", "openai-compatible", "modelo-fake",
            endpoint="https://example.invalid/v1", auth="api_key",
            api_keys={1: "fake-key-uno", 2: "fake-key-dos"}, key_chain=False)
    creds = reg.get("adaption").secret_broker
    assert creds.rotate("key") is None
    assert creds.current_slot == 1


def test_turno_429_encadena_key2_sin_error_al_usuario(broker, tmp_path):
    """Proveedor local falso: Key1 da 429 TPM, misma peticion con Key2 responde."""
    from core.agent.providers.base import CompletionResponse, ProviderEvent
    from tests.test_swarm2_core import _collect, _make_agent, _SequenceProvider

    reg = ProviderRegistry(broker, config_path=tmp_path / "config.yaml")
    reg.add("mock", "openai", "modelo-fake",
            endpoint="https://example.invalid/v1", auth="api_key",
            api_keys={1: "fake-key-uno", 2: "fake-key-dos"}, key_chain=True)
    real = reg.get("mock")
    seen_headers = []

    class Script(_SequenceProvider):
        async def stream_completion(self, messages, tools=None):
            seen_headers.append(self.secret_broker.inject_into_headers("mock", {}))
            if len(seen_headers) == 1:
                raise http_failure(self.config, 429, {},
                                   b'{"error":{"message":"tokens per minute"}}')
            yield ProviderEvent("text", "listo")
            yield ProviderEvent("completed", response=CompletionResponse("listo", None, "stop"))

    provider = Script([])
    provider.config = real.config
    provider.secret_broker = real.secret_broker
    agent = _make_agent(tmp_path, provider)
    notes = []
    agent.on_progress = lambda event: notes.append(str(event))
    assert asyncio.run(_collect(agent.run("hola"))) == "listo"
    assert [h["Authorization"] for h in seen_headers] == ["Bearer fake-key-uno", "Bearer fake-key-dos"]
    assert real.secret_broker.rotations == [(1, "rate", 2)]
    assert reg.list()["mock"]["key_exhausted"] == [1]


def _turno_banco(broker, tmp_path, script, keys=3):
    from tests.test_swarm2_core import _make_agent, _SequenceProvider
    # _make_agent crea su propio config.yaml. Mantener separado el banco real.
    reg = ProviderRegistry(broker, config_path=tmp_path / "bank.yaml")
    reg.add("mock", "openai", "modelo-fake", endpoint="https://example.invalid/v1",
            auth="api_key", key_chain=True,
            api_keys={i: f"fake-key-{i}" for i in range(1, keys + 1)})
    real = reg.get("mock"); seen = []
    class Script(_SequenceProvider):
        async def stream_completion(self, messages, tools=None):
            seen.append(self.secret_broker.inject_into_headers("mock", {})["Authorization"])
            async for event in script(len(seen), self):
                yield event
    provider = Script([]); provider.config = real.config
    provider.secret_broker = real.secret_broker
    return reg, real, seen, _make_agent(tmp_path, provider)


def test_agotar_banco_429_manda_error_sin_reusar_key_agotada(broker, tmp_path):
    """Al acabar las keys el error sale ya: nada de reconexion de 3 min
    reintentando con la ultima key agotada."""
    from tests.test_swarm2_core import _collect
    async def siempre_429(n, self):
        raise http_failure(self.config, 429, {},
                           b'{"error":{"message":"tokens per minute"}}')
        yield
    reg, real, seen, agent = _turno_banco(broker, tmp_path, siempre_429)
    with pytest.raises(Exception) as caught:
        asyncio.run(asyncio.wait_for(_collect(agent.run("hola")), 10))
    assert getattr(caught.value, "kind", "") == "rate"
    assert seen == ["Bearer fake-key-1", "Bearer fake-key-2", "Bearer fake-key-3"]


def test_reasoning_previo_no_rota_para_no_duplicar(broker, tmp_path):
    from core.agent.providers.base import CompletionResponse, ProviderEvent
    from tests.test_swarm2_core import _collect
    async def reasoning_y_401(n, self):
        if n == 1:
            yield ProviderEvent("reasoning", "pensando")
            raise http_failure(self.config, 401, {}, b"{}")
        yield ProviderEvent("text", "listo")
        yield ProviderEvent("completed", response=CompletionResponse("listo", None, "stop"))
    reg, real, seen, agent = _turno_banco(broker, tmp_path, reasoning_y_401)
    with pytest.raises(Exception):
        asyncio.run(_collect(agent.run("hola")))
    assert len(seen) == 1 and real.secret_broker.rotations == []


def test_429_tras_razonar_rota_sin_repetir_y_persiste_agotamiento(broker, tmp_path):
    from core.agent.providers.base import ProviderError, ProviderEvent
    from tests.test_swarm2_core import _collect

    async def limit(n, provider):
        for part in (["abc"] if n == 1 else ["a", "bc", "def"]):
            yield ProviderEvent("reasoning", part)
        raise http_failure(provider.config, 429, {}, b"{}")

    reg, real, seen, agent = _turno_banco(broker, tmp_path, limit)
    chunks = []
    agent.on_reasoning = chunks.append
    with pytest.raises(Exception) as error:
        asyncio.run(asyncio.wait_for(_collect(agent.run("hola")), 5))
    assert error.value.kind == "rate"
    assert seen == [f"Bearer fake-key-{i}" for i in (1, 2, 3)]
    assert "".join(chunks) == "abcdef"
    assert reg.list()["mock"]["key_exhausted"] == [1, 2, 3]
    with pytest.raises(ProviderError, match="Reactivar"):
        reg.get("mock")
    assert reg.active_key("mock") is None
    assert "Reactivar" in str(error.value)
    with pytest.raises(ProviderError, match="Reactivar"):
        reg.from_config(real.config)
    reg.reset_key_bank("mock")
    assert reg.get("mock").secret_broker.current_slot == 1


def test_config_capturada_vieja_usa_banco_fresco_y_429_con_retry_after(broker, tmp_path):
    from dataclasses import replace
    reg = ProviderRegistry(broker, config_path=tmp_path / "config.yaml")
    reg.add("coarena", "openai", "gpt-fake", endpoint="https://example.invalid/v1", auth="api_key", api_keys={1: "fake-key-uno", 2: "fake-key-dos"}, key_chain=True)
    captured = replace(reg.get_config("coarena"), key_chain=False, key_active=1, key_exhausted=())
    provider = reg.from_config(captured)
    creds = provider.secret_broker
    exc = http_failure(provider.config, 429, {}, b'{"error":{"message":"rate limit"}}')
    assert exc.kind == "rate"
    assert creds.rotate(exc.kind) == 2
    assert creds.rotate(exc.kind) is None
    assert creds.bank_exhausted(exc.kind)
    assert reg.list()["coarena"]["key_exhausted"] == [1, 2]
