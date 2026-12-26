"""Reviewed commits from the Git page, in any folder of a repository. The names are relative to that folder."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from core.github_local import LocalActions
from core.github_service import GitHubError
from core.ide_state import async_state_lock, project_state, state_home
from core.sensitive_paths import has_sensitive_path_part


MAX_CHANGES = 500   # every one is opened to know that it is text
MAX_FILES = 200     # in one commit


@dataclass(frozen=True)
class CommitReview:
    repo: str
    folder: str
    branch: str
    head: str
    paths: tuple[str, ...]
    new: tuple[str, ...]
    diff: str


# Hidden files that belong to a project. Any other new hidden file waits for the user to choose it.
PROJECT_HIDDEN = frozenset({".github", ".gitignore", ".gitattributes", ".gitmodules", ".editorconfig"})


def problem(root: Path, name: str, *, gone=False) -> str:
    """Why this file can not go in a commit from here. Empty when it can."""
    path = Path(name)
    if name.endswith("/"):
        return "carpeta con su propio Git"
    if (not name or path.is_absolute() or str(path) != name or ".." in path.parts or "\\" in name
            or not name.isprintable()):
        return "nombre no admitido"
    if (has_sensitive_path_part(path)
            or any(part.casefold() in {".isycode-ide", ".isyvm", ".isyroot"} for part in path.parts)):
        return "puede tener datos privados"
    file = root / path
    if gone:
        return "" if not file.exists() and not file.is_symlink() else "cambió mientras se leía"
    try:
        if file.resolve() != file or not file.is_file():
            return "enlace o archivo especial"
        with file.open("rb") as stream:
            content = stream.read(1_000_001)
        if len(content) > 1_000_000:
            return "más de 1 MB"
        if b"\0" in content:
            return "no es texto"
        content.decode("utf-8")
        return ""
    except UnicodeDecodeError:
        return "no es texto"
    except (OSError, RuntimeError):
        return "no se puede leer"


def editable(root: Path, name: str) -> bool:
    return not problem(root, name)


def preselected(changes: dict[str, str]) -> list[str]:
    """What a commit normally takes: everything Git already follows, and new files unless they are hidden or too many."""
    new = [name for name, state in changes.items() if state == "??"]
    skip = {name for name in new if any(part.startswith(".") and part not in PROJECT_HIDDEN for part in Path(name).parts)}
    if len(new) - len(skip) > 50:
        skip = set(new)
    return [name for name in changes if name not in skip][:MAX_FILES]


# --- ignoring what can not go up -----------------------------------------------------------------

CACHE_SEGMENTS = frozenset({".cache", "cache", "__pycache__", "node_modules", "target", "zig-out",
                            "zig-cache", ".home-build", "DerivedData", "Pods", ".build", "build"})
CODE_SUFFIXES = frozenset({".py", ".zig", ".rs", ".swift", ".js", ".ts", ".tsx", ".c", ".h", ".cpp", ".go",
                           ".java", ".kt", ".rb", ".md", ".toml", ".json", ".yaml", ".yml"})


def _escape(name: str) -> str:
    return "".join("\\" + ch if ch in "#![*?\\" else ch for ch in name)


def suggest_ignore(paths) -> str:
    """One pattern for a group of excluded files: the cache root, not twelve lines.

    A single loose binary keeps its exact path. A group under a cache/build
    folder proposes that folder. Anything else proposes the common folder
    only when every path shares it, and the dialog shows it editable.
    """
    names = [str(name).rstrip("/") for name in paths if str(name).strip("/")]
    if not names:
        return ""
    if len(names) == 1 and not str(paths[0]).endswith("/"):
        parts = Path(names[0]).parts
        for index, part in enumerate(parts[:-1]):
            if part in CACHE_SEGMENTS:
                return "/".join(parts[:index + 1]) + "/"
        return _escape(names[0])
    split = [Path(name).parts for name in names]
    common = []
    for group in zip(*split):
        if len(set(group)) != 1:
            break
        common.append(group[0])
    for index, part in enumerate(common):
        if part in CACHE_SEGMENTS:
            return "/".join(common[:index + 1]) + "/"
    if len(common) >= 2:
        return "/".join(common) + "/"
    if len(names) == 1:
        return names[0] + "/"
    return _escape(names[0])


def pattern_warning(pattern: str) -> str:
    """Why this pattern could eat code. Empty when it looks safe."""
    text = pattern.strip()
    if not text or text in {"/", "*", "**", "./"}:
        return "Ese patrón se comería todo el repositorio."
    if text.startswith("*") and Path(text).suffix in CODE_SUFFIXES:
        return f"Ese patrón ignoraría todo el código {Path(text).suffix} del repositorio."
    if "*" in text and "/" not in text.strip("/"):
        return "Ese patrón aplica en todas las carpetas del repositorio."
    if text.endswith("/") and len(Path(text).parts) == 1 and not text.startswith("."):
        return "Esa es una carpeta raíz del repositorio; revisa que no lleve código."
    return ""

class ReviewedActions(LocalActions):
    async def changed_files(self):
        return (await self.changes())[0]

    async def changes(self) -> tuple[dict[str, str], dict[str, str]]:
        """(files that can go in a commit with their state, the others with the reason)."""
        await self._supported()
        result = await self._git(["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                                  "--ignore-submodules=all"])
        changes, left = {}, {}
        for entry in result.stdout.split(b"\0"):
            if not entry:
                continue
            name = os.fsdecode(entry[3:])
            state = entry[:2].decode()
            if state not in {" M", "M ", "A ", "??", " D", "D "}:
                # A partial stage carries a second version. Leave both untouched.
                left[name] = "conflicto" if "U" in state or state in {"AA", "DD"} else "preparado solo en parte"
            elif len(changes) >= MAX_CHANGES:
                left[name] = "demasiados cambios a la vez"
            elif why := problem(self.folder, name, gone="D" in state):
                left[name] = why
            else:
                changes[name] = state
        # A folder is not a file: its contents were already judged one by one.
        for name in [n for n in changes if n.endswith("/")]:
            left[name] = "carpeta; su contenido se revisa archivo por archivo"
            del changes[name]
        for name in [n for n in left if n.endswith("/") and any(other != n and other.startswith(n) for other in left)]:
            del left[name]
        return changes, left

    async def subjects(self, paths=(), limit=40) -> list[str]:
        """Subjects of the last commits, of the whole branch or only of those that touched ``paths``."""
        log = await self._git(["log", "--no-merges", "--format=%s", f"--max-count={limit}", "HEAD", "--",
                               *(":(literal)" + name for name in paths)], allow_failure=True)
        return log.stdout.decode("utf-8", errors="replace").splitlines() if log.returncode == 0 else []

    async def review(self, repo, paths):
        paths = tuple(dict.fromkeys(paths))
        if not paths or len(paths) > MAX_FILES:
            raise GitHubError(f"Elige de 1 a {MAX_FILES} archivos para el commit.")
        changes = await self.changed_files()
        if any(name not in changes for name in paths):
            raise GitHubError("La selección cambió o incluye archivos no admitidos. Actualiza la lista.")
        status = await self.inspect(expected_repo=repo)
        if not status.branch or status.conflicts:
            raise GitHubError("Elige una rama y resuelve los conflictos antes del commit.")
        new = tuple(name for name in paths if changes[name] == "??")
        attrs = (await self._git(["check-attr", "-z", "filter", "--", *paths])).stdout.split(b"\0")
        if any(value not in {b"unspecified", b"unset"} for value in attrs[2::3]):
            raise GitHubError("La selección usa filtros Git. Revisa esos archivos en la terminal.")
        flags = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--full-index"]
        chunks = []
        tracked = [":(literal)" + name for name in paths if name not in new]
        if tracked:
            chunks.append((await self._git([*flags, status.head, "--", *tracked])).stdout)
        for name in new:
            result = await self._git([*flags, "--no-index", "--", os.devnull, name], allow_failure=True)
            if result.returncode != 1:
                raise GitHubError("No se pudo revisar el archivo nuevo.")
            chunks.append(result.stdout)
        diff = b"".join(chunks)
        if not diff or len(diff) > 1_000_000 or b"\nBinary files " in diff:
            raise GitHubError("No se pudo preparar el diff: los archivos elegidos suman más de 1 MB de cambios o ya no cambian.")
        try:
            text = diff.decode("utf-8")
        except UnicodeDecodeError:
            raise GitHubError("Selecciona archivos de texto UTF-8.") from None
        return CommitReview(repo, str(self.folder), status.branch, status.head, paths, new, text)

    async def commit_review(self, review, message, *, operator_approved=False):
        if operator_approved is not True or not message.strip() or len(message) > 4000:
            raise GitHubError("Revisa los archivos y confirma el mensaje del commit.")
        # The agent takes the same lock in the project it works on. Another folder gets no files of the IDE.
        state = project_state(self.folder)
        lock = state / "workspace-edit.lock" if state.is_dir() else state_home() / "github-commit.lock"
        try:
            async with async_state_lock(lock):
                return await self._commit_locked(review, message)
        except TimeoutError as exc:
            raise GitHubError(str(exc)) from None

    async def _commit_locked(self, review, message):
        if review != await self.review(review.repo, review.paths):
            raise GitHubError("La rama o los archivos cambiaron. Vuelve a revisar el diff.")
        # --only accepts new files with intent-to-add and leaves unrelated staged changes alone.
        if review.new:
            await self._git(["add", "--intent-to-add", "--", *(":(literal)" + p for p in review.new)])
        await self._git(["commit", "--only", "-m", message.strip(), "--", *(":(literal)" + p for p in review.paths)])
        return (await self._git(["rev-parse", "--verify", "HEAD"])).stdout.decode().strip()

    async def push_head(self, repo, branch, head, *, operator_approved=False):
        if operator_approved is not True:
            raise GitHubError("Confirma los commits que quieres subir.")
        status = await self.inspect(expected_repo=repo)
        if not branch or status.branch != branch or status.head != head:
            raise GitHubError("La rama o el commit cambiaron. Revisa la subida de nuevo.")
        return await self.push_branch(repo, operator_approved=True, expected_head=head)

    async def tracked(self, paths) -> list[str]:
        found = []
        for name in paths:
            result = await self._git(["ls-files", "-z", "--", ":(literal)" + name])
            if result.stdout:
                if result.stdout != os.fsencode(name) + b"\0":
                    raise GitHubError("La selección contiene varias rutas. Elige archivos individuales.")
                found.append(name)
        return found

    async def already_ignored(self, paths) -> bool:
        if not paths:
            return False
        result = await self._git(["check-ignore", "-q", "--", *paths], allow_failure=True)
        return result.returncode == 0

    async def ignore(self, pattern: str, paths, *, where: str = "gitignore", operator_approved=False) -> str:
        """Append one pattern to .gitignore (for everyone) or .git/info/exclude (only this PC).

        Returns where it landed, or "ya" when Git already ignores those paths.
        Tracked files are refused here: ignoring them does nothing until they
        stop being tracked, and that is a separate, explicit decision.
        """
        if operator_approved is not True:
            raise GitHubError("Falta tu confirmación para ignorar eso.")
        pattern = pattern.strip()
        if not pattern or "\n" in pattern or pattern.startswith("!"):
            raise GitHubError("Ese patrón no se puede escribir tal cual.")
        if await self.tracked(paths):
            raise GitHubError("Eso ya está rastreado por Git: .gitignore no lo saca. "
                              "Primero hay que dejar de rastrearlo, y eso se confirma aparte.")
        if await self.already_ignored(paths):
            return "ya"
        if where == "exclude":
            found = await self._git(["rev-parse", "--git-path", "info/exclude"])
            target = Path(found.stdout.decode().strip())
            if not target.is_absolute():
                target = self.folder / target
        else:
            target = self.folder / ".gitignore"
        try:
            before = target.read_text(encoding="utf-8") if target.exists() else ""
        except OSError as exc:
            raise GitHubError("No se pudo leer " + target.name + ".") from exc
        if pattern in {line.strip() for line in before.splitlines()}:
            return "ya"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as stream:
                if before and not before.endswith("\n"):
                    stream.write("\n")
                stream.write(pattern + "\n")
        except OSError as exc:
            raise GitHubError("No se pudo escribir " + target.name + ".") from exc
        return where

    async def untrack(self, paths, *, operator_approved=False) -> list[str]:
        """git rm --cached: the file stays on disk, Git stops following it."""
        if operator_approved is not True:
            raise GitHubError("Falta tu confirmación para dejar de rastrear eso.")
        found = await self.tracked(paths)
        if found:
            await self._git(["rm", "--cached", "--", *(":(literal)" + p for p in found)])
        return found
