"""Bring API keys from other installed terminals, names first, values last.

Discovery only ever surfaces provider *names*. Secret values are read and
copied into the SecretBroker only for the providers the user explicitly
selected and accepted, and are never returned, logged or displayed.
OAuth records are excluded by parse_api_credentials, as before.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from core.secret_broker import parse_api_credentials


@dataclass(frozen=True)
class KeySource:
    id: str
    label: str
    binary: str
    candidates: tuple[Path, ...]

    @property
    def path(self) -> Path | None:
        return next((p for p in self.candidates if p.is_file()), None)

    @property
    def installed(self) -> bool:
        return shutil.which(self.binary) is not None or self.path is not None


def _home() -> Path:
    return Path.home()


def key_sources(home: Path | None = None, environ: dict | None = None) -> tuple[KeySource, ...]:
    home = home or _home()
    env = environ if environ is not None else os.environ
    data = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    return (
        KeySource("openisy", "OpenISy / ISyCode terminal", "isycode", (
            config / "openisy/auth.json", data / "openisy/auth.json",
            config / "isycode/auth.json", data / "isycode/auth.json",
        )),
        KeySource("opencode", "opencode", "opencode", (data / "opencode/auth.json",)),
        KeySource("codex", "Codex", "codex", (home / ".codex/auth.json",)),
        KeySource("claude-code", "Claude Code", "claude", (
            home / ".claude/.credentials.json", home / ".claude/auth.json",
        )),
    )


def installed_sources(home: Path | None = None, environ: dict | None = None) -> list[KeySource]:
    return [s for s in key_sources(home, environ) if s.installed]


def _credentials(path: Path) -> dict[str, str]:
    """API records of one auth file, including Codex's OPENAI_API_KEY shape."""
    keys = {n: k for n, k in parse_api_credentials(path).items() if not n.endswith("_API_KEY")}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return keys
    if isinstance(data, dict):
        value = data.get("OPENAI_API_KEY")
        if isinstance(value, str) and value.strip() and "openai" not in keys:
            keys["openai"] = value.strip()
    return keys


def provider_names(source: KeySource) -> list[str]:
    """Names only: the caller never receives a secret value from discovery."""
    if source.path is None:
        return []
    try:
        return sorted(_credentials(source.path))
    except (OSError, ValueError):
        return []


def import_selected(broker, source: KeySource, selected) -> dict[str, str]:
    """Copy only the accepted providers into the broker; returns name -> storage."""
    wanted = {name for name in selected if isinstance(name, str)}
    if source.path is None or not wanted:
        return {}
    return {name: broker.set(name, key)
            for name, key in _credentials(source.path).items() if name in wanted}
