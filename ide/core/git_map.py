"""The Git of one folder as a picture: its commits, branches, workspaces, saved changes and lost commits.

Reading never writes in the folder. The writes only add: they never force, reset or drop anything that
no other name keeps, and they stop before touching a folder with changes that are not saved.
"""
from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from core.github_changes import ReviewedActions
from core.github_local import local_state
from core.github_service import GitHubError

COMMITS = 400
LOST = 100
SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")
FIELDS = "%H%x1f%P%x1f%an%x1f%aI%x1f%s"


@dataclass
class Commit:
    sha: str
    parents: tuple[str, ...]
    author: str
    when: str
    title: str
    refs: list = field(default_factory=list)    # (name, kind) with kind head, local, remote, tag
    lane: int = 0
    lines: list = field(default_factory=list)   # (lane here, lane in the next row, colour) from this row to the next
    color: int = 0


@dataclass
class Branch:
    name: str
    sha: str
    when: str
    title: str
    upstream: str = ""
    ahead: int = 0          # commits that the main branch does not have
    behind: int = 0
    folder: str = ""        # the workspace where it is open
    current: bool = False
    remote: bool = False    # it is only on GitHub


@dataclass
class Space:
    folder: str
    branch: str
    sha: str
    main: bool = False      # the first copy: it is not a worktree and can not be removed
    current: bool = False
    dirty: int | None = None
    missing: bool = False


@dataclass
class Picture:
    commits: list
    branches: list
    spaces: list
    drawer: list            # stashes: {"sha", "when", "title", "branch"}
    trunk: str              # the reference that the branches are compared with
    more: bool = False
    hidden: int = 0         # branches beyond the ones shown


def lay_out(commits: list[Commit]) -> int:
    """Give each commit its lane and the lines to the next row. Returns how many lanes the picture needs.

    A lane waits for one commit. The first parent goes on in the lane of its child, so a branch is one
    straight line until the row where it started, and there all the lanes that waited for it come together.
    """
    shown = {commit.sha for commit in commits}
    waiting: list[tuple[str, int] | None] = []      # (commit expected, colour)
    colors = widest = 0
    above: Commit | None = None
    for commit in commits:
        mine = [index for index, lane in enumerate(waiting) if lane and lane[0] == commit.sha]
        if mine:
            commit.lane, commit.color = mine[0], waiting[mine[0]][1]
            above.lines = [(start, commit.lane if end in mine else end, color) for start, end, color in above.lines]
        else:
            commit.lane = next((index for index, lane in enumerate(waiting) if lane is None), len(waiting))
            commit.color, colors = colors, colors + 1
            if commit.lane == len(waiting):
                waiting.append(None)
        for index in mine:
            waiting[index] = None
        through = [(index, lane) for index, lane in enumerate(waiting) if lane]
        lines = []
        for order, parent in enumerate(commit.parents):
            known = next((index for index, lane in enumerate(waiting) if lane and lane[0] == parent), None)
            if known is not None and order:
                lines.append((commit.lane, known, waiting[known][1]))
                continue
            if order == 0:
                target, color = commit.lane, commit.color
            else:
                target = next((index for index, lane in enumerate(waiting) if lane is None and index != commit.lane), len(waiting))
                color, colors = colors, colors + 1
                if target == len(waiting):
                    waiting.append(None)
            if parent in shown:
                waiting[target] = (parent, color)
            lines.append((commit.lane, target, color))
        lines += [(index, index, lane[1]) for index, lane in through]
        commit.lines = lines
        above = commit
        widest = max(widest, commit.lane + 1, *(max(a, b) + 1 for a, b, _ in lines), 1)
        while waiting and waiting[-1] is None:
            waiting.pop()
    return widest


def safe_name(text: str) -> str:
    """A branch name from what a person writes: ``Arreglar el faro`` becomes ``arreglar-el-faro``."""
    import unicodedata
    if " " in text.strip():
        text = text.lower()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9._/-]+", "-", text.strip())
    text = re.sub(r"/{2,}", "/", re.sub(r"\.{2,}", ".", re.sub(r"-{2,}", "-", text)))
    parts = [part.strip(".-").removesuffix(".lock") for part in text.split("/")]
    return "/".join(part for part in parts if part)[:120]


