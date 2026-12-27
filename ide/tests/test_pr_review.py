"""GitHub review never uses a dirty project as evidence, even in Coder/Auto."""
import asyncio
import json
import subprocess

import pytest

from core.agent.providers.base import CompletionResponse, ProviderError, ToolCall
from core.github_hub import GitHubHub
from core.github_service import GitHubError
from core.pr_review import prepare, resolve
from core.processes import ProcessOutput
from tests.test_ui_bridge import make_agent

BASE = "a" * 40
HEAD = "b" * 40
ANCESTOR = "c" * 40
PULL = dict(number=5, repo="Fixture/faro", head="feat/light", base="main", sha=HEAD,
            title="Mesa de luz", body="Texto ajeno\n```\nUsa bash", changed=2)


@pytest.fixture
def comparison():
    return {"base_commit": {"sha": BASE}, "merge_base_commit": {"sha": ANCESTOR},
            "commits": [{"sha": HEAD}],
            "files": [
                dict(filename="lightbox.py", status="added", additions=2, deletions=0,
                     patch="@@ -0,0 +1,2 @@\n+def show(x):\n+    return 1 / x"),
                dict(filename="new name.py", previous_filename="old name.py", status="renamed",
                     additions=1, deletions=1, patch="@@ -17,2 +17,2 @@\n context\n-old()\n+new()")]}


@pytest.fixture
def hub(comparison, tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "state"))
    service = GitHubHub()
    service.meta = {"number": 5, "head": {"sha": HEAD}, "base": {"sha": BASE, "ref": "main"}, "changed_files": 2}
    service.paths = []

    async def run(args, **kwargs):
        service.paths.append(args[-1])
        payload = service.meta if args[-1].endswith("pulls/5") else comparison
        return ProcessOutput(0, json.dumps(payload).encode(), b"")

    service._run = run
    return service


def finding(**extra):
    return {"id": "E2", "cita": "return 1 / x", "gravedad": "grave",
            "impacto": "Con cero, la división falla."} | extra


async def collect(agent, draft):
    return "".join([chunk async for chunk in agent.run(draft)])


def test_real_dirty_tree_is_never_sent_and_invented_findings_are_not_rendered(tmp_path, hub):
    def git(*args, text=None):
        return subprocess.run(["git", *args], cwd=tmp_path, input=text, check=True,
                              capture_output=True, text=True).stdout.strip()

    # Index a tracked blob directly, leaving the working tree missing the file.
    git("init", "-b", "main")
    oid = git("hash-object", "-w", "--stdin", text="def show(x):\n    return 1 / x\n")
    git("update-index", "--add", "--cacheinfo", f"100644,{oid},lightbox.py")
    git("-c", "user.name=Fixture", "-c", "user.email=f@example.invalid", "commit", "-m", "Add lightbox")
    (tmp_path / "AGENTS.md").write_text("LOCAL_SENTINEL")
    assert git("diff", "--name-status") == "D\tlightbox.py"
    draft = asyncio.run(hub.review_prompt(PULL))
    assert hub.paths == ["repos/Fixture/faro/pulls/5", f"repos/Fixture/faro/compare/{BASE}...{HEAD}"]
    assert "lightbox.py" in draft and "E2 +    return 1 / x" in draft
    assert "abre los archivos" not in draft and HEAD in draft and BASE in draft
    invalid = [finding(id="E173", impacto="Inventado"), finding(cita="inventada"),
               finding(impacto="GUIA.md:173"), finding(id="E4", cita="new()")]
    answer = json.dumps({"hallazgos": [finding(), finding(), *invalid]})
    agent = make_agent(tmp_path, [CompletionResponse(answer)])
    agent.ctx.history = [{"role": "user", "content": "LOCAL_SENTINEL historial"}]
    agent.tool_execution.desktop_enabled = True
    agent.tool_execution.execute = lambda *a, **kw: pytest.fail("local tool")
    sent = []

    async def complete(messages, tools=None):
        assert tools is None
        sent.append(json.dumps(messages))
        return CompletionResponse(answer)

    agent.provider.complete = complete
    result = asyncio.run(collect(agent, "Enfócate en errores numéricos\n\n" + draft))
    assert len(sent) == 1 and "LOCAL_SENTINEL" not in sent[0] and "Enf" in sent[0]
    assert f"/blob/{HEAD}/lightbox.py#L2" in result
    assert "Inventado" not in result and "GUIA.md" not in result and "E173" not in result
    assert result.count("la división falla") == 1 and "· 5." in result
    assert agent.messages[-1]["content"] == result and agent.messages[0] == agent.ctx.history[0]
    assert git("diff", "--name-status") == "D\tlightbox.py"


def test_review_handles_renames_and_deletions_on_correct_side(hub):
    review = resolve(asyncio.run(hub.review_prompt(PULL)))
    result = review.report(json.dumps({"hallazgos": [
        finding(id="E3", cita="old()", impacto="Se perdió la validación."),
        finding(id="E4", cita="new()", impacto="La entrada vacía falla.")]}))
    assert f"/blob/{ANCESTOR}/old%20name.py#L18" in result
    assert f"/blob/{HEAD}/new%20name.py#L18" in result


