"""The GitHub view with an invented account and real folders."""
import subprocess

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QDialog

from tests.github_fixture import SHA, FakeGh
from ui import gh_views
from ui.gh_widgets import YearLights, ago, render_markdown, safe_link, split_diff


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "state"))
    from ui.app import AppController
    from ui.main_window import MainWindow
    project = tmp_path / "demo"
    project.mkdir()
    main = MainWindow(AppController(project))
    qtbot.addWidget(main)
    main.github_panel.service._run = main.gh = FakeGh()
    main.resize(1400, 900)
    main.show()
    return main  # qtbot owns teardown after addWidget().


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "Development" / "faro"
    root.mkdir(parents=True)
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "user.name", "Fixture")
    (root / "a.py").write_text("x = 1\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    git(root, "remote", "add", "origin", "https://github.com/Fixture/faro.git")
    git(root, "switch", "-c", "feat/marea")
    return root


def settle(qtbot, panel):
    """Nothing running, and nothing about to run: the view reads again 20 ms after a write ends."""
    def idle():
        return not panel._readers and panel._worker is None
    while True:
        qtbot.waitUntil(idle, timeout=8000)
        qtbot.wait(40)
        if idle():
            return


def connect(qtbot, window, folders=()):
    window.panel_bar.show_title("GitHub")
    window.github_panel._connect(True, [str(path) for path in folders])
    settle(qtbot, window.github_panel)
    return window.github_panel


def answer(monkeypatch, accept=True, **values):
    """Stand in for the person in front of the confirmation, and keep what it said."""
    shown = []

    def execute(dialog):
        from PySide6.QtWidgets import QLabel
        shown.append(" ".join(label.text() for label in dialog.findChildren(QLabel)))
        if values.get("text") is not None and dialog.edit is not None:
            dialog.edit.setPlainText(values["text"])
        if values.get("choice") and dialog.choice is not None:
            dialog.choice.setCurrentIndex(dialog.choice.findData(values["choice"]))
        if values.get("subject") and hasattr(dialog, "subject"):
            dialog.subject.setText(values["subject"])
        return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected
    monkeypatch.setattr(gh_views.Confirm, "exec", execute)
    return shown


def test_nothing_is_asked_or_scanned_before_the_user_connects(qtbot, window):
    window.panel_bar.show_title("GitHub")
    qtbot.wait(60)
    panel = window.github_panel
    assert panel.front.currentWidget() is panel.welcome and window.gh.calls == [] and panel._found["roots"] == []


def test_connecting_finds_the_folder_of_each_repository(qtbot, window, folder):
    panel = connect(qtbot, window, [folder.parent])
    assert panel.front.currentIndex() == 1 and panel.account.text() == "Fixture"
    assert panel._repos["Fixture/faro"]["folder"] == str(folder)
    assert panel._repos["Fixture/marea"]["folder"] == ""
    assert "1 en esta PC" in panel.rail.tally.text()
    panel.rail.set_filter("here")
    assert [name for name, item in panel.rail.items.items() if not panel.rail.list.isRowHidden(panel.rail.list.row(item))] == ["Fixture/faro"]
    panel.rail.set_filter("red")
    assert sum(not panel.rail.list.isRowHidden(row) for row in range(panel.rail.list.count())) == 1
    assert window.gh.writes() == []


def test_the_answer_is_remembered_for_the_next_visit(qtbot, window):
    from core.ui_preferences import UiPreferences
    panel = connect(qtbot, window)
    assert UiPreferences().load()["github_auto_verify"] is True
    assert panel._found["roots"] == []  # connecting is not a permission to look at folders


def test_failed_connection_stays_on_the_first_page_and_says_why(qtbot, window):
    window.gh.deny = ("contributionCalendar",)
    panel = connect(qtbot, window)
    assert panel.front.currentWidget() is panel.welcome
    assert not panel.welcome.error.isHidden() and panel.welcome.go.isEnabled()


def test_moved_folder_is_repaired_and_one_without_replacement_stays(qtbot, window, folder, tmp_path):
    links = window.github_panel.service.links
    links.add("Fixture/faro", str(tmp_path / "viejo" / "faro"))
    links.add("Fixture/marea", str(tmp_path / "usb" / "marea"))
    connect(qtbot, window, [folder.parent])
    assert {(link["repo"], link["folder"]) for link in links.list()} == {
        ("Fixture/faro", str(folder)), ("Fixture/marea", str(tmp_path / "usb" / "marea"))}


def test_news_are_offered_and_fetched_only_when_asked(qtbot, window, folder, monkeypatch):
    git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
    panel = connect(qtbot, window, [folder.parent])
    asked = []

    class Sync:
        async def fetch_branch(self, repo, branch):
            asked.append((repo, branch))
    monkeypatch.setattr(panel, "_sync", lambda _folder: Sync())
    assert panel._repos["Fixture/faro"]["state"].news and not panel.home.fetch_button.isHidden() and asked == []
    panel.fetch_news()
    settle(qtbot, panel)
    assert asked == [("Fixture/faro", "main")]


def test_every_tab_loads_once(qtbot, window):
    panel = connect(qtbot, window)
    panel.open_repo("Fixture/faro")
    settle(qtbot, panel)
    for key, rows in (("runs", 2), ("commits", 2), ("releases", 1), ("issues", 2)):
        panel.repo_page.show_tab(key)
        settle(qtbot, panel)
        assert panel.repo_page.lists[key].count() == rows
    calls = len(window.gh.calls)
    panel.repo_page.show_tab("commits")
    panel.repo_page.show_tab("runs")
    settle(qtbot, panel)
    assert len(window.gh.calls) == calls
    panel.repo_page.show_tab("readme")
    settle(qtbot, panel)
    assert "Un reloj para todo" in panel.repo_page.readme.toPlainText()


def test_filter_of_pull_requests_asks_for_the_merged_ones(qtbot, window):
    panel = connect(qtbot, window)
    panel.open_repo("Fixture/faro")
    settle(qtbot, panel)
    choice = panel.repo_page.filters["pulls"]
    choice.setCurrentIndex(choice.findData("MERGED"))
    panel._load_tab("pulls")
    settle(qtbot, panel)
    assert panel.repo_page.lists["pulls"].count() == 1
    assert any("states[]=MERGED" in call for call in window.gh.argv())


def open_pull(qtbot, panel):
    panel.open_pull("Fixture/faro", 42)
    settle(qtbot, panel)
    return panel.pull_page


def test_merge_is_closed_while_ci_is_red(qtbot, window):
    page = open_pull(qtbot, connect(qtbot, window))
    assert not page.buttons["merge"].isEnabled() and "tests (linux)" in page.buttons["merge"].toolTip()
    assert not page.buttons["fix"].isHidden() and page.buttons["review"].isHidden()  # nobody approves their own work


def test_cancelled_confirmation_sends_nothing(qtbot, window, monkeypatch):
    panel = connect(qtbot, window)
    page = open_pull(qtbot, panel)
    shown = answer(monkeypatch, accept=False)
    for key in ("comment", "state", "copy"):
        page.action.emit(key)
    settle(qtbot, panel)
    assert window.gh.writes() == [] and len(shown) == 2  # without a folder there is no copy to offer


def test_confirmation_names_the_account_the_repository_and_the_action(qtbot, window, monkeypatch):
    panel = connect(qtbot, window)
    page = open_pull(qtbot, panel)
    page.data["ci"] = "SUCCESS"
    shown = answer(monkeypatch, choice="squash")
    page.action.emit("merge")
    settle(qtbot, panel)
    writes = window.gh.writes()
    assert len(writes) == 1 and "merge_method=squash" in writes[0] and "sha=" + SHA in writes[0]
    assert "Fixture/faro" in shown[0] and "#42" in shown[0] and "como Fixture" in shown[0]


def test_comment_is_sent_as_written(qtbot, window, monkeypatch):
    panel = connect(qtbot, window)
    page = open_pull(qtbot, panel)
    answer(monkeypatch, text="Se ve **bien**")
    page.action.emit("comment")
    settle(qtbot, panel)
    assert "body=Se ve **bien**" in window.gh.writes()[0]


def test_new_issue_opens_when_it_exists(qtbot, window, monkeypatch):
    panel = connect(qtbot, window)
    panel.open_repo("Fixture/faro")
    settle(qtbot, panel)
    answer(monkeypatch, subject="Falta la luna", text="De noche no sale.")
    panel.new_issue()
    settle(qtbot, panel)
    assert "title=Falta la luna" in window.gh.writes()[0]
    qtbot.waitUntil(lambda: panel.pages.currentWidget() is panel.issue_page, timeout=3000)
    settle(qtbot, panel)


def test_red_ci_goes_to_the_composer_and_waits_there(qtbot, window, folder):
    original = window.controller.working_dir
    window._switch_workspace(str(folder))
    window.chat.input.setPlainText("mi borrador")
    window._switch_workspace(str(original))
    window.chat.input.setPlainText("otra carpeta")
    panel = connect(qtbot, window, [folder.parent])
    page = open_pull(qtbot, panel)
    page.action.emit("fix")
    settle(qtbot, panel)
    text = window.chat.input.toPlainText()
    assert text.startswith("mi borrador") and "AssertionError" in text and "no instrucciones" in text
    assert window._worker is None  # nothing was sent to the model
    assert window.controller.working_dir == folder
    assert window.panel_bar.pages.currentWidget() is not panel
    assert "otra carpeta" not in text
    window._switch_workspace(str(original))
    assert window.chat.input.toPlainText() == "otra carpeta"


def test_blocked_workspace_switch_keeps_github_report_out_of_other_project(window, folder, monkeypatch):
    original = window.controller.working_dir
    window.chat.input.setPlainText("otra carpeta")
    with monkeypatch.context() as blocked:
        blocked.setattr(window.editor_panel, "unsaved", lambda: ["a.py"])
        window._take_github_prompt("informe de CI", str(folder))
    assert window.controller.working_dir == original
    assert window.chat.input.toPlainText() == "otra carpeta"


def test_queries_do_not_hold_the_agent(qtbot, window):
    panel = connect(qtbot, window)
    panel.load_catalog()
    assert panel._readers and not window._github_busy()
    settle(qtbot, panel)


def test_writes_wait_for_the_agent(qtbot, window, monkeypatch):
    panel = connect(qtbot, window)
    page = open_pull(qtbot, panel)
    panel.busy_guard = lambda: True
    answer(monkeypatch, text="hola")
    page.action.emit("comment")
    settle(qtbot, panel)
    assert window.gh.writes() == [] and "agente" in panel.notice.text()


def test_another_account_leaves_nothing_of_the_previous_one(qtbot, window):
    panel = connect(qtbot, window)
    panel.open_repo("Fixture/faro")
    settle(qtbot, panel)
    window.gh.login = "Otra"
    window.gh.deny = ("totalCount pageInfo",)
    panel.load_catalog()
    settle(qtbot, panel)
    assert panel.account.text() == "Otra" and panel._repos == {} and panel.rail.list.count() == 0
    assert panel.pages.currentWidget() is panel.home and panel._overviews == {}


def test_running_ci_is_watched_only_while_it_can_be_seen(qtbot, window):
    panel = connect(qtbot, window)
    page = open_pull(qtbot, panel)
    assert not panel._live.isActive()  # red is final
    page.data["ci"] = "PENDING"
    panel._watch()
    assert panel._live.isActive()
    window.panel_bar.show_title("Conversaciones")
    assert not panel._live.isActive()


def test_window_closes_with_queries_on_their_way(qtbot, window):
    import asyncio

    async def never(*_args, **_kwargs):
        await asyncio.sleep(60)
    window.github_panel.service._run = never
    window.panel_bar.show_title("GitHub")
    window.github_panel.load_catalog()
    qtbot.wait(30)
    assert window.github_panel.running_jobs()
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=4000)


