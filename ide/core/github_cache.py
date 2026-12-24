"""Private display cache. Never restores permissions, GitStatus, approvals or logs."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path

from core.github_local import LocalState, git_config, local_states
from core.github_service import github_identity
from core.ide_state import atomic_write, state_home

MAX_AGE = 300  # edits inside existing files need not move either the folder or the index
FIELDS = ("name", "description", "private", "archived", "fork", "pushed", "stars", "language",
          "color", "branch", "sha", "pulls", "issues", "ci", "updated")


def key(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cache_path(login):
    return state_home() / ("github-summary-" + key(login.casefold()) + ".json")


def load(login):
    """Only after gh identified its viewer. Discard the whole snapshot on invalid data."""
    path = cache_path(login)
    try:
        if path.is_symlink() or path.stat().st_size > 8_000_000:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["version"] != 1 or data["login"] != login or not isinstance(data["local"], dict)
                or not (data["home"] is None or data["home"]["login"] == login)):
            return {}
        for row in data["repos"]:
            if github_identity("https://github.com/" + row["name"]) != row["name"]:
                return {}
            for field in FIELDS:
                kind = bool if field in ("private", "archived", "fork") else int if field in ("stars", "pulls", "issues") else str
                if type(row[field]) is not kind:
                    return {}
        for item in data["local"].values():
            state = LocalState(folder="", **item["state"])
            if (not isinstance(state.branch, str) or not isinstance(state.upstream, str)
                    or any(type(n) is not int for n in (state.changed, state.untracked, state.conflicts, state.excluded))
                    or any(n is not None and type(n) is not int for n in (state.ahead, state.behind))
                    or not isinstance(item["at"], (int, float))):
                return {}
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}


def save(login, rows, local, home=None):
    path = cache_path(login)
    data = {"version": 1, "login": login, "repos": rows, "local": local, "home": home}
    try:
        text = json.dumps(data, ensure_ascii=False)
        if not path.is_symlink() and len(text.encode()) <= 8_000_000:
            atomic_write(path, text)
        else:
            return False
    except (OSError, ValueError):
        return False
    return True


def fingerprint(folder, main):
    """Cheap stat checks, including the separate index and HEAD of linked worktrees."""
    root = Path(folder)
    config = git_config(folder)
    if not config:
        return ""
    common = config.parent
    here = root / ".git"
    if not here.is_dir():
        pointer = here.read_text(errors="replace").strip()
        here = root / pointer.removeprefix("gitdir:").strip()
    head = (here / "HEAD").read_text(errors="replace").strip()
    paths = [root, config, here / "HEAD", here / "index", common / "packed-refs",
             common / "refs/remotes", common / "refs/heads"]
    refs = [main[0]]
    if head.startswith("ref: refs/heads/"):
        refs.append(head[16:])
    for ref in refs:
        if ref and not ref.startswith("/") and ".." not in ref and "\\" not in ref:
            paths.extend(common / base / ref for base in ("refs/heads", "refs/remotes/origin"))
    stamps = []
    for path in paths:
        try:
            stat = path.stat()
            stamps.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            stamps.append(None)
    return key(repr((main, head, stamps)))


async def changed_states(mains, previous, force=()):
    """Never renew the age of a cache hit. A failed read remains eligible for retry."""
    dirty, stamps = [], {}
    for folder, main in mains.items():
        old = previous.get(key(folder), {})
        try:
            stamp = fingerprint(folder, main)
        except (OSError, ValueError):
            stamp = ""
        if (folder in force or not stamp or stamp != old.get("stamp")
                or not 0 <= time.time() - old.get("at", 0) < MAX_AGE):
            dirty.append(folder)
            stamps[folder] = stamp
    states = await local_states(dirty, mains) if dirty else {}
    changes = {}
    for folder, state in states.items():
        values = asdict(state)
        values.pop("folder")
        changes[key(folder)] = {"state": values, "stamp": stamps[folder], "at": time.time()}
    return states, changes


def _overview_path(repo):
    return state_home() / ("github-overview-" + key(repo.casefold()) + ".json")


def save_overview(repo, data) -> None:
    """Front-page snapshot for a warm, honest start. Avatar bytes never land on disk."""
    try:
        clean = {name: value for name, value in data.items() if name != "avatars"}
        clean["languages"] = [list(part) for part in data.get("languages", [])]
        atomic_write(_overview_path(repo), json.dumps({"version": 1, "repo": repo, "data": clean},
                                                      ensure_ascii=False))
    except (OSError, TypeError, ValueError):
        pass


def load_overview(repo) -> dict:
    path = _overview_path(repo)
    try:
        if path.is_symlink() or path.stat().st_size > 4_000_000:
            return {}
        found = json.loads(path.read_text(encoding="utf-8"))
        data = found["data"]
        if found["version"] != 1 or found["repo"] != repo or not isinstance(data, dict):
            return {}
        if github_identity("https://github.com/" + str(data.get("repo"))) != repo:
            return {}
        data["languages"] = [tuple(part) for part in data.get("languages", [])
                             if isinstance(part, list) and len(part) == 3]
        data.setdefault("avatars", {})
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {}
