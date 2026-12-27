"""Local disk and Git observations for the Qt spaces page. No network, no content indexing."""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from core.ide_state import state_home
from core.processes import ProcessFailure, capture_process
from core.worktrees import Worktree, WorktreeError, WorktreeManager, parse_worktree_list


def has_git_marker(folder: Path) -> bool:
    """An empty .git in an ancestor (e.g. /tmp) does not own this folder.

    Let Git check direct markers, worktree files and ambiguous repositories.
    """
    if (folder / ".git").exists():
        return True
    for parent in folder.parents:
        marker = parent / ".git"
        if not marker.exists():
            continue
        if marker.is_symlink() or not marker.is_dir():
            return True
        try:
            with os.scandir(marker) as entries:
                if next(entries, None) is not None:
                    return True
        except OSError:
            return True
    return False


def amount(n):
    if n is None:
        return "Sin medir"
    for suffix in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or suffix == "TiB":
            return f"{n:,} B" if suffix == "B" else f"{n:.1f} {suffix}"
        n /= 1024


@dataclass(frozen=True)
class Entry:
    path: Path
    size: int
    folder: bool
    note: str = ""


@dataclass(frozen=True)
class Usage:
    path: Path
    size: int | None = None
    entries: tuple[Entry, ...] = ()
    warning: str = ""


async def measure(path: Path) -> Usage:
    """GNU du counts allocated blocks, including hidden names, without following links."""
    if not path.is_dir() or path.is_symlink():
        return Usage(path, warning="Ruta ausente o enlace simbólico")
    try:
        proc = await capture_process(
            ["du", "-a", "-x", "-B1", "-0", "--max-depth=1", "--", str(path)],
            timeout=60, limit=16_000_000, env={**os.environ, "LC_ALL": "C"})
        sizes = {}
        for line in proc.stdout.split(b"\0"):
            if line:
                size, raw = line.split(b"\t", 1)
                sizes[Path(os.fsdecode(raw))] = int(size)
        entries = []
        # du omits second names for hard links. Keep those names visible as well.
        with os.scandir(path) as children:
            for child in children:
                p = Path(child.path)
                folder = child.is_dir(follow_symlinks=False)
                note = "Enlace" if child.is_symlink() else ""
                if p not in sizes:
                    note = "Sin sumar"
                if folder and os.path.ismount(p):
                    folder, note = False, "Otro montaje"
                entries.append(Entry(p, sizes.get(p, 0), folder, note))
        entries.sort(key=lambda x: (-x.size, x.path.name.casefold()))
        warning = proc.stderr.decode(errors="replace").strip() if proc.returncode else ""
        return Usage(path, sizes.get(path), tuple(entries), warning or ("Medición incompleta" if path not in sizes else ""))
    except (OSError, ValueError, TimeoutError, ProcessFailure) as exc:
        return Usage(path, warning=f"No se pudo medir con du · {exc or 'tiempo agotado'}")


@dataclass(frozen=True)
class Space:
    usage: Usage
    role: str
    record: Worktree | None = None
    reference: str = ""
    integrated: bool | None = None
    changes: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()
    activity: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    protected: bool = False

    @property
    def path(self):
        return self.usage.path

    @property
    def blockers(self):
        reasons = list(self.issues)
        if self.role != "Auxiliar":
            reasons.append(self.role)
        if self.protected:
            reasons.append("En uso por el IDE")
        if self.record and self.record.locked:
            reasons.append("Bloqueado por Git")
        if self.integrated is not True:
            reasons.append("Integración sin verificar" if self.integrated is None else "Sin integrar")
        if self.changes:
            reasons.append("Cambios locales")
        if self.ignored:
            reasons.append("Archivos ignorados")
        if self.activity:
            reasons.append("Procesos activos")
        if self.usage.warning or self.usage.size is None:
            reasons.append("Medición incompleta")
        return reasons

    @property
    def status(self):
        if self.issues or self.usage.warning:
            return "Revisar" if self.role == "Auxiliar" else self.role
        if self.activity:
            return "En uso"
        if self.role != "Auxiliar":
            return self.role
        if self.changes:
            return "Con cambios"
        if self.integrated:
            return "Integrado"
        return "Sin integrar" if self.integrated is False else "Sin referencia"


def inside(path, root):
    return path == root or root in path.parents


async def processes():
    """A snapshot, never a guarantee that no other program uses a folder."""
    proc = Path("/proc")
    if not (proc / "self/fd").is_dir():
        return None
    result = {}
    for i, pid in enumerate(proc.glob("[0-9]*")):
        if i % 32 == 0:
            await asyncio.sleep(0)
        try:
            paths = set()
            for link in [pid / "cwd", pid / "exe", *(pid / "fd").iterdir()]:
                try:
                    target = link.readlink()
                    if target.is_absolute():
                        paths.add(target)
                except OSError:
                    continue
            if paths:
                result[f"{(pid / 'comm').read_text(errors='replace').strip()} · PID {pid.name}"] = paths
        except OSError:
            continue
    return result


def _orphans(records, common):
    """Only sibling pointers into this repository's own worktree registry."""
    known = {Path(r.path) for r in records}
    for parent in sorted({p.parent for p in known}):
        try:
            if parent in (Path("/"), Path.home()) or not parent.is_dir():
                continue
            with os.scandir(parent) as children:
                for child in children:
                    if not child.is_dir(follow_symlinks=False):
                        continue
                    p = Path(child.path)
                    marker = p / ".git"
                    if p in known or marker.is_symlink() or not marker.is_file():
                        continue
                    try:
                        with marker.open("rb") as stream:
                            line = stream.readline(8192).rstrip(b"\r\n")
                        if line.startswith(b"gitdir: ") and (p / os.fsdecode(line[8:])).resolve().parent == common / "worktrees":
                            yield p
                    except (OSError, RuntimeError):
                        continue
        except OSError:
            continue