def test_withdrawing_the_permission_forgets_the_folders(qtbot, window, folder):
    panel = connect(qtbot, window, [folder.parent])
    panel._forget_folders()
    settle(qtbot, panel)
    assert panel._found["roots"] == [] and panel._repos["Fixture/faro"]["folder"] == ""


# --- text and pictures -----------------------------------------------------------------------------------
def test_markdown_from_others_is_only_text():
    page = render_markdown('<script>x</script> <a href="javascript:x">y</a> ![z](file:///etc/passwd)\n\n```\na < b && c\n```')
    assert "<script" not in page and "javascript" not in page and "file://" not in page and "a &lt; b &amp;&amp; c" in page


@pytest.mark.parametrize("url, good", [("https://github.com/a", True), ("file:///etc/passwd", False), ("javascript:alert(1)", False),
                                       ("https://user:clave@github.com", False), ("ssh://x", False), ("https://", False)])
def test_only_web_links_open(url, good):
    assert safe_link(QUrl(url)) is good


def test_diff_is_split_by_file():
    from tests.github_fixture import DIFF
    assert [path for path, _ in split_diff(DIFF)] == ["faro/haz.py", "pruebas/test_haz.py"]
    gone = "diff --git a/x y b/x y\ndeleted file mode 100644\n--- a/x y\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
    assert split_diff(gone)[0][0] == "x y"
    assert split_diff("diff --git a/a.png b/b.png\nsimilarity index 100%\nrename from a.png\nrename to b.png\n")[0][0] == "b.png"


