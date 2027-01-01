"""Use an authenticated local grok CLI sign-in inside ISyCode.

The access token stays in ``~/.grok/auth.json``. This module reads it only to
send a chat request. It never returns the refresh token, and it never writes
the access token into the project, the journal, or preferences.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from isycode.provider_executable import (
    bind_executable_sha256,
    executable_record_matches,
    protected_system_environment,
    provider_executable_record,
)

ISSUER = "https://auth.x.ai"
SESSION_BASE = "https://cli-chat-proxy.grok.com/v1"
SESSION_HOST = "cli-chat-proxy.grok.com"
SESSION_MODEL = "grok-4.7"
DEFAULT_CLIENT_VERSION = "1.0.92"
_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")
_CLIENT_VERSION_CACHE: dict[str, str] = {}


def auth_file() -> Path:
    from isycode.account_slots import PRIMARY_SLOT, active_slot, slot_home
    slot = active_slot("grok")
    if slot == PRIMARY_SLOT:
        return Path.home() / ".grok" / "auth.json"
    return slot_home("grok", slot) / ".grok" / "auth.json"


def auth_file_for_slot(slot: str | None = None) -> Path:
    if slot is None:
        return auth_file()
    from isycode.account_slots import PRIMARY_SLOT, active_slot, slot_home, validate_slot_name
    safe = validate_slot_name(slot)
    if safe == PRIMARY_SLOT:
        if active_slot("grok") == PRIMARY_SLOT:
            return auth_file()
        return Path.home() / ".grok" / "auth.json"
    return slot_home("grok", safe) / ".grok" / "auth.json"


def grok_executable_record(executable: str | None = None) -> dict[str, str]:
    return provider_executable_record(
        "grok", "ISYCODE_GROK_EXECUTABLE", "Grok CLI", candidate=executable)


def grok_executable() -> str:
    return grok_executable_record()["executable"]


def _mode_path() -> Path:
    from isycode.workspace_setup import state_root
    directory = state_root() / "preferences"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory / "xai-auth.json"


def xai_auth_mode() -> str:
    """``session`` uses the grok CLI sign-in. Anything else stays on the API key."""
    try:
        from isycode.workspace_setup import state_root
        path = state_root() / "preferences" / "xai-auth.json"
        info = path.lstat()
    except (OSError, ValueError):
        return "api_key"
    if not path.is_file() or info.st_size > 4096:
        return "api_key"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return "api_key"
    if isinstance(data, dict) and data.get("mode") == "session":
        return "session"
    return "api_key"


def set_xai_auth_mode(mode: str) -> None:
    if mode not in {"api_key", "session"}:
        raise ValueError("xAI auth mode is invalid")
    path = _mode_path()
    temporary = path.with_name(".xai-auth-" + os.urandom(4).hex() + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "mode": mode}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            path.chmod(0o600)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _expires(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _record(slot: str | None = None) -> dict | None:
    path = auth_file_for_slot(slot)
    try:
        info = path.lstat()
    except OSError:
        return None
    if info.st_size > 65_536 or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    for item in data.values():
        if isinstance(item, dict) and item.get("oidc_issuer") == ISSUER:
            return item
    return None


def status(slot: str | None = None) -> str:
    """``signed-in``, ``expired``, or ``missing``. Never includes credential text."""
    record = _record(slot)
    if not isinstance(record, dict) or not isinstance(record.get("key"), str) or not record["key"]:
        return "missing"
    expires = _expires(record.get("expires_at"))
    if expires is None or expires <= datetime.now(timezone.utc):
        return "expired"
    return "signed-in"


def access_token(slot: str | None = None) -> str:
    """The current access token, or empty. The refresh token is never read out."""
    live = status() if slot is None else status(slot)
    if live != "signed-in":
        return ""
    record = _record(slot)
    key = record.get("key") if isinstance(record, dict) else ""
    return key if isinstance(key, str) else ""


def _provider_process_environment() -> dict[str, str]:
    """Keep provider subprocesses off ambient PATH and code-injection variables."""
    allowed = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
        "LC_CTYPE", "TZ", "TMPDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
        "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
        "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    }
    proxies = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    env = {key: value for key, value in os.environ.items()
           if key in allowed or key.lower() in proxies}
    env.update(protected_system_environment())
    return env


def client_version() -> str:
    """Read the protected local grok CLI semver (cached), or fall back safely."""
    try:
        record = grok_executable_record()
    except (OSError, ValueError):
        return DEFAULT_CLIENT_VERSION
    executable = record["executable"]
    cache_key = f'{executable}:{record["executable_sha256"]}'
    cached = _CLIENT_VERSION_CACHE.get(cache_key)
    if cached:
        return cached
    version = DEFAULT_CLIENT_VERSION
    try:
        bind_executable_sha256(executable, record["executable_sha256"])
        proc = subprocess.run(
            [executable, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=2.0,
            check=False,
            env=_provider_process_environment(),
        )
        match = _VERSION_RE.search(f"{proc.stdout} {proc.stderr}")
        if match:
            version = match.group(1)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    _CLIENT_VERSION_CACHE[cache_key] = version
    return version


def session_headers() -> dict[str, str]:
    """Headers required by cli-chat-proxy.grok.com (avoids HTTP 426 Upgrade Required)."""
    version = client_version()
    return {
        "User-Agent": f"grok-cli/{version}",
        "x-grok-client-version": version,
        "x-grok-client-identifier": "grok-cli",
        "X-XAI-Token-Auth": "xai-grok-cli",
    }


def session_transport() -> str | None:
    """Chat base URL for a chosen Grok sign-in. API-key mode keeps api.x.ai."""
    if xai_auth_mode() == "session":
        return SESSION_BASE
    return None


async def run_login(method: str, on_line, executable: str, *,
                    executable_sha256: str,
                    executable_provenance: str,
                    slot: str | None = None) -> int:
    """Run authenticated ``grok login``. ``on_line`` sees status, never a token.

    ``executable`` is the exact program the execution owner already bound to
    the authorized request; it must still be the grok CLI discovered here, so
    a stale or swapped path fails closed before the process starts.
    """
    import asyncio
    if method not in {"device", "browser"}:
        raise ValueError("unsupported grok login")
    record = grok_executable_record(executable)
    expected = grok_executable_record()
    if not executable_record_matches(record, expected):
        raise ValueError("grok executable changed after authorization")
    if not executable_record_matches({
            "executable": record["executable"],
            "executable_sha256": executable_sha256,
            "executable_provenance": executable_provenance,
    }, record):
        raise ValueError("grok executable content changed after authorization")
    program = record["executable"]
    flag = "--device-auth" if method == "device" else "--oauth"
    exec_kwargs: dict[str, object] = {
        "stdout": asyncio.subprocess.DEVNULL,
        "stderr": asyncio.subprocess.PIPE,
        "env": _provider_process_environment(),
    }
    from isycode.account_slots import PRIMARY_SLOT, active_slot, slot_home, validate_slot_name
    target_slot = validate_slot_name(slot) if slot is not None else active_slot("grok")
    if target_slot != PRIMARY_SLOT:
        from isycode.platform_storage import storage
        isolated_home = slot_home("grok", target_slot)
        storage.ensure_directory(isolated_home, repair=True)
        storage.ensure_directory(isolated_home / ".grok", repair=True)
        storage.ensure_directory(isolated_home / ".config", repair=True)
        env = exec_kwargs["env"]
        assert isinstance(env, dict)
        env["HOME"] = str(isolated_home)
        env["USERPROFILE"] = str(isolated_home)
        env["XDG_CONFIG_HOME"] = str(isolated_home / ".config")
    bind_executable_sha256(program, record["executable_sha256"])
    proc = await asyncio.create_subprocess_exec(
        program, "login", flag,
        **exec_kwargs)

    async def _show() -> None:
        assert proc.stderr is not None
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            shown = public_login_line(line.decode("utf-8", errors="replace"))
            if shown:
                on_line(shown)

    shower = asyncio.create_task(_show())
    try:
        code = await asyncio.wait_for(proc.wait(), timeout=180)
    except asyncio.TimeoutError:
        proc.kill()
        code = 1
    await shower
    return code


def public_login_line(line: str) -> str | None:
    """A grok login status line safe to show. Drops blank lines and bare tokens."""
    text = " ".join(line.replace("\x1b", "").split())
    if not text or len(text) > 240:
        return None
    if len(text) > 80 and " " not in text:
        return None
    return text