def installation_paths():
    source = Path(__file__).resolve().parents[2]
    prefix = Path(sys.prefix).resolve()
    if source.parent == prefix.parent and source.parent.name == "isycode-ide-app":
        yield source.parent, "Instalación"
    else:
        yield source / "ide" if (source / "ide").is_dir() else Path(__file__).resolve().parent, "Aplicación"
        if sys.prefix != sys.base_prefix:
            yield prefix, "Entorno"
    yield state_home(), "Datos del IDE"


class SpaceInventory(WorktreeManager):
    def _env(self):
        return {**super()._env(), "GIT_NO_LAZY_FETCH": "1"}

    async def list_worktrees(self):
        data = await self._git(["worktree", "list", "--porcelain", "-z"])
        if "\n" in data or "\r" in data or "\ufffd" in data:
            raise WorktreeError("Git informó una ruta o un bloqueo que no puede mostrarse de forma inequívoca.")
        return parse_worktree_list(data.replace("\0", "\n"))

    async def _reference(self):
        refs = (await self._git(["for-each-ref", "--format=%(refname:short)",
                                 "refs/heads", "refs/remotes"])).splitlines()
        default = (await self._git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                                   allow_failure=True)).strip()
        return next((r for r in (default, "origin/main", "origin/master", "main", "master") if r and r in refs), "")

    async def _inspect(self, r, primary, reference, running, active):
        path = Path(r.path)
        role = "Principal" if primary else "Auxiliar"
        if r.prunable or not path.is_dir():
            return Space(Usage(path, warning="Registro de Git sin carpeta disponible"), "Ausente", r)
        if path.is_symlink() or path.resolve() != path or path in (Path("/"), Path.home()):
            return Space(Usage(path, warning="No se recorre esta ruta"), "Protegido", r)
        issues = []
        changes, ignored = [], []
        integrated = None
        if running is None:
            issues.append("Sin datos de procesos")
        activity = tuple(name for name, paths in (running or {}).items()
                         if any(inside(p, path) for p in paths))
        protected = any(inside(p, path) for p in (self.repo, active, Path(__file__).resolve(), Path(sys.prefix)))
        try:
            if r.bare or (path / ".git").is_symlink():
                raise WorktreeError("Repositorio sin árbol de trabajo o registro enlazado")
            common = (await self._git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)).strip()
            top = (await self._git(["rev-parse", "--show-toplevel"], cwd=path)).rstrip("\n")
            if Path(common) != self.common or Path(top) != path:
                raise WorktreeError("El registro de Git apunta a otra carpeta")
            if not primary:
                directory = Path((await self._git(["rev-parse", "--absolute-git-dir"], cwd=path)).strip())
                if directory.parent != self.common / "worktrees" or (directory / "gitdir").read_text().rstrip("\n") != str(path / ".git"):
                    raise WorktreeError("El enlace de retorno de Git no coincide")
            status = await self._git(["status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all",
                                      "--ignored", "--ignore-submodules=none"], cwd=path)
            for line in status.split("\0"):
                if line.startswith("!! "):
                    ignored.append(line[3:])
                elif line:
                    changes.append(line)
            if reference and r.head and r.head.strip("0"):
                integrated = int(await self._git(["rev-list", "--count", reference + ".." + r.head])) == 0
        except (WorktreeError, OSError, ValueError) as exc:
            issues.append(str(exc))
        return Space(await measure(path), role, r, reference, integrated, tuple(changes), tuple(ignored),
                     activity, tuple(issues), protected)

    async def scan(self, active, *, installation=False, progress=lambda text: None):
        if installation:
            result = []
            for path, role in installation_paths():
                progress(str(path))
                result.append(Space(await measure(path), role))
            return result
        if self.repo in (Path.home(), Path("/")):
            raise WorktreeError("Elige una carpeta de proyecto para medirla.")
        if not has_git_marker(self.repo):
            return [Space(await measure(self.repo), "Carpeta")]
        self.common = Path((await self._git(["rev-parse", "--path-format=absolute", "--git-common-dir"])).strip())
        records = await self.list_worktrees()
        reference = await self._reference()
        running = await processes()
        result = []
        for i, r in enumerate(records):
            progress(f"{i + 1} de {len(records)} · {r.path}")
            row = await self._inspect(r, i == 0, reference, running, active)
            if any(other != r and inside(Path(other.path), row.path) for other in records):
                row = replace(row, issues=(*row.issues, "Contiene otro espacio"))
            result.append(row)
        for path in _orphans(records, self.common):
            progress(str(path))
            result.append(Space(await measure(path), "Huérfano", issues=("Comparte un registro sin tener entrada propia",)))
        return result

    async def retire(self, reviewed, active, *, approved=False):
        """Only an exact, integrated, clean, unused copy. Never force, prune or delete a branch."""
        if approved is not True or reviewed.blockers or not reviewed.record:
            raise WorktreeError("Hace falta confirmar un espacio integrado y sin riesgos pendientes.")
        records = await self.list_worktrees()
        if reviewed.record not in records[1:] or any(
                other != reviewed.record and inside(Path(other.path), reviewed.path) for other in records):
            raise WorktreeError("Cambió el registro de espacios. Vuelve a medir.")
        current = await self._inspect(reviewed.record, False, await self._reference(), await processes(), active)
        if current.blockers or current != reviewed:
            raise WorktreeError("El espacio cambió o está en uso. Vuelve a medir.")
        # Avoid the older panel's force option. Leave the branch and Git's own
        # last-minute checks intact, including its refusal to remove dirty work.
        await self._git(["worktree", "remove", "--", str(reviewed.path)])
