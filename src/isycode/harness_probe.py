"""Shell-free Multi Harness CLI probes and root validation."""
from __future__ import annotations

import asyncio
import os
import signal
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from isycode.harness_graph import CATALOG_IDS
from isycode.workspace_setup import broad_workspace_reason
from isycode.winfs import is_link


@dataclass(frozen=True)
class HarnessCatalogEntry:
    harness_id: str
    executables: tuple[str, ...]
    dotfolder: str
    # Extra environment for the `--version` probe only. Some CLIs self-update
    # when run; the probe must stay read-only, so they get their opt-out here.
    probe_env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ProbeResult:
    harness_id: str
    executable: Path | None
    answered: bool
    version_line: str


CATALOG: dict[str, HarnessCatalogEntry] = {
    "crush": HarnessCatalogEntry("crush", ("crush",), ".crush"),
    "qwen": HarnessCatalogEntry("qwen", ("qwen",), ".qwen"),
    "opencode": HarnessCatalogEntry("opencode", ("opencode",), ".opencode"),
    "claude": HarnessCatalogEntry("claude", ("claude",), ".claude"),
    "codex": HarnessCatalogEntry("codex", ("codex",), ".codex"),
    "grok": HarnessCatalogEntry("grok", ("grok",), ".grok"),
    "hermes": HarnessCatalogEntry("hermes", ("hermes",), ".hermes"),
    "fx": HarnessCatalogEntry("fx", ("fx",), ".fx"),
    "openclaw": HarnessCatalogEntry("openclaw", ("openclaw",), ".openclaw"),
    "pi": HarnessCatalogEntry("pi", ("pi",), ".pi"),
    "kimi": HarnessCatalogEntry("kimi", ("kimi",), ".kimi-code"),
    "cursor": HarnessCatalogEntry("cursor", ("cursor-agent", "cursor"), ".cursor"),
    "copilot": HarnessCatalogEntry("copilot", ("copilot",), ".copilot"),
    # `command-code --version` installs pending updates (1.74.1 -> 1.77.0 seen
    # 2026-10-07); COMMANDCODE_SKIP_UPDATES gates both its check and its apply.
    "commandcode": HarnessCatalogEntry(
        "commandcode", ("command-code",), ".commandcode",
        probe_env=(("COMMANDCODE_SKIP_UPDATES", "1"),),
    ),
    "kilo": HarnessCatalogEntry("kilo", ("kilo", "kilocode"), ".config/kilo"),
}

if tuple(CATALOG) != CATALOG_IDS:  # checked-in data must not silently reorder the UI.
    raise RuntimeError("Multi Harness catalog order drifted")


def _resolved_executable(name: str) -> Path | None:
    found = shutil.which(name)
    if not found:
        return None
    try:
        path = Path(found).resolve(strict=True)
        info = path.stat()
    except (OSError, RuntimeError):
        return None
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        return None
    return path


def _public_version_line(output: bytes) -> str:
    try:
        text = output.decode("utf-8", errors="strict")
    except UnicodeError:
        return ""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not first:
        return ""
    first = first[:120]
    if "@" in first or (" " not in first and len(first) > 80):
        return ""
    return first


# A `--version` probe runs third-party code with the user's permissions.
# It must never inherit the full host environment: discovery used to pass
# env=None (full inheritance), which handed planted PATH binaries every
# credential in the process environment (finding acf_83c03376). The probe
# now gets a minimal scrubbed environment; `probe_env` entries are layered
# on top.
_SAFE_ENV_KEYS = (
    "PATH", "HOME", "LANG", "LC_ALL", "TERM",
    "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TMP", "TEMP",
)


def _scrubbed_env(extra: tuple[tuple[str, str], ...] = ()) -> dict[str, str] | None:
    if os.name != "posix":
        return {**{key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ},
                **dict(extra)}
    # POSIX: keep only allow-listed keys; never inherit anything else.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TERM")
           if key in os.environ}
    env.update(dict(extra))
    return env


