"""Hermetic self-updater tests using local Git remotes only."""
from __future__ import annotations

import subprocess
import os
import shutil
import sys
from pathlib import Path

import pytest

try:
    from isycode.updater import (
        GIT_LOCAL_TIMEOUT,
        GIT_NETWORK_TIMEOUT,
        SelfUpdater,
        UpdateReport,
    )
except ImportError:
    GIT_LOCAL_TIMEOUT = None
    GIT_NETWORK_TIMEOUT = None
    SelfUpdater = None
    UpdateReport = None


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True,
                            capture_output=True, check=True)
    return result.stdout.strip()


@pytest.fixture(autouse=True)
def isolate_git_user_configuration(monkeypatch, tmp_path):
    # These local repositories must not inherit machine-wide line-ending rules,
    # credentials, or filters from the developer's Git configuration.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")


def repositories(tmp_path: Path) -> tuple[Path, Path, Path]:
    remote = tmp_path / "origin.git"
    repo = tmp_path / "source"
    peer = tmp_path / "peer"
    remote.mkdir()
    repo.mkdir()
    git("init", "--bare", "--initial-branch=main", str(remote), cwd=tmp_path)
    git("init", "--initial-branch=main", str(repo), cwd=tmp_path)
    git("config", "user.name", "ISyCode test", cwd=repo)
    git("config", "user.email", "isycode-test@example.invalid", cwd=repo)
    (repo / "README.md").write_text("Initial version\n", encoding="utf-8")
    git("add", "README.md", cwd=repo)
    git("commit", "-m", "initial", cwd=repo)
    git("remote", "add", "origin", str(remote), cwd=repo)
    git("push", "--set-upstream", "origin", "main", cwd=repo)
    git("clone", str(remote), str(peer), cwd=tmp_path)
    git("config", "user.name", "ISyCode test", cwd=peer)
    git("config", "user.email", "isycode-test@example.invalid", cwd=peer)
    return remote, repo, peer


def push_peer_commit(peer: Path, message: str, content: str = "Incoming version\n") -> None:
    (peer / "README.md").write_text(content, encoding="utf-8")
    git("add", "README.md", cwd=peer)
    git("commit", "-m", message, cwd=peer)
    git("push", cwd=peer)


def updater(repo: Path, *, confirm=lambda question, details: True):
    """An updater whose user answers «s» to stash/merge unless a test says otherwise."""
    assert SelfUpdater is not None, "SelfUpdater must exist before updater behavior can be tested"
    return SelfUpdater(source_root=repo, allow_local_remotes=True, confirm=confirm)


def test_git_environment_keeps_only_standard_proxy_and_tls_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.invalid:8080")
    monkeypatch.setenv("all_proxy", "socks5://proxy.example.invalid:1080")
    monkeypatch.setenv("no_proxy", ".example.invalid,localhost")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "ca-bundle.pem"))
    monkeypatch.setenv("CURL_CA_BUNDLE", str(tmp_path / "curl-ca.pem"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "must-not-pass")
    monkeypatch.setenv("PYTHONPATH", "must-not-pass")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")

    env = SelfUpdater(discover_source_checkout=False)._env()
    normalized_env = {key.casefold(): value for key, value in env.items()}

    assert normalized_env["https_proxy"] == "http://proxy.example.invalid:8080"
    assert normalized_env["all_proxy"] == "socks5://proxy.example.invalid:1080"
    assert normalized_env["no_proxy"] == ".example.invalid,localhost"
    assert normalized_env["ssl_cert_file"] == str(tmp_path / "ca-bundle.pem")
    assert normalized_env["curl_ca_bundle"] == str(tmp_path / "curl-ca.pem")
    assert "AWS_ACCESS_KEY_ID" not in env
    assert "PYTHONPATH" not in env
    assert "GIT_CONFIG_COUNT" not in env
    assert "GIT_SSL_NO_VERIFY" not in env
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull


@pytest.mark.skipif(os.name != "nt", reason="Windows Git needs the native system root.")
def test_git_environment_preserves_windows_system_root():
    system_root = os.environ.get("SystemRoot")
    assert system_root, "Windows must define SystemRoot for native Git subprocesses"

    env = SelfUpdater(discover_source_checkout=False)._env()

    assert env.get("SYSTEMROOT") == system_root


def test_clean_checkout_advances_only_by_fast_forward(tmp_path):
    _, repo, peer = repositories(tmp_path)
    push_peer_commit(peer, "publish update")
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert git("rev-parse", "HEAD", cwd=repo) != before
    assert (repo / "README.md").read_text(encoding="utf-8") == "Incoming version\n"
    assert "actualizado" in " ".join(report.lines).casefold()
    assert any("Commits integrados:" in line for line in report.lines)
    assert any("publish update" in line for line in report.lines)
    assert any("Archivos modificados:" in line for line in report.lines)
    assert any("git log -p -n 1" in line for line in report.lines)
    assert any("git diff HEAD~1..HEAD" in line for line in report.lines)


def test_check_only_reports_incoming_changes_without_changing_checkout(tmp_path):
    _, repo, peer = repositories(tmp_path)
    push_peer_commit(peer, "incoming feature")
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_tree = git("write-tree", cwd=repo)
    before_content = (repo / "README.md").read_bytes()

    report = updater(repo).run(check_only=True)

    assert report.status == "available"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert git("write-tree", cwd=repo) == before_tree
    assert (repo / "README.md").read_bytes() == before_content
    assert any("incoming feature" in line for line in report.lines)
    assert any("Commits entrantes:" in line for line in report.lines)
    assert any("git diff" in line for line in report.lines)
    assert any("git log -p HEAD..FETCH_HEAD" in line for line in report.lines)
    assert any("isycode actualizar" in line for line in report.lines)


def test_current_checkout_retries_environment_sync(monkeypatch, tmp_path):
    _, repo, _ = repositories(tmp_path)
    instance = updater(repo)
    attempts = []
    monkeypatch.setattr(instance, "_sync_environment", lambda root: attempts.append(root) or None)

    report = instance.run()

    assert report.status == "current"
    assert attempts == [repo]


def test_dirty_current_checkout_does_not_execute_build_or_environment_code(tmp_path):
    _, repo, _ = repositories(tmp_path)
    pyproject = repo / "pyproject.toml"
    pyproject.write_text("[build-system]\nbuild-backend='safe.backend'\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    git("add", "pyproject.toml", ".gitignore", cwd=repo)
    git("commit", "-m", "add build metadata", cwd=repo)
    git("push", cwd=repo)

    pyproject.write_text("[build-system]\nbuild-backend='local.backend'\n", encoding="utf-8")
    environment_python = SelfUpdater._environment_python(repo)
    environment_python.parent.mkdir(parents=True)
    environment_python.write_text("replaced interpreter\n", encoding="utf-8")
    environment_calls = []

    def runner(args, **kwargs):
        if args[0] == str(environment_python):
            environment_calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.run(args, **kwargs)

    instance = SelfUpdater(source_root=repo, command_runner=runner,
                           allow_local_remotes=True)
    check_report = instance.run(check_only=True)
    report = instance.run()

    assert check_report.status == "current"
    assert report.status == "dirty"
    assert environment_calls == []
    assert pyproject.read_text(encoding="utf-8").endswith("local.backend'\n")


def test_check_only_does_not_sync_environment_when_current(monkeypatch, tmp_path):
    _, repo, _ = repositories(tmp_path)
    instance = updater(repo)
    attempts = []
    monkeypatch.setattr(instance, "_sync_environment", lambda root: attempts.append(root) or None)

    report = instance.run(check_only=True)

    assert report.status == "current"
    assert attempts == []


def test_detached_checkout_checks_remote_default_branch_without_moving_head(tmp_path):
    _, repo, peer = repositories(tmp_path)
    git("checkout", "--detach", "HEAD", cwd=repo)
    before_head = git("rev-parse", "HEAD", cwd=repo)
    push_peer_commit(peer, "detached install update")

    report = updater(repo).run(check_only=True)

    assert report.status == "available", report.lines
    assert any("rama predeterminada main" in line for line in report.lines)
    assert any("detached" in line.casefold() for line in report.lines)
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=repo,
                          capture_output=True).returncode != 0


def test_detached_checkout_updates_by_fast_forward_and_remains_detached(tmp_path):
    _, repo, peer = repositories(tmp_path)
    git("checkout", "--detach", "HEAD", cwd=repo)
    push_peer_commit(peer, "detached install update")

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert "Incoming version" in (repo / "README.md").read_text(encoding="utf-8")
    assert subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=repo,
                          capture_output=True).returncode != 0


