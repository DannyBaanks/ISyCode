"""Runtime configuration and dependency discovery for ISyCode."""
from __future__ import annotations

import os
import tempfile
import stat
import hashlib
from importlib import import_module
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from isycode.platform_storage import storage


PACKAGE_ROOT = Path(__file__).resolve().parent
_SOURCE_ROOT = PACKAGE_ROOT.parent
PROJECT_ROOT = (
    _SOURCE_ROOT.parent
    if (_SOURCE_ROOT.parent / "pyproject.toml").is_file()
    else _SOURCE_ROOT
)
_MAX_PROVIDER_KEY_BYTES = 16 * 1024
_MAX_KEY_STORE_BYTES = 256 * 1024


class ConfigurationError(RuntimeError):
    """A required local configuration value is missing or invalid."""


@dataclass(frozen=True)
class WorkspaceIdentity:
    """Logical workspace identity, independent of launch location and grants."""

    launch_dir: Path
    workspace_root: Path
    workspace_root_source: Literal["isyroot", "fallback"]


def gateway_workspace_id(workspace_root: Path) -> str:
    """Return the non-secret Gateway binding label for one canonical workspace.

    The label binds the remote semantic service to this logical root. It is
    deliberately not a grant, proof of a shared filesystem, or credential.
    An explicit environment override remains available for operator-managed
    deployments and fixtures.
    """
    override = os.environ.get("ISYCODE_GATEWAY_WORKSPACE_ID", "").strip()
    if override:
        return override
    root = Path(workspace_root).expanduser().resolve(strict=True)
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:32]
    return f"isyco-ws-{digest}"


def discover_workspace_identity(launch_dir: Path | None = None) -> WorkspaceIdentity:
    """Resolve the nearest regular .isyroot marker, or fall back to launch cwd.

    All paths are canonicalized before walking, so a symlinked launch path is
    treated as its real location. A marker must itself be a regular file; a
    symlink named .isyroot is not an identity boundary.
    """
    requested = launch_dir if launch_dir is not None else Path.cwd()
    try:
        launch = requested.expanduser().resolve(strict=True)
    except OSError as exc:
        raise ConfigurationError(f"Could not resolve launch directory: {exc}") from exc
    if not launch.is_dir():
        raise ConfigurationError(f"Launch directory is not a directory: {launch}")
    current = launch
    while True:
        marker = current / ".isyroot"
        try:
            metadata = marker.lstat()
        except FileNotFoundError:
            metadata = None
        except OSError as exc:
            raise ConfigurationError(f"Could not inspect workspace marker: {exc}") from exc
        if metadata is not None and stat.S_ISREG(metadata.st_mode) and metadata.st_size == 0:
            return WorkspaceIdentity(launch, current.resolve(strict=True), "isyroot")
        parent = current.parent
        if parent == current:
            break
        current = parent
    return WorkspaceIdentity(launch, launch, "fallback")


NVIDIA_NEMOTRON_550B = "nvidia/nemotron-3-ultra-550b-a55b"


def provider_default_model(provider_name: str) -> str | None:
    """Return ISyCode's NVIDIA NIM default without overriding a user model."""
    if provider_name.casefold() != "nvidia":
        return None
    active = os.environ.get("ISYCODE_PROVIDER", os.environ.get(
        "ISYMOTRON_PROVIDER", "nebius")).casefold()
    if active == "nvidia" and (os.environ.get("ISYCODE_MODEL") or os.environ.get("ISYMOTRON_MODEL")):
        return None
    return NVIDIA_NEMOTRON_550B


def find_isymotron_root() -> Path:
    """Find the sibling IsyMotron checkout or use an explicit override."""
    configured = os.environ.get("ISYMOTRON_ROOT")
    candidates = [Path(configured).expanduser()] if configured else []
    candidates.append(PROJECT_ROOT.parent / "IsyMotron")

    for candidate in candidates:
        root = candidate.resolve()
        if (root / "agents" / "planner.py").is_file() and (root / "core").is_dir():
            return root

    expected = candidates[0] if configured else PROJECT_ROOT.parent / "IsyMotron"
    raise ConfigurationError(
        "IsyMotron was not found. Set ISYMOTRON_ROOT to its checkout; "
        f"the default sibling path checked was {expected}."
    )


