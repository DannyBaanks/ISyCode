"""PR 195 cierre: procesos por repo, monitor, excluidos/.gitignore, portada y replay de tools."""
import asyncio
import subprocess
import sys

import pytest

from core.conversations import ConversationStore, replay_segments
from core.github_changes import ReviewedActions, pattern_warning, suggest_ignore
from core.github_hub import resolve_readme
from core.github_local import local_state
from core.github_service import GitHubError
from core.processes import REGISTRY, capture_process, describe, redact
from tests.test_ui_github import window  # noqa: F401


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "user.name", "Fixture")
    (root / "a.py").write_text("x = 1\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    return root


# --- monitor de procesos -------------------------------------------------------------------------

def test_capture_registers_redacts_and_describes(repo):
    before = {r.id for r in REGISTRY.snapshot()}
    out = asyncio.run(capture_process(
        [sys.executable, "-c", "print('token=secreto123'); print('hola')"], cwd=repo, timeout=10))
    assert out.returncode == 0
    fresh = [r for r in REGISTRY.snapshot() if r.id not in before]
    assert len(fresh) == 1
    record = fresh[0]
    assert record.state == "done" and record.pid and record.exit_code == 0
    assert "secreto123" not in record.log and "hola" in record.log
    assert redact("ghp_abcdefghij https://user:pass@github.com/x") == "ghp_… https://…@github.com/x"
    assert describe(["git", "status", "--porcelain"]) == ("Git", "Git · revisar cambios")
    assert describe(["gh", "pr", "list"])[0] == "gh"


def test_cancel_only_own_process(repo):
    async def run():
        task = asyncio.create_task(capture_process(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=repo, timeout=60))
        for _ in range(100):
            running = [r for r in REGISTRY.snapshot() if r.state == "running" and r.pid]
            if running:
                break
            await asyncio.sleep(0.05)
        assert running and REGISTRY.cancel(running[0].id)
        return await task
    out = asyncio.run(run())
    assert out.returncode != 0
    assert any(r.state == "cancelled" for r in REGISTRY.snapshot())


def test_processes_panel_shows_cards(qapp):
    from ui.panels.processes import ProcessesPanel
    asyncio.run(capture_process(["git", "status", "--porcelain"], timeout=10))
    panel = ProcessesPanel()
    panel.refresh()
    assert panel._cards
    assert "activos" in panel.summary.text()


# --- excluidos y .gitignore ----------------------------------------------------------------------

def test_cache_folder_is_not_a_checkable_file_and_pattern_is_the_root(repo):
    cache = repo / ".home-build/.cache/clang/ModuleCache/HASH"
    cache.mkdir(parents=True)
    (cache / "x.pcm").write_bytes(b"\x00\xff" * 100)
    (cache / "y.pcm").write_bytes(b"z" * 2_000_000)
    changes, left = asyncio.run(ReviewedActions(str(repo)).changes())
    assert changes == {}
    assert len(left) == 2 and all(name.endswith(".pcm") for name in left)
    assert suggest_ignore(sorted(left)) == ".home-build/"
    state = asyncio.run(local_state(str(repo)))
    assert state.pending == 0 and state.excluded >= 1


def test_ignore_gitignore_then_pending_drops_and_gitignore_can_be_committed(repo):
    (repo / "bin").mkdir()
    (repo / "bin" / "tool").write_bytes(b"\x00" * 2_000_000)
    sync = ReviewedActions(str(repo))
    assert suggest_ignore(["bin/tool"]) == "bin/tool"
    assert asyncio.run(local_state(str(repo))).pending == 0
    with pytest.raises(GitHubError, match="confirmación"):
        asyncio.run(sync.ignore("bin/tool", ["bin/tool"]))
    assert asyncio.run(sync.ignore("bin/tool", ["bin/tool"], operator_approved=True)) == "gitignore"
    assert asyncio.run(sync.ignore("bin/tool", ["bin/tool"], operator_approved=True)) == "ya"
    changes, left = asyncio.run(sync.changes())
    assert ".gitignore" in changes and left == {}
    assert (repo / ".gitignore").read_text() == "bin/tool\n"


def test_ignore_local_exclude_and_tracked_refusal(repo):
    (repo / "big.bin").write_bytes(b"\x00" * 10)
    sync = ReviewedActions(str(repo))
    assert asyncio.run(sync.ignore("big.bin", ["big.bin"], where="exclude", operator_approved=True)) == "exclude"
    assert not (repo / ".gitignore").exists()
    changes, left = asyncio.run(sync.changes())
    assert changes == {} and left == {}
    git(repo, "add", "-f", "a.py")
    with pytest.raises(GitHubError, match="rastreado"):
        asyncio.run(sync.ignore("a.py", ["a.py"], operator_approved=True))
    assert asyncio.run(sync.untrack(["a.py"], operator_approved=True)) == ["a.py"]
    assert (repo / "a.py").exists()


def test_pattern_warning_eats_no_code():
    assert pattern_warning("*.py")
    assert pattern_warning("*")
    assert pattern_warning("src/")
    assert pattern_warning(".home-build/") == ""
    assert pattern_warning("evidence/bin/tool") == ""


def test_commit_dialog_select_all_only_what_fits(qapp):
    from ui.gh_commit import CommitDialog
    dialog = CommitDialog("Fixture/faro", "main")
    dialog.show_changes({"a.py": "modified", "b.py": "new"}, {"big.bin": "más de 1 MB"}, [])
    dialog._pick(True)
    assert sorted(dialog.selection()) == ["a.py", "b.py"]
    dialog._pick(False)
    assert dialog.selection() == []
    assert not dialog.keep.isEnabled()
    assert "Marca" in dialog.keep.toolTip()
    dialog.show_changes({}, {"big.bin": "más de 1 MB"}, [])
    assert "ignorar" in dialog.note.text()
    assert dialog.excluded.count() == 1


# --- portada del repo ----------------------------------------------------------------------------

def test_resolve_readme_relative_links():
    text = "[docs](docs/x.md) ![logo](img.png) [web](https://example.com) [top](#top)"
    out = resolve_readme(text, "DannyBaanks/ISyCode", "main")
    assert "https://github.com/DannyBaanks/ISyCode/blob/main/docs/x.md" in out
    assert "![logo](img.png)" in out
    assert "https://example.com" in out and "(#top)" in out


def test_repo_home_renders_fixture(qapp):
    from ui.gh_home import RepoHome
    home = RepoHome()
    home.show_data("DannyBaanks/ISyCode", {
        "checked": "2026-12-24T17:00:00Z", "stars": 3, "forks": 1, "watchers": 2,
        "pull_total": 1, "issue_total": 0, "branches": 5, "tags": 2, "release_total": 1,
        "size_kb": 2048, "license": "MIT", "branch": "main", "topics": ["zig"],
        "languages": [("Python", "#3572A5", 0.8), ("Zig", "#ec915c", 0.2)],
        "collaborators": [{"login": "DannyBaanks", "avatar": ""}], "collaborator_total": 1,
        "contributors": [{"login": "DannyBaanks", "avatar": "", "contributions": 42}],
        "commits": [{"sha": "a" * 40, "title": "hola", "author": "DannyBaanks",
                     "updated": "2026-12-24T16:00:00Z", "ci": "SUCCESS"}],
        "latest_release": {"title": "v1", "tag": "v1.0", "updated": "2026-12-20T00:00:00Z",
                           "author": "DannyBaanks", "body": "notas"},
        "tree": [{"name": "ide", "type": "tree"}, {"name": "README.md", "type": "blob"}],
        "avatars": {}}, cached=True, stale="GitHub no respondió ahora: red")
    home.show_readme("# Hola\n[docs](docs/x.md)")
    assert "guardados" in home.age.text() and "no respondió" in home.age.text()
    assert "Python 80.0%" in home.legend.text()
    assert home.readme.isVisible() or home.readme.toPlainText()


# --- replay de tools al reabrir ------------------------------------------------------------------

def test_replay_segments_order_args_result_and_error():
    wire = [
        {"role": "user", "content": "viejo"},
        {"role": "assistant", "content": "antes", "tool_calls": [
            {"id": "c1", "function": {"name": "read", "arguments": '{"path": "a.py"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "contenido"},
        {"role": "assistant", "content": "después", "tool_calls": [
            {"id": "c2", "function": {"name": "bash", "arguments": '{"command": "false"}'}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "falló"},
        {"role": "assistant", "content": "final"},
    ]
    events = [
        {"created": "2026-12-24T17:00:00Z", "payload": {"type": "tool_started", "tool": "read", "call_id": "c1"}},
        {"created": "2026-12-24T17:00:02Z", "payload": {"type": "tool_finished", "tool": "read", "call_id": "c1", "success": True}},
        {"created": "2026-12-24T17:00:03Z", "payload": {"type": "tool_finished", "tool": "bash", "call_id": "c2", "success": False, "error_code": "EXIT_1"}},
        {"created": "2026-12-24T17:00:04Z", "payload": {"type": "tool_finished", "tool": "grep", "call_id": "c3", "success": True}},
    ]
    segments = replay_segments(wire, events)
    assert [s["kind"] for s in segments] == ["text", "tool", "text", "tool", "text", "tool"]
    read = segments[1]
    assert read["arguments"] == {"path": "a.py"} and read["result"] == "contenido"
    assert read["success"] is True and read["duration"] == 2.0
    assert segments[3]["success"] is False and segments[3]["error_code"] == "EXIT_1"
    orphan = segments[5]
    assert orphan["name"] == "grep" and orphan["kept"] is False
    assert "no quedaron guardados" in orphan["result"]


def test_conversation_roundtrip_keeps_tools_for_replay(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    store = ConversationStore(workspace)
    session = store.create("prueba")
    turn = store.begin(session, "hazlo", "p", "m", "openai")
    store.append_event(session, turn, {"type": "provider_reasoning", "text": "pienso", "status": "completed"})
    store.append_event(session, turn, {"type": "tool_started", "tool": "read", "call_id": "c1"})
    store.append_event(session, turn, {"type": "tool_finished", "tool": "read", "call_id": "c1", "success": True})
    store.append_response(session, turn, "listo")
    store.finish(turn, "completed", wire=[
        {"role": "user", "content": "hazlo"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "read", "arguments": '{"path": "a.py"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "datos"},
        {"role": "assistant", "content": "listo"}])
    reopened = ConversationStore(workspace)
    segments = replay_segments(reopened.turn_wires(session)[turn],
                               [e for e in reopened.events(session) if e["turn"] == turn])
    assert [s["kind"] for s in segments] == ["tool", "text"]
    assert segments[0]["result"] == "datos" and segments[0]["success"] is True


def test_git_jobs_run_per_repo_and_queue_on_same_repo(qtbot, window, tmp_path):
    panel = window.github_panel
    order = []

    def slow(name, delay):
        async def run():
            order.append(name + ":start")
            await asyncio.sleep(delay)
            order.append(name + ":end")
            return name
        return run
    done = []
    panel._job(slow("a1", 0.25), done.append, mutating=True, folder=str(tmp_path / "a"), label="A1")
    panel._job(slow("b1", 0.05), done.append, mutating=True, folder=str(tmp_path / "b"), label="B1")
    panel._job(slow("a2", 0.01), done.append, mutating=True, folder=str(tmp_path / "a"), label="A2")
    qtbot.waitUntil(lambda: len(done) == 3, timeout=8000)
    # B finished while A1 still ran; A2 waited for A1 on the same repository.
    assert order.index("b1:end") < order.index("a1:end")
    assert order.index("a2:start") > order.index("a1:end")