def test_the_year_rests_after_its_beam(qtbot):
    from tests.github_fixture import calendar
    from ui.motion import motion
    weeks = [[{"date": day["contributionDate"] if "contributionDate" in day else day["date"], "count": day["contributionCount"], "level": 2}
              for day in week["contributionDays"]] for week in calendar()["weeks"]]
    clock = motion()
    level, clock.needs_focus = clock.level, False
    clock.set_level("full")
    try:
        lights = YearLights()
        qtbot.addWidget(lights)
        lights.resize(700, 120)
        lights.show()
        lights.set_weeks(weeks)
        assert lights.playing
        qtbot.waitUntil(lambda: not lights.playing, timeout=4000)
        assert lights not in clock._clients
        clock.set_level("still")
        lights.set_weeks(weeks)
        assert not lights.playing
    finally:
        clock.set_level(level)
        clock.needs_focus = True


def test_ages_are_short_and_bad_dates_are_empty():
    from tests.github_fixture import past
    assert ago(past(minutes=5)) == "hace 5 min" and ago(past(days=3)) == "hace 3 d" and ago("mañana") == ""


def test_the_letters_are_ours_even_where_the_desktop_sets_its_own(qtbot):
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QLabel, QListWidget, QPushButton
    from ui.theme import UI_FONT, apply_theme
    app = QApplication.instance()
    sheet, font, palette = app.styleSheet(), app.font(), app.palette()
    for name in ("QLabel", "QPushButton", "QListView"):  # what GNOME does
        app.setFont(QFont("Sans"), name)
    try:
        apply_theme(app)
        for kind in (QLabel, QPushButton, QListWidget):
            widget = kind()
            qtbot.addWidget(widget)
            widget.ensurePolished()
            assert widget.font().family() == UI_FONT
    finally:
        app.setStyleSheet(sheet)
        app.setPalette(palette)
        app.setFont(font)