class GitMap(ReviewedActions):
    async def _lines(self, *arguments, limit=8_000_000) -> list[str]:
        output = await self._git(list(arguments), limit=limit)
        return output.stdout.decode("utf-8", errors="replace").splitlines()

    async def _exists(self, reference: str) -> str:
        found = await self._git(["rev-parse", "--verify", "--quiet", reference + "^{commit}"], allow_failure=True)
        return found.stdout.decode().strip() if found.returncode == 0 else ""

    async def _trunk(self, main: str) -> str:
        """What the branches are compared with: main as GitHub had it at the last look, or the local one."""
        for name in filter(None, (main, "main", "master")):
            for reference in ("refs/remotes/origin/" + name, "refs/heads/" + name):
                if await self._exists(reference):
                    return reference
        return ""

    async def picture(self, main: str = "") -> Picture:
        trunk = await self._trunk(main)
        rows, refs, spaces, drawer = await asyncio.gather(
            self._lines("log", "--branches", "--remotes", "--tags", "HEAD", "--topo-order", f"--max-count={COMMITS + 1}", "--format=" + FIELDS),
            self._lines("for-each-ref", "--sort=-committerdate", "--count=2000",
                        "--format=%(refname)%1f%(objectname)%1f%(*objectname)%1f%(committerdate:iso-strict)%1f%(upstream:short)%1f%(HEAD)%1f%(contents:subject)",
                        "refs/heads", "refs/remotes", "refs/tags"),
            self.spaces(), self.drawer())
        commits = []
        for row in rows[:COMMITS]:
            sha, parents, author, when, title = (row.split("\x1f") + [""] * 5)[:5]
            if SHA.match(sha):
                commits.append(Commit(sha, tuple(parents.split()), author, when, title))
        by_sha = {commit.sha: commit for commit in commits}
        here = next((space for space in spaces if space.current), None)
        if here is not None and here.dirty and here.sha in by_sha:
            title = "1 cambio sin commit" if here.dirty == 1 else f"{here.dirty} cambios sin commit"
            commits.insert(0, Commit("", (here.sha,), "", "", title))
        places = {space.branch: space for space in spaces if space.branch}
        branches, copied = [], {}
        for row in refs:
            name, sha, peeled, when, upstream, head, title = (row.split("\x1f") + [""] * 7)[:7]
            kind, _, short = name.removeprefix("refs/").partition("/")
            if kind == "remotes" and short.endswith("/HEAD"):
                continue
            commit = by_sha.get(peeled or sha)
            if commit is not None:
                commit.refs.append((short, "head" if head == "*" else {"heads": "local", "remotes": "remote"}.get(kind, "tag")))
            if kind == "heads":
                place = places.get(short)
                branches.append(Branch(short, sha, when, title, upstream, folder=place.folder if place else "", current=head == "*"))
            elif kind == "remotes" and name != trunk:
                copied[short.partition("/")[2]] = Branch(short, sha, when, title, remote=True)
        local = {branch.name for branch in branches}
        branches += [branch for name, branch in copied.items() if name not in local]
        await self._compare(branches[:80], trunk)
        lay_out(commits)
        return Picture(commits, branches[:80], spaces, drawer, trunk, len(rows) > COMMITS, max(0, len(branches) - 80))

    async def _compare(self, branches: list[Branch], trunk: str) -> None:
        if not trunk:
            return
        limit = asyncio.Semaphore(8)

        async def one(branch):
            async with limit:
                output = await self._git(["rev-list", "--left-right", "--count", f"{trunk}...{branch.sha}", "--"], allow_failure=True)
            if output.returncode == 0:
                branch.behind, branch.ahead = (int(part) for part in output.stdout.split()[:2])
        await asyncio.gather(*(one(branch) for branch in branches))

    async def spaces(self) -> list[Space]:
        """Every folder that shares this repository, with what it has not saved."""
        output = await self._git(["worktree", "list", "--porcelain", "-z"])
        spaces = []
        for number, block in enumerate(filter(None, output.stdout.split(b"\0\0"))):
            values = dict(part.partition(b" ")[::2] for part in block.strip(b"\0").split(b"\0"))
            if b"bare" in values or b"worktree" not in values:
                continue
            folder = os.fsdecode(values[b"worktree"])
            spaces.append(Space(folder, values.get(b"branch", b"").decode(errors="replace").removeprefix("refs/heads/"),
                                values.get(b"HEAD", b"").decode(), number == 0, Path(folder) == self.folder,
                                missing=not Path(folder).is_dir()))
        limit = asyncio.Semaphore(6)

        async def look(space):
            async with limit:
                state = await local_state(space.folder)
            space.dirty = state.dirty if state else None
        await asyncio.gather(*(look(space) for space in spaces[:40] if not space.missing))
        return spaces

    async def drawer(self) -> list[dict]:
        rows = await self._lines("stash", "list", "--format=%H%x1f%aI%x1f%gs")
        found = []
        for row in rows[:100]:
            sha, when, text = (row.split("\x1f") + ["", ""])[:3]
            match = re.match(r"(?:WIP on|On) ([^:]*): (.*)", text)
            found.append({"sha": sha, "when": when, "branch": match.group(1) if match else "", "title": match.group(2) if match else text})
        return found

    async def lost(self) -> list[Commit]:
        """Commits that this folder once had and no branch, tag or drawer keeps. Git deletes them after some weeks."""
        rows = await self._lines("log", "--reflog", f"--max-count={LOST * 3}", "--format=" + FIELDS,
                                 "--not", "--branches", "--remotes", "--tags")
        kept = {item["sha"] for item in await self.drawer()}
        found = []
        for row in rows:
            sha, parents, author, when, title = (row.split("\x1f") + [""] * 5)[:5]
            if sha not in kept and not re.match(r"(WIP on|On|index on|untracked files on) [^:]*: ", title):
                found.append(Commit(sha, tuple(parents.split()), author, when, title))
        # Only the last commit of each lost line: a branch made there brings back the ones below.
        inside = {parent for commit in found for parent in commit.parents}
        return [commit for commit in found if commit.sha not in inside][:LOST]

    async def show(self, sha: str) -> str:
        if not SHA.match(sha):
            raise GitHubError("Ese commit no es válido.")
        parent = await self._exists(sha + "^1")
        base = [parent] if parent else [(await self._git(["hash-object", "-t", "tree", os.devnull])).stdout.decode().strip()]
        output = await self._git(["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--find-renames", *base, sha, "--"],
                                 limit=6_000_000)
        return output.stdout.decode("utf-8", errors="replace")

    async def clashes(self, shas, trunk: str) -> dict[str, list[str]]:
        """Which files would clash with main if each commit were merged now. Git tries it in memory, no folder changes."""
        limit = asyncio.Semaphore(4)

        async def one(sha):
            async with limit:
                output = await self._git(["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", trunk, sha], allow_failure=True)
            if output.returncode == 0:
                return sha, []
            if output.returncode == 1:
                return sha, [os.fsdecode(name) for name in output.stdout.split(b"\0")[1:] if name]
            return sha, None
        return {sha: names for sha, names in await asyncio.gather(*(one(sha) for sha in shas if SHA.match(sha))) if names is not None}

    # --- writes, one confirmed action each ---------------------------------------------------------
    async def _begin(self, approved, *, clean=False) -> None:
        if approved is not True:
            raise GitHubError("Confirma la acción antes de cambiar el repositorio.")
        await self._supported()
        if clean:
            state = await local_state(str(self.folder))
            if state is None or state.dirty:
                raise GitHubError("Esta carpeta tiene cambios sin guardar. Haz un commit o guárdalos en el cajón antes.")

    async def _free_name(self, name: str) -> None:
        valid = await self._git(["check-ref-format", "--branch", name], allow_failure=True)
        if not name or name.startswith("-") or valid.returncode:
            raise GitHubError("Ese nombre no sirve para una rama. Usa letras, números, guiones y /.")
        if await self._exists("refs/heads/" + name):
            raise GitHubError(f"Ya existe una rama {name}. Elige otro nombre.")

    async def _start(self, start: str) -> str:
        found = await self._exists(start) if start and not start.startswith("-") else ""
        if not found:
            raise GitHubError("El punto de partida ya no existe. Actualiza el mapa.")
        return found

    async def new_branch(self, name: str, start: str, *, switch=False, operator_approved=False) -> str:
        """``switch`` moves this folder there. Git refuses on its own if a change would be lost."""
        await self._begin(operator_approved)
        await self._free_name(name)
        sha = await self._start(start)
        await self._git(["branch", "--no-track", name, sha])
        if switch:
            await self.switch(name, operator_approved=True)
        return name

    async def switch(self, name: str, *, operator_approved=False) -> str:
        await self._begin(operator_approved)
        if not await self._exists("refs/heads/" + name):
            raise GitHubError("Esa rama ya no existe. Actualiza el mapa.")
        done = await self._git(["switch", "--no-guess", name], allow_failure=True)
        if done.returncode:
            if b"already" in done.stderr:
                raise GitHubError(f"{name} ya está abierta en otro espacio. Ábrela desde ahí.")
            raise GitHubError(f"Git no cambió a {name} porque se perderían cambios tuyos. Guárdalos en el cajón o haz un commit antes.")
        return name

    async def main_reference(self, repo: str, main: str) -> str:
        return f"refs/remotes/{await self._remote_for(repo, main, push=False)}/{main}"

    async def place_for(self, name: str) -> str:
        """Next to the other workspaces of this repository when there are some; if not, next to the first copy."""
        spaces = await self.spaces()
        first = Path(spaces[0].folder) if spaces else self.folder
        leaf = name.replace("/", "-")
        homes = [Path(space.folder).parent for space in spaces[1:] if not space.missing and Path(space.folder).parent != first.parent]
        home = max(set(homes), key=homes.count) if homes else None
        return str(home / leaf if home is not None and homes.count(home) > 1 else first.parent / f"{first.name}-{leaf}")

    async def new_space(self, name: str, start: str, folder: str, *, operator_approved=False) -> str:
        """A folder of its own for a branch. Everything else stays where it is."""
        await self._begin(operator_approved)
        target = Path(folder)
        if not target.is_absolute() or os.path.lexists(target):
            raise GitHubError(f"Ya existe {target}. Elige otro nombre.")
        if any(target.is_relative_to(Path(space.folder)) for space in await self.spaces()):
            raise GitHubError("Un espacio no puede ir dentro de otra copia del repositorio.")
        if await self._exists("refs/heads/" + name) and not start:
            create = [str(target), name]
            await self._no_filters("refs/heads/" + name)
        else:
            await self._free_name(name)
            sha = await self._start(start)
            await self._no_filters(sha)
            create = ["-b", name, "--no-track", str(target), sha]
        done = await self._git(["worktree", "add", *create], allow_failure=True)
        if done.returncode:
            raise GitHubError("Git no pudo crear el espacio. Revisa que la rama no esté abierta en otro y que haya permiso en esa carpeta.")
        return str(target)

    async def _only_here(self, sha: str, *, without: str = "") -> int:
        """Commits that would be left without a name."""
        known = [f"--exclude={without}"] if without else []
        rows = await self._lines("rev-list", "--count", sha, "--not", *known, "--branches", "--remotes", "--tags")
        return int(rows[0]) if rows else 0

    async def ignored(self, folder: str) -> list[str]:
        """What Git does not follow in a workspace and leaves with it, such as ``.venv``."""
        output = await GitMap(folder)._git(["status", "--porcelain", "-z", "--ignored", "--untracked-files=normal"])
        return [os.fsdecode(row[3:]) for row in output.stdout.split(b"\0") if row.startswith(b"!! ")]

    async def remove_space(self, folder: str, *, operator_approved=False) -> None:
        """The folder goes and its branch stays. With unsaved changes, or commits with no branch, nothing happens."""
        await self._begin(operator_approved)
        space = next((space for space in await self.spaces() if space.folder == folder), None)
        if space is None or space.main or space.current:
            raise GitHubError("Ese espacio no se puede quitar desde aquí.")
        if not space.missing:
            if space.dirty != 0:
                raise GitHubError("Ese espacio tiene cambios sin guardar. Ábrelo y haz un commit antes.")
            if not space.branch and await self._only_here(space.sha):
                raise GitHubError("Ese espacio tiene commits que no están en ninguna rama. Crea una rama ahí antes.")
        done = await self._git(["worktree", "remove", folder], allow_failure=True)
        if done.returncode:
            raise GitHubError("Git no quitó el espacio: está bloqueado o tiene algo sin guardar.")

    async def delete_branch(self, name: str, sha: str, *, operator_approved=False) -> None:
        """Only when every commit of the branch is also somewhere else."""
        await self._begin(operator_approved)
        reference = "refs/heads/" + name
        if await self._exists(reference) != sha:
            raise GitHubError("La rama cambió. Actualiza el mapa.")
        if any(space.branch == name for space in await self.spaces()):
            raise GitHubError(f"{name} está abierta en un espacio. Quita el espacio antes.")
        alone = await self._only_here(sha, without=name)
        if alone:
            raise GitHubError(f"{name} tiene {alone} commits que no están en ningún otro lado. Súbela a GitHub o únela antes de borrarla.")
        await self._git(["update-ref", "-d", reference, sha])

    async def save_away(self, title: str, *, operator_approved=False) -> None:
        await self._begin(operator_approved)
        before = await self._exists("refs/stash")
        await self._git(["stash", "push", "--include-untracked", "-m", title.strip()[:200] or "Cambios guardados"])
        if await self._exists("refs/stash") == before:
            raise GitHubError("No había cambios que guardar.")

    async def bring_back(self, sha: str, *, operator_approved=False) -> None:
        """Git keeps the saved changes in the drawer when they do not fit."""
        await self._begin(operator_approved, clean=True)
        rows = await self._lines("stash", "list", "--format=%H")
        if sha not in rows:
            raise GitHubError("Esos cambios ya no están en el cajón. Actualiza el mapa.")
        done = await self._git(["stash", "pop", f"stash@{{{rows.index(sha)}}}"], allow_failure=True)
        if done.returncode:
            raise GitHubError("Esos cambios chocan con los archivos de esta rama. Siguen en el cajón; revisa la carpeta antes de seguir.")

    async def _replay(self, verb: str, sha: str, what: str) -> str:
        if len((await self._lines("rev-list", "--parents", "--max-count=1", await self._start(sha)))[0].split()) > 2:
            raise GitHubError("Ese commit une dos ramas y no se puede " + what + " desde aquí.")
        options = ["--no-edit"] if verb == "revert" else ["-x"]
        done = await self._git([verb, *options, sha], allow_failure=True)
        if done.returncode:
            # The folder was clean, so going back leaves it exactly as it was.
            await self._git([verb, "--abort"], allow_failure=True)
            raise GitHubError("Ese commit choca con lo que tiene esta rama, o ya está aquí. No se cambió nada.")
        return await self._exists("HEAD")

    async def bring_commit(self, sha: str, *, operator_approved=False) -> str:
        await self._begin(operator_approved, clean=True)
        return await self._replay("cherry-pick", sha, "copiar")

    async def undo_commit(self, sha: str, *, operator_approved=False) -> str:
        """A new commit that does the opposite. The history stays."""
        await self._begin(operator_approved, clean=True)
        return await self._replay("revert", sha, "deshacer")
