"""Checkouts of GitHub repositories on this computer.

Nothing is scanned until the user picks the folders. The walk reads directory names and
the ``remote.*.url`` entries of each ``.git/config``: it runs no hook, filter or alias and
never contacts a remote.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from pathlib import Path

from core.github_service import GitHubError, GitSyncService, github_identity
from core.ide_state import atomic_write, state_home, state_lock
from core.processes import capture_process
from core.sensitive_paths import has_sensitive_path_part
from core.resident.store import utc_now

SKIP = frozenset({"node_modules", "target", "venv", "env", "__pycache__", "site-packages", "zig-out",
                  "zig-cache", "DerivedData", "Pods", "vendor", "lost+found"})
MAX_DEPTH = 7
WALKERS = 8
MAX_FOLDERS = 250_000
MAX_SECONDS = 90


@dataclass(frozen=True)
class LocalCopy:
    folder: str
    remotes: tuple[tuple[str, str], ...]   # (remote name, owner/repo)
    worktree: bool = False

    @property
    def repo(self) -> str:
        """The repository this folder is a copy of: ``origin`` wins over any other remote."""
        names = dict(self.remotes)
        return names.get("origin") or (self.remotes[0][1] if self.remotes else "")

    def matches(self, repo: str) -> bool:
        return any(identity.casefold() == repo.casefold() for _, identity in self.remotes)


@dataclass(frozen=True)
class LocalState:
    """What the folder says by itself, compared with the last time the remote was fetched."""
    folder: str
    branch: str
    upstream: str
    ahead: int | None
    behind: int | None
    changed: int
    untracked: int
    conflicts: int
    excluded: int = 0       # changes a commit from here can not take (>1 MB, binary, private)
    news: bool = False      # GitHub's main branch is not where this folder last saw it
    copied: bool = False    # GitHub has a branch with this name, whoever pushed it

    @property
    def dirty(self) -> int:
        return self.changed + self.untracked + self.conflicts

    @property
    def pending(self) -> int:
        """What could actually go in a commit. Excluded files never wait forever as pending."""
        return max(0, self.dirty - self.excluded)

    @property
    def published(self) -> bool:
        """The branch follows its own copy on GitHub, not just the branch it started from."""
        return bool(self.branch) and (self.copied or self.upstream.partition("/")[2] == self.branch)


class LocalMap:
    """Folders the user allowed to scan and the copies found in them."""

    def __init__(self):
        self.path = state_home() / "github-map.json"

    def load(self) -> dict:
        empty = {"roots": [], "scanned": "", "copies": []}
        try:
            if not self.path.exists() or self.path.is_symlink() or self.path.stat().st_size > 8_000_000:
                return empty
            data = json.loads(self.path.read_text())
            copies = []
            for row in data["copies"]:
                remotes = tuple((str(name), github_identity("https://github.com/" + identity))
                                for name, identity in row["remotes"])
                if Path(row["folder"]).is_absolute():
                    copies.append(LocalCopy(row["folder"], remotes, bool(row.get("worktree"))))
            roots = [str(root) for root in data["roots"] if Path(root).is_absolute()]
            return {"roots": roots, "scanned": str(data.get("scanned", "")), "copies": copies}
        except (OSError, ValueError, KeyError, TypeError):
            return empty

    def save(self, roots, copies) -> dict:
        data = {"roots": [str(root) for root in roots], "scanned": utc_now(),
                "copies": [asdict(copy) for copy in copies]}
        with state_lock(self.path.with_suffix(".lock")):
            atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
        return self.load()

    def forget(self) -> None:
        """Withdraw the permission: no folders and no copies remain on record."""
        with state_lock(self.path.with_suffix(".lock")):
            atomic_write(self.path, json.dumps({"roots": [], "scanned": "", "copies": []}) + "\n")


def suggested_roots() -> list[str]:
    home = Path.home()
    names = ("Development", "Developer", "Projects", "Proyectos", "projects", "proyectos",
             "code", "Code", "src", "dev", "repos", "git", "GitHub", "workspace")
    found: list[str] = []
    seen = set()
    for name in names:
        path = home / name
        try:
            key = path.stat().st_ino
        except OSError:
            continue
        if path.is_dir() and key not in seen:
            seen.add(key)
            found.append(str(path))
    return found


def _look(folders):
    """One batch of folders: which ones are checkouts and where to continue."""
    found, children = [], []
    for folder, depth in folders:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name == ".git":
                        found.append((folder, entry.is_file(follow_symlinks=False)))
                    elif (depth < MAX_DEPTH and not entry.name.startswith(".") and entry.name not in SKIP
                          and entry.is_dir(follow_symlinks=False)):
                        children.append((entry.path, depth + 1))
        except OSError:
            continue
    return found, children


def walk(roots, *, stopped=lambda: False, progress=lambda folders, found: None):
    """Every checkout below ``roots``, including those nested in another checkout.

    Nearly all the time goes in waiting for the disk, so a few threads look at the same time.
    """
    found: list[tuple[str, bool]] = []
    visited = told = 0
    deadline = time.monotonic() + MAX_SECONDS
    complete = True
    seen: set[str] = set()
    pending = [(str(Path(root).resolve()), 0) for root in roots]
    running: set = set()
    with ThreadPoolExecutor(WALKERS, thread_name_prefix="isycode-scan") as pool:
        while pending or running:
            if stopped():
                complete = False
                break
            if visited >= MAX_FOLDERS or time.monotonic() > deadline:
                complete = False
                break
            while pending and len(running) < WALKERS * 2:
                batch = []
                while pending and len(batch) < 24:
                    item = pending.pop()
                    if item[0] not in seen:
                        seen.add(item[0])
                        batch.append(item)
                if batch:
                    visited += len(batch)
                    running.add(pool.submit(_look, batch))
            if not running:
                break
            done, running = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
            for job in done:
                more, children = job.result()
                found.extend(more)
                pending.extend(children)
            if visited - told >= 400:
                told = visited
                progress(visited, len(found))
        for job in running:
            job.cancel()
    found.sort()
    progress(visited, len(found))
    return found, complete


def git_config(folder: str) -> Path | None:
    """Config file of a checkout, following the pointer files of linked worktrees."""
    dot = Path(folder) / ".git"
    try:
        if dot.is_dir():
            return dot / "config"
        pointer = dot.read_text(errors="replace")[:4096].strip()
        if not pointer.startswith("gitdir:"):
            return None
        directory = (Path(folder) / pointer.removeprefix("gitdir:").strip()).resolve()
        common = directory / "commondir"
        if common.is_file():
            directory = (directory / common.read_text()[:4096].strip()).resolve()
        return directory / "config"
    except OSError:
        return None


async def read_remotes(config: Path) -> tuple[tuple[str, str], ...]:
    """GitHub remotes only. ``--file`` ignores the includes and the rest of the configuration."""
    git = shutil.which("git")
    if not git or not config.is_file():
        return ()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        output = await capture_process([git, "config", "--file", str(config), "--null", "--get-regexp",
                                        r"^remote\..*\.url$"], env=env, timeout=5, limit=200_000)
    except (OSError, TimeoutError, ValueError):
        return ()
    remotes: dict[str, str] = {}
    for item in output.stdout.split(b"\0"):
        key, _, url = item.decode("utf-8", errors="replace").partition("\n")
        name = key.removeprefix("remote.").removesuffix(".url")
        try:
            remotes.setdefault(name, github_identity(url.strip()))
        except ValueError:
            continue
    return tuple(sorted(remotes.items(), key=lambda row: (row[0] != "origin", row[0])))


async def discover(roots, *, stopped=lambda: False, progress=lambda folders, found: None):
    """Checkouts with at least one remote on github.com, and whether the walk was complete."""
    found, complete = await asyncio.to_thread(walk, roots, stopped=stopped, progress=progress)
    limit = asyncio.Semaphore(8)
    shared: dict[Path, asyncio.Task] = {}

    async def bounded(config):
        async with limit:
            return await read_remotes(config)

    copies = []
    for folder, linked in found:
        config = git_config(folder)
        if config is not None:
            if config not in shared:
                shared[config] = asyncio.create_task(bounded(config))
            copies.append((folder, linked, shared[config]))
    result = []
    try:
        for folder, linked, task in copies:
            remotes = await task
            if remotes:
                result.append(LocalCopy(folder, remotes, linked))
    except asyncio.CancelledError:
        for task in shared.values():
            task.cancel()
        raise
    return result, complete


def copies_of(repo: str, copies) -> list[LocalCopy]:
    """Best copy first: a full checkout, named like the repository and near the top."""
    name = repo.split("/", 1)[-1].casefold()

    def rank(copy: LocalCopy):
        path = Path(copy.folder)
        return (copy.repo.casefold() != repo.casefold(), copy.worktree,
                path.name.casefold() != name, len(path.parts), copy.folder)

    return sorted((copy for copy in copies if copy.matches(repo)), key=rank)


def _excluded(folder: Path, name: str) -> bool:
    """Same reasons the commit dialog gives, cheap enough for a badge."""
    if name.endswith("/") or has_sensitive_path_part(Path(name)):
        return True
    file = folder / name
    try:
        if file.is_symlink() or not file.is_file():
            return True
        if file.stat().st_size > 1_000_000:
            return True
        with file.open("rb") as stream:
            content = stream.read(1_000_001)
        if b"\0" in content:
            return True
        content.decode("utf-8")
        return False
    except (OSError, UnicodeDecodeError):
        return True


async def local_state(folder: str, main: tuple[str, str] | None = None) -> LocalState | None:
    """Offline status. It writes nothing, not even the index of the checkout.

    ``main`` is the name and commit of the main branch according to GitHub. Comparing it with the
    remote reference of the folder tells that there is something new without a fetch.
    """
    git = shutil.which("git")
    if not git or not Path(folder).is_dir():
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        output = await capture_process(
            [git, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "status", "--porcelain=v2",
             "--branch", "-z", "--untracked-files=normal", "--ignore-submodules=all",
             "--", ".", ":(exclude).isycode-ide", ":(exclude).isyvm"],
            cwd=folder, env=env, timeout=12, limit=8_000_000)
    except (OSError, TimeoutError, ValueError):
        return None
    if output.returncode:
        return None
    branch = upstream = ""
    ahead = behind = None
    changed = untracked = conflicts = excluded = 0
    root = Path(folder)
    rows = iter(output.stdout.split(b"\0"))
    for row in rows:
        if row.startswith(b"# branch.head "):
            branch = row[14:].decode(errors="replace")
        elif row.startswith(b"# branch.upstream "):
            upstream = row[18:].decode(errors="replace")
        elif row.startswith(b"# branch.ab "):
            plus, minus = row[12:].split()
            ahead, behind = int(plus), abs(int(minus))
        elif row.startswith(b"1 "):
            changed += 1
            name = os.fsdecode(row.split(b" ", 8)[8]) if row.count(b" ") >= 8 else ""
            gone = row[2:4].decode(errors="replace")  # both columns: a deletion can be staged
            if name and "D" not in gone and changed + untracked <= 200 and _excluded(root, name):
                excluded += 1
        elif row.startswith(b"2 "):
            changed += 1
            next(rows, None)  # -z puts the old name of a rename in its own field
        elif row.startswith(b"u "):
            conflicts += 1
        elif row.startswith(b"? "):
            untracked += 1
            name = os.fsdecode(row[2:])
            if name and changed + untracked <= 200 and _excluded(root, name):
                excluded += 1
    branch = "" if branch == "(detached)" else branch

    async def ask(*arguments):
        answer = await capture_process([git, *arguments], cwd=folder, env=env, timeout=5, limit=200_000)
        return answer.returncode, answer.stdout.decode(errors="replace").split()

    copied = news = False
    try:
        if branch:
            # A push from Bash or a terminal moves the remote reference of the branch, but the branch may
            # still follow ``main``. What is left to upload is what no copy on GitHub has yet.
            copies = (await ask("for-each-ref", "--format=%(refname)", "refs/remotes/*/" + branch))[1]
            copied = bool(copies)
            if copied or ahead:
                known = [*copies, *(["@{upstream}"] if ahead is not None else [])] if copied else ["--remotes"]
                trunks = {"main", "master", main[0] if main else ""} - {""}
                if copied and branch not in trunks:  # what main already has does not wait for this branch
                    known += (await ask("for-each-ref", "--format=%(refname)", *("refs/remotes/*/" + name for name in sorted(trunks))))[1]
                code, count = await ask("rev-list", "--count", "HEAD", "--not", *known, "--")
                if code == 0 and count:
                    ahead = int(count[0])
        if main and main[0] and main[1]:
            known = (await ask("for-each-ref", "--format=%(objectname)", "refs/remotes/*/" + main[0]))[1]
            news = bool(known) and main[1] not in known
            if news:  # The folder can also be newer than the catalog: then it already has that commit.
                for commit in known:
                    if (await ask("merge-base", "--is-ancestor", main[1], commit))[0] == 0:
                        news = False
                        break
    except (OSError, TimeoutError, ValueError):
        pass
    return LocalState(folder, branch, upstream, ahead, behind, changed, untracked, conflicts, excluded, news, copied)


async def local_states(folders, mains: dict | None = None) -> dict[str, LocalState]:
    limit = asyncio.Semaphore(6)
    states: dict[str, LocalState] = {}

    async def one(folder):
        async with limit:
            state = await local_state(folder, (mains or {}).get(folder))
        if state is not None:
            states[folder] = state

    await asyncio.gather(*(one(folder) for folder in dict.fromkeys(folders)))
    return states


async def clone(repo: str, parent: str, *, operator_approved=False) -> str:
    """Clone next to the final place and rename at the end, so a failure leaves no half copy."""
    if operator_approved is not True:
        raise GitHubError("Confirma la carpeta antes de clonar.")
    repo = github_identity("https://github.com/" + repo)
    gh = shutil.which("gh")
    if not gh:
        raise GitHubError("gh no está instalado.")
    target = Path(parent).resolve() / repo.split("/", 1)[1]
    if os.path.lexists(target):
        raise GitHubError(f"Ya existe {target}. Elige otra carpeta.")
    staging = Path(tempfile.mkdtemp(prefix=".isycode-clon-", dir=target.parent))
    env = dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0")
    try:
        try:
            output = await capture_process([gh, "repo", "clone", repo, str(staging / "repo"), "--", "--quiet"],
                                           env=env, timeout=3600)
        except (OSError, TimeoutError, ValueError):
            raise GitHubError("El clon no terminó. Revisa la red y el espacio en disco.") from None
        if output.returncode:
            raise GitHubError("GitHub rechazó el clon. Revisa la red, el espacio en disco y tus permisos.")
        if os.path.lexists(target):
            raise GitHubError(f"Apareció {target} mientras se clonaba. No se reemplazó nada.")
        os.rename(staging / "repo", target)
        return str(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)  # our own staging folder only


class LocalActions(GitSyncService):
    """Local writes the user confirms one by one. They never force, reset, stash or change the
    branch of a folder that is already in use."""

    async def push_branch(self, expected_repo: str, *, operator_approved=False, expected_head=None):
        if operator_approved is not True:
            raise GitHubError("Confirma la rama y los commits antes de subirlos.")
        await self._supported()
        state = await local_state(str(self.folder))
        if state is None or not state.branch:
            raise GitHubError("La carpeta no está en una rama. Cambia a una rama antes de subir.")
        remote = await self._remote_for(expected_repo, state.branch)
        # Always the same name on both sides: a branch that merely follows ``main`` must never land on it.
        reference = "refs/heads/" + state.branch
        await self._git(["check-ref-format", reference])
        if expected_head is not None:
            head = await self._git(["rev-parse", "--verify", "HEAD"])
            current_branch = await self._git(["symbolic-ref", "--quiet", "--short", "HEAD"], allow_failure=True)
            if (head.stdout.decode().strip() != expected_head
                    or current_branch.stdout.decode().strip() != state.branch):
                raise GitHubError("La rama o el commit cambiaron. Revisa la subida de nuevo.")
        source = expected_head or reference
        result = await self._git(["push", "--set-upstream", remote, f"{source}:{reference}"],
                                 network=True, allow_failure=True)
        if result.returncode:
            detail = result.stderr.decode(errors="replace")
            if "non-fast-forward" in detail or "fetch first" in detail:
                raise GitHubError("GitHub tiene commits que tu carpeta no tiene. Baja esos cambios antes de subir; no se forzó nada.")
            if "protected branch" in detail or "GH006" in detail or "GH013" in detail:
                raise GitHubError("Esa rama está protegida en GitHub. Sube los cambios en otra rama y abre un PR.")
            raise GitHubError("GitHub rechazó la subida. Tu carpeta sigue igual.")
        if expected_head is not None:
            try:
                await self._git(["update-ref", f"refs/remotes/{remote}/{state.branch}", expected_head])
                await self._git(["config", f"branch.{state.branch}.remote", remote])
                await self._git(["config", f"branch.{state.branch}.merge", reference])
            except GitHubError:
                raise GitHubError("GitHub recibió el commit, pero no se guardó el seguimiento local de la rama.") from None
        return await local_state(str(self.folder))

    async def fetch_branch(self, repo: str, branch: str) -> None:
        """Update only the remote reference of one branch. The files and the branches stay as they are."""
        await self._supported()
        remote = await self._remote_for(repo, branch, push=False)
        await self._git(["check-ref-format", "refs/heads/" + branch])
        await self._git(["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                         "https://github.com/" + github_identity("https://github.com/" + repo) + ".git",
                         f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"], network=True)

    async def _remote_for(self, repo: str, branch: str, *, push=True) -> str:
        names = (await self._git(["remote"])).stdout.decode().split()
        tracked = await self._git(["config", "--get", f"branch.{branch}.remote"], allow_failure=True)
        preferred = tracked.stdout.decode().strip()
        for name in sorted(names, key=lambda item: (item != preferred, item != "origin", item)):
            # What matters is where a push goes, which can differ from the fetch address.
            url = await self._git(["remote", "get-url", *(["--push"] if push else []), "--", name], allow_failure=True)
            try:
                if url.returncode == 0 and github_identity(url.stdout.decode().strip()).casefold() == repo.casefold():
                    return name
            except GitHubError:
                continue
        raise GitHubError("Esta carpeta no tiene un remoto que apunte a " + repo + ".")

    async def branch_commits(self, base: str, limit: int = 30) -> list[str]:
        """Subjects of the commits of the current branch that ``base`` does not have yet."""
        for reference in ("refs/remotes/origin/" + base, "refs/heads/" + base):
            known = await self._git(["rev-parse", "--verify", "--quiet", reference + "^{commit}"], allow_failure=True)
            if known.returncode == 0:
                log = await self._git(["log", "--format=%s", f"--max-count={limit}", reference + "..HEAD"])
                return log.stdout.decode("utf-8", errors="replace").splitlines()
        return []

    # --- diverged branch: the exits GitHub/gh offer, with a rescue branch first ---
    async def divergence(self, repo: str) -> dict:
        """Fetch the branch and say exactly how it diverged: your commits and GitHub's."""
        await self._supported()
        state = await local_state(str(self.folder))
        if state is None or not state.branch:
            raise GitHubError("La carpeta no está en una rama.")
        await self.fetch_branch(repo, state.branch)
        remote = await self._remote_for(repo, state.branch, push=False)
        ref = f"refs/remotes/{remote}/{state.branch}"
        target = (await self._git(["rev-parse", "--verify", ref])).stdout.decode().strip()
        head = (await self._git(["rev-parse", "--verify", "HEAD"])).stdout.decode().strip()
        async def log(rng):
            out = await self._git(["log", "--format=%h %s", "--max-count=30", rng])
            return out.stdout.decode("utf-8", errors="replace").splitlines()
        counts = (await self._git(["rev-list", "--left-right", "--count", head + "..." + target])).stdout.split()
        return {"branch": state.branch, "remote": remote, "head": head, "target": target,
                "ahead": int(counts[0]), "behind": int(counts[1]), "dirty": state.dirty,
                "mine": await log(target + ".." + head), "theirs": await log(head + ".." + target)}

    async def _rescue_branch(self, branch: str, head: str) -> str:
        """A local branch pinning the current head, before anything rewrites it."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"rescate/{branch}-{stamp}-{head[:8]}"
        await self._git(["branch", name, head])
        return name

    async def integrate_diverged(self, repo: str, mode: str, *, operator_approved=False) -> dict:
        """Bring GitHub's commits in: rebase yours on top, or merge. Rescue branch first;
        a conflict aborts cleanly and says so, leaving the folder as it was."""
        if operator_approved is not True or mode not in {"rebase", "merge"}:
            raise GitHubError("Elige cómo integrar y confírmalo antes.")
        info = await self.divergence(repo)
        if not info["behind"]:
            raise GitHubError("GitHub ya no tiene commits por bajar; comprueba el remoto otra vez.")
        if info["dirty"]:
            raise GitHubError("Hay cambios sin commit en la carpeta. Haz commit o guárdalos antes de integrar.")
        rescue = await self._rescue_branch(info["branch"], info["head"])
        ref = f"refs/remotes/{info['remote']}/{info['branch']}"
        args = ["rebase", ref] if mode == "rebase" else ["merge", "--no-edit", ref]
        result = await self._git(args, allow_failure=True)
        if result.returncode:
            await self._git([mode, "--abort"], allow_failure=True)
            raise GitHubError(
                f"La integración chocó con los cambios de GitHub y se deshizo; tu carpeta quedó como estaba. "
                f"Tu commit sigue en la rama de rescate {rescue}. Resuélvelo en la terminal o sube tu commit en otra rama con PR.")
        return {**info, "rescue": rescue, "mode": mode,
                "head": (await self._git(["rev-parse", "--verify", "HEAD"])).stdout.decode().strip()}

    async def publish_as_branch(self, repo: str, name: str, *, operator_approved=False) -> str:
        """Push the current head as a new branch, without touching the diverged one."""
        if operator_approved is not True:
            raise GitHubError("Confirma la rama nueva antes de subirla.")
        await self._supported()
        state = await local_state(str(self.folder))
        if state is None or not state.branch or name == state.branch:
            raise GitHubError("Elige un nombre de rama distinto al actual.")
        await self._git(["check-ref-format", "refs/heads/" + name])
        remote = await self._remote_for(repo, state.branch)
        result = await self._git(["push", remote, f"HEAD:refs/heads/{name}"], network=True, allow_failure=True)
        if result.returncode:
            raise GitHubError("GitHub rechazó la rama nueva (¿ya existe con otros commits?). Tu carpeta sigue igual.")
        return name

    async def force_with_lease(self, repo: str, expected_target: str, *, reviewed=None, operator_approved=False) -> dict:
        """Overwrite GitHub's branch with yours, only if it is still exactly where you saw it.
        A rescue branch pins your head first; the remote commits it replaces are named by the UI."""
        if operator_approved is not True:
            raise GitHubError("Confirma el force-with-lease antes de ejecutarlo.")
        info = await self.divergence(repo)
        if info["target"] != expected_target:
            raise GitHubError("GitHub cambió desde que lo viste; no se forzó nada. Vuelve a revisar la divergencia.")
        if not reviewed or any(reviewed.get(key) != info[key] for key in ("head", "branch", "remote", "target")):
            raise GitHubError("Cambió la rama, el commit o el remoto. Vuelve a revisar la divergencia.")
        rescue = await self._rescue_branch(info["branch"], info["head"])
        lease = f"--force-with-lease=refs/heads/{info['branch']}:{expected_target}"
        result = await self._git(["push", lease, info["remote"], f"{info['head']}:refs/heads/{info['branch']}"],
                                 network=True, allow_failure=True)
        if result.returncode:
            raise GitHubError("GitHub rechazó el force-with-lease (protección de rama o cambió en el intento). No se forzó nada.")
        return {**info, "rescue": rescue}

    async def pull_copy(self, repo: str, number: int, *, operator_approved=False) -> str:
        """Put a pull request in its own worktree; the current folder is not touched."""
        if operator_approved is not True:
            raise GitHubError("Confirma la carpeta nueva antes de crearla.")
        number = int(number)
        repo = github_identity("https://github.com/" + repo)
        await self._supported()
        target = self.folder.parent / f"{self.folder.name}-pr-{number}"
        branch = f"pr-{number}"
        if (target / ".git").exists():
            return str(target)
        if os.path.lexists(target):
            raise GitHubError(f"Ya existe {target} y no es una copia de este PR.")
        reference = f"refs/isycode/pr/{number}"
        await self._git(["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                         "https://github.com/" + repo + ".git", f"+refs/pull/{number}/head:{reference}"], network=True)
        await self._no_filters(reference)
        exists = await self._git(["show-ref", "--verify", "--quiet", "refs/heads/" + branch], allow_failure=True)
        # An existing pr-N branch may hold work of the user, so it is never moved.
        create = ["--detach", str(target), reference] if exists.returncode == 0 else ["-b", branch, "--no-track", str(target), reference]
        await self._git(["worktree", "add", *create])
        return str(target)
