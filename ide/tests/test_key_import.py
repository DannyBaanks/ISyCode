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


# -- databases, variables and the connection that uses the key ---------------------------

import sqlite3

from core.key_import import connection_for, default_model, existing_connection


def _source(home, name):
    return next(s for s in key_sources(home, {}) if s.id == name)


def _credentials_db(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE credential (id TEXT, integration_id TEXT, label TEXT, value TEXT, active INTEGER, time_updated INTEGER)")
        db.executemany("INSERT INTO credential VALUES ('x', ?, 'etiqueta', ?, ?, ?)",
                       [(name, json.dumps(value), active, when) for name, value, active, when in rows])


def test_openisy_database_gives_the_active_key_and_no_sessions(tmp_path):
    _credentials_db(tmp_path / ".local/share/opencode/opencode-local.db", [
        ("adaption", {"type": "key", "key": "vieja"}, 0, 9),
        ("adaption", {"type": "key", "key": "activa"}, 1, 5),
        ("spur", {"type": "key", "key": "clave-s"}, None, 1),
        ("openai", {"type": "oauth", "access": "no", "refresh": "no", "expires": 1}, 1, 9)])
    source = _source(tmp_path, "openisy")
    assert provider_names(source) == ["adaption", "spur"]
    broker = SecretBroker()
    stored = import_selected(broker, source, ["adaption"], {"adaption": "Adaption"})
    assert list(stored) == ["adaption"] and broker.get("Adaption") == "activa"
    assert not broker.has_key("spur")


def test_variables_of_other_programs(tmp_path):
    env = tmp_path / ".config/isymotron/keys.env"
    env.parent.mkdir(parents=True)
    env.write_text("# nota\nNVIDIA_NIM_API_KEY='clave-n'\nexport SPUR_API_KEY=clave-s\nOTRA=1\n", encoding="utf-8")
    assert provider_names(_source(tmp_path, "isymotron")) == ["nvidia", "spur"]
    _write(tmp_path / ".qwen/settings.json", {"env": {"XAI_API_KEY": "clave-x", "MODO": "a"}})
    assert provider_names(_source(tmp_path, "qwen")) == ["xai"]
    _write(tmp_path / ".config/crush/crush.json", {"providers": {
        "venice": {"api_key": "clave-v"}, "nvidia": {"api_key": "$NVIDIA_API_KEY"}}})
    assert provider_names(_source(tmp_path, "crush")) == ["venice"]  # a variable's name is not a key


def test_a_broken_store_does_not_hide_the_others(tmp_path):
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    db.write_text("no es una base de datos", encoding="utf-8")
    _write(tmp_path / ".local/share/opencode/auth.json", {"groq": {"type": "api", "key": "clave-g"}})
    assert provider_names(_source(tmp_path, "opencode")) == ["groq"]


def test_connection_comes_from_what_is_known_and_never_in_the_clear(tmp_path):
    _write(tmp_path / ".config/opencode/opencode.json", {"provider": {
        "adaption": {"models": {"gemma-4-26b-a4b-it": {}}},
        "xkiro": {"settings": {"baseURL": "https://xkiro.example/v1"}, "models": {"m": {}}},
        "local": {"settings": {"baseURL": "http://10.0.0.4/v1"}}}})
    source = _source(tmp_path, "openisy")
    assert connection_for(source, "adaption") == {
        "provider": "openai-compatible", "endpoint": "https://api.prod.adaptionlabs.ai/api/v1", "models": ["gemma-4-26b-a4b-it"]}
    assert connection_for(source, "xkiro")["endpoint"] == "https://xkiro.example/v1"
    assert connection_for(source, "local") == {} and connection_for(source, "desconocido") == {}


def test_reuses_the_connection_that_already_exists():
    configured = {"SPUR": {"endpoint": "https://ai.spuric.com/v1"}, "mi nvidia": {"endpoint": "https://integrate.api.nvidia.com/v1"}}
    assert existing_connection(configured, "spur") == "SPUR"
    assert existing_connection(configured, "nvidia", "https://integrate.api.nvidia.com/v1/") == "mi nvidia"
    assert existing_connection(configured, "groq", "") == ""


def test_first_model_is_one_that_can_chat():
    assert default_model(["ya-no-existe"], ["text-embedding-3", "glm-5"]) == "glm-5"
    assert default_model([], ["amazon/ergo", "beam-contributor", "qwen4-35b"]) == "qwen4-35b"
    assert default_model(["glm-5"], []) == "glm-5" and default_model([], []) == ""


def test_dialog_lists_programs_then_providers_and_never_a_value(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from ui.key_import_dialog import KeyImportDialog
    _credentials_db(tmp_path / ".local/share/opencode/opencode-local.db", [
        ("adaption", {"type": "key", "key": "secreto-a"}, 1, 5), ("spur", {"type": "key", "key": "secreto-s"}, 1, 5)])
    dialog = KeyImportDialog([_source(tmp_path, "openisy")], {"SPUR": {"endpoint": "https://ai.spuric.com/v1"}}, lambda name: False)
    texts = [dialog.programs.item(0).text()] + [dialog.providers.item(i).text() for i in range(dialog.providers.count())]
    assert texts == ["OpenISy · 2", "adaption · crea su conexión", "spur · conexión sin clave"]
    assert not dialog.accept_button.isEnabled()
    dialog.providers.item(1).setCheckState(Qt.CheckState.Checked)
    assert dialog.accept_button.isEnabled() and dialog.plan()["spur"]["name"] == "SPUR"
    assert "secreto" not in repr(dialog.plan()) + "".join(texts)
    dialog.deleteLater()