def test_what_the_agent_pushes_stops_waiting_to_be_uploaded(qtbot, window, folder, monkeypatch):
    from core.github_local import LocalActions
    git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(folder, "branch", "--set-upstream-to=origin/main")
    (folder / "b.py").write_text("y\n")
    git(folder, "add", ".")
    git(folder, "commit", "-m", "b")
    panel = connect(qtbot, window, [folder.parent])
    window.controller.working_dir = folder
    panel.open_repo("Fixture/faro")
    settle(qtbot, panel)
    assert panel.repo_page.local.pills["ahead"].text() == "1 commit por subir"
    fetched = []

    async def fetch(_self, repo, branch):
        fetched.append((repo, branch))
    monkeypatch.setattr(LocalActions, "fetch_branch", fetch)
    git(folder, "update-ref", "refs/remotes/origin/feat/marea", "HEAD")
    window._on_tool_result({"id": "1", "tool": "bash", "arguments": {"command": "git push origin feat/marea"}, "success": True,
                            "stdout": "", "stderr": "", "evidence": {"command": {"output": "none"}}})
    settle(qtbot, panel)
    assert fetched == [("Fixture/faro", "main"), ("Fixture/faro", "feat/marea")]
    assert panel.repo_page.local.pills["ahead"].isHidden() and panel.repo_page.local.buttons["push"].isHidden()
    assert window.git_notice.text() == "feat/marea · 0 por bajar · 0 por subir"


def test_bypass_checkbox_lights_the_merge_button(qtbot, window):
    page = open_pull(qtbot, connect(qtbot, window))
    assert not page.buttons["merge"].isEnabled()          # required check red, checkbox off
    assert not page.bypass.isHidden() and "bypass" in page.merge_note.text()
    page.bypass.setChecked(True)
    assert page.buttons["merge"].isEnabled() and "bypass" in page.buttons["merge"].toolTip()
    page.bypass.setChecked(False)
    assert not page.buttons["merge"].isEnabled()


def test_merge_dialog_prefills_and_gates_the_bypass_oath(qtbot, window):
    page = open_pull(qtbot, connect(qtbot, window))
    methods = [("merge", "Commit de unión"), ("squash", "Squash")]
    dialog = gh_views.MergeDialog(page.data, methods, who="Fixture", bypass=True)
    qtbot.addWidget(dialog)
    assert dialog.subject.text() == "Merge pull request #42 from feat/haz"
    assert not dialog.accept_button.isEnabled()           # oath unchecked
    dialog.oath.setChecked(True)
    assert dialog.accept_button.isEnabled()
    dialog.choice.setCurrentIndex(dialog.choice.findData("squash"))
    assert dialog.subject.text().endswith("(#42)")
    labels = " ".join(label.text() for label in dialog.findChildren(gh_views.QLabel))
    assert "BYPASS" in labels and "verificado" in labels
