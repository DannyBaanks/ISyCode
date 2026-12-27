"""Bring API keys from other installed programs: names first, values last.

Discovery surfaces only the *names* of programs and providers. A value is read and copied
into the SecretBroker only for the providers the person ticked and accepted; it is never
returned, logged or displayed. OAuth sessions are not API keys and stay where they are.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from core.secret_broker import parse_api_credentials

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_KEY_VARIABLE = re.compile(r"([A-Z][A-Z0-9_]*?)(?:_NIM)?_API_KEY")
_MAX_FILE = 4_000_000


@dataclass(frozen=True)
class KeySource:
    id: str
    label: str
    binary: str
    # (kind, file): how each file of this program stores its keys.
    stores: tuple[tuple[str, Path], ...]
    # Files with the endpoint and models of the providers the person added there.
    settings: tuple[Path, ...] = ()

    @property
    def path(self) -> Path | None:
        return next((path for _kind, path in self.stores if path.is_file()), None)

    @property
    def installed(self) -> bool:
        return self.path is not None or shutil.which(self.binary) is not None


def key_sources(home: Path | None = None, environ: dict | None = None) -> tuple[KeySource, ...]:
    home = home or Path.home()
    env = environ if environ is not None else os.environ
    data = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    state = Path(env.get("XDG_STATE_HOME") or home / ".local/state")
    opencode = (config / "opencode/opencode.json", config / "opencode/opencode.jsonc")
    return (
        KeySource("openisy", "OpenISy", "openisy", (
            ("table", data / "opencode/opencode-local.db"),
            ("records", config / "openisy/auth.json"), ("records", data / "openisy/auth.json"),
        ), opencode),
        KeySource("isycode", "ISyCode terminal", "isycode", (
            ("vault", state / "isycode/credentials.sqlite3"),
            ("records", config / "isycode/auth.json"), ("records", data / "isycode/auth.json"),
        )),
        KeySource("opencode", "opencode", "opencode", (
            ("table", data / "opencode/opencode.db"), ("records", data / "opencode/auth.json"),
        ), opencode),
        KeySource("kilo", "Kilo Code", "kilo", (
            ("table", data / "kilo/kilo.db"), ("records", data / "kilo/auth.json"),
        ), (config / "kilo/kilo.json", config / "kilo/opencode.json")),
        KeySource("crush", "Crush", "crush", (
            ("providers", data / "crush/crush.json"), ("providers", config / "crush/crush.json"),
        ), (config / "crush/crush.json", data / "crush/crush.json")),
        KeySource("qwen", "Qwen Code", "qwen", (("env-json", home / ".qwen/settings.json"),)),
        KeySource("pi", "Pi", "pi", (("records", home / ".pi/agent/auth.json"),)),
        KeySource("isymotron", "ISyMotron", "isymotron", (("env", config / "isymotron/keys.env"),)),
        KeySource("codex", "Codex", "codex", (("records", home / ".codex/auth.json"),)),
        KeySource("claude-code", "Claude Code", "claude", (
            ("records", home / ".claude/.credentials.json"), ("records", home / ".claude/auth.json"),
        )),
    )


def installed_sources(home: Path | None = None, environ: dict | None = None) -> list[KeySource]:
    """Programs with their folder here, those that hold some API key first."""
    found = [source for source in key_sources(home, environ) if source.installed]
    return sorted(found, key=lambda source: not provider_names(source))


# -- readers: every one answers {provider: key} and lets nothing else out ---------------

def _clean(name, key) -> tuple[str, str] | None:
    if not isinstance(name, str) or not isinstance(key, str) or not _NAME.fullmatch(name):
        return None
    key = key.strip().removeprefix("Bearer ").strip()
    # "$NVIDIA_API_KEY" points at a variable: it is not a key.
    return (name, key) if key and not key.startswith("$") and key.isprintable() else None


def _json(path: Path) -> dict:
    if path.stat().st_size > _MAX_FILE:
        raise ValueError("Archivo demasiado grande.")
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except ValueError:
        if path.suffix != ".jsonc":
            raise
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", re.sub(r"^\s*//.*$", "", text, flags=re.M)))
    if not isinstance(data, dict):
        raise ValueError("El archivo debe contener un mapa.")
    return data


def _variables(pairs) -> dict[str, str]:
    """NVIDIA_NIM_API_KEY belongs to nvidia."""
    found = {}
    for name, key in pairs:
        match = _KEY_VARIABLE.fullmatch(str(name))
        row = _clean(match[1].lower().replace("_", "-"), key) if match and len(match[1]) <= 24 else None
        if row:
            found.setdefault(*row)
    return found


def _read_records(path: Path) -> dict[str, str]:
    """auth.json of the opencode family, and Codex's OPENAI_API_KEY."""
    keys = {name: key for name, key in parse_api_credentials(path).items() if not name.endswith("_API_KEY")}
    for name, key in _variables(_json(path).items()).items():
        keys.setdefault(name, key)
    return keys


def _open(path: Path) -> sqlite3.Connection:
    # Read-only: the program may be open, and its database is not ours to touch.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)


def _read_table(path: Path) -> dict[str, str]:
    """The credential table of OpenISy, opencode and Kilo: the active key of each provider."""
    with closing(_open(path)) as db:
        rows = db.execute("SELECT integration_id, value, active FROM credential "
                          "ORDER BY COALESCE(active, 0) DESC, time_updated DESC").fetchall()
    keys = {}
    for name, value, _active in rows:
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        if isinstance(record, dict) and record.get("type") in {"key", "api"}:
            row = _clean(name, record.get("key"))
            if row:
                keys.setdefault(*row)
    return keys


