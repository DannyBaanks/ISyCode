"""Conservative self-update support for ISyCode source checkouts."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


OFFICIAL_REPOSITORY = "https://github.com/DannyBaanks/ISyCode.git"
GENERATED_COVERAGE_SNAPSHOT = "docs/security/m15-authority-coverage.json"
# Local plumbing (rev-parse, status, diff) must never hang the terminal. A first
# clone or a catch-up after weeks of commits is a different job: measured here at
# 205 s for a 927-commit / 164 MB delta, so a shared 90 s cap aborted downloads
# that were still progressing correctly.
GIT_LOCAL_TIMEOUT = 90
GIT_NETWORK_TIMEOUT = 900
# Subcommands that talk to a remote. Anything else stays on the local budget, so
# a new network call site only has to use the real Git subcommand to be covered.
_NETWORK_GIT_COMMANDS = frozenset({"fetch", "clone", "ls-remote", "pull", "push"})
_DANGEROUS_CONFIG = re.compile(
    r"(^|\.)(filter|diff|merge)\..*\.(clean|smudge|process|textconv|command|driver)$"
    r"|(^|\.)(core\.fsmonitor|core\.hookspath|core\.sshcommand|credential\.helper)$"
    r"|(^|\.)(include|includeif)\."
    r"|(^|\.)(remote\..*\.(uploadpack|receivepack|vcs))$"
    r"|(^|\.)(url\..*\.insteadof|http\..*\.extraheader)$",
    re.IGNORECASE,
)
_NETWORK_ENVIRONMENT_KEYS = frozenset({
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "ssl_cert_file", "ssl_cert_dir", "curl_ca_bundle", "git_ssl_cainfo",
})


@dataclass(frozen=True)
class UpdateReport:
    status: str
    lines: tuple[str, ...]


class SelfUpdater:
    """Inspect and fast-forward a clean checkout without shelling out to user hooks."""

    def __init__(self, source_root: Path | str | None = None, *, data_home: Path | str | None = None,
                 command_runner=subprocess.run, allow_local_remotes: bool = False,
                 official_repository: str = OFFICIAL_REPOSITORY,
                 discover_source_checkout: bool = True,
                 confirm=None):
        self.source_root = (Path(source_root).resolve() if source_root is not None else
                            self.discover_checkout() if discover_source_checkout else None)
        self.data_home = Path(data_home) if data_home is not None else None
        self.command_runner = command_runner
        self.allow_local_remotes = allow_local_remotes
        self.official_repository = official_repository
        # Asked before anything beyond a clean fast-forward (backing up local
        # changes in a stash, or creating a merge commit). None means "no".
        self.confirm = confirm

    def _confirmed(self, question: str, details: tuple[str, ...] = ()) -> bool:
        if self.confirm is None:
            return False
        try:
            return self.confirm(question, details) is True
        except (EOFError, KeyboardInterrupt):
            return False

    @staticmethod
    def discover_checkout(package_file: Path | str | None = None) -> Path | None:
        start = Path(package_file or __file__).resolve()
        for candidate in (start.parent, *start.parents):
            if (candidate / "pyproject.toml").is_file() and (
                    (candidate / ".git").exists() or (candidate / ".git").is_file()):
                return candidate
        return None

    @staticmethod
    def _git_path() -> str:
        for candidate in ("/usr/local/bin/git", "/usr/bin/git", "/bin/git"):
            if Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return candidate
        return shutil.which("git") or "git"

    def _env(self) -> dict[str, str]:
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(Path.home()),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_ATTR_NOSYSTEM": "1",
        }
        if os.name == "nt":
            # Native Windows programs such as Git need SystemRoot even when
            # their environment is otherwise deliberately kept minimal.
            system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
            if system_root:
                env["SYSTEMROOT"] = system_root
        # Keep Git isolated from arbitrary user environment while allowing the
        # standard proxy and trusted-CA settings needed on managed networks.
        # Deliberately exclude variables that disable TLS verification.
        for key, value in os.environ.items():
            if key.casefold() in _NETWORK_ENVIRONMENT_KEYS:
                env[key] = value
        return env

    def _git(self, *args: str, cwd: Path | None = None, check: bool = True,
             local_file_protocol: bool = False, timeout: int | None = None):
        options = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                   "-c", "diff.external=", "-c", "credential.helper=",
                   "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
        if local_file_protocol:
            options.extend(["-c", "protocol.file.allow=always"])
        if timeout is None:
            timeout = (GIT_NETWORK_TIMEOUT if args and args[0] in _NETWORK_GIT_COMMANDS
                       else GIT_LOCAL_TIMEOUT)
        try:
            result = self.command_runner(
                [self._git_path(), *options, *args],
                cwd=str(cwd or self.source_root),
                env=self._env(),
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            name = args[0] if args else "operación"
            raise RuntimeError(
                f"Git '{name}' superó {timeout} s y se canceló. Lo que ya se descargó se "
                "conserva; vuelve a ejecutar isycode actualizar para continuar."
            )
        except OSError:
            raise RuntimeError("No se pudo ejecutar Git de forma segura.")
        if check and result.returncode:
            raise RuntimeError("Falló una operación Git; no se modificó el checkout.")
        return result

    def _adopt_published_upstream(self, branch_name: str) -> str | None:
        """Configure tracking for a branch already published on the one official remote."""
        if self._git("check-ref-format", "--branch", branch_name, check=False).returncode:
            return None
        published = []
        for candidate in (line.strip() for line in self._git("remote").stdout.splitlines()):
            if not candidate:
                continue
            url = self._git("remote", "get-url", candidate, check=False)
            if url.returncode or not self._remote_allowed(url.stdout.strip()):
                continue
            heads = self._git("ls-remote", "--heads", candidate, f"refs/heads/{branch_name}", check=False,
                              local_file_protocol=self.allow_local_remotes)
            if heads.returncode == 0 and any(
                    line.split("\t", 1)[-1] == f"refs/heads/{branch_name}" for line in heads.stdout.splitlines()):
                published.append(candidate)
        if len(published) != 1:
            return None
        remote_name = published[0]
        tracking = f"refs/remotes/{remote_name}/{branch_name}"
        refspecs = self._git("config", "--get-all", f"remote.{remote_name}.fetch", check=False).stdout.split()
        covered = {f"+refs/heads/*:refs/remotes/{remote_name}/*", f"refs/heads/*:refs/remotes/{remote_name}/*",
                   f"+refs/heads/{branch_name}:{tracking}", f"refs/heads/{branch_name}:{tracking}"}
        if not covered.intersection(refspecs):
            # --depth installs are single-branch: add only this branch's mapping.
            self._git("config", "--add", f"remote.{remote_name}.fetch", f"+refs/heads/{branch_name}:{tracking}")
        fetch = self._git("fetch", "--no-tags", "--no-recurse-submodules", remote_name,
                          f"+refs/heads/{branch_name}:{tracking}", check=False,
                          local_file_protocol=self.allow_local_remotes)
        if fetch.returncode:
            return None
        if self._git("branch", "--set-upstream-to", f"{remote_name}/{branch_name}", branch_name,
                     check=False).returncode:
            return None
        return f"La rama no tenía upstream; se enlazó a {remote_name}/{branch_name}, que ya estaba publicada."

    def _official_default_branch(self, context: str) -> tuple[str, str] | UpdateReport:
        """Resolve the single official remote and the branch its HEAD advertises.

        Used when the checkout gives no tracking branch to follow (detached HEAD
        or a local-only branch). Never guesses main/master and never creates,
        moves or publishes a branch.
        """
        remotes = [line.strip() for line in self._git("remote").stdout.splitlines() if line.strip()]
        allowed = []
        for candidate in remotes:
            candidate_url = self._git("remote", "get-url", candidate, check=False)
            if candidate_url.returncode == 0 and self._remote_allowed(candidate_url.stdout.strip()):
                allowed.append(candidate)
        if len(allowed) != 1:
            return UpdateReport("blocked", (
                f"{context} y no hay un único remoto oficial para determinar qué actualizar.",
                f"Agrega el remoto oficial con: git remote add isycode {self.official_repository}",
            ) if not allowed else (
                f"{context} y hay varios remotos oficiales; no se adivinó cuál usar.",
            ))
        remote_name = allowed[0]
        advertised = self._git("ls-remote", "--symref", remote_name, "HEAD", check=False,
                               local_file_protocol=self.allow_local_remotes)
        match = re.search(r"^ref:\s+refs/heads/(\S+)\s+HEAD$", advertised.stdout, re.MULTILINE)
        if advertised.returncode or not match:
            return UpdateReport("blocked", (
                f"{context} y no se pudo identificar la rama predeterminada del remoto oficial.",
            ))
        return remote_name, match.group(1)

    def _config_keys_safe(self) -> bool:
        root = self.source_root
        if root is None:
            return False
        git_dir_result = self._git("rev-parse", "--absolute-git-dir", check=False)
        if git_dir_result.returncode:
            return False
        git_dir = Path(git_dir_result.stdout.strip())
        common_result = self._git("rev-parse", "--git-common-dir", check=False)
        if common_result.returncode:
            return False
        common_dir = Path(common_result.stdout.strip())
        if not common_dir.is_absolute():
            common_dir = (root / common_dir).resolve()
        config_paths = [common_dir / "config", git_dir / "config.worktree"]
        for config in config_paths:
            if not config.is_file():
                continue
            result = self._git("config", "--file", str(config), "--no-includes",
                               "--name-only", "--list", "-z", check=False)
            if result.returncode:
                return False
            keys = [key.casefold() for key in result.stdout.split("\0") if key]
            if any(_DANGEROUS_CONFIG.search(key) for key in keys):
                return False
        return True

    def _remote_allowed(self, url: str) -> bool:
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            return False
        # A Windows absolute path such as ``C:\\...`` is parsed as URL scheme
        # ``c``. The opt-in test/local-remotes mode must recognize that native
        # filesystem path without weakening the production HTTPS allowlist.
        if self.allow_local_remotes and (not parsed.scheme or Path(url).is_absolute()):
            return True
        if (parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.username
                or parsed.password or port not in (None, 443) or parsed.query or parsed.fragment):
            return False
        try:
            official = urlsplit(self.official_repository)
            path = unquote(parsed.path)
            official_path = unquote(official.path)
        except (AttributeError, ValueError):
            return False
        # Bind both owner and repository to the configured official source; a
        # matching final component alone lets any GitHub user impersonate ISyCode.
        if (official.scheme != "https" or official.hostname != "github.com"
                or not official_path or official.username or official.password):
            return False
        def canonical(value: str) -> str:
            return value.rstrip("/").removesuffix(".git").casefold()

        return canonical(path) == canonical(official_path)

    @staticmethod
    def _clean_line(value: str) -> str:
        return "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in value).strip()

    @staticmethod
    def _clean_pycache(root: Path) -> int:
        count = 0
        try:
            for p in root.rglob("__pycache__"):
                if p.is_dir() and not any(part.startswith(".") for part in p.parts if part != "__pycache__"):
                    shutil.rmtree(p, ignore_errors=True)
                    count += 1
        except Exception:
            pass
        return count

    def _incoming_details(self) -> tuple[str, list[str], list[str], list[str]]:
        counts = self._git("rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD").stdout.split()
        ahead, behind = (int(counts[0]), int(counts[1]))
        commits = self._git("log", "--format=%h %s", "HEAD..FETCH_HEAD").stdout.splitlines()
        summary = self._git("diff", "--stat", "HEAD...FETCH_HEAD").stdout.splitlines()
        paths = [p for p in self._git("diff", "--name-only", "-z", "HEAD...FETCH_HEAD").stdout.split("\0") if p]
        return f"{ahead} {behind}", commits, summary, paths

    def _ignored_paths(self) -> list[str]:
        result = self._git("ls-files", "--others", "--ignored", "--directory",
                           "--exclude-standard", "-z", check=False)
        return [p.rstrip("/") for p in result.stdout.split("\0") if p]

    def _merge_preview(self) -> tuple[str, list[str]]:
        """Preflight a merge without touching the index or working tree."""
        result = self._git("merge-tree", "--write-tree", "HEAD", "FETCH_HEAD", check=False)
        if result.returncode == 0:
            return "clean", []
        if result.returncode != 1:
            return "error", []
        paths: list[str] = []
        for line in result.stdout.splitlines():
            match = re.search(r"Merge conflict in (.+)$", line)
            if match:
                path = self._clean_line(match.group(1))
                if path and path not in paths:
                    paths.append(path)
        return "conflict", paths[:30]

    @staticmethod
    def _overlap(path: str, ignored: str) -> bool:
        return path == ignored or path.startswith(ignored + "/") or ignored.startswith(path + "/")

    @staticmethod
    def _external_symlinks(root: Path, paths: list[str]) -> list[str]:
        """Dirty links whose target is outside the checkout; never pack their contents.

        A self-update may stash ordinary local work, but following a private
        external link (agent memory, credentials, personal state) could copy
        data that does not belong to the repository. The link itself is left
        dirty and untouched; an incoming change to it blocks instead.
        """
        canonical_root = root.resolve()
        external = []
        for path in paths:
            candidate = root / path
            try:
                if not candidate.is_symlink():
                    continue
                resolved = candidate.resolve(strict=False)
            except (OSError, RuntimeError):
                continue
            try:
                resolved.relative_to(canonical_root)
            except ValueError:
                external.append(path)
        return external

    def run(self, check_only: bool = False) -> UpdateReport:
        root = self.source_root
        if root is None:
            return self._bootstrap(check_only)
        if not root.is_dir():
            return UpdateReport("blocked", ("No se encontró un checkout de ISyCode.",))
        return self._update_checkout(root, check_only)

    def _update_checkout(self, root: Path, check_only: bool) -> UpdateReport:
        self.source_root = root.resolve()
        if not (root / ".git").exists() and not (root / ".git").is_file():
            return UpdateReport("blocked", ("La carpeta actual no es un checkout Git administrado.",))
        try:
            if not self._config_keys_safe():
                return UpdateReport("blocked", ("Configuración local de Git con filtros o ejecutables: revisión manual requerida.",))
            branch = self._git("symbolic-ref", "--quiet", "--short", "HEAD", check=False)
            detached_note = ""
            if branch.returncode:
                # Managed installs may intentionally pin a release commit in a
                # detached checkout. Resolve only the official remote's default
                # branch; never guess main/master or create/move a branch.
                resolved = self._official_default_branch("HEAD está separado")
                if isinstance(resolved, UpdateReport):
                    return resolved
                remote_name, remote_branch = resolved
                detached_note = (
                    f"Checkout detached: se consultó la rama predeterminada {remote_branch}; "
                    "la actualización conservará HEAD separado."
                )
            else:
                branch_name = branch.stdout.strip()
                upstream = self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", check=False)
                if upstream.returncode:
                    # Every published branch must stay updatable: a branch pushed
                    # without -u (or a --depth/single-branch install) has no
                    # tracking config. Adopt it when exactly one official remote
                    # publishes a branch with this very name; never guess another.
                    adopted = self._adopt_published_upstream(branch_name)
                    if adopted is None:
                        # A purely local branch (for example one that combines
                        # several PRs to try them) is still an ISyCode install:
                        # integrate the official default branch into it, exactly
                        # like a detached checkout, keeping every local commit.
                        # Tracking config is left untouched; nothing is pushed.
                        resolved = self._official_default_branch("Esta rama local no tiene upstream")
                        if isinstance(resolved, UpdateReport):
                            return resolved
                        remote_name, remote_branch = resolved
                        upstream = None
                        detached_note = (
                            f"La rama local {branch_name} no tiene upstream; se actualizó desde "
                            f"{remote_name}/{remote_branch} sin publicarla ni cambiar su configuración."
                        )
                    else:
                        detached_note = adopted
                        upstream = self._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}",
                                             check=False)
                        if upstream.returncode:
                            return UpdateReport("blocked", ("No se pudo configurar el upstream de esta rama.",))
                if upstream is not None:
                    upstream_name = upstream.stdout.strip()
                    remote_name, separator, remote_branch = upstream_name.partition("/")
                    if not separator or not remote_name or not remote_branch or remote_branch.startswith("/"):
                        return UpdateReport("blocked", ("La referencia upstream no es válida.",))
            remote = self._git("remote", "get-url", remote_name, check=False)
            if remote.returncode or not self._remote_allowed(remote.stdout.strip()):
                return UpdateReport("blocked", ("El remoto configurado no es un repositorio ISyCode de GitHub permitido.",))
            fetch = self._git("fetch", "--no-tags", "--no-recurse-submodules", remote_name,
                              f"refs/heads/{remote_branch}", check=False,
                              local_file_protocol=self.allow_local_remotes)
            if fetch.returncode:
                return UpdateReport("error", ("Falló el fetch; revisa la conexión y la disponibilidad del remoto.",))
            counts, commits, summary, incoming_paths = self._incoming_details()
            ahead, behind = (int(value) for value in counts.split())
            status = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
            dirty_paths = [self._clean_line(item[3:]) for item in status.split("\0") if item]
            ignored_paths = self._ignored_paths()
            collisions = [incoming for incoming in incoming_paths
                          if any(self._overlap(incoming, ignored) for ignored in ignored_paths)]
            private_links = self._external_symlinks(root, dirty_paths)
            private_collisions = [incoming for incoming in incoming_paths
                                  if any(self._overlap(incoming, link) for link in private_links)]
            if private_collisions:
                return UpdateReport("blocked", (
                    "Hay un enlace privado externo que la actualización podría tocar; no se actualizó el checkout.",
                    "El enlace y su contenido externo se conservaron sin cambios; revisa esa integración manualmente.",
                    *(f"Enlace privado: {path}" for path in private_collisions[:30]),
                ))
            stash_paths = [path for path in dirty_paths if path not in private_links]
            head_short = self._git("rev-parse", "--short", "HEAD", check=False).stdout.strip()
            remote_url_display = re.sub(r"^https?://", "", remote.stdout.strip()).removesuffix(".git")
            channel_info = f"{remote_name}/{remote_branch} ({remote_url_display})"
            if behind == 0:
                # Syncing is execution-capable: pip evaluates checkout build metadata and
                # the environment interpreter itself lives under the checkout.  Refuse
                # local source before either can run, even when there is nothing to merge.
                if dirty_paths and not check_only:
                    return UpdateReport("dirty", (
                        "Updating ISyCode...",
                        "",
                        f"→ Canal / Rama: {channel_info}",
                        f"⚠️ Hay {len(dirty_paths)} cambio(s) local(es); no se sincronizó el entorno.",
                        "Guarda o confirma tus cambios locales y vuelve a ejecutar el comando.",
                        *(f"Local: {path}" for path in dirty_paths[:30]),
                    ))
                if not check_only:
                    sync = self._sync_environment(root)
                    if sync is not None:
                        return sync
                lines = [
                    "Updating ISyCode...",
                    "",
                    f"→ Canal / Rama: {channel_info}",
                    "→ Consultando actualizaciones...",
                    "  ✓ Conexión con el repositorio verificada",
                    "  ✓ Entorno y dependencias sincronizadas",
                    "",
                    f"✓ ISyCode ya está actualizado; no hay commits remotos nuevos. [{head_short}]",
                ]
                if dirty_paths:
                    lines.append(
                        f"  (Se conservaron {len(dirty_paths)} cambio(s) local(es) sin modificar.)"
                    )
                lines.append("")
                lines.append("Tip: Inicia el entorno interactivo con:")
                lines.append("  isycode")
                return UpdateReport("current", tuple(lines))
            if dirty_paths or collisions:
                if (stash_paths and not collisions and not check_only and self._confirmed(
                        f"Tienes {len(stash_paths)} cambio(s) local(es). ¿Guardarlos en un git stash, "
                        "actualizar y volver a aplicarlos?",
                        tuple(f"Local: {p}" for p in stash_paths[:30])
                        + tuple(f"Externo sin tocar: {p}" for p in private_links[:30]))):
                    saved = self._stash_local_changes(excluded=private_links)
                    if isinstance(saved, UpdateReport):
                        return saved
                    stash_oid = saved
                    integrated = self._update_checkout(root, check_only=False)
                    restored = self._restore_local_changes(stash_oid)
                    if restored is not None:
                        return UpdateReport(restored.status,
                                            (*integrated.lines, *restored.lines))
                    return integrated
                # Only private external links are dirty: there is nothing to
                # pack, and the incoming change does not touch them. Continue
                # without stashing or following them.
                if stash_paths or collisions or check_only:
                    lines = [
                        "Updating ISyCode...",
                        "",
                        f"→ Canal / Rama: {channel_info}",
                        f"⚠️ Hay {len(dirty_paths)} cambio(s) local(es); no se actualizó el checkout.",
                    ]
                    if behind:
                        lines.append(
                            f"El remoto todavía tiene {behind} commit(s) pendiente(s); "
                            "guarda o confirma tus cambios locales y vuelve a ejecutar el comando."
                        )
                    lines.extend(f"Local: {p}" for p in dirty_paths[:30])
                    lines.extend(f"Archivo ignorado que coincide con la actualización: {p}" for p in collisions[:30])
                    if commits:
                        lines.append("")
                        lines.append("Novedades remotas:")
                        lines.extend(f"  • {self._clean_line(line)}" for line in commits[:12])
                    if summary:
                        lines.append("")
                        lines.append("Resumen de cambios:")
                        lines.extend(f"  {self._clean_line(line)}" for line in summary[:12])
                    return UpdateReport("dirty", tuple(lines))
            details = [
                "Comprobando actualizaciones de ISyCode...",
                "",
                f"→ Canal / Rama: {channel_info}",
                "→ Consultando actualizaciones...",
                "  ✓ Conexión con el repositorio verificada",
                f"  ℹ️  Actualizaciones disponibles: {behind} commit(s).",
            ]
            if detached_note:
                details.append(f"  ℹ️  {detached_note}")
            if commits:
                details.append("")
                details.append("Commits entrantes:")
                details.extend(f"  • {self._clean_line(line)}" for line in commits[:12])
            if summary:
                details.append("")
                details.append("Resumen de cambios:")
                details.extend(f"  {self._clean_line(line)}" for line in summary[:12])
            details.append("")
            review = "git diff --stat HEAD FETCH_HEAD"
            details.append(f"Tip: Revisa el cambio con git diff: {review}")
            details.append("Tip: Para ver los diffs completos: git log -p HEAD..FETCH_HEAD")
            details.append("Tip: Para aplicar la actualización: isycode actualizar")
            diverged = ahead > 0 and behind > 0
            if diverged:
                local_commits = self._git("log", "--format=%h %s", "FETCH_HEAD..HEAD").stdout.splitlines()
                lines = [f"Historial divergente: {ahead} commit(s) local(es) y {behind} remoto(s)."]
                if detached_note:
                    lines.insert(0, detached_note)
                lines.append("Commits locales:")
                lines.extend(self._clean_line(line) for line in local_commits[:10])
                lines.append("Commits remotos:")
                lines.extend(self._clean_line(line) for line in commits[:10])
                lines.extend(self._clean_line(line) for line in summary[:12])
                state, conflicts = self._merge_preview()
                if state == "error":
                    lines.append("Falló la previsualización previa; la rama y los archivos se conservaron.")
                    lines.append("Revisa Git y vuelve a ejecutar isycode actualizar.")
                    return UpdateReport("blocked", tuple(lines))
                if state == "conflict":
                    if conflicts == [GENERATED_COVERAGE_SNAPSHOT]:
                        lines.append(
                            "El único conflicto es el snapshot de cobertura generado; "
                            "puede regenerarse desde el código integrado."
                        )
                        if check_only:
                            lines.append("La comprobación no integró ni regeneró archivos.")
                            return UpdateReport("available", tuple(lines))
                        if not self._confirmed("Tu rama y la remota divergieron. ¿Crear un commit de merge?",
                                               tuple(lines)):
                            return self._merge_declined(lines)
                        merged = self._merge_and_regenerate_coverage(root)
                        if merged is not None:
                            return UpdateReport(merged.status, (*lines, *merged.lines))
                        sync = self._sync_environment(root)
                        if sync is not None:
                            return sync
                        log_cmd = f"git log -p -n {behind + 1}"
                        return UpdateReport(
                            "updated",
                            (
                                "✨ ISyCode actualizado; se conservaron ambas historias y se regeneró el snapshot.",
                                *lines,
                                f"Para ver el historial completo con diffs: {log_cmd}",
                            ),
                        )
                    lines.append("Git detectó conflictos; no se integró nada y se conservaron la rama y los archivos.")
                    lines.extend(f"Conflicto: {path}" for path in conflicts)
                    if not conflicts:
                        lines.append("Git no pudo identificar las rutas en conflicto; revisa el merge manualmente.")
                    lines.append("Resuelve los conflictos y vuelve a ejecutar isycode actualizar.")
                    return UpdateReport("blocked", tuple(lines))
                lines.append("La previsualización confirma que ambas historias se pueden integrar sin conflictos.")
                if check_only:
                    lines.append("No se integró nada porque esta es una comprobación.")
                    return UpdateReport("available", tuple(lines))
                if not self._confirmed("Tu rama y la remota divergieron. ¿Crear un commit de merge?",
                                       tuple(lines)):
                    return self._merge_declined(lines)
                merge = self._git("merge", "--no-edit", "--no-ff", "FETCH_HEAD", check=False)
                if merge.returncode:
                    return UpdateReport("error", (
                        "Git no completó la integración después de la previsualización.",
                        "No se reescribieron commits; revisa git status antes de continuar.",
                    ))
                sync = self._sync_environment(root)
                if sync is not None:
                    return sync
                log_cmd = f"git log -p -n {behind + 1}"
                return UpdateReport(
                    "updated",
                    (
                        "✨ ISyCode actualizado; se conservaron ambas historias.",
                        *lines,
                        f"Para ver el historial completo con diffs: {log_cmd}",
                    )
                )
            if check_only:
                return UpdateReport("available", tuple(details))
            merge = self._git("merge", "--ff-only", "--no-edit", "FETCH_HEAD", check=False)
            if merge.returncode:
                return UpdateReport("error", ("Git rechazó el avance rápido; tu rama y archivos se conservaron.",))
            sync = self._sync_environment(root)
            if sync is not None:
                return sync
            pycache_cleaned = self._clean_pycache(root)
            new_head_short = self._git("rev-parse", "--short", "HEAD", check=False).stdout.strip()
            applied_lines = [
                "Updating ISyCode...",
                "",
                f"→ Canal / Rama: {channel_info}",
                "→ Consultando actualizaciones...",
                "  ✓ Conexión con el repositorio verificada",
                f"  ✓ {behind} nuevo(s) commit(s) encontrados",
                "",
                "→ Aplicando actualización...",
                f"  ✓ Avance rápido aplicado exitosamente [{new_head_short}]",
                f"  ✓ Limpieza de __pycache__ ({pycache_cleaned} directorios actualizados)",
                "  ✓ Dependencias y entorno virtual sincronizados (.venv)",
                "  ✓ Catálogo de modelos y proveedores al día",
                "",
                f"✓ ¡ISyCode actualizado correctamente! [{new_head_short}]",
            ]
            if detached_note:
                applied_lines.append(f"  ℹ️  {detached_note}")
            if commits:
                applied_lines.append("")
                applied_lines.append("Commits integrados:")
                applied_lines.extend(f"  • {self._clean_line(line)}" for line in commits[:12])
            if summary:
                applied_lines.append("")
                applied_lines.append("Archivos modificados:")
                applied_lines.extend(f"  {self._clean_line(line)}" for line in summary[:12])
            applied_lines.append("")
            log_cmd = f"git log -p -n {behind}" if behind > 0 else "git show HEAD"
            diff_cmd = f"git diff HEAD~{behind}..HEAD" if behind > 0 else "git show"
            applied_lines.append(f"Tip: Para ver el detalle completo con diffs: {log_cmd}")
            applied_lines.append(f"Tip: Para ver diff directo con git diff: {diff_cmd}")
            applied_lines.append("Tip: Inicia el entorno interactivo con: isycode")
            return UpdateReport("updated", tuple(applied_lines))
        except RuntimeError as exc:
            return UpdateReport("error", (str(exc),))

    @staticmethod
    def _merge_declined(lines: list[str]) -> UpdateReport:
        return UpdateReport("blocked", (*lines,
            "No se integró nada: el merge necesita tu confirmación.",
            "Ejecuta isycode actualizar en una terminal y responde «s», o integra con git merge."))

    def _stash_local_changes(self, *, excluded: list[str] | None = None) -> str | UpdateReport:
        """Back up staged-safe dirty work before merging; never absorb an existing index."""
        excluded = excluded or []
        pathspec = [".", *(f":(exclude){path}" for path in excluded)]
        staged = self._git("diff", "--cached", "--quiet", check=False)
        if staged.returncode != 0:
            return UpdateReport("dirty", (
                "Hay cambios preparados en el índice; se conservaron y no se actualizó el checkout.",
                "Confirma o retira esos cambios preparados y vuelve a ejecutar isycode actualizar.",
            ))
        before = self._git("rev-parse", "--verify", "refs/stash", check=False)
        before_oid = before.stdout.strip() if before.returncode == 0 else ""
        added = self._git("add", "--all", "--", *pathspec, check=False)
        if added.returncode:
            self._git("reset", "--mixed", "HEAD", check=False)
            return UpdateReport("error", (
                "No se pudieron preparar temporalmente los cambios locales; se conservaron los archivos.",
            ))
        saved = self._git("stash", "push", "--include-untracked", "-m",
                          "isycode actualizar: respaldo temporal", "--", *pathspec, check=False)
        after = self._git("rev-parse", "--verify", "refs/stash", check=False)
        after_oid = after.stdout.strip() if after.returncode == 0 else ""
        if saved.returncode or not after_oid or after_oid == before_oid:
            self._git("reset", "--mixed", "HEAD", check=False)
            return UpdateReport("error", (
                "No se pudo crear un respaldo Git de los cambios locales; se conservaron los archivos.",
            ))
        return after_oid

    def _restore_local_changes(self, stash_oid: str) -> UpdateReport | None:
        restored = self._git("stash", "apply", stash_oid, check=False)
        if restored.returncode:
            unresolved = self._git("ls-files", "--unmerged", "-z", check=False)
            if unresolved.returncode == 0 and not unresolved.stdout:
                restored = self._git("stash", "apply", stash_oid, check=False)
        if restored.returncode == 0:
            return None
        unresolved = self._git("ls-files", "--unmerged", "-z", check=False)
        paths = []
        for record in unresolved.stdout.split("\0"):
            if "\t" in record:
                path = self._clean_line(record.split("\t", 1)[1])
                if path not in paths:
                    paths.append(path)
        if paths == [GENERATED_COVERAGE_SNAPSHOT] and self._regenerate_coverage_snapshot():
            return None
        lines = [
            "El código remoto se integró; algunos cambios locales necesitan resolución manual.",
            f"Respaldo completo conservado en Git stash {stash_oid[:12]}.",
        ]
        lines.extend(f"Conflicto: {path}" for path in paths[:30])
        if not paths:
            lines.append("La restauración no terminó; recupera los cambios con git stash apply "
                         f"{stash_oid[:12]}.")
        return UpdateReport("updated-conflicts", tuple(lines))

    def _regenerate_coverage_snapshot(self) -> bool:
        root = self.source_root
        if root is None:
            return False
        snapshot = root / GENERATED_COVERAGE_SNAPSHOT
        try:
            if not stat.S_ISREG(snapshot.lstat().st_mode):
                return False
        except OSError:
            return False
        python = root / ".venv" / "bin" / "python"
        if not python.is_file():
            python = Path(sys.executable)
        generator = "\n".join((
            "import json, os, stat, tempfile",
            "from pathlib import Path",
            "from isycode.action_coverage import authority_coverage_snapshot",
            f"p = Path({GENERATED_COVERAGE_SNAPSHOT!r})",
            "if not stat.S_ISDIR(p.parent.parent.lstat().st_mode) or not stat.S_ISDIR(p.parent.lstat().st_mode): raise ValueError('snapshot parent is not a directory')",
            "info = p.lstat()",
            "if not stat.S_ISREG(info.st_mode): raise ValueError('snapshot is not a regular file')",
            "fd, temporary = tempfile.mkstemp(prefix='.' + p.name + '.', suffix='.tmp', dir=p.parent)",
            "try:",
            "    with os.fdopen(fd, 'w', encoding='utf-8', newline='\\n') as stream:",
            "        stream.write(json.dumps(authority_coverage_snapshot(), ensure_ascii=False, indent=2) + '\\n')",
            "    os.chmod(temporary, stat.S_IMODE(info.st_mode))",
            "    os.replace(temporary, p)",
            "finally:",
            "    try: os.unlink(temporary)",
            "    except FileNotFoundError: pass",
        ))
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(
            None, (str(root / "src"), str(root), env.get("PYTHONPATH", ""))))
        try:
            generated = self.command_runner(
                [str(python), "-c", generator], cwd=str(root), env=env,
                text=True, capture_output=True, timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if generated.returncode:
            return False
        staged = self._git("add", "--", GENERATED_COVERAGE_SNAPSHOT, check=False)
        if staged.returncode:
            return False
        unresolved = self._git("diff", "--name-only", "--diff-filter=U", "-z", check=False)
        return unresolved.returncode == 0 and not unresolved.stdout

    def _merge_and_regenerate_coverage(self, root: Path) -> UpdateReport | None:
        """Resolve only the canonical generated coverage report during a merge."""
        self._git("merge", "--no-edit", "--no-ff", "--no-commit", "FETCH_HEAD", check=False)
        merge_head = self._git("rev-parse", "--verify", "MERGE_HEAD", check=False)
        if merge_head.returncode:
            return UpdateReport("error", (
                "Git no dejó activa la integración regenerable; no se tocaron archivos para resolver el conflicto.",
            ))

        unresolved = self._git("diff", "--name-only", "--diff-filter=U", "-z", check=False)
        unresolved_paths = [p for p in unresolved.stdout.split("\0") if p]
        if unresolved.returncode or unresolved_paths != [GENERATED_COVERAGE_SNAPSHOT]:
            return self._abort_generated_merge("blocked", (
                "El merge produjo conflictos distintos a la previsualización; se abortó sin resolverlos.",
                *(f"Conflicto: {path}" for path in unresolved_paths[:30]),
            ))

        python = root / ".venv" / "bin" / "python"
        if not python.is_file():
            python = Path(sys.executable)
        generator = "\n".join((
            "import json, os, stat, tempfile",
            "from pathlib import Path",
            "from isycode.action_coverage import authority_coverage_snapshot",
            f"p = Path({GENERATED_COVERAGE_SNAPSHOT!r})",
            "if not stat.S_ISDIR(p.parent.parent.lstat().st_mode) or not stat.S_ISDIR(p.parent.lstat().st_mode): raise ValueError('snapshot parent is not a directory')",
            "info = p.lstat()",
            "if not stat.S_ISREG(info.st_mode): raise ValueError('snapshot is not a regular file')",
            "fd, temporary = tempfile.mkstemp(prefix='.' + p.name + '.', suffix='.tmp', dir=p.parent)",
            "try:",
            "    with os.fdopen(fd, 'w', encoding='utf-8', newline='\\n') as stream:",
            "        stream.write(json.dumps(authority_coverage_snapshot(), ensure_ascii=False, indent=2) + '\\n')",
            "    os.chmod(temporary, stat.S_IMODE(info.st_mode))",
            "    os.replace(temporary, p)",
            "finally:",
            "    try:",
            "        os.unlink(temporary)",
            "    except FileNotFoundError:",
            "        pass",
        ))
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(
            None, (str(root / "src"), str(root), env.get("PYTHONPATH", ""))))
        try:
            regenerated = self.command_runner(
                [str(python), "-c", generator], cwd=str(root), env=env,
                text=True, capture_output=True, timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            regenerated = None
        if regenerated is None or regenerated.returncode:
            return self._abort_generated_merge("error", (
                "No se pudo regenerar el snapshot oficial de cobertura.",
            ))

        staged = self._git("add", "--", GENERATED_COVERAGE_SNAPSHOT, check=False)
        if staged.returncode:
            return self._abort_generated_merge("error", (
                "No se pudo registrar el snapshot regenerado.",
            ))
        committed = self._git("commit", "--no-edit", check=False)
        if committed.returncode:
            return self._abort_generated_merge("error", (
                "No se pudo completar el commit de integración.",
            ))
        return None

    def _abort_generated_merge(self, status: str, lines: tuple[str, ...]) -> UpdateReport:
        aborted = self._git("merge", "--abort", check=False)
        if aborted.returncode:
            return UpdateReport("error", (*lines,
                "Git no pudo abortar el merge; revisa `git status` antes de continuar."))
        return UpdateReport(status, (*lines,
            "Se abortó el merge; HEAD, índice y archivos volvieron al estado previo."))

    def _data_root(self) -> Path:
        if self.data_home is not None:
            base = self.data_home
        elif os.name == "nt":
            local_app_data = os.environ.get("LOCALAPPDATA", "")
            base = (Path(local_app_data) if local_app_data and Path(local_app_data).is_absolute()
                    else Path.home() / "AppData" / "Local") / "ISyCode"
        else:
            xdg = os.environ.get("XDG_DATA_HOME", "")
            base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
        return base / "isycode"

    @staticmethod
    def _environment_python(root: Path) -> Path:
        scripts = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        return root / ".venv" / scripts

    @staticmethod
    def _venv_is_trusted(root: Path, platform: str | None = None) -> bool:
        """True when an existing .venv looks like a real virtual environment.

        `.venv` is Git-ignored, so its content is invisible to clean-checkout
        checks: a planted `.venv/bin/python` would run as the user on the next
        update or reinstall (finding acf_5d037487). Trust is established from
        structure, not from the predictable path: a venv created by venv/uv has
        a `pyvenv.cfg` whose `home` points to a Python outside the checkout,
        and on POSIX `bin/python` is a symlink resolving outside the checkout.
        Anything else is discarded before any interpreter is executed.
        """
        venv_dir = root / ".venv"
        if not venv_dir.is_dir() or venv_dir.is_symlink():
            return False
        config = venv_dir / "pyvenv.cfg"
        try:
            text = config.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeError):
            return False
        home = ""
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "home":
                home = value.strip()
                break
        if not home:
            return False
        try:
            home_resolved = Path(home).resolve()
            root_resolved = root.resolve()
            if root_resolved == home_resolved or root_resolved in home_resolved.parents:
                return False
        except OSError:
            return False
        if (platform or os.name) != "nt":
            interpreter = venv_dir / "bin" / "python"
            if not interpreter.is_symlink():
                return False
            try:
                target = interpreter.resolve(strict=False)
            except OSError:
                return False
            if target == root_resolved or root_resolved in target.parents:
                return False
        return True

    def _recreate_environment(self, root: Path, venv_dir: Path) -> bool:
        """Discard an untrusted .venv and rebuild it with the running interpreter.

        Returns True when a fresh environment is in place. Only the checkout's
        own ignored `.venv` is ever removed, and only when it failed the trust
        check; the failure is reported to the user by the caller.
        """
        try:
            if venv_dir.is_symlink() or venv_dir.is_file():
                venv_dir.unlink()
            else:
                shutil.rmtree(venv_dir, ignore_errors=True)
            if venv_dir.exists() or venv_dir.is_symlink():
                return False
            created = self.command_runner([sys.executable, "-m", "venv", str(venv_dir)],
                                          cwd=str(root), env=os.environ.copy(),
                                          text=True, capture_output=True, timeout=180, check=False)
            return created.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _bootstrap(self, check_only: bool) -> UpdateReport:
        destination = self._data_root() / "source"
        if destination.exists() or destination.is_symlink():
            if destination.is_symlink():
                return UpdateReport("blocked", (f"Se conservó el enlace existente: {destination}",))
            if not ((destination / ".git").exists() or (destination / ".git").is_file()):
                return UpdateReport("blocked", (
                    f"Se conservó la carpeta existente: {destination}",
                    "Muévela manualmente a otra ubicación para instalar ISyCode ahí.",
                ))
            self.source_root = destination.resolve()
            report = self._update_checkout(self.source_root, check_only)
            if check_only or report.status not in {"updated", "current"}:
                return report
            sync = self._sync_environment(self.source_root)
            if sync is not None:
                return sync
            return self._manage_launcher(self.source_root, report)

        if check_only:
            result = self._git("ls-remote", "--symref", self.official_repository, "HEAD",
                               cwd=Path.cwd(), check=False,
                               local_file_protocol=self.allow_local_remotes)
            if result.returncode:
                return UpdateReport("error", ("No se pudo consultar el repositorio oficial; revisa la conexión.",))
            match = re.search(r"^ref:\s+refs/heads/(\S+)\s+HEAD$", result.stdout, re.MULTILINE)
            branch = match.group(1) if match else "rama predeterminada"
            return UpdateReport("available", (f"Repositorio oficial disponible ({branch}).",
                                               "La comprobación no clonó ni instaló archivos."))

        parent = destination.parent
        staging: Path | None = None
        try:
            parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".isycode-source-", dir=parent))
            shutil.rmtree(staging)
            clone = self._git("clone", "--", self.official_repository, str(staging),
                              cwd=parent, check=False, local_file_protocol=self.allow_local_remotes)
            if clone.returncode:
                shutil.rmtree(staging, ignore_errors=True)
                return UpdateReport("error", ("No se pudo clonar ISyCode. Revisa la conexión y vuelve a intentar.",))
            if destination.exists() or destination.is_symlink():
                shutil.rmtree(staging, ignore_errors=True)
                return UpdateReport("blocked", (f"Se preservó la carpeta que apareció durante la instalación: {destination}",))
            os.rename(staging, destination)
        except RuntimeError as exc:
            # Git failed or ran out of time: surface that reason instead of
            # blaming the data folder, and leave no half-cloned staging behind.
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            return UpdateReport("error", (
                str(exc),
                "No se completó la instalación; vuelve a ejecutar isycode actualizar.",
            ))
        except OSError:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            return UpdateReport("error", ("No se pudo preparar la carpeta de datos de ISyCode.",))
        self.source_root = destination.resolve()
        sync = self._sync_environment(destination)
        if sync is not None:
            return sync
        return self._manage_launcher(destination, UpdateReport("updated", (
            f"Código descargado en {destination}.",
            "ISyCode se instaló en un entorno virtual aislado.",
        )))

    def _environment_has_pip(self, environment_python: Path, root: Path) -> bool:
        """True when the environment can run pip. A uv-created environment has none."""
        # acf_5d037487: never hand a planted or missing interpreter to the
        # runner; a venv recreated without its Scripts/python.exe is treated
        # as pip-less instead of being probed.
        if not environment_python.is_file():
            return False
        try:
            probe = self.command_runner(
                [str(environment_python), "-c", "import pip"],
                cwd=str(root), env=os.environ.copy(), text=True, capture_output=True,
                timeout=60, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            # An environment whose interpreter cannot run is treated as one
            # without pip: the seeding step reports the actionable guidance.
            return False
        return probe.returncode == 0

    def _sync_environment(self, root: Path) -> UpdateReport | None:
        if not (root / "pyproject.toml").is_file():
            return None
        environment_python = self._environment_python(root)
        try:
            if not self._venv_is_trusted(root):
                # acf_5d037487: the ignored .venv is invisible to clean-checkout
                # checks. An existing environment that does not look like a real
                # venv is discarded and rebuilt; its interpreter is never run.
                if not self._recreate_environment(root, root / ".venv"):
                    return UpdateReport("blocked", (
                        "El entorno virtual existente no parece legítimo y no se pudo recrear.",
                        f"Entorno: {root / '.venv'}",
                        "Revisa esa carpeta manualmente y vuelve a ejecutar `isycode actualizar`.",
                    ))
            if not environment_python.is_file():
                created = self.command_runner([sys.executable, "-m", "venv", str(root / ".venv")],
                                              cwd=str(root), env=os.environ.copy(),
                                              text=True, capture_output=True, timeout=180, check=False)
                if created.returncode:
                    return UpdateReport("error", ("No se pudo crear el entorno virtual; el checkout se conservó.",))
            if not self._environment_has_pip(environment_python, root):
                # The official installer builds the environment with uv, and a uv
                # environment ships without pip. Seed it before syncing.
                seeded = self.command_runner(
                    [str(environment_python), "-m", "ensurepip", "--upgrade"],
                    cwd=str(root), env=os.environ.copy(), text=True, capture_output=True,
                    timeout=300, check=False,
                )
                if seeded.returncode and not self._environment_has_pip(environment_python, root):
                    return UpdateReport("error", (
                        "El código quedó actualizado, pero el entorno virtual no incluye pip "
                        "y no se pudo añadirlo.",
                        f"Reintenta: {environment_python} -m ensurepip --upgrade",
                    ))
            self._discard_stale_dist_info(root)
            locked = self._launcher_lock(root)
            if locked is not None:
                return locked
            installed = self.command_runner(
                [str(environment_python), "-m", "pip", "install", "--upgrade", "-e", str(root)],
                cwd=str(root), env=os.environ.copy(), text=True, capture_output=True,
                timeout=900, check=False,
            )
            if installed.returncode:
                return UpdateReport("error", self._sync_failure_lines(
                    environment_python, root, installed))
        except (OSError, subprocess.TimeoutExpired):
            return UpdateReport("error", ("No se pudo sincronizar el entorno virtual de ISyCode.",))
        return None

    @staticmethod
    def _sync_failure_lines(environment_python: Path, root: Path, installed) -> tuple[str, ...]:
        """Explain a failed sync, naming the Windows launcher lock when it caused it."""
        output = f"{getattr(installed, 'stdout', '') or ''}\n{getattr(installed, 'stderr', '') or ''}"
        lines = ["El código quedó actualizado, pero no se pudieron sincronizar sus dependencias."]
        if "WinError 32" in output or "being used by another process" in output:
            lines.append("Windows no pudo reemplazar el launcher: otra ventana de ISyCode lo tiene abierto.")
            lines.append("Cierra todas las ventanas de ISyCode y vuelve a ejecutar `isycode actualizar`.")
        lines.append(f"Reintenta: {environment_python} -m pip install --upgrade -e {shlex.quote(str(root))}")
        return tuple(lines)

    @staticmethod
    def _windows_site_packages(root: Path) -> Path:
        return root / ".venv" / "Lib" / "site-packages"

    def _discard_stale_dist_info(self, root: Path, platform: str | None = None) -> None:
        """Remove pip's ``~name`` leftovers so one failed run cannot poison the next.

        A sync that dies while replacing the launcher leaves the previous
        distribution stashed as ``~isycode-<version>.dist-info``; pip keeps
        warning about it and the next run starts from a half-installed venv.
        """
        if (platform or os.name) != "nt":
            return
        try:
            stale = list(self._windows_site_packages(root).glob("~*.dist-info"))
        except OSError:
            return
        for path in stale:
            shutil.rmtree(path, ignore_errors=True)

    def _launcher_lock(self, root: Path, platform: str | None = None) -> UpdateReport | None:
        """Report a live ISyCode window that would make the sync destroy the install.

        pip's uninstall stashes the console script and its install rewrites it,
        but Windows refuses both operations while another process keeps
        ``isycode.exe`` open. Renaming the file with the same operation pip uses
        answers the question directly: if it fails, running pip would abort
        half-way and leave the venv without a distribution. Blocking here keeps
        the working install intact. ``platform`` is injectable for tests.
        """
        if (platform or os.name) != "nt":
            return None
        launcher = root / ".venv" / "Scripts" / "isycode.exe"
        if not launcher.is_file():
            return None
        probe = launcher.with_name(f"{launcher.name}.lock-{os.getpid()}")
        try:
            os.replace(launcher, probe)
        except OSError:
            return UpdateReport("blocked", (
                "Otra ventana de ISyCode está abierta y Windows no permite reemplazar su launcher.",
                f"  En uso: {launcher}",
                "Cierra todas las ventanas de ISyCode y vuelve a ejecutar `isycode actualizar`.",
                "El código ya quedó actualizado; el entorno virtual no se tocó.",
            ))
        try:
            os.replace(probe, launcher)
        except OSError:
            return UpdateReport("blocked", (
                "No se pudo devolver el launcher a su sitio después de comprobarlo.",
                f"  Mueve {probe} a {launcher} antes de seguir.",
            ))
        return None

    @staticmethod
    def _is_generated_pip_launcher(path: Path) -> bool:
        # This matcher recognizes the small POSIX console-script wrapper. A
        # Windows pip install publishes an executable pair under Scripts/;
        # that native launcher is handled directly by _manage_launcher.
        if os.name != "posix":
            return False
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_size > 8192):
                return False
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return False
        normalized = text.replace("\r\n", "\n")
        if not normalized.startswith("#!") or len(normalized.splitlines()) > 12:
            return False
        lines = normalized.splitlines()
        interpreter = Path(lines[0][2:]).name.casefold() if lines[0].startswith("#!") else ""
        if (not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", interpreter)
                or any("\x00" in line for line in lines)):
            return False
        body = "\n".join(lines[1:]) + "\n"
        prefixes = ("", "# -*- coding: utf-8 -*-\n")
        for prefix in prefixes:
            for re_import in ("", "import re\n"):
                candidate = (prefix + re_import + "import sys\n"
                             "from isycode.launcher import main\n"
                             "if __name__ == '__main__':\n")
                for argv_line in (
                    "",
                    "    sys.argv[0] = re.sub(r'(-script\\.pyw?|\\.exe)?$', '', sys.argv[0])\n",
                ):
                    if body == candidate + argv_line + "    sys.exit(main())\n":
                        return not argv_line or bool(re_import)
        return False

    def _manage_launcher(self, root: Path, report: UpdateReport) -> UpdateReport:
        if os.name == "nt":
            command = root / ".venv" / "Scripts" / "isycode.exe"
            if not command.is_file() or command.is_symlink():
                return UpdateReport(report.status, (*report.lines,
                    f"No se encontró el launcher nativo de Windows; entorno preparado en: {root / '.venv'}",
                    f"Instálalo con: {self._environment_python(root)} -m pip install --upgrade -e {root}",
                ))
            return UpdateReport(report.status, (*report.lines,
                f"Comando disponible: {command}",
                "Activa el entorno .venv para usar `isycode`, o ejecuta el launcher indicado.",
            ))
        bin_dir = Path.home() / ".local" / "bin"
        command = bin_dir / "isycode"
        launcher = root / "scripts" / "isycode"
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
            if command.is_symlink() and command.resolve() == launcher.resolve():
                return report
            if command.exists() or command.is_symlink():
                if not self._is_generated_pip_launcher(command):
                    return UpdateReport(report.status, (*report.lines,
                        f"Se conservó el comando existente. El launcher preparado está en: {launcher}",
                        f"Para usarlo directamente: {launcher}",
                    ))
            temporary = bin_dir / f".isycode-link-{os.getpid()}"
            if temporary.exists() or temporary.is_symlink():
                return UpdateReport("blocked", (*report.lines, "No se reemplazó un archivo temporal existente."))
            temporary.symlink_to(launcher)
            if command.exists() or command.is_symlink():
                if not self._is_generated_pip_launcher(command):
                    temporary.unlink()
                    return UpdateReport(report.status, (*report.lines,
                        f"Se conservó el comando existente. El launcher preparado está en: {launcher}"))
            os.replace(temporary, command)
        except OSError:
            return UpdateReport(report.status, (*report.lines,
                f"No se pudo enlazar el comando; launcher preparado: {launcher}",
                f"Enlázalo manualmente en {command}.",
            ))
        lines = [*report.lines, f"Comando disponible: {command}"]
        if str(bin_dir) not in os.environ.get("PATH", "").split(os.pathsep):
            lines.append(f"Añádelo al PATH: export PATH={shlex.quote(str(bin_dir))}:$PATH")
        return UpdateReport(report.status, tuple(lines))
