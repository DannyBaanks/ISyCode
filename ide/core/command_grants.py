"""Exact, revocable permissions. A grant never bypasses mode, policy or isolation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from core.ide_state import atomic_write, state_home, state_lock
from core.resident.store import utc_now


@dataclass(frozen=True)
class CommandIdentity:
    workspace: str
    executable: str
    executable_sha256: str
    argv: tuple[str, ...]
    cwd: str
    profile: str

    @property
    def key(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class GrantStore:
    def __init__(self, workspace):
        self.workspace = Path(workspace).resolve()
        self._workspace_id = hashlib.sha256(str(self.workspace).encode("utf-8")).hexdigest()[:32]
        self.root = state_home() / "command-grants"
        self.path = self.root / f"{self._workspace_id}.json"
        self._lock_path = self.root / f"{self._workspace_id}.lock"

    def _read(self):
        if self.root.is_symlink() or self.path.is_symlink():
            raise ValueError("Permisos: enlaces simbólicos no admitidos.")
        if self.root.exists():
            root_info = self.root.lstat()
            if not stat.S_ISDIR(root_info.st_mode) or (os.name == "posix" and (root_info.st_uid != os.getuid() or root_info.st_mode & 0o022)):
                raise ValueError("Permisos: la carpeta privada de permisos no es segura.")
        if not self.path.exists():
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(self.path, flags)
        stream = None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Permisos: el archivo de permisos no es un archivo regular seguro.")
            if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                raise ValueError("Permisos: el archivo de permisos tiene propietario o permisos inseguros.")
            if info.st_size > 2_000_000:
                raise ValueError("El registro de permisos supera el límite.")
            stream = os.fdopen(fd, "r", encoding="utf-8")
            with stream:
                raw = stream.read()
        except BaseException:
            if stream is None:
                os.close(fd)
            raise
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Registro de permisos no válido.")
        for key, value in data.items():
            if not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(value, dict) or type(value.get("enabled")) is not bool:
                raise ValueError("Registro de permisos no válido.")
            identity = value.get("identity")
            if not isinstance(identity, dict) or set(identity) != set(CommandIdentity.__dataclass_fields__):
                raise ValueError("Identidad de permiso no válida.")
            if not isinstance(identity["argv"], list) or not all(isinstance(arg, str) for arg in identity["argv"]):
                raise ValueError("Argumentos de permiso no válidos.")
            if any(not isinstance(identity[k], str) for k in identity if k != "argv"):
                raise ValueError("Identidad de permiso no válida.")
            parsed = CommandIdentity(**{**identity, "argv": tuple(identity["argv"])})
            if parsed.key != key or parsed.workspace != str(self.workspace):
                raise ValueError("El permiso no coincide con su proyecto o identidad.")
        return data

    def allowed(self, identity):
        entry = self._read().get(identity.key)
        return bool(entry and entry["enabled"])

    def allow(self, identity):
        if identity.workspace != str(self.workspace):
            raise ValueError("El permiso pertenece a otro proyecto.")
        with state_lock(self._lock_path):
            records = self._read()
            records[identity.key] = {"identity": asdict(identity), "enabled": True, "created": utc_now()}
            atomic_write(self.path, json.dumps(records, indent=2) + "\n")
            if os.name == "posix":
                os.chmod(self.path, 0o600)

    def revoke(self, key):
        with state_lock(self._lock_path):
            records = self._read()
            if key not in records:
                raise ValueError("El permiso ya no existe.")
            records[key].update(enabled=False, revoked=utc_now())
            atomic_write(self.path, json.dumps(records, indent=2) + "\n")
            if os.name == "posix":
                os.chmod(self.path, 0o600)

    def list(self):
        return [{"key": key, **entry} for key, entry in self._read().items()]
