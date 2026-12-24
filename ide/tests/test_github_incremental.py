import asyncio
import json

import pytest

from core import github_cache
from core.github_hub import GitHubHub, DETAILS, SUMMARY
from core.github_service import GitHubError, GitSyncService
from tests.github_fixture import FakeGh, REPOS, repository
from tests.test_ui_github import connect, folder, settle, window  # noqa: F401


def test_diff_fetches_metadata_only_for_changed_nodes(monkeypatch):
    hub = GitHubHub()
    hub._run = FakeGh()
    old = {r["name"]: dict(r, updated="yesterday") for r in asyncio.run(hub.repositories())}
    nodes = [repository(row, i) | {"id": str(i), "updatedAt": "today" if i == 1 else "yesterday"}
             for i, row in enumerate(REPOS)]
    nodes[0]["issues"]["totalCount"] = 42
    nodes[1]["description"] = "changed"
    calls = []

    async def graphql(query, **kw):
        calls.append(query)
        if query == DETAILS:
            assert kw["ids"] == ["1"]
            return {"viewer": {"login": "Fixture"}, "nodes": [nodes[1]]}
        assert query == SUMMARY
        return {"viewer": {"login": "Fixture", "repositories": {
            "nodes": nodes, "pageInfo": {"hasNextPage": False}, "totalCount": len(nodes)}}}
    monkeypatch.setattr(hub, "_graphql", graphql)
    rows = asyncio.run(hub.repositories(previous=old, login="Fixture"))
    assert rows[0]["issues"] == 42 and rows[1]["description"] == "changed"
    assert calls == [SUMMARY, DETAILS]
    with pytest.raises(GitHubError):
        asyncio.run(hub.repositories(previous=old, login="Other"))


def test_local_cache_never_renews_a_hit_and_detects_index(folder, monkeypatch):
    mains = {str(folder): ("main", "")}
    states, old = asyncio.run(github_cache.changed_states(mains, {}))
    assert str(folder) in states
    assert asyncio.run(github_cache.changed_states(mains, old)) == ({}, {})
    (folder / ".git" / "index").touch()
    assert asyncio.run(github_cache.changed_states(mains, old))[0]
    monkeypatch.setattr(github_cache, "MAX_AGE", 0)
    assert asyncio.run(github_cache.changed_states(mains, old))[0]


def test_warm_catalog_restores_before_refresh_and_ignores_bad_data(qtbot, window, folder):
    panel = connect(qtbot, window, [folder.parent])
    path = github_cache.cache_path("Fixture")
    assert path.exists() and path.stat().st_mode & 0o077 == 0
    assert str(folder) not in path.read_text() and "gho_secret" not in path.read_text()
    assert not github_cache.load("Other")
    panel._forget_account()
    panel._restore_summary(("Fixture", github_cache.load("Fixture")))
    assert panel._repos["Fixture/faro"]["state"].branch == "feat/marea"
    assert not panel._statuses and panel._status is None
    window.gh.deny = ("totalCount pageInfo",)
    panel.load_catalog()
    settle(qtbot, panel)
    assert panel._repos["Fixture/faro"]["folder"] == str(folder)
    assert len(json.loads(path.read_text())["repos"]) == len(REPOS)
    path.write_text("{")
    assert github_cache.load("Fixture") == {}


def test_job_details_do_not_reload_the_run_or_mix_logs(qtbot, window):
    panel = connect(qtbot, window)
    panel.open_run("Fixture/faro", 91)
    settle(qtbot, panel)
    assert "AssertionError" in panel.run_page.log.toPlainText()
    assert sum("/jobs?" in cmd for cmd in window.gh.argv()) == 1
    panel.run_page.jobs.opened.emit(701)
    settle(qtbot, panel)
    text = panel.run_page.log.toPlainText()
    assert "Tests (macOS)" in text and "ERROR:" in text and "##[" not in text
    assert "/jobs/701/logs" in window.gh.argv()[-1]
    assert window.gh.writes() == []


def test_live_git_lock_is_explained_and_preserved(folder):
    lock = folder / ".git" / "index.lock"
    lock.write_text("owned")
    with pytest.raises(GitHubError, match="index.lock"):
        asyncio.run(GitSyncService(folder)._git(["write-tree"]))
    assert lock.read_text() == "owned"