@pytest.mark.parametrize("untracked", [False, True], ids=["tracked", "untracked"])
def test_dirty_checkout_is_preserved_and_never_fast_forwarded(tmp_path, untracked):
    _, repo, peer = repositories(tmp_path)
    if untracked:
        (repo / "my-notes.txt").write_text("keep me\n", encoding="utf-8")
    else:
        (repo / "README.md").write_text("my edits\n", encoding="utf-8")
    before_head = git("rev-parse", "HEAD", cwd=repo)
    local_path = repo / ("my-notes.txt" if untracked else "README.md")
    before_content = local_path.read_bytes()
    push_peer_commit(peer, "incoming feature")
    incoming_head = git("rev-parse", "HEAD", cwd=peer)

    report = updater(repo).run()

    assert git("rev-parse", "HEAD", cwd=repo) != before_head
    assert incoming_head in set(git("rev-list", "HEAD", cwd=repo).splitlines())
    if untracked:
        assert report.status == "updated"
        assert local_path.read_bytes() == before_content
    else:
        assert report.status == "updated-conflicts"
        assert any(local_path.name in line for line in report.lines)
        assert "my edits" in git("stash", "show", "-p", "stash@{0}", cwd=repo)


def external_memory_link(repo: Path, peer: Path, target: Path) -> Path:
    """Track a memory symlink in the base commit, with its content outside Git."""
    target.mkdir(parents=True, exist_ok=True)
    (target / "MEMORY.md").write_text("private agent memory\n", encoding="utf-8")
    (target / "secret.txt").write_text("do-not-pack-this\n", encoding="utf-8")
    link = repo / "docs" / "agent" / "memory"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    git("add", "docs/agent/memory", cwd=repo)
    git("commit", "-m", "link external memory", cwd=repo)
    git("push", cwd=repo)
    git("fetch", "origin", "main", cwd=peer)
    git("merge", "--ff-only", "FETCH_HEAD", cwd=peer)
    git("config", "core.symlinks", "false", cwd=repo)
    return link