def _run_probe(path: Path, *, timeout: float, env: tuple[tuple[str, str], ...] = ()) -> tuple[bool, str]:
    if timeout <= 0 or timeout > 10:
        raise ValueError("probe timeout is outside the allowed range")
    process = None
    try:
        process = subprocess.Popen(
            [str(path), "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            env=_scrubbed_env(env),
            start_new_session=(os.name == "posix"),
        )
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if process is not None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                elif process.poll() is None:
                    process.kill()
            except ProcessLookupError:
                pass
            # A child may have inherited stdout, even after the probed CLI
            # exits. Never wait indefinitely for that pipe to close.
            try:
                process.communicate(timeout=0.5)
            except subprocess.TimeoutExpired:
                if process.stdout is not None:
                    process.stdout.close()
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        return False, ""
    except OSError:
        return False, ""
    if process.returncode != 0 or len(output) > 4096:
        return False, ""
    line = _public_version_line(output)
    return bool(line), line


def probe_one(executable_name: str, *, timeout: float = 3.0) -> ProbeResult:
    """Resolve one executable name on PATH without executing it.

    Discovery is static: a PATH match is reported as `installed` with its
    resolved path; `answered` stays False until the user explicitly runs the
    `--version` probe via `verify_probe`. Executing PATH-selected binaries
    automatically let a planted executable run with host permissions
    (finding acf_83c03376).
    """
    path = _resolved_executable(executable_name)
    if path is None:
        return ProbeResult(executable_name, None, False, "")
    return ProbeResult(executable_name, path, False, "")


def verify_probe(result: ProbeResult, *, timeout: float = 3.0) -> ProbeResult:
    """Run the explicit `--version` probe for an already-resolved executable.

    Called only from an explicit user action (never from discovery). The
    executable still runs with the user's permissions; the scrubbed
    environment limits inherited credential exposure.
    """
    if result.executable is None:
        return result
    entry = CATALOG.get(result.harness_id)
    env = entry.probe_env if entry is not None else ()
    answered, line = _run_probe(result.executable, timeout=timeout, env=env)
    return ProbeResult(result.harness_id, result.executable, answered, line)


def probe_catalog_entry(harness_id: str, *, timeout: float = 3.0) -> ProbeResult:
    """Resolve one catalog entry's first PATH match without executing it."""
    entry = CATALOG.get(harness_id)
    if entry is None:
        raise ValueError("unknown harness id")
    for executable_name in entry.executables:
        path = _resolved_executable(executable_name)
        if path is None:
            continue
        # First PATH match wins, matching the previous resolution order, but
        # no binary is executed during discovery.
        return ProbeResult(harness_id, path, False, "")
    return ProbeResult(harness_id, None, False, "")


async def probe_catalog(*, timeout: float = 3.0) -> dict[str, ProbeResult]:
    """Resolve all catalog harnesses on PATH concurrently; never execute.

    Static discovery: each result reports the resolved executable path with
    `answered=False`. Version verification is a separate explicit user
    action (`verify_probe`).
    """
    results = await asyncio.gather(*(
        asyncio.to_thread(probe_catalog_entry, harness_id, timeout=timeout)
        for harness_id in CATALOG_IDS
    ))
    return {result.harness_id: result for result in results}


def unlock_dotfolder(result: ProbeResult, *, home: Path | None = None) -> Path | None:
    """Return the harness's real dotfolder when its binary is present.

    Requires only static presence (resolved executable on PATH plus a real
    dotfolder): discovery no longer executes the binary, so `answered` is no
    longer a precondition for reading configuration evidence.
    """
    if result.executable is None or result.harness_id not in CATALOG:
        return None
    base = Path(home) if home is not None else Path.home()
    candidate = base / CATALOG[result.harness_id].dotfolder
    try:
        info = candidate.lstat()
        if not stat.S_ISDIR(info.st_mode) or is_link(candidate):
            return None
        resolved = candidate.resolve(strict=True)
        if resolved != candidate.absolute():
            return None
    except (OSError, RuntimeError):
        return None
    return resolved


def _has_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            if is_link(current):
                return True
        except OSError:
            return True
    return False


def validate_picked_root(candidate: Path) -> Path:
    """Validate one explicit harness root without granting workspace authority."""
    try:
        lexical = Path(os.path.abspath(os.fspath(candidate.expanduser())))
        os.fspath(lexical).encode("utf-8", errors="strict")
        info = lexical.lstat()
        if not stat.S_ISDIR(info.st_mode) or _has_symlink_component(lexical):
            raise ValueError("selected root must be a real directory without symlinks")
        resolved = lexical.resolve(strict=True)
        if resolved != lexical:
            raise ValueError("selected root changed while resolving")
    except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
        raise ValueError("selected harness folder is unavailable or unsafe") from exc

    home = Path.home().expanduser().resolve(strict=True)
    rejected = {home, home / ".config", home / ".local", home / ".local" / "share"}
    if resolved in rejected or resolved == Path(resolved.anchor) or resolved in home.parents:
        raise ValueError("selected harness folder is too broad")
    # broad_workspace_reason also rejects temp roots and mount points.
    if broad_workspace_reason(resolved) is not None:
        raise ValueError("selected harness folder is too broad")
    return resolved


__all__ = [
    "CATALOG", "HarnessCatalogEntry", "ProbeResult", "probe_catalog", "probe_catalog_entry",
    "probe_one", "unlock_dotfolder", "validate_picked_root", "verify_probe",
]
