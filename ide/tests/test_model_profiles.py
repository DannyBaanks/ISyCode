import pytest
from core.model_profiles import (ModelProfileStore, parse_models_api,
                                 validate_extraction)


def test_ficha_persistente_con_origen(tmp_path):
    store = ModelProfileStore(tmp_path / "p.json")
    store.set_field("adaption", "qwen4-35b-a3b", "max_tokens", 16384, origin="manual")
    cell = store.get("adaption", "qwen4-35b-a3b")["max_tokens"]
    assert cell["value"] == 16384 and cell["origin"] == "manual" and cell["updated_at"]
    assert store.effective_limits("adaption", "qwen4-35b-a3b")["max_tokens"] == 16384


def test_manual_manda_sobre_proveedor(tmp_path):
    store = ModelProfileStore(tmp_path / "p.json")
    store.set_field("x", "m", "context_window", 1000, origin="manual")
    store.apply_proposal("x", "m", {"context_window": {"value": 2000, "source_url": "u"}}, approved=True)
    assert store.value("x", "m", "context_window") == 1000


def test_aprobacion_requerida(tmp_path):
    store = ModelProfileStore(tmp_path / "p.json")
    with pytest.raises(PermissionError):
        store.apply_proposal("x", "m", {"max_tokens": {"value": 5}}, approved=False)
    assert store.get("x", "m") == {}


def test_digito_ausente_no_se_inventa():
    text = "El modelo tiene ventana de 131072 tokens y salida de 8192."
    out = validate_extraction(
        {"context_window": 131072, "max_tokens": 999999, "price_input": 3.5},
        text, "https://example.com/models")
    assert out["context_window"]["value"] == 131072
    assert "131072" in out["context_window"]["fragment"]
    assert "max_tokens" not in out and "price_input" not in out


def test_parse_models_api_con_cita():
    payload = {"data": [{"id": "qwen4-35b-a3b", "context_length": 262144,
                          "top_provider": {"max_completion_tokens": 16384},
                          "pricing": {"prompt": "0.0000005", "completion": "0.0000015"}}]}
    out = parse_models_api(payload, "qwen4-35b-a3b", "https://api.example/v1/models")
    assert out["context_window"]["value"] == 262144
    assert out["max_tokens"]["value"] == 16384
    assert out["price_input"]["value"] == pytest.approx(0.5)
    assert all(c["source_url"].endswith("/models") for c in out.values())
    assert parse_models_api(payload, "otro", "u") == {}
