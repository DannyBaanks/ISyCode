"""User-selected sibling roots; membership never replaces per-root action gates.

Only native user controls call mutation methods. Model tools may select an
already registered alias, never register roots or enable delegated approval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

from isycode.workspace_authority import WorkspaceAuthority, WorkspaceAuthorityError
from isycode.workspace_setup import private_state_warning, state_root

MAX_FOLDERS = 8
MAX_CONFIG_BYTES = 32 * 1024
ALIAS = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
READ_GRANTS = ('workspace.files.list', 'workspace.files.read', 'workspace.files.search')


class WorkspaceFolders:
    def __init__(self, main: Path):
        self.main = Path(main).resolve(strict=True)
        private = state_root().resolve()
        warning = private_state_warning(self.main, private)
        if warning:
            raise ValueError(warning)
        directory = private / 'workspace-folders'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('Folder settings directory is unsafe')
        if os.name == 'posix':
            directory.chmod(0o700)
        identity = hashlib.sha256(str(self.main).encode()).hexdigest()[:32]
        self.path = directory / f'{identity}.json'
        self.stale_quarantined: Path | None = None

    @staticmethod
    def _identity(path: Path) -> list[int]:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('Folder must be a real directory, not a symlink')
        return [info.st_dev, info.st_ino]

    def _check_project_root(self, root: Path) -> None:
        private = state_root().resolve()
        if (root.name.startswith('.') or root == private
                or private in root.parents or root in private.parents):
            raise ValueError('Choose a project folder, not a hidden folder or ISyCode private state')

    def _load(self) -> dict:
        identity = self._identity(self.main)
        default = {'version': 1, 'main': str(self.main), 'identity': identity,
                   'auto_edit': False, 'folders': []}
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return default
        if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG_BYTES
                or (os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
            raise ValueError('Folder settings are unsafe')
        fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size):
                raise ValueError('Folder settings changed during inspection')
            payload = os.read(fd, MAX_CONFIG_BYTES + 1)
            after = os.fstat(fd)
            if (after.st_mtime_ns, after.st_ctime_ns, after.st_size) != (opened.st_mtime_ns, opened.st_ctime_ns, opened.st_size):
                raise ValueError('Folder settings changed while reading')
        finally:
            os.close(fd)
        try:
            data = json.loads(payload)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('Folder settings are unreadable') from exc
        if (not isinstance(data, dict) or set(data) != set(default)
                or data['version'] != 1 or type(data['auto_edit']) is not bool
                or not isinstance(data['folders'], list) or len(data['folders']) > MAX_FOLDERS):
            raise ValueError('Folder settings do not match this workspace')
        if data['main'] != str(self.main) or data['identity'] != identity:
            # This path no longer holds the directory that wrote the settings
            # (recreated, moved or replaced). Set the file aside and start from
            # zero: quarantined grants are never applied, so a swapped directory
            # cannot inherit access, and registering folders again stays possible.
            self._quarantine_stale()
            return default
        aliases, paths = set(), set()
        for item in data['folders']:
            keys = set(item) if isinstance(item, dict) else set()
            if (not isinstance(item, dict) or keys - {'granted'} != {'alias', 'path', 'editable', 'auto_edit', 'identity', 'registration'}
                    or ('granted' in keys and not self._valid_granted(item['granted'], item.get('editable')))
                    or not isinstance(item['alias'], str) or not ALIAS.fullmatch(item['alias'])
                    or not isinstance(item['registration'], str) or not re.fullmatch('[0-9a-f]{32}', item['registration'])
                    or item['alias'] == 'main' or item['alias'] in aliases
                    or not isinstance(item['path'], str) or len(item['path']) > 4096
                    or Path(item['path']).parent != self.main.parent or item['path'] == str(self.main)
                    or item['path'] in paths or type(item['editable']) is not bool
                    or type(item['auto_edit']) is not bool or (item['auto_edit'] and not item['editable'])
                    or not isinstance(item['identity'], list) or len(item['identity']) != 2
                    or not all(type(n) is int and n >= 0 for n in item['identity'])):
                raise ValueError('Folder registration is malformed')
            self._check_project_root(Path(item['path']))
            aliases.add(item['alias'])
            paths.add(item['path'])
        return data

    def _quarantine_stale(self) -> None:
        """Move settings written by another identity of this path aside, never delete them."""
        target = self.path.with_name(
            f'{self.path.name}.stale-{time.strftime("%Y%m%dT%H%M%S")}-{secrets.token_hex(4)}')
        try:
            self.path.rename(target)
        except OSError:
            raise ValueError('Folder settings do not match this workspace') from None
        self.stale_quarantined = target

    def _save(self, data: dict) -> None:
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
        if len(payload) > MAX_CONFIG_BYTES:
            raise ValueError('Folder settings exceed the size limit')
        temporary = self.path.parent / ('.folders-' + secrets.token_hex(8))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _valid_granted(granted, editable) -> bool:
        allowed = set(READ_GRANTS) | ({'workspace.files.write'} if editable is True else set())
        return (isinstance(granted, list) and len(granted) == len(set(granted))
                and all(isinstance(action, str) and action in allowed for action in granted))

    @staticmethod
    def _granted_by_isycode(item: dict) -> list[str]:
        """Grants this registration switched on. Entries saved before this was
        recorded always set every read grant (and write when editable)."""
        if 'granted' in item:
            return list(item['granted'])
        return list(READ_GRANTS) + (['workspace.files.write'] if item['editable'] else [])

    def list(self) -> list[dict]:
        return [dict(item) for item in self._load()['folders']]

    def resolve(self, alias: str = 'main', *, write: bool = False) -> Path:
        data = self._load()
        if alias == 'main':
            return self.main
        item = next((item for item in data['folders'] if item['alias'] == alias), None)
        if item is None:
            raise ValueError('Folder alias is not registered')
        root = Path(item['path'])
        try:
            if self._identity(root) != item['identity'] or root.resolve(strict=True) != root:
                raise ValueError('Registered folder identity changed')
        except (OSError, RuntimeError) as exc:
            raise ValueError('Registered folder is unavailable') from exc
        if write and not item['editable']:
            raise ValueError('This attachment is read-only')
        return root

    def binding(self, alias: str = 'main') -> tuple:
        """Stable attachment identity across awaits; removal/re-add invalidates approval."""
        data = self._load()
        self.resolve(alias)
        if alias == 'main':
            return ('main', *data['identity'])
        item = next(item for item in data['folders'] if item['alias'] == alias)
        return (item['path'], *item['identity'], item['registration'])

    def add(self, alias: str, path: str, *, editable: bool) -> None:
        data = self._load()
        # Folder aliases are identifiers passed through model tools. Canonicalize
        # human-entered casing so labels like "Github" remain valid identifiers.
        if isinstance(alias, str):
            alias = alias.lower()
        if (not isinstance(alias, str) or not ALIAS.fullmatch(alias) or alias == 'main'
                or type(editable) is not bool or not isinstance(path, str) or len(path) > 4096):
            raise ValueError('Use an alias like other-project and an absolute sibling folder path')
        root = Path(path).expanduser()
        if not root.is_absolute() or '..' in root.parts or root.parent != self.main.parent or root == self.main:
            raise ValueError('Choose a direct sibling folder, not the shared parent or a child')
        self._check_project_root(root)
        try:
            identity = self._identity(root)
            if root.resolve(strict=True) != root:
                raise ValueError('Symlink folders are not allowed')
        except (OSError, RuntimeError) as exc:
            raise ValueError('Folder is unavailable') from exc
        if len(data['folders']) >= MAX_FOLDERS:
            raise ValueError('At most eight additional folders are allowed')
        if any(item['alias'] == alias or item['path'] == str(root) for item in data['folders']):
            raise ValueError('Folder or alias is already registered')
        authority = WorkspaceAuthority(root)
        existing = authority.policy()['grants']
        granted = []
        for action in READ_GRANTS + (('workspace.files.write',) if editable else ()):
            current = existing.get(action, {})
            prefixes = set(current.get('path_prefixes', []))
            if current.get('enabled') is True and str(root) in prefixes:
                continue  # the user already granted this; removal must leave it alone
            authority.set_grant(action, enabled=True, path_prefixes=sorted(prefixes | {str(root)}))
            granted.append(action)
        data['folders'].append({'alias': alias, 'path': str(root), 'editable': editable,
                                'auto_edit': False, 'identity': identity, 'registration': secrets.token_hex(16),
                                'granted': granted})
        self._save(data)

    def remove(self, alias: str) -> list[str]:
        """Unregister a folder and revoke the grants its registration switched on.

        Returns the revoked action ids. Grants the user had already given that
        folder before it was attached are left untouched."""
        data = self._load()
        item = next((item for item in data['folders'] if item['alias'] == alias), None)
        if alias == 'main' or item is None:
            raise ValueError('Additional folder alias is not registered')
        revoked = []
        root = Path(item['path'])
        # Revoke even if the directory was replaced: grants are keyed by path, so a
        # new folder at the same path would otherwise inherit them.
        if root.is_dir() and not root.is_symlink():
            authority = WorkspaceAuthority(root)
            for action in self._granted_by_isycode(item):
                authority.set_grant(action, enabled=False)
                revoked.append(action)
        data['folders'] = [entry for entry in data['folders'] if entry['alias'] != alias]
        self._save(data)
        return revoked

    def auto_edit_allowed(self, alias: str = 'main') -> bool:
        data = self._load()
        self.resolve(alias, write=True)
        if not self.auto_edit_available(alias):
            return False
        return data['auto_edit'] if alias == 'main' else next(item['auto_edit'] for item in data['folders'] if item['alias'] == alias)

    def auto_edit_available(self, alias: str = 'main') -> bool:
        """Security in either workspace requires individual review.

        Recheck live policies so switching modes suspends saved preferences.
        Unconfigured and legacy workspaces retain Security's review rule.
        """
        root = self.resolve(alias, write=True)
        try:
            return (WorkspaceAuthority(self.main).mode() == 'classic'
                    and WorkspaceAuthority(root).mode() == 'classic')
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False

    def set_auto_edit(self, alias: str, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError('Auto-edit preference must be a boolean')
        data = self._load()
        self.resolve(alias, write=enabled)
        if enabled and not self.auto_edit_available(alias):
            raise ValueError('Security requires review of each edit; automatic edits need Classic mode')
        if alias == 'main':
            data['auto_edit'] = enabled
        else:
            next(item for item in data['folders'] if item['alias'] == alias)['auto_edit'] = enabled
        self._save(data)
