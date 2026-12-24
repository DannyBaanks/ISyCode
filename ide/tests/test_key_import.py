import json

from core.key_import import import_selected, installed_sources, key_sources, provider_names
from core.secret_broker import SecretBroker


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_discovery_returns_names_never_values(tmp_path):
    auth = _write(tmp_path / ".local/share/opencode/auth.json", {
        "adaption": {"type": "api", "key": "secreto-adaption"},
        "spur": {"type": "api", "key": "secreto-spur"},
        "oauth-only": {"type": "oauth", "access": "no-importar"},
    })
    source = next(s for s in key_sources(tmp_path, {}) if s.id == "opencode")
    names = provider_names(source)
    assert names == ["adaption", "spur"]
    assert "secreto" not in repr(names)
    assert auth.is_file()


def test_import_copies_only_accepted_providers(tmp_path):
    _write(tmp_path / ".local/share/opencode/auth.json", {
        "adaption": {"type": "api", "key": "clave-a"},
        "spur": {"type": "api", "key": "clave-s"},
    })
    source = next(s for s in key_sources(tmp_path, {}) if s.id == "opencode")
    broker = SecretBroker()
    imported = import_selected(broker, source, ["spur"])
    assert list(imported) == ["spur"]
    assert broker.has_key("spur")
    assert not broker.has_key("adaption")
    assert "clave" not in repr(imported)


def test_codex_openai_key_shape_and_oauth_excluded(tmp_path):
    _write(tmp_path / ".codex/auth.json", {
        "OPENAI_API_KEY": "clave-openai",
        "tokens": {"access_token": "oauth-no"},
    })
    source = next(s for s in key_sources(tmp_path, {}) if s.id == "codex")
    assert provider_names(source) == ["openai"]


def test_installed_sources_by_config_presence(tmp_path, monkeypatch):
    import core.key_import as key_import
    monkeypatch.setattr(key_import.shutil, "which", lambda _name: None)
    _write(tmp_path / ".config/openisy/auth.json", {"spur": "clave"})
    found = [s.id for s in installed_sources(tmp_path, {})]
    assert found == ["openisy"]
