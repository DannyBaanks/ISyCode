import asyncio
import json

import pytest

from core import github_cache
from core.github_hub import GitHubHub, DETAILS, SUMMARY, split_log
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
    panel._restore_summary(("Fixture", github_cache.load("Fixture"), False))
    assert panel._repos["Fixture/faro"]["state"].branch == "feat/marea"
    assert not panel._statuses and panel._status is None
    assert panel._home["login"] == "Fixture"
    panel.open_repo("Fixture/faro")  # nothing opens until gh proves who it is
    assert panel.pages.currentWidget() is panel.home and not panel._selected_repo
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
    assert "Tests (macOS)" in text and "exit code" in text and "##[" not in text
    assert "/jobs/701/logs" in window.gh.argv()[-1]
    assert window.gh.writes() == []


def test_live_git_lock_is_explained_and_preserved(folder):
    lock = folder / ".git" / "index.lock"
    lock.write_text("owned")
    with pytest.raises(GitHubError, match="index.lock"):
        asyncio.run(GitSyncService(folder)._git(["write-tree"]))
    assert lock.read_text() == "owned"


def test_the_last_view_is_painted_before_the_network_and_dropped_if_the_account_changed(qtbot, window, folder):
    panel = connect(qtbot, window, [folder.parent])
    order = []
    original = window.gh.__call__

    async def slow(arguments, **options):
        if arguments[0] == "config":
            from core.processes import ProcessOutput
            return ProcessOutput(0, b"Fixture\n", b"")
        order.append(len(panel._repos))
        return await original(arguments, **options)
    panel._forget_account()
    assert not panel._repos
    panel.service._run = slow
    panel.load_catalog()
    qtbot.waitUntil(lambda: bool(panel._repos))
    settle(qtbot, panel)
    assert panel._account_verified and len(panel._repos) == len(REPOS)
    # Same files, but gh now answers as someone else.
    panel._restore_summary(("Otra", {}, True))
    assert not panel._repos and panel._home is None and not panel._account_verified


def test_a_catalog_with_places_without_access_is_still_complete(monkeypatch):
    hub = GitHubHub()
    hub._run = FakeGh()
    original = hub._graphql

    async def graphql(query, **values):
        data = await original(query, **values)
        found = data["viewer"]["repositories"]
        found["nodes"].append(None)  # what GitHub sends for a repository behind another login
        found["totalCount"] = len(found["nodes"])
        return data
    monkeypatch.setattr(hub, "_graphql", graphql)
    assert len(asyncio.run(hub.repositories())) == len(REPOS)


def step(name, start, end, state="SUCCESS", number=0):
    return {"name": name, "number": number, "state": state, "started": f"2026-12-24T16:07:{start}Z", "finished": f"2026-12-24T16:07:{end}Z"}


def test_the_log_of_a_job_is_cut_into_its_steps():
    rows = [("16", "Current runner version"), ("17", "Complete job name: Lint"), ("17", "##[group]Run actions/checkout@v7"), ("17", "##[endgroup]"),
            ("24", "abc123"), ("24", "##[group]Run pytest"), ("29", "\x1b[31mFAILED\x1b[0m \u202etxt"), ("30", "##[error]Process completed with exit code 1."),
            ("30", "Post job cleanup."), ("30", "Cleaning up orphan processes")]
    raw = "\ufeff" + "\n".join(f"2026-12-24T16:07:{when}.1234567Z {text}" for when, text in rows)
    steps = [step("Set up job", 16, 17), step("Check out", 17, 24), step("Skipped", 24, 24, "SKIPPED"), step("Run tests", 24, 30, "FAILURE"),
             step("Post Check out", 30, 30), step("Complete job", 30, 30)]
    parts = split_log(raw, steps)
    assert parts[0] == "Current runner version\nComplete job name: Lint"
    assert parts[1].endswith("abc123") and parts[2] == ""
    assert parts[3] == "##[group]Run pytest\n\x1b[31mFAILED\x1b[0m txt\n##[error]Process completed with exit code 1."
    assert parts[4:] == ["Post job cleanup.", "Cleaning up orphan processes"]
    assert split_log(raw, [step("a", 16, 17, "SKIPPED")]) == [""] and split_log("", steps) == [""] * 6
    long = "\n".join(f"2026-12-24T16:07:16.1Z {n}" for n in range(5000))
    assert split_log(long, steps[:1])[0].split("\n") == ["… 4600 líneas antes", *(str(n) for n in range(4600, 5000))]


