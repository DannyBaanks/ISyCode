"""Authenticated local executable records for local provider helpers.

Provider CLIs run with the user's host authority and can access their dedicated
credential homes.  A PATH result is therefore only eligible when an OS trust
root owns the executable and every directory that can replace it.  The content
digest is carried in action identities so approval never binds only a pathname.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import shutil
import stat


EXECUTABLE_PROVENANCE = "os-protected-installation"
_MAX_EXECUTABLE_BYTES = 512 * 1024 * 1024


def _candidate_name_matches(path: Path, command: str) -> bool:
    accepted = {command.casefold(), f"{command}.exe", f"{command}.cmd",
                f"{command}.bat"}
    return path.name.casefold() in accepted


def _path_is_os_protected(path: Path) -> bool:
    """Return whether lower-trust users cannot replace ``path`` or its parents."""
    if os.name == "nt":
        try:
            from isycode.platform_windows_git import WindowsGit
            checker = WindowsGit()
            return all(checker._trusted(item) for item in (path, *path.parents))
        except (ImportError, OSError, ValueError):
            return False
    if os.name != "posix":
        return False
    try:
        for item in (path, *path.parents):
            info = item.stat()
            if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return False
    except OSError:
        return False
    return True


def _stable_sha256(path: Path) -> str:
    flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_size < 1
                or before.st_size > _MAX_EXECUTABLE_BYTES):
            raise ValueError("provider executable is not a bounded regular file")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
        named = path.stat()
        stable = (before.st_dev, before.st_ino, before.st_size,
                  before.st_mtime_ns, before.st_ctime_ns)
        if stable != (after.st_dev, after.st_ino, after.st_size,
                      after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("provider executable changed while it was inspected")
        if (after.st_dev, after.st_ino) != (named.st_dev, named.st_ino):
            raise ValueError("provider executable path changed while it was inspected")
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def bind_executable_sha256(executable: str, expected_sha256: str | None = None) -> str:
    """Return the stable content digest, rejecting a caller-supplied mismatch."""
    if not isinstance(executable, str) or "\x00" in executable:
        raise ValueError("provider executable path is invalid")
    try:
        path = Path(executable).resolve(strict=True)
        actual = _stable_sha256(path)
    except (OSError, RuntimeError) as exc:
        raise ValueError("provider executable is unavailable") from exc
    if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or not hmac.compare_digest(actual, expected_sha256)):
        raise ValueError("provider executable content does not match its approved digest")
    return actual


def protected_system_environment() -> dict[str, str]:
    """Return fixed OS command paths without trusting ambient path variables."""
    if os.name == "nt":
        try:
            import win32api
            system_directory = Path(win32api.GetSystemDirectory()).resolve(strict=True)
            system_root = system_directory.parent
            command_shell = system_directory / "cmd.exe"
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise ValueError("Windows system command directory is unavailable") from exc
        if (not system_directory.is_dir() or not command_shell.is_file()
                or not _path_is_os_protected(system_directory)
                or not _path_is_os_protected(command_shell)):
            raise ValueError("Windows system command directory is not OS-protected")
        return {
            "SYSTEMROOT": str(system_root),
            "WINDIR": str(system_root),
            "COMSPEC": str(command_shell),
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "PATH": str(system_directory),
        }
    if os.name == "posix":
        directories: list[str] = []
        for entry in os.defpath.split(os.pathsep):
            path = Path(entry)
            try:
                target = path.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if (path.is_absolute() and target.is_dir()
                    and _path_is_os_protected(path)
                    and _path_is_os_protected(target)):
                directories.append(str(path))
        if directories:
            return {"PATH": os.pathsep.join(directories)}
    raise ValueError("OS-protected system command path is unavailable")


def provider_executable_record(command: str, env_var: str, label: str, *,
                               candidate: str | None = None) -> dict[str, str]:
    """Resolve one named CLI and authenticate its ownership and stable content."""
    selected = candidate if candidate is not None else (
        os.environ.get(env_var) or shutil.which(command))
    if not isinstance(selected, str) or not selected or "\x00" in selected:
        raise ValueError(f"{label} is not installed")
    lexical = Path(os.path.abspath(str(Path(selected).expanduser())))
    if not _candidate_name_matches(lexical, command):
        raise ValueError(f"{label} executable name is invalid")
    try:
        target = lexical.resolve(strict=True)
        mode = target.stat().st_mode
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{label} executable is unavailable") from exc
    if not stat.S_ISREG(mode) or not os.access(target, os.X_OK):
        raise ValueError(f"{label} is not executable")
    if (not _path_is_os_protected(lexical)
            or not _path_is_os_protected(target)):
        raise ValueError(f"{label} is not installed in an OS-protected location")
    digest = bind_executable_sha256(str(target))
    if (not _path_is_os_protected(lexical)
            or not _path_is_os_protected(target)):
        raise ValueError(f"{label} installation protection changed during inspection")
    return {
        "executable": str(lexical),
        "executable_sha256": digest,
        "executable_provenance": EXECUTABLE_PROVENANCE,
    }


def executable_record_matches(record: object, expected: dict[str, str]) -> bool:
    if not isinstance(record, dict) or set(record) != set(expected):
        return False
    return (record.get("executable") == expected["executable"]
            and record.get("executable_provenance") == EXECUTABLE_PROVENANCE
            and isinstance(record.get("executable_sha256"), str)
            and hmac.compare_digest(record["executable_sha256"],
                                    expected["executable_sha256"]))