def _read_vault(path: Path) -> dict[str, str]:
    """The terminal keeps names in SQLite and each key in the system keyring."""
    with closing(_open(path)) as db:
        rows = db.execute("SELECT id, service FROM credentials WHERE revoked_at IS NULL "
                          "ORDER BY created_at DESC").fetchall()
    return {service: key_id for key_id, service in reversed(rows) if _NAME.fullmatch(str(service))}


def _vault_secret(key_id: str) -> str:
    try:
        import keyring
        return keyring.get_password("isycode.api-key", key_id) or ""
    except Exception:
        # Never include keyring exception text: some backends echo secrets.
        return ""


def _read_providers(path: Path) -> dict[str, str]:
    rows = (_clean(name, value.get("api_key")) for name, value in (_json(path).get("providers") or {}).items()
            if isinstance(value, dict))
    return dict(row for row in rows if row)


def _read_env_json(path: Path) -> dict[str, str]:
    return _variables((_json(path).get("env") or {}).items())


def _read_env(path: Path) -> dict[str, str]:
    lines = (line.strip().removeprefix("export ").partition("=") for line in path.read_text(encoding="utf-8").splitlines())
    return _variables((name.strip(), value.strip().strip("'\"")) for name, mark, value in lines if mark)


_READERS = {"records": _read_records, "table": _read_table, "vault": _read_vault,
            "providers": _read_providers, "env-json": _read_env_json, "env": _read_env}


def _credentials(source: KeySource) -> dict[str, tuple[str, str]]:
    """provider -> (kind, key). The first store that has a provider wins."""
    found: dict[str, tuple[str, str]] = {}
    for kind, path in source.stores:
        if not path.is_file():
            continue
        try:
            for name, key in _READERS[kind](path).items():
                found.setdefault(name, (kind, key))
        except (OSError, ValueError, sqlite3.Error):
            continue  # One unreadable store must not hide the others.
    return found


def provider_names(source: KeySource) -> list[str]:
    """Names only: the caller never receives a secret value from discovery."""
    return sorted(_credentials(source), key=str.casefold)


def import_selected(broker, source: KeySource, selected, names: dict[str, str] | None = None) -> dict[str, str]:
    """Copy only the accepted providers into the broker; returns name -> storage.

    ``names`` says under which connection each one is kept, when it already has one.
    """
    wanted = {name for name in selected if isinstance(name, str)}
    if not wanted:
        return {}
    stored = {}
    for name, (kind, key) in _credentials(source).items():
        if name not in wanted:
            continue
        secret = _vault_secret(key) if kind == "vault" else key
        if secret:
            stored[name] = broker.set((names or {}).get(name, name), secret)
    return stored


# -- the connection that uses the key ---------------------------------------------------

def connection_for(source: KeySource, provider: str) -> dict:
    """{"provider", "endpoint", "models"} of a provider, or {} when its address is unknown."""
    from core.provider_service import PRESETS
    endpoint, models, protocol = "", [], "openai-compatible"
    for path in source.settings:
        try:
            data = _json(path)
        except (OSError, ValueError):
            continue
        block = data.get("provider") or data.get("providers")
        entry = block.get(provider) if isinstance(block, dict) else None
        if not isinstance(entry, dict):
            continue
        for place in (entry.get("settings"), entry.get("options"), entry):
            if isinstance(place, dict):
                endpoint = endpoint or str(place.get("baseURL") or place.get("base_url") or "")
        listed = entry.get("models")
        models += [str(row.get("id", "")) if isinstance(row, dict) else str(row) for row in listed or ()]
    known = {"gemini": "google", "kimi": "moonshot"}.get(provider.casefold(), provider.casefold())
    preset = next((row for row in PRESETS if row.id == known and row.auth == "api_key" and row.endpoint), None)
    if preset is not None:
        endpoint, protocol = preset.endpoint, preset.protocol
    if not endpoint.startswith("https://"):
        # A key never travels in the clear, nor to an address nobody wrote
        # down; the one exception is a literal loopback router (FreeLLMAPI),
        # whose local key never leaves this machine.
        import ipaddress
        from urllib.parse import urlsplit
        parsed = urlsplit(endpoint)
        try:
            loopback = parsed.scheme == "http" and ipaddress.ip_address(parsed.hostname or "").is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            return {}
    return {"provider": protocol, "endpoint": endpoint, "models": [model for model in models if model]}


def default_model(preferred, available) -> str:
    """What that program used, if the provider still has it; otherwise the first that can chat."""
    available = list(available)
    for model in preferred:
        if model in available or not available:
            return model
    other = re.compile(r"embed|whisper|tts|speech|audio|image|video|rerank|moderation|guard|transcri|ocr", re.I)
    chat = [model for model in available if not other.search(model)]
    # Alphabetical order would start a connection on whatever begins with "a": known chat families go first.
    for family in ("glm", "qwen", "deepseek", "kimi", "gpt", "claude", "gemini", "mistral", "llama", "gemma"):
        found = next((model for model in chat if family in model.casefold()), None)
        if found:
            return found
    return (chat or available or [""])[0]


def existing_connection(configured: dict, provider: str, endpoint: str = "") -> str:
    """The name of the connection this provider already has: by name, or by address."""
    for name in configured:
        if name.casefold() == provider.casefold():
            return name
    address = endpoint.rstrip("/")
    return next((name for name, row in configured.items() if address and row.get("endpoint") == address), "")


__all__ = ["KeySource", "connection_for", "default_model", "existing_connection", "import_selected", "installed_sources",
           "key_sources", "provider_names"]
