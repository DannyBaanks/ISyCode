"""Read-only REST fixtures; never use an account or token from this computer."""
import asyncio

import pytest

from core.github_service import GitHubError, GitHubService


def fixture_responses(repo="Fixture/project"):
    return {
        "user": {"login": "Fixture"},
        "repos/" + repo: {"full_name": repo, "description": "Native IDE", "private": True,
                          "default_branch": "main", "language": "Python", "stargazers_count": 8,
                          "forks_count": 2, "pushed_at": "2026-10-11T02:00:00Z"},
        "pulls": [{"number": 7, "title": "<script>not executable</script>", "draft": True,
                   "user": {"login": "Fixture"}, "html_url": "https://evil.invalid/token"}],
        "issues": [{"number": 7, "pull_request": {}, "title": "This is a PR"},
                   {"number": 12, "title": "Layout"}],
        "commits": [{"sha": "a" * 40, "commit": {"message": "Polish\nprivate full body",
                     "author": {"name": "Fixture", "date": "2026-10-11T02:00:00Z"}}}],
        "actions": {"workflow_runs": [{"id": 91, "name": "Tests", "status": "completed",
                    "conclusion": "failure", "head_branch": "main"}]}}


def fake_api(data, calls, *, denied=None):
    async def query(args):
        assert args[:3] == ["api", "--hostname", "github.com"]
        endpoint = args[-1]
        calls.append(endpoint)
        key = "user" if endpoint == "user" else endpoint if endpoint in data else (
            "actions" if "/actions/" in endpoint else endpoint.split("/")[-1].split("?")[0])
        if key == denied:
            raise GitHubError("fixture permission denied")
        return data[key]
    return query


def test_remote_activity_without_local_folder_is_read_only_and_bounded(monkeypatch):
    service = GitHubService()
    calls = []
    monkeypatch.setattr(service, "_gh", fake_api(fixture_responses(), calls))
    report = asyncio.run(service.repository_details("Fixture/project"))
    assert report["branch"] == "main" and report["stars"] == 8
    assert calls[0] == "user" and len(calls) == 6
    assert all("per_page=30" in call for call in calls[2:])
    sections = report["sections"]
    assert len(sections["issues"]["rows"]) == 1
    assert sections["pulls"]["rows"][0]["url"] == "https://github.com/Fixture/project/pull/7"
    assert sections["commits"]["rows"][0]["title"] == "Polish"
    assert "private full body" not in str(report)
    assert sections["actions"]["rows"][0]["conclusion"] == "failure"


def test_actions_permission_failure_is_unknown_not_success(monkeypatch):
    service = GitHubService()
    monkeypatch.setattr(service, "_gh", fake_api(fixture_responses(), [], denied="actions"))
    report = asyncio.run(service.repository_details("Fixture/project"))
    assert not report["sections"]["actions"]["available"]
    assert report["sections"]["pulls"]["available"]


def test_account_switch_stops_before_repository_query(monkeypatch):
    service = GitHubService()
    calls = []
    data = fixture_responses()
    data["user"] = {"login": "Other"}
    monkeypatch.setattr(service, "_gh", fake_api(data, calls))
    with pytest.raises(GitHubError, match="cuenta activa"):
        asyncio.run(service.repository_details("Fixture/project"))
    assert calls == ["user"]


def test_recent_sample_limit_is_explicit_and_unknown_counters_preserved(monkeypatch):
    service = GitHubService()
    data = fixture_responses()
    data["pulls"] *= 35
    data["repos/Fixture/project"]["stargazers_count"] = "invalid"
    monkeypatch.setattr(service, "_gh", fake_api(data, []))
    report = asyncio.run(service.repository_details("Fixture/project"))
    assert report["stars"] is None
    assert len(report["sections"]["pulls"]["rows"]) == 30
    assert report["sections"]["pulls"]["limited"]


def test_panel_shows_a_repository_without_a_folder_and_offers_nothing_local(qtbot, tmp_path, monkeypatch):
    """What other people wrote is shown as text, links go to GitHub and Pull needs a folder."""
    from ui.app import AppController
    from ui.panels.github import GitHubPanel
    from tests.github_fixture import FakeGh
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "state"))
    panel = GitHubPanel(AppController(tmp_path))
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel.service, "_run", FakeGh())
    panel.show()
    panel.load_catalog()
    qtbot.waitUntil(lambda: len(panel._repos) == 7 and not panel._readers, timeout=5000)
    panel.open_repo("Fixture/faro")
    qtbot.waitUntil(lambda: not panel._readers, timeout=5000)
    assert panel.repo_page.lists["pulls"].count() == 3
    assert panel._selected_folder == ""
    local = panel.repo_page.local.buttons
    assert not local["clone"].isHidden() and local["pull"].isHidden() and local["push"].isHidden() and local["check"].isHidden()
    panel.open_pull("Fixture/faro", 42)
    qtbot.waitUntil(lambda: bool(panel.pull_page.data) and not panel._readers, timeout=5000)
    assert "<script>no se ejecuta</script>" in panel.pull_page.talk.toPlainText()
    assert "evil.invalid" not in panel.pull_page.talk.toHtml()
    # The answer of another repository never lands on the page that is open.
    panel.open_repo("Fixture/marea")
    qtbot.waitUntil(lambda: not panel._readers, timeout=5000)
    assert panel.repo_page.title.text() == "Fixture/marea" and panel.repo_page.lists["pulls"].count() == 0