def _read_key_store_text(path: Path) -> str:
    """Read the legacy key store through a verified private handle on Windows."""
    if os.name != "nt":
        return path.read_text(encoding="utf-8")

    # Existing fallback stores predate native ACL enforcement. Repair only a
    # store owned by this user; WindowsStorage rejects foreign owners and every
    # reparse point in the path before changing or opening anything.
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
            or metadata.st_size > _MAX_KEY_STORE_BYTES):
        raise ConfigurationError(
            "The IsyMotron key store is not a bounded private regular file."
        )
    try:
        storage.ensure_directory(path.parent, repair=True)
        if not storage.private(path):
            storage.protect(path)
        flags = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        raise ConfigurationError(
            "The IsyMotron key store is not private or has an unsafe path."
        ) from exc

    try:
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or before.st_size > _MAX_KEY_STORE_BYTES
                    or not storage.private_child(path, fd=stream.fileno())):
                raise ConfigurationError(
                    "The IsyMotron key store is not a bounded private regular file."
                )
            content = stream.read(_MAX_KEY_STORE_BYTES + 1)
            after = os.fstat(stream.fileno())
            revision_before = (
                before.st_dev, before.st_ino, before.st_size,
                before.st_mtime_ns, before.st_ctime_ns,
            )
            revision_after = (
                after.st_dev, after.st_ino, after.st_size,
                after.st_mtime_ns, after.st_ctime_ns,
            )
            if (revision_after != revision_before
                    or not storage.private_child(path, fd=stream.fileno())):
                raise ConfigurationError(
                    "The IsyMotron key store changed while it was being read."
                )
    except ConfigurationError:
        raise
    except OSError as exc:
        raise ConfigurationError("Could not safely read the IsyMotron key store.") from exc

    if len(content) > _MAX_KEY_STORE_BYTES:
        raise ConfigurationError("The IsyMotron key store exceeds its size limit.")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigurationError("The IsyMotron key store is not valid UTF-8.") from exc


def load_api_key(provider_name: str | None = None) -> str:
    """Load the selected provider key from env or IsyMotron's external store."""
    active_provider = os.environ.get("ISYCODE_PROVIDER", os.environ.get(
        "ISYMOTRON_PROVIDER", "nebius")).casefold()
    selected_provider = (provider_name or active_provider).casefold()
    # Generic overrides describe only the active provider. Explicit provider
    # lookups (for example, the Roundtrip reviewer) resolve their own key.
    generic_override_applies = (
        provider_name is None or selected_provider == active_provider)
    if generic_override_applies:
        value = os.environ.get("ISYMOTRON_API_KEY", "").strip()
        if value:
            return value
    configured_file = (os.environ.get("ISYMOTRON_API_KEY_FILE")
                       if generic_override_applies else None)
    if configured_file:
        key_file = Path(configured_file).expanduser()
    else:
        provider = selected_provider
        from isycode.providers import provider_key_envs
        key_envs = provider_key_envs(provider)
        if not key_envs:
            return ""
        for env_name in key_envs:
            provider_value = os.environ.get(env_name, "").strip()
            if provider_value:
                return provider_value

        store_path = key_store_path()
        try:
            stored_values: dict[str, str] = {}
            for line in _read_key_store_text(store_path).splitlines():
                name, separator, stored = line.partition("=")
                key_name = name.strip()
                if separator and key_name in key_envs and stored.strip():
                    stored_values.setdefault(key_name, stored.strip())
            for env_name in key_envs:
                if env_name in stored_values:
                    return stored_values[env_name]
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ConfigurationError(
                f"Could not read the IsyMotron key store: {exc}"
            ) from exc

        # Backwards compatibility with the original ISyCode NVIDIA key file.
        if provider == "nvidia":
            legacy_home = Path(
                os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
            )
            legacy_file = legacy_home / "isycode" / "NVAPI.txt"
            if not legacy_file.is_file():
                return ""
            key_file = legacy_file
        else:
            return ""

    try:
        value = key_file.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise ConfigurationError(
            f"The configured API key file does not exist: {key_file}"
        ) from exc
    except OSError as exc:
        raise ConfigurationError(f"Could not read the configured API key file: {exc}") from exc

    if not value:
        raise ConfigurationError(f"The API key file is empty: {key_file}")
    return value


def key_store_path() -> Path:
    """Return the external IsyMotron key store used by the sibling runtime."""
    override = os.environ.get("ISYMOTRON_KEY_STORE")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "isymotron" / "keys.env"