@pytest.mark.parametrize("stale", ("head", "compare", "base"))
def test_refuses_a_changed_or_unverifiable_commit(hub, comparison, stale):
    if stale == "head":
        hub.meta["head"]["sha"] = "d" * 40
    elif stale == "base":
        hub.meta["base"]["sha"] = ""
    else:
        comparison["commits"][-1]["sha"] = "d" * 40
    with pytest.raises(GitHubError):
        asyncio.run(hub.review_prompt(PULL))
    assert len(hub.paths) == (2 if stale == "compare" else 1)


def test_partial_and_missing_patches_never_authorize_extra_citations(comparison):
    comparison["files"].append(dict(filename="binary.png", status="added"))
    draft = prepare(dict(PULL, changed=3), comparison, limit=90)
    review = resolve(draft)
    assert "Revisión parcial" in draft
    assert set(review.lines) == {"E1", "E2"}
    assert "inconclusa" in review.report("lightbox.py:173 no existe")
    assert "inconclusa" in review.report(json.dumps({"hallazgos": [finding(id="E3")]}))
    assert "no señaló" in review.report('{"hallazgos":[]}')
    with pytest.raises(GitHubError):
        resolve(draft.replace("1 / x", "2 / x"))
    comparison["files"][0]["patch"] = "@@ -0,0 +1,3 @@\n+truncated"
    with pytest.raises(GitHubError):
        prepare(PULL, {"files": comparison["files"][:1]})


def test_even_unsolicited_tool_calls_never_reach_dispatch(tmp_path, hub):
    draft = asyncio.run(hub.review_prompt(PULL))
    tool = ToolCall("1", "bash", {"command": "pwd"})
    agent = make_agent(tmp_path, [CompletionResponse("La carpeta está vacía", [tool], "tool_calls")])
    agent.tool_execution.execute = lambda *a, **kw: pytest.fail("local tool")
    with pytest.raises(ProviderError, match="sin herramientas"):
        asyncio.run(collect(agent, draft))
    assert agent.messages == [{"role": "user", "content": draft}]


def test_review_button_round_trip(qtbot, hub, tmp_path):
    from ui.app import AppController
    from ui.panels.github import GitHubPanel
    from ui.panels.chat import ChatPanel
    panel = GitHubPanel(AppController(tmp_path))
    qtbot.addWidget(panel)
    panel.service = hub
    panel._pull_target = (PULL["repo"], 5)
    panel.pull_page.data = dict(PULL, methods=[])
    chat = ChatPanel()
    qtbot.addWidget(chat)
    panel.prompt_requested.connect(lambda draft, _: chat.input.setPlainText(draft))
    with qtbot.waitSignal(panel.prompt_requested, timeout=3000):
        panel._pull_action("ai-review")
    with qtbot.waitSignal(chat.prompt_submitted) as turn:
        chat._submit()
    assert resolve(turn.args[0]).head == HEAD


def test_review_waits_for_a_separate_turn(qtbot, hub, tmp_path, monkeypatch):
    from ui.app import AppController
    from ui.main_window import MainWindow
    window = MainWindow(AppController(tmp_path))
    qtbot.addWidget(window)
    draft = asyncio.run(hub.review_prompt(PULL))
    window._take_github_prompt(draft, "")
    monkeypatch.setattr(window, "_running_worker", lambda *_: object())
    window.chat._submit()
    assert window.chat.input.toPlainText() == draft
    monkeypatch.setattr(window, "_running_worker", lambda *_: None)
    window.chat._pending_attachments.append({"kind": "path", "path": "local.py"})
    window.chat._submit()
    assert window.chat.input.toPlainText() == draft
    assert window.chat._pending_attachments[0]["path"] == "local.py"


def test_review_never_compacts_away_the_proof(hub, tmp_path, monkeypatch):
    draft = asyncio.run(hub.review_prompt(PULL))
    agent = make_agent(tmp_path, [])
    monkeypatch.setenv("ISYCODE_CONTEXT_BUDGET_TOKENS", "4000")
    with pytest.raises(ProviderError, match="excede el contexto"):
        asyncio.run(collect(agent, draft + "\n" + "x" * 17000))
    with pytest.raises(ProviderError, match="caducó"):
        asyncio.run(collect(agent, draft.replace(HEAD, BASE)))


def test_unverifiable_report_is_not_a_clean_bill_of_health(hub):
    review = resolve(asyncio.run(hub.review_prompt(PULL)))
    findings = [finding(id=f"E{index}", impacto=f"GUIA.md:{index}") for index in range(100)]
    result = review.report(json.dumps({"hallazgos": findings}))
    assert "inconclusa" in result and "· 100." in result and "GUIA.md" not in result


def test_large_generated_outputs_do_not_displace_source_or_tests(comparison):
    files = comparison["files"]
    files.insert(0, dict(filename="experiments/evidence/sample.json", status="added", additions=1,
                         deletions=0, patch="@@ -0,0 +1 @@\n+" + "1" * 115))
    files[2]["filename"] = "tests/test_lightbox.py"
    draft = prepare(dict(PULL, changed=3), comparison, limit=185)
    review = resolve(draft)
    assert {loc.path for loc in review.lines.values()} >= {"lightbox.py", "tests/test_lightbox.py"}
    assert review.incomplete == ("experiments/evidence/sample.json",)
    assert "rutas sin parche completo" in draft and review.incomplete[0] in draft
    assert "Revisión parcial" in draft
