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