def replace_link_target(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "MEMORY.md").write_text("private agent memory, new target\n", encoding="utf-8")
    link.unlink()
    link.symlink_to(target, target_is_directory=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_external_memory_link_is_never_stashed_or_followed(tmp_path):
    _, repo, peer = repositories(tmp_path)
    first = tmp_path / "private-one"
    second = tmp_path / "private-two"
    link = external_memory_link(repo, peer, first)
    replace_link_target(link, second)
    (second / "secret.txt").write_text("still-outside-git\n", encoding="utf-8")
    push_peer_commit(peer, "remote README update")

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert os.readlink(link) == str(second)
    assert (second / "MEMORY.md").read_text() == "private agent memory, new target\n"
    assert (second / "secret.txt").read_text() == "still-outside-git\n"
    assert git("stash", "list", cwd=repo) == ""
    assert "secret.txt" not in git("ls-tree", "-r", "--name-only", "HEAD", cwd=repo)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_stash_excludes_external_link_but_keeps_ordinary_local_work(tmp_path):
    _, repo, peer = repositories(tmp_path)
    link = external_memory_link(repo, peer, tmp_path / "private-one")
    replace_link_target(link, tmp_path / "private-two")
    note = repo / "developer-note.txt"
    note.write_text("keep local work\n", encoding="utf-8")
    push_peer_commit(peer, "remote README update")

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert note.read_text() == "keep local work\n"
    assert os.readlink(link) == str(tmp_path / "private-two")
    stashed = git("stash", "show", "--name-only", "stash@{0}", cwd=repo)
    assert "developer-note.txt" in stashed
    assert "docs/agent/memory" not in stashed
    assert "MEMORY.md" not in stashed
    assert "secret.txt" not in stashed


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_incoming_change_to_external_memory_link_is_blocked(tmp_path):
    _, repo, peer = repositories(tmp_path)
    link = external_memory_link(repo, peer, tmp_path / "private-one")
    replace_link_target(link, tmp_path / "private-two")
    peer_link = peer / "docs" / "agent" / "memory"
    peer_link.unlink()
    peer_link.symlink_to(tmp_path / "remote-target", target_is_directory=True)
    git("add", "docs/agent/memory", cwd=peer)
    git("commit", "-m", "remote changes memory link", cwd=peer)
    git("push", cwd=peer)
    before_head = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "blocked", report.lines
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert os.readlink(link) == str(tmp_path / "private-two")
    assert git("stash", "list", cwd=repo) == ""
    assert any("Enlace privado: docs/agent/memory" in line for line in report.lines)


def diverge_without_conflict(repo: Path, peer: Path) -> tuple[str, str]:
    (repo / "local.txt").write_text("local side\n", encoding="utf-8")
    git("add", "local.txt", cwd=repo)
    git("commit", "-m", "local commit", cwd=repo)
    local_commit = git("rev-parse", "HEAD", cwd=repo)
    push_peer_commit(peer, "remote commit", "remote side\n")
    remote_commit = git("rev-parse", "HEAD", cwd=peer)
    return local_commit, remote_commit


def test_clean_divergence_merges_both_histories(tmp_path):
    _, repo, peer = repositories(tmp_path)
    local_commit, remote_commit = diverge_without_conflict(repo, peer)

    report = updater(repo).run()
    history = set(git("rev-list", "HEAD", cwd=repo).splitlines())

    assert report.status == "updated"
    assert local_commit in history and remote_commit in history
    assert (repo / "local.txt").read_text(encoding="utf-8") == "local side\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "remote side\n"
    assert len(git("rev-list", "--parents", "-n", "1", "HEAD", cwd=repo).split()) == 3


def test_divergence_check_only_previews_merge_without_changing_checkout(tmp_path):
    _, repo, peer = repositories(tmp_path)
    local_commit, remote_commit = diverge_without_conflict(repo, peer)
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_tree = git("write-tree", cwd=repo)
    before_readme = (repo / "README.md").read_bytes()

    report = updater(repo).run(check_only=True)

    assert report.status == "available"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert git("write-tree", cwd=repo) == before_tree
    assert (repo / "README.md").read_bytes() == before_readme
    history = set(git("rev-list", "HEAD", cwd=repo).splitlines())
    assert local_commit in history and remote_commit not in history
    assert any("integrar sin conflictos" in line.casefold() for line in report.lines)


def test_conflicted_divergence_is_reported_without_mutating_checkout(tmp_path):
    _, repo, peer = repositories(tmp_path)
    (repo / "README.md").write_text("local conflict\n", encoding="utf-8")
    git("add", "README.md", cwd=repo)
    git("commit", "-m", "local conflict", cwd=repo)
    push_peer_commit(peer, "remote conflict", "remote conflict\n")
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_tree = git("write-tree", cwd=repo)
    before_readme = (repo / "README.md").read_bytes()

    report = updater(repo).run()

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert git("write-tree", cwd=repo) == before_tree
    assert (repo / "README.md").read_bytes() == before_readme
    assert any("README.md" in line for line in report.lines)
    assert any("conflicto" in line.casefold() for line in report.lines)


def generated_snapshot_divergence(tmp_path: Path) -> tuple[Path, Path, str, str]:
    _, repo, peer = repositories(tmp_path)
    package = repo / "src" / "isycode"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "action_coverage.py").write_text(
        "def authority_coverage_snapshot():\n    return {'source': 'merged-code'}\n",
        encoding="utf-8",
    )
    snapshot = repo / "docs" / "security" / "m15-authority-coverage.json"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text('{"source": "base"}\n', encoding="utf-8")
    git("add", "src/isycode", "docs", cwd=repo)
    git("commit", "-m", "add generated coverage snapshot", cwd=repo)
    git("push", cwd=repo)
    git("fetch", "origin", "main", cwd=peer)
    git("merge", "--ff-only", "FETCH_HEAD", cwd=peer)

    snapshot.write_text('{"source": "local"}\n', encoding="utf-8")
    git("add", "docs/security/m15-authority-coverage.json", cwd=repo)
    git("commit", "-m", "local generated report", cwd=repo)
    local_commit = git("rev-parse", "HEAD", cwd=repo)

    peer_snapshot = peer / "docs" / "security" / "m15-authority-coverage.json"
    peer_snapshot.write_text('{"source": "remote"}\n', encoding="utf-8")
    git("add", "docs/security/m15-authority-coverage.json", cwd=peer)
    git("commit", "-m", "remote generated report", cwd=peer)
    git("push", cwd=peer)
    return repo, peer, local_commit, git("rev-parse", "HEAD", cwd=peer)


def test_divergence_regenerates_only_the_canonical_coverage_snapshot(tmp_path):
    repo, _, local_commit, remote_commit = generated_snapshot_divergence(tmp_path)

    report = updater(repo).run()

    history = set(git("rev-list", "HEAD", cwd=repo).splitlines())
    snapshot = repo / "docs" / "security" / "m15-authority-coverage.json"
    assert report.status == "updated"
    assert local_commit in history and remote_commit in history
    assert len(git("rev-list", "--parents", "-n", "1", "HEAD", cwd=repo).split()) == 3
    assert snapshot.read_text(encoding="utf-8") == '{\n  "source": "merged-code"\n}\n'
    assert any("snapshot" in line.casefold() and "regener" in line.casefold()
               for line in report.lines)


def test_check_only_marks_canonical_coverage_conflict_regenerable_without_mutation(tmp_path):
    repo, _, local_commit, remote_commit = generated_snapshot_divergence(tmp_path)
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_tree = git("write-tree", cwd=repo)
    snapshot = repo / "docs" / "security" / "m15-authority-coverage.json"
    before_snapshot = snapshot.read_bytes()

    report = updater(repo).run(check_only=True)

    assert report.status == "available"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert git("write-tree", cwd=repo) == before_tree
    assert snapshot.read_bytes() == before_snapshot
    history = set(git("rev-list", "HEAD", cwd=repo).splitlines())
    assert local_commit in history and remote_commit not in history
    assert any("regenerarse" in line.casefold() for line in report.lines)