def credential_state(provider_name: str) -> str:
    """Describe credential presence without exposing its value."""
    preset = _provider_preset(provider_name)
    if not preset.get("key_required", True):
        return "optional"
    from isycode.providers import provider_key_envs
    key_envs = provider_key_envs(provider_name)
    generic_override_applies = (
        provider_name.casefold() == os.environ.get(
            "ISYMOTRON_PROVIDER", "nebius").casefold()
        and bool(os.environ.get("ISYMOTRON_API_KEY")))
    if any(os.environ.get(env_name, "").strip() for env_name in key_envs) or generic_override_applies:
        return "environment"
    if (provider_name.casefold() == os.environ.get(
            "ISYMOTRON_PROVIDER", "nebius").casefold()
            and os.environ.get("ISYMOTRON_API_KEY_FILE")):
        try:
            if Path(os.environ["ISYMOTRON_API_KEY_FILE"]).expanduser().read_text(
                    encoding="utf-8").strip():
                return "environment"
        except FileNotFoundError:
            pass
        except OSError:
            return "unavailable"
    try:
        for line in _read_key_store_text(key_store_path()).splitlines():
            name, separator, value = line.partition("=")
            if separator and name.strip() in key_envs and value.strip():
                return "stored"
    except FileNotFoundError:
        pass
    except (ConfigurationError, OSError):
        return "unavailable"
    if provider_name == "nvidia":
        legacy = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        try:
            if (legacy / "isycode" / "NVAPI.txt").read_text(encoding="utf-8").strip():
                return "legacy"
        except (FileNotFoundError, OSError):
            pass
    return "missing"


def save_api_key(provider_name: str, value: str) -> Path:
    """Atomically store a provider key outside the repo with native privacy."""
    preset = _provider_preset(provider_name)
    if not preset.get("key_required", True):
        raise ConfigurationError(f"{provider_name} does not require an API key.")
    key_env = preset["key_env"]
    secret = value.strip()
    if not secret or "\n" in secret or "\r" in secret:
        raise ConfigurationError("Enter a non-empty single-line API key.")
    if (os.name == "nt"
            and len(secret.encode("utf-8")) > _MAX_PROVIDER_KEY_BYTES):
        raise ConfigurationError("The API key is too long.")
    target = key_store_path()
    try:
        if os.name == "nt":
            storage.ensure_directory(target.parent, repair=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if target.is_symlink():
                raise ConfigurationError("Refusing to replace a symbolic-link credential store.")
        try:
            existing = _read_key_store_text(target).splitlines()
        except FileNotFoundError:
            existing = []
        updated = []
        found = False
        for line in existing:
            name, separator, _ = line.partition("=")
            if separator and name.strip() == key_env:
                if not found:
                    updated.append(f"{key_env}={secret}")
                    found = True
            else:
                updated.append(line)
        if not found:
            updated.append(f"{key_env}={secret}")
        payload = ("\n".join(updated) + "\n").encode("utf-8")
        if os.name == "nt" and len(payload) > _MAX_KEY_STORE_BYTES:
            raise ConfigurationError("The IsyMotron key store exceeds its size limit.")
        fd, temporary = tempfile.mkstemp(prefix=".keys-", dir=target.parent, text=False)
        temporary_path = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as handle:
                if os.name == "nt":
                    storage.protect(temporary_path)
                    if not storage.private_child(temporary_path, fd=handle.fileno()):
                        raise ConfigurationError(
                            "The temporary IsyMotron key store is not private."
                        )
                else:
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
                if (os.fstat(handle.fileno()).st_size != len(payload)
                        or (os.name == "nt" and not storage.private_child(
                            temporary_path, fd=handle.fileno()))):
                    raise ConfigurationError(
                        "The temporary IsyMotron key store could not be verified."
                    )
            if os.name == "nt":
                storage.ensure_directory(target.parent)
                storage.replace(temporary_path, target)
                storage.sync_directory(target.parent)
                if _read_key_store_text(target).encode("utf-8") != payload:
                    raise ConfigurationError(
                        "The saved IsyMotron key store could not be verified."
                    )
            else:
                os.replace(temporary, target)
                target.chmod(0o600)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    except ConfigurationError:
        raise
    except (OSError, ValueError) as exc:
        raise ConfigurationError("Could not save the key in IsyMotron's external store.") from exc
    return target


def _provider_preset(provider_name: str) -> dict:
    """Resolve first-party provider metadata, retaining legacy adapter fallback."""
    try:
        from isycode.providers import PRESETS as ISYCODE_PRESETS
        preset = ISYCODE_PRESETS.get(provider_name.casefold())
        if preset is not None:
            return preset
    except ImportError:
        pass
    try:
        PRESETS = import_module("agents.provider").PRESETS
        return PRESETS[provider_name.casefold()]
    except (ImportError, KeyError) as exc:
        raise ConfigurationError(f"Unknown provider: {provider_name}") from exc


def isymotron_provider_available(provider_name: str) -> bool:
    """Return whether the optional legacy planner adapter knows this provider."""
    try:
        PRESETS = import_module("agents.provider").PRESETS
    except ImportError:
        return False
    return provider_name.casefold() in PRESETS