def test_steps_open_what_failed_and_keep_what_the_person_opened(qtbot):
    from ui.gh_steps import StepsView, step_html
    view = StepsView()
    qtbot.addWidget(view)
    job = {"id": 5, "name": "Tests", "state": "IN_PROGRESS", "started": "", "finished": "",
           "steps": [step("Instalar", 16, 17), step("Probar", 17, 30, "IN_PROGRESS")]}
    view.show_job(job, None, "Sigue corriendo.")
    assert "Sigue corriendo." in view.toPlainText() and view.rows[0].head.property("silent")
    view.rows[0].head.click()               # GitHub has no text for it yet
    assert not view.rows[0].opened
    done = {**job, "state": "FAILURE", "steps": [job["steps"][0], step("Probar", 17, 30, "FAILURE")]}
    texts = ["<b>listo</b>", "##[group]Run pytest\ncd x\n##[endgroup]\n##[error]E <script>"]
    view.show_job(done, texts)
    assert not view.rows[0].opened and view.rows[1].opened
    assert "E <script>" in view.toPlainText() and "<script>" not in step_html(texts[1])
    view.rows[0].head.click()
    view.rows[1].head.click()
    view.show_job(done, texts)
    assert view.rows[0].opened and not view.rows[1].opened and "<b>listo</b>" in view.toPlainText()
    view.show_job({**done, "id": 6}, texts)
    assert not view.rows[0].opened and view.rows[1].opened


def test_running_steps_have_a_clock_and_an_estimate(qtbot, window):
    from datetime import datetime, timedelta, timezone
    from ui.gh_widgets import VIEW
    begin = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    step = {"name": "Run tests", "number": 1, "started": begin, "finished": "", "state": "IN_PROGRESS"}
    run = {"id": 5, "repo": "Fixture/faro", "title": "CI", "workflow": "CI", "branch": "x", "author": "y", "started": begin, "updated": begin,
           "state": "IN_PROGRESS", "done": False, "attempt": 1, "flow": 9, "checked": begin,
           "jobs": [{"id": n, "name": name, "state": "IN_PROGRESS", "started": begin, "finished": "", "steps": [step]}
                    for n, name in ((1, "Linux"), (2, "Mac"))]}
    asked = []

    async def one(_repo, _number):
        return {**run, "jobs": [dict(job) for job in run["jobs"]]}

    async def timings(repo, flow, skip=0):
        asked.append((repo, flow, skip))
        return {"Mac": {"": 600, "Run tests": 260}}
    window.github_panel.service.run, window.github_panel.service.timings = one, timings
    panel = connect(qtbot, window)
    panel.open_run("Fixture/faro", 5, 2)            # the check that was clicked, not the first job
    settle(qtbot, panel)
    page = panel.run_page
    assert page.log.title.text() == "Mac" and asked == [("Fixture/faro", 9, 5)]
    row = page.log.rows[0]
    assert "de ~4 min" in row.time.text() and 45 <= row.bar.value() <= 60 and not row.bar.isHidden()
    assert "de ~10 min" in page.jobs.item(1).data(VIEW)["right"] and "~" not in page.jobs.item(0).data(VIEW)["right"]
    assert page._clock.isActive() and panel._live.interval() == 6000
    panel._load_run()
    settle(qtbot, panel)
    assert len(asked) == 1 and page.log.title.text() == "Mac"
    # One missing answer changes nothing on screen. Three in a row, or a refresh by hand, are told.
    async def broken(_repo, _number):
        raise GitHubError("sin red")
    panel.service.run = broken
    for told in (False, False, True):
        panel._load_run()
        settle(qtbot, panel)
        assert (panel.notice.text() == "sin red") is told
    panel.service.run = one
    panel._load_run()
    settle(qtbot, panel)
    panel.service.run = broken
    page.action.emit("refresh")
    settle(qtbot, panel)
    assert panel.notice.text() == "sin red" and page.log.title.text() == "Mac"