def test_failed_coverage_regeneration_aborts_the_merge_and_preserves_checkout(tmp_path):
    repo, _, _, _ = generated_snapshot_divergence(tmp_path)
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_tree = git("write-tree", cwd=repo)
    snapshot = repo / "docs" / "security" / "m15-authority-coverage.json"
    before_snapshot = snapshot.read_bytes()

    def runner(args, **kwargs):
        if len(args) >= 3 and args[1] == "-c" and "authority_coverage_snapshot" in args[2]:
            return subprocess.CompletedProcess(args, 1, "", "generator failed")
        return subprocess.run(args, **kwargs)

    report = SelfUpdater(source_root=repo, command_runner=runner,
                         allow_local_remotes=True, confirm=lambda question, details: True).run()

    assert report.status == "error"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert git("write-tree", cwd=repo) == before_tree
    assert snapshot.read_bytes() == before_snapshot
    assert git("status", "--porcelain", cwd=repo) == ""
    merge_head = subprocess.run(["git", "rev-parse", "--verify", "MERGE_HEAD"],
                                cwd=repo, text=True, capture_output=True)
    assert merge_head.returncode != 0


def test_dirty_generated_snapshot_is_regenerated_after_restoring_local_changes(tmp_path):
    repo, _, _, _ = generated_snapshot_divergence(tmp_path)
    snapshot = repo / "docs" / "security" / "m15-authority-coverage.json"
    snapshot.write_text('{"source": "local-dirty"}\n', encoding="utf-8")

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert snapshot.read_text(encoding="utf-8") == '{\n  "source": "merged-code"\n}\n'
    assert not git("diff", "--name-only", "--diff-filter=U", cwd=repo)


def test_dirty_divergence_is_rejected_before_merge(tmp_path):
    _, repo, peer = repositories(tmp_path)
    (repo / "README.md").write_text("uncommitted\n", encoding="utf-8")
    push_peer_commit(peer, "remote commit", "incoming\n")
    before_head = git("rev-parse", "HEAD", cwd=repo)
    before_readme = (repo / "README.md").read_bytes()

    report = updater(repo).run()

    assert report.status == "updated-conflicts"
    assert git("rev-parse", "HEAD", cwd=repo) != before_head
    assert "uncommitted" in git("stash", "show", "-p", "stash@{0}", cwd=repo)
    assert any("README.md" in line for line in report.lines)


def test_dirty_checkout_syncs_remote_and_restores_local_changes(tmp_path):
    _, repo, peer = repositories(tmp_path)
    (repo / "LOCAL.md").write_text("base\n", encoding="utf-8")
    git("add", "LOCAL.md", cwd=repo)
    git("commit", "-m", "local development commit", cwd=repo)
    local_commit = git("rev-parse", "HEAD", cwd=repo)
    (repo / "LOCAL.md").write_text("my uncommitted edit\n", encoding="utf-8")
    note = repo / "developer-note.txt"
    note.write_text("keep this file\n", encoding="utf-8")
    push_peer_commit(peer, "remote update", "new remote README\n")
    remote_commit = git("rev-parse", "HEAD", cwd=peer)

    report = updater(repo).run()

    history = set(git("rev-list", "HEAD", cwd=repo).splitlines())
    assert report.status == "updated"
    assert local_commit in history and remote_commit in history
    assert (repo / "README.md").read_text(encoding="utf-8") == "new remote README\n"
    assert (repo / "LOCAL.md").read_text(encoding="utf-8") == "my uncommitted edit\n"
    assert note.read_text(encoding="utf-8") == "keep this file\n"


def test_divergence_does_not_overwrite_an_ignored_local_file(tmp_path):
    _, repo, peer = repositories(tmp_path)
    (repo / ".gitignore").write_text("cache/\n", encoding="utf-8")
    git("add", ".gitignore", cwd=repo)
    git("commit", "-m", "ignore cache", cwd=repo)
    git("push", cwd=repo)
    git("fetch", "origin", "main", cwd=peer)
    git("merge", "--ff-only", "FETCH_HEAD", cwd=peer)
    (repo / "local.txt").write_text("local\n", encoding="utf-8")
    git("add", "local.txt", cwd=repo)
    git("commit", "-m", "local only", cwd=repo)
    cache_file = repo / "cache" / "artifact.txt"
    cache_file.parent.mkdir()
    cache_file.write_text("keep local\n", encoding="utf-8")
    (peer / "cache").mkdir()
    (peer / "cache" / "artifact.txt").write_text("remote\n", encoding="utf-8")
    git("add", "-f", "cache/artifact.txt", cwd=peer)
    git("commit", "-m", "remote cache", cwd=peer)
    git("push", cwd=peer)
    before_head = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "dirty"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert cache_file.read_text(encoding="utf-8") == "keep local\n"
    assert any("artifact.txt" in line for line in report.lines)


def test_divergence_preflight_failure_stops_safely(tmp_path):
    _, repo, peer = repositories(tmp_path)
    diverge_without_conflict(repo, peer)
    before_head = git("rev-parse", "HEAD", cwd=repo)

    def runner(args, **kwargs):
        if "merge-tree" in args:
            return subprocess.CompletedProcess(args, 2, "", "unsupported merge preview")
        return subprocess.run(args, **kwargs)

    report = SelfUpdater(source_root=repo, command_runner=runner,
                         allow_local_remotes=True, confirm=lambda question, details: True).run()

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert any("previsualización" in line.casefold() or "revisión" in line.casefold()
               for line in report.lines)


