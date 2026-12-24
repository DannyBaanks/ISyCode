"""Reviewed commits from the Git page. The file list is always relative to the open checkout."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from core.github_local import LocalActions
from core.github_service import GitHubError
from core.ide_state import async_state_lock, project_state
from core.sensitive_paths import has_sensitive_path_part


MAX_CHANGES = 500   # every one is opened to know that it is text


@dataclass(frozen=True)
class CommitReview:
    repo: str
    folder: str
    branch: str
    head: str
    paths: tuple[str, ...]
    new: tuple[str, ...]
    diff: str


def editable(root: Path, name: str) -> bool:
    path = Path(name)
    if (not name or path.is_absolute() or str(path) != name or ".." in path.parts or "\\" in name
            or not name.isprintable() or has_sensitive_path_part(path)
            or any(part.casefold() in {".isycode-ide", ".isyvm", ".isyroot"} for part in path.parts)):
        return False
    file = root / path
    try:
        if file.resolve() != file or not file.is_file() or file.stat().st_size > 1_000_000:
            return False
        with file.open("rb") as stream:
            content = stream.read(1_000_001)
        if len(content) > 1_000_000 or b"\0" in content:
            return False
        content.decode("utf-8")
        return True
    except (OSError, RuntimeError, UnicodeDecodeError):
        return False


class ReviewedActions(LocalActions):
    async def changed_files(self):
        await self._supported()
        result = await self._git(["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                                  "--ignore-submodules=all"])
        changes = {}
        for entry in result.stdout.split(b"\0"):
            if not entry:
                continue
            name = os.fsdecode(entry[3:])
            # A partial stage carries a second version. Leave both untouched.
            if entry[:2] in {b" M", b"M ", b"A ", b"??"} and editable(self.folder, name):
                changes[name] = entry[:2].decode()
                if len(changes) == MAX_CHANGES:
                    break
        return changes

    async def review(self, repo, paths):
        paths = tuple(dict.fromkeys(paths))
        if not paths or len(paths) > 50:
            raise GitHubError("Elige de 1 a 50 archivos para revisar.")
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
            raise GitHubError("La selección no tiene un diff de texto pequeño que se pueda revisar.")
        try:
            text = diff.decode("utf-8")
        except UnicodeDecodeError:
            raise GitHubError("Selecciona archivos de texto UTF-8.") from None
        return CommitReview(repo, str(self.folder), status.branch, status.head, paths, new, text)

    async def commit_review(self, review, message, *, operator_approved=False):
        if operator_approved is not True or not message.strip() or len(message) > 4000:
            raise GitHubError("Revisa los archivos y confirma el mensaje del commit.")
        async with async_state_lock(project_state(self.folder) / "workspace-edit.lock"):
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