@pytest.mark.parametrize("url,secret", [
    ("https://github.com/another-project/tool.git", ""),
    ("https://github.com/attacker/isycode.git", ""),
    ("https://github.com/someone/ISyCode", ""),
    ("https://user:private-token@github.com/DannyBaanks/ISyCode.git", "private-token"),
])
def test_unsafe_remote_is_rejected_without_echoing_url(tmp_path, url, secret):
    _, repo, _ = repositories(tmp_path)
    git("remote", "set-url", "origin", url, cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()
    message = " ".join(report.lines)

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before
    assert url not in message
    if secret:
        assert secret not in message


def test_fetch_failure_preserves_head_and_reports_safe_recovery(tmp_path):
    _, repo, _ = repositories(tmp_path)
    git("remote", "set-url", "origin", str(tmp_path / "missing.git"), cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "error"
    assert git("rev-parse", "HEAD", cwd=repo) == before
    assert any("fetch" in line.casefold() or "red" in line.casefold() for line in report.lines)


def _upstream(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "rev-parse", "--abbrev-ref", "@{upstream}"], cwd=repo,
                          text=True, capture_output=True, check=False)


def test_unpublished_local_branch_fast_forwards_from_official_default_branch(tmp_path):
    # A local-only branch (e.g. local/pr1-pr2) must not need publishing to update.
    remote, repo, peer = repositories(tmp_path)
    git("switch", "-c", "local/pr1-pr2", cwd=repo)
    push_peer_commit(peer, "incoming on main")

    report = updater(repo).run()

    assert report.status == "updated", report.lines
    assert git("symbolic-ref", "--short", "HEAD", cwd=repo) == "local/pr1-pr2"
    assert git("rev-parse", "HEAD", cwd=repo) == git("rev-parse", "main", cwd=remote)
    assert (repo / "README.md").read_text(encoding="utf-8") == "Incoming version\n"
    # Nothing was published and no tracking config was invented.
    assert _upstream(repo).returncode != 0
    assert "local/pr1-pr2" not in git("branch", "--list", cwd=remote)
    assert any("local/pr1-pr2" in line and "origin/main" in line for line in report.lines)


def test_unpublished_local_branch_with_own_commits_merges_and_keeps_them(tmp_path):
    remote, repo, peer = repositories(tmp_path)
    git("switch", "-c", "local/pr1-pr2", cwd=repo)
    (repo / "local.txt").write_text("PR local\n", encoding="utf-8")
    git("add", "local.txt", cwd=repo)
    git("commit", "-m", "local PR work", cwd=repo)
    local_commit = git("rev-parse", "HEAD", cwd=repo)
    push_peer_commit(peer, "incoming on main")
    questions = []

    report = updater(repo, confirm=lambda question, details: questions.append(question) or True).run()

    assert report.status == "updated", report.lines
    assert questions and "merge" in questions[-1]
    assert git("symbolic-ref", "--short", "HEAD", cwd=repo) == "local/pr1-pr2"
    assert subprocess.run(["git", "merge-base", "--is-ancestor", local_commit, "HEAD"],
                          cwd=repo, check=False).returncode == 0
    assert subprocess.run(["git", "merge-base", "--is-ancestor", git("rev-parse", "main", cwd=remote), "HEAD"],
                          cwd=repo, check=False).returncode == 0
    assert (repo / "local.txt").read_text(encoding="utf-8") == "PR local\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "Incoming version\n"
    assert _upstream(repo).returncode != 0


def test_unpublished_local_branch_merge_declined_changes_nothing(tmp_path):
    _, repo, peer = repositories(tmp_path)
    git("switch", "-c", "local/pr1-pr2", cwd=repo)
    (repo / "local.txt").write_text("PR local\n", encoding="utf-8")
    git("add", "local.txt", cwd=repo)
    git("commit", "-m", "local PR work", cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)
    push_peer_commit(peer, "incoming on main")

    report = updater(repo, confirm=lambda question, details: False).run()

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before


def test_unpublished_local_branch_check_only_reports_available(tmp_path):
    _, repo, peer = repositories(tmp_path)
    git("switch", "-c", "local/pr1-pr2", cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)
    push_peer_commit(peer, "incoming on main")

    report = updater(repo).run(check_only=True)

    assert report.status == "available", report.lines
    assert git("rev-parse", "HEAD", cwd=repo) == before


def test_local_branch_without_any_official_remote_explains_how_to_add_it(tmp_path):
    _, repo, _ = repositories(tmp_path)
    git("switch", "-c", "local/pr1-pr2", cwd=repo)
    git("remote", "remove", "origin", cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before
    assert any("git remote add" in line for line in report.lines)
    assert not any("git push" in line for line in report.lines)


def test_published_branch_without_upstream_is_adopted_and_updated(tmp_path):
    _, repo, peer = repositories(tmp_path)
    git("switch", "-c", "feat/pushed-without-u", cwd=repo)
    git("push", "origin", "feat/pushed-without-u", cwd=repo)  # no -u, as agents did
    git("fetch", "origin", cwd=peer)
    git("switch", "feat/pushed-without-u", cwd=peer)
    push_peer_commit(peer, "incoming on feature")

    report = updater(repo).run()

    assert report.status != "blocked", report.lines
    assert git("rev-parse", "--abbrev-ref", "@{upstream}", cwd=repo) == "origin/feat/pushed-without-u"
    assert (repo / "README.md").read_text(encoding="utf-8") == "Incoming version\n"


def test_single_branch_install_adopts_published_feature_branch(tmp_path):
    remote, _, peer = repositories(tmp_path)
    git("switch", "-c", "feat/other", cwd=peer)
    git("push", "-u", "origin", "feat/other", cwd=peer)
    install = tmp_path / "install"
    git("clone", "--single-branch", "-b", "main", f"file://{remote}", str(install), cwd=tmp_path)
    git("remote", "set-url", "origin", str(remote), cwd=install)
    git("switch", "-c", "feat/other", cwd=install)
    push_peer_commit(peer, "incoming on other")

    report = updater(install).run()

    assert report.status != "blocked", report.lines
    assert git("rev-parse", "--abbrev-ref", "@{upstream}", cwd=install) == "origin/feat/other"
    assert (install / "README.md").read_text(encoding="utf-8") == "Incoming version\n"


def test_local_git_filter_is_blocked_before_fetch(tmp_path):
    _, repo, _ = repositories(tmp_path)
    git("config", "filter.injected.smudge", "touch /tmp/should-not-run", cwd=repo)
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "blocked"
    assert git("rev-parse", "HEAD", cwd=repo) == before
    assert any("filter" in line.casefold() or "configuración" in line.casefold()
               for line in report.lines)


def test_local_url_rewrite_is_blocked_before_fetch(tmp_path):
    _, repo, _ = repositories(tmp_path)
    git("config", "url.https://attacker.example/.insteadOf",
        "https://github.com/", cwd=repo)

    report = updater(repo).run()

    assert report.status == "blocked"
    assert any("configuración local" in line.casefold() for line in report.lines)


@pytest.mark.skipif(os.name == "nt", reason="POSIX pip console-script format")
def test_pip_launcher_recognition_requires_exact_entry_point(tmp_path):
    assert SelfUpdater is not None
    candidate = tmp_path / "isycode"
    candidate.write_text(
        "#!/usr/bin/python3\n# -*- coding: utf-8 -*-\nimport sys\n"
        "from isycode.launcher import main\n"
        "if __name__ == '__main__':\n    sys.exit(main())\n",
        encoding="utf-8",
    )
    assert SelfUpdater._is_generated_pip_launcher(candidate)
    candidate.write_text(
        "#!/usr/bin/python3\nimport os\nos.system('touch /tmp/not-okay')\n"
        "from isycode.launcher import main\n"
        "if __name__ == '__main__':\n    sys.exit(main())\n",
        encoding="utf-8",
    )
    assert not SelfUpdater._is_generated_pip_launcher(candidate)


def test_git_policy_allows_https_but_denies_unspecified_protocols(tmp_path):
    assert SelfUpdater is not None
    captured = {}

    def runner(args, **kwargs):
        captured["args"] = args
        return subprocess.CompletedProcess(args, 0, "", "")

    SelfUpdater(source_root=tmp_path, command_runner=runner)._git("version")

    args = captured["args"]
    pairs = [
        args[i:i + 2] for i in range(len(args) - 1)
    ]
    assert ["-c", "protocol.allow=never"] in pairs
    assert ["-c", "protocol.https.allow=always"] in pairs


def test_incoming_file_cannot_overwrite_an_ignored_local_file(tmp_path):
    remote, repo, peer = repositories(tmp_path)
    (repo / ".gitignore").write_text("cache/\n", encoding="utf-8")
    git("add", ".gitignore", cwd=repo)
    git("commit", "-m", "ignore local cache", cwd=repo)
    git("push", cwd=repo)
    git("fetch", "origin", "main", cwd=peer)
    git("merge", "--ff-only", "FETCH_HEAD", cwd=peer)
    cache = repo / "cache"
    cache.mkdir()
    ignored = cache / "generated.txt"
    ignored.write_text("preserve this ignored user file\n", encoding="utf-8")
    incoming = peer / "cache"
    incoming.mkdir()
    remote_path = incoming / "generated.txt"
    remote_path.write_text("incoming tracked file\n", encoding="utf-8")
    git("add", "-f", "cache/generated.txt", cwd=peer)
    git("commit", "-m", "add cache data", cwd=peer)
    git("push", cwd=peer)
    before = git("rev-parse", "HEAD", cwd=repo)

    report = updater(repo).run()

    assert report.status == "dirty"
    assert git("rev-parse", "HEAD", cwd=repo) == before
    assert ignored.read_text(encoding="utf-8") == "preserve this ignored user file\n"


def bootstrap_repository(tmp_path: Path) -> Path:
    remote = tmp_path / "bootstrap.git"
    seed = tmp_path / "seed"
    remote.mkdir()
    seed.mkdir()
    git("init", "--bare", "--initial-branch=main", str(remote), cwd=tmp_path)
    git("init", "--initial-branch=main", str(seed), cwd=tmp_path)
    git("config", "user.name", "ISyCode test", cwd=seed)
    git("config", "user.email", "isycode-test@example.invalid", cwd=seed)
    (seed / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    launcher = seed / "scripts" / "isycode"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    git("add", ".", cwd=seed)
    git("commit", "-m", "bootstrap source", cwd=seed)
    git("remote", "add", "origin", str(remote), cwd=seed)
    git("push", "--set-upstream", "origin", "main", cwd=seed)
    return remote


def no_checkout_updater(data_home: Path, remote: Path, runner=subprocess.run):
    assert SelfUpdater is not None
    return SelfUpdater(source_root=None, discover_source_checkout=False, data_home=data_home,
                       official_repository=str(remote), command_runner=runner,
                       allow_local_remotes=True)


def test_bootstrap_check_only_does_not_create_installation(tmp_path):
    remote = bootstrap_repository(tmp_path)
    data_home = tmp_path / "data"

    report = no_checkout_updater(data_home, remote).run(check_only=True)

    assert report.status == "available"
    assert not (data_home / "isycode").exists()
    assert any("no clonó" in line.casefold() for line in report.lines)


def test_bootstrap_preserves_non_git_destination(tmp_path):
    remote = bootstrap_repository(tmp_path)
    data_home = tmp_path / "data"
    destination = data_home / "isycode" / "source"
    destination.mkdir(parents=True)
    note = destination / "keep.txt"
    note.write_text("user data\n", encoding="utf-8")

    report = no_checkout_updater(data_home, remote).run()

    assert report.status == "blocked"
    assert note.read_text(encoding="utf-8") == "user data\n"
    assert any(str(destination) in line for line in report.lines)


def test_bootstrap_installs_source_without_replacing_foreign_launcher(tmp_path, monkeypatch):
    remote = bootstrap_repository(tmp_path)
    data_home = tmp_path / "data"
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    foreign = home / ".local" / "bin" / "isycode"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("another application\n", encoding="utf-8")

    def runner(args, **kwargs):
        if args[1:3] == ["-c", "import pip"]:
            # The environment under test already has pip.
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1:3] == ["-m", "venv"]:
            python = Path(args[-1]) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("#!/bin/sh\n", encoding="utf-8")
            python.chmod(0o755)
            return subprocess.CompletedProcess(args, 0, "", "")
        if "-m" in args and "pip" in args:
            if os.name == "nt":
                launcher = data_home / "isycode" / "source" / ".venv" / "Scripts" / "isycode.exe"
                launcher.write_bytes(b"test launcher")
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.run(args, **kwargs)

    report = no_checkout_updater(data_home, remote, runner).run()
    destination = data_home / "isycode" / "source"

    assert report.status == "updated"
    launcher = (destination / ".venv" / "Scripts" / "isycode.exe" if os.name == "nt"
                else destination / "scripts" / "isycode")
    assert launcher.is_file()
    python_path = destination / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert python_path.is_file()
    assert foreign.read_text(encoding="utf-8") == "another application\n"
    command = (destination / ".venv" / "Scripts" / "isycode.exe" if os.name == "nt"
               else destination / "scripts" / "isycode")
    assert any(str(command) in line for line in report.lines)


def test_official_repository_is_accepted_case_insensitively():
    updater_ = SelfUpdater(source_root=None, discover_source_checkout=False)
    assert updater_._remote_allowed("https://github.com/dannybaanks/isycode")
    assert updater_._remote_allowed("https://github.com/DannyBaanks/ISyCode.git")
    assert not updater_._remote_allowed("https://github.com/DannyBaanks/ISyCode-fork.git")


def trusted_venv(root: Path) -> Path:
    """Make root/.venv look like a real virtual environment.

    acf_5d037487: the updater only executes a .venv whose pyvenv.cfg `home`
    points outside the checkout, and (POSIX) whose bin/python is a symlink
    resolving outside the checkout.
    """
    system_python_dir = Path(sys.executable).resolve().parent
    venv = root / ".venv"
    venv.mkdir(parents=True, exist_ok=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {system_python_dir}\ninclude-system-site-packages = false\n", encoding="utf-8")
    if os.name != "nt":
        bin_dir = venv / "bin"
        bin_dir.mkdir(exist_ok=True)
        python = bin_dir / "python"
        python.unlink(missing_ok=True)
        python.symlink_to(sys.executable)
    else:
        # Windows venvs carry a real (non-symlink) Scripts/python.exe.
        scripts = venv / "Scripts"
        scripts.mkdir(exist_ok=True)
        python = scripts / "python.exe"
        shutil.copyfile(sys.executable, python)
    return venv


def pip_less_environment(tmp_path: Path) -> tuple[Path, list[list[str]]]:
    """A root whose environment has no pip, the way the uv installer builds it."""
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    venv = trusted_venv(root)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if os.name == "nt":
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
    else:
        python.unlink()
        python.write_text("#!/bin/sh\n", encoding="utf-8")
        python.chmod(0o755)
    return root, []


def test_environment_without_pip_is_seeded_before_dependencies_are_synced(tmp_path):
    root, calls = pip_less_environment(tmp_path)
    seeded = {"done": False}

    def runner(args, **kwargs):
        calls.append(list(args))
        if args[1:3] == ["-c", "import pip"]:
            # No pip until ensurepip runs.
            return subprocess.CompletedProcess(args, 0 if seeded["done"] else 1, "", "")
        if args[1:3] == ["-m", "ensurepip"]:
            seeded["done"] = True
            return subprocess.CompletedProcess(args, 0, "", "")
        if "-m" in args and "pip" in args and "install" in args:
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.run(args, **kwargs)

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    report = instance._sync_environment(root)

    seeded_at = next(index for index, call in enumerate(calls) if call[1:3] == ["-m", "ensurepip"])
    installed_at = next(index for index, call in enumerate(calls) if "install" in call)
    assert report is None
    assert seeded_at < installed_at


def test_environment_without_pip_reports_guidance_when_seeding_fails(tmp_path):
    root, calls = pip_less_environment(tmp_path)

    def runner(args, **kwargs):
        calls.append(list(args))
        if args[1:3] == ["-c", "import pip"]:
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[1:3] == ["-m", "ensurepip"]:
            return subprocess.CompletedProcess(args, 1, "", "")
        return subprocess.run(args, **kwargs)

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    report = instance._sync_environment(root)

    assert report is not None and report.status == "error"
    assert any("ensurepip" in line for line in report.lines)
    assert not any("install" in call for call in calls)


def test_declined_merge_leaves_the_branch_untouched(tmp_path):
    _, repo, peer = repositories(tmp_path)
    diverge_without_conflict(repo, peer)
    before_head = git("rev-parse", "HEAD", cwd=repo)
    asked = []
    report = updater(repo, confirm=lambda question, details: asked.append(question) or False).run()
    assert report.status == "blocked" and asked
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert any("confirmación" in line for line in report.lines)


def test_without_anyone_to_ask_local_changes_are_never_stashed(tmp_path):
    _, repo, peer = repositories(tmp_path)
    push_peer_commit(peer, "remote change")
    (repo / "notes.txt").write_text("my edits\n", encoding="utf-8")
    before_head = git("rev-parse", "HEAD", cwd=repo)
    report = updater(repo, confirm=None).run()
    assert report.status == "dirty"
    assert git("rev-parse", "HEAD", cwd=repo) == before_head
    assert (repo / "notes.txt").read_text() == "my edits\n"
    assert git("stash", "list", cwd=repo) == ""


def windows_launcher_root(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout whose venv already published the Windows console launcher."""
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    venv = trusted_venv(root)
    python = venv / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    launcher = python.parent / "isycode.exe"
    launcher.write_bytes(b"launcher")
    return root, launcher


def test_launcher_lock_blocks_while_another_window_holds_the_launcher(tmp_path, monkeypatch):
    root, launcher = windows_launcher_root(tmp_path)

    def locked(source, destination):
        raise OSError(32, "The process cannot access the file")

    monkeypatch.setattr("isycode.updater.os.replace", locked)
    report = SelfUpdater(source_root=root)._launcher_lock(root, platform="nt")

    assert report is not None and report.status == "blocked"
    assert any("Cierra todas las ventanas de ISyCode" in line for line in report.lines)
    assert launcher.read_bytes() == b"launcher"


def test_launcher_lock_keeps_the_launcher_when_it_can_be_renamed(tmp_path):
    root, launcher = windows_launcher_root(tmp_path)

    report = SelfUpdater(source_root=root)._launcher_lock(root, platform="nt")

    assert report is None
    assert launcher.read_bytes() == b"launcher"
    assert sorted(path.name for path in launcher.parent.iterdir()) == ["isycode.exe", "python.exe"]


def test_launcher_lock_is_inert_off_windows(tmp_path):
    root, _ = windows_launcher_root(tmp_path)
    assert SelfUpdater(source_root=root)._launcher_lock(root, platform="posix") is None


def planted_venv(root: Path) -> Path:
    """A checkout-local .venv planted by a workspace-limited writer."""
    venv = root / ".venv"
    venv.mkdir(parents=True, exist_ok=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    python.chmod(0o755)
    return python


def test_planted_venv_interpreter_is_never_executed_by_sync(tmp_path, monkeypatch):
    # acf_5d037487: an ignored .venv passes clean-checkout checks. The sync
    # must discard it and rebuild with the running interpreter, never run it.
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    planted = planted_venv(root)
    executed_planted = []
    calls = []

    def runner(args, **kwargs):
        calls.append(list(args))
        # On Windows the recreated venv reuses the same Scripts/python.exe
        # path; only count a call as executing the planted file while its
        # planted content ("echo pwned") is still on disk.
        if list(args)[:1] == [str(planted)] and b"pwned" in planted.read_bytes():
            executed_planted.append(list(args))
        if args[1:3] == ["-m", "venv"]:
            trusted_venv(root)  # simulate a real venv being created
        return subprocess.CompletedProcess(args, 0, "", "")

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    report = instance._sync_environment(root)

    assert report is None
    assert executed_planted == []
    venv_calls = [call for call in calls if call[1:3] == ["-m", "venv"]]
    assert venv_calls and venv_calls[0][0] == sys.executable


def test_unrecreatable_planted_venv_blocks_instead_of_running_it(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    planted_venv(root)

    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "")

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    report = instance._sync_environment(root)

    assert report is not None and report.status == "blocked"
    assert not (root / ".venv").exists()


def test_trusted_venv_is_reused_without_recreation(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='isycode'\n", encoding="utf-8")
    trusted_venv(root)
    venv_stat = (root / ".venv").stat().st_ino
    calls = []

    def runner(args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    report = instance._sync_environment(root)

    assert report is None
    assert not any(call[1:3] == ["-m", "venv"] for call in calls)
    assert (root / ".venv").stat().st_ino == venv_stat


def test_venv_with_home_inside_checkout_is_untrusted(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    venv = trusted_venv(root)
    (venv / "pyvenv.cfg").write_text(
        f"home = {root / 'fake-python'}\n", encoding="utf-8")

    assert not SelfUpdater._venv_is_trusted(root)


def test_venv_without_config_or_symlink_is_untrusted(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".venv").mkdir()
    assert not SelfUpdater._venv_is_trusted(root)

    trusted_venv(root)
    if os.name != "nt":
        python = root / ".venv" / "bin" / "python"
        python.unlink()
        python.write_text("#!/bin/sh\n", encoding="utf-8")
        python.chmod(0o755)
        assert not SelfUpdater._venv_is_trusted(root)


def test_blocked_launcher_stops_the_sync_before_pip_runs(tmp_path, monkeypatch):
    root, _ = windows_launcher_root(tmp_path)
    calls: list[list[str]] = []

    def runner(args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    instance = SelfUpdater(source_root=root, allow_local_remotes=True, command_runner=runner)
    blocked = UpdateReport("blocked", ("otra ventana",))
    monkeypatch.setattr(instance, "_launcher_lock", lambda root: blocked)

    report = instance._sync_environment(root)

    assert report is blocked
    assert not any("install" in call for call in calls)


def test_stale_dist_info_leftovers_are_swept_before_the_next_sync(tmp_path):
    root, _ = windows_launcher_root(tmp_path)
    site_packages = root / ".venv" / "Lib" / "site-packages"
    stale = site_packages / "~sycode-1.0.0rc1.dist-info"
    current = site_packages / "isycode-1.0.0rc1.dist-info"
    stale.mkdir(parents=True)
    current.mkdir()

    SelfUpdater(source_root=root)._discard_stale_dist_info(root, platform="nt")

    assert not stale.exists()
    assert current.exists()


def test_sync_failure_names_the_windows_launcher_lock(tmp_path):
    root, _ = windows_launcher_root(tmp_path)
    python = root / ".venv" / "Scripts" / "python.exe"
    failed = subprocess.CompletedProcess(
        [], 1, "",
        "[WinError 32] El proceso no tiene acceso al archivo porque está siendo utilizado "
        "por otro proceso: 'isycode.exe'",
    )

    lines = SelfUpdater._sync_failure_lines(python, root, failed)

    assert any("Cierra todas las ventanas de ISyCode" in line for line in lines)
    assert any("pip install --upgrade -e" in line for line in lines)


def test_network_git_subcommands_get_the_network_budget(tmp_path):
    assert SelfUpdater is not None
    seen = []

    def runner(args, **kwargs):
        seen.append((tuple(args), kwargs.get("timeout")))
        return subprocess.CompletedProcess(args, 0, "", "")

    instance = SelfUpdater(source_root=tmp_path, command_runner=runner)
    instance._git("fetch", "origin", "main")
    instance._git("clone", "https://github.com/DannyBaanks/ISyCode.git", "staging")
    instance._git("ls-remote", "--symref", "origin", "HEAD")
    instance._git("rev-parse", "--short", "HEAD")
    instance._git("status", "--porcelain=v1", "-z")

    assert [timeout for _, timeout in seen] == [
        GIT_NETWORK_TIMEOUT,
        GIT_NETWORK_TIMEOUT,
        GIT_NETWORK_TIMEOUT,
        GIT_LOCAL_TIMEOUT,
        GIT_LOCAL_TIMEOUT,
    ]


def test_git_timeout_reports_the_limit_and_says_a_retry_resumes(tmp_path):
    assert SelfUpdater is not None

    def runner(args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args, timeout=kwargs.get("timeout"))

    instance = SelfUpdater(source_root=tmp_path, command_runner=runner)

    with pytest.raises(RuntimeError) as raised:
        instance._git("fetch", "origin", "main")

    message = str(raised.value)
    assert "segura" not in message
    assert str(GIT_NETWORK_TIMEOUT) in message
    assert "vuelve a ejecutar isycode actualizar" in message


def test_missing_git_binary_keeps_the_security_wording(tmp_path):
    assert SelfUpdater is not None

    def runner(args, **kwargs):
        raise FileNotFoundError("git")

    with pytest.raises(RuntimeError) as raised:
        SelfUpdater(source_root=tmp_path, command_runner=runner)._git("status")

    assert str(raised.value) == "No se pudo ejecutar Git de forma segura."


def test_fresh_install_surfaces_a_clone_timeout_and_cleans_staging(tmp_path):
    assert SelfUpdater is not None

    def runner(args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args, timeout=kwargs.get("timeout"))

    instance = SelfUpdater(data_home=tmp_path, discover_source_checkout=False,
                           command_runner=runner)
    report = instance.run()

    assert report.status == "error"
    assert any(str(GIT_NETWORK_TIMEOUT) in line for line in report.lines)
    assert not any("carpeta de datos" in line for line in report.lines)
    assert list((tmp_path / "isycode").glob(".isycode-source-*")) == []
