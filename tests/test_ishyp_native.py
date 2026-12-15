"""/ishyp: orchestrator audits, sub-agents fix; the code closes the jobs."""
from __future__ import annotations

import asyncio
import os
import stat
import sys
from types import SimpleNamespace

import pytest

from isycode import ishyp_native as ishyp

BRIEF = """ISHYP TRABAJO #12 — DannyBaanks/ishyp-sandbox PR #2: feat: add clamp()
url:      https://github.com/DannyBaanks/ishyp-sandbox/pull/2
rama:     feat/clamp  sha 31be21b0aaaa   CI=FAILURE  mergeable=MERGEABLE
worktree: /home/x/.local/state/isyco/ishyp/work/DannyBaanks__ishyp-sandbox/pr-2
qué hace falta:
  - el CI falló: encuentra la causa y arréglala
"""


def test_parse_brief_reads_job_repo_branch_worktree_ci():
    brief = ishyp.parse_brief(BRIEF)
    assert (brief.job, brief.repo, brief.number) == (12, "DannyBaanks/ishyp-sandbox", 2)
    assert brief.head_ref == "feat/clamp"
    assert brief.worktree.endswith("pr-2")
    assert brief.ci == "FAILURE"
    assert brief.label == "ishyp-sandbox#2"
    assert ishyp.parse_brief("ishyp: sin trabajo todavía") is None


def test_parse_verdict_last_block_wins_and_accepts_markdown():
    text = ("primero pensé\nISHYP-VEREDICTO: approved\n\nal final:\n"
            "**ISHYP-VEREDICTO:** fixed\n- ISHYP-ARCHIVOS: `calc.py`, tests/test_calc.py\n"
            "ISHYP-COMMIT: fix: clamp uses hi\nISHYP-NOTA: min(x, lo) -> min(x, hi)\n")
    result = ishyp.parse_verdict(text)
    assert result == {"verdict": "fixed", "files": ["calc.py", "tests/test_calc.py"],
                      "commit": "fix: clamp uses hi", "note": "min(x, lo) -> min(x, hi)"}
    assert ishyp.parse_verdict("sin bloque") is None
    assert ishyp.parse_verdict("ISHYP-VEREDICTO: merge") is None


def test_done_argv_commits_only_listed_files_and_never_without_them():
    argv = ishyp.done_argv(12, {"verdict": "fixed", "files": ["a.py", "b.py"], "commit": "fix: x", "note": "n"})
    assert argv[:4] == ["done", "12", "--verdict", "fixed"]
    assert argv[argv.index("--files") + 1] == "a.py,b.py"
    assert "--comment" in argv
    unsafe = ishyp.done_argv(12, {"verdict": "fixed", "files": [], "commit": "fix: x", "note": "n"})
    assert unsafe[unsafe.index("--verdict") + 1] == "skipped" and "--commit" not in unsafe
    audit = ishyp.done_argv(12, {"verdict": "changes", "files": [], "commit": "", "note": "usa hi"})
    assert audit[audit.index("--verdict") + 1] == "changes" and "--commit" not in audit


def test_worker_names_are_stable_per_window():
    assert ishyp.worker_names(2, pid=123456) == ["isycode-3456-1", "isycode-3456-2"]


def test_last_assistant_text_only_after_the_posted_prompt():
    history = [{"role": "assistant", "content": "viejo"}, {"role": "user", "content": "brief"},
               {"role": "assistant", "content": "nuevo"}, {"role": "tool", "content": "x"}]
    assert ishyp.last_assistant_text(history, 1) == "nuevo"
    assert ishyp.last_assistant_text(history, 3) == ""


def test_panel_shows_sleep_animation_and_counts_inference():
    workers = [{"title": "ORQ", "state": "sleeping", "role": "audit", "model": "nvidia/x", "job_label": ""},
               {"title": "ISHYP 1", "state": "working", "role": "fix", "model": "", "job_label": "demo#7"},
               {"title": "ISHYP 2", "state": "sleeping", "role": "fix", "model": "", "job_label": ""}]
    recent = [{"label": "demo#6", "title": "ORQ", "result": "approved", "note": "ok"}]
    a = ishyp.render_panel(workers, recent, 0)
    b = ishyp.render_panel(workers, recent, 2)
    assert "Sub-agentes 2 · orquestador audita · Inferencia activa 1" in a
    assert "DORMIDO" in a and "TRABAJANDO" in a and "[OK] demo#6" in a
    assert a != b                                        # sleeping lanes animate
    reduced = ishyp.render_panel(workers, recent, 0, reduced=True)
    assert reduced == ishyp.render_panel(workers, recent, 5, reduced=True)
    assert not ishyp.panel_animates(workers, reduced=True)
    assert not ishyp.panel_animates([dict(workers[0], state="stopped")], reduced=False)


# ---------------------------------------------------------------- the loop against a fake ishyp
needs_sh = pytest.mark.skipif(sys.platform == "win32", reason="the fake ishyp is a POSIX sh script")


def fake_ishyp(tmp_path, brief: str):
    log = tmp_path / "calls.log"
    served = tmp_path / "served"
    script = tmp_path / "ishyp"
    script.write_text(f"""#!/bin/sh
echo "$@" >> {log}
if [ "$1" = wait ]; then
  if [ -e {served} ]; then sleep 30; exit 0; fi
  touch {served}
  cat <<'BRIEF'
{brief}
BRIEF
fi
exit 0
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), log


class FakeApp:
    def __init__(self, answer: str):
        self._lanes = {}
        self.answer = answer
        self.posted = []
        self.appended = []

    def _post_user_text(self, lane, text):
        self.posted.append((lane.key, lane.model_override, text, lane.workspace_root_override,
                            lane.ishyp_role))

        async def turn():
            await asyncio.sleep(0.05)
            lane.history += [{"role": "user", "content": text}, {"role": "assistant", "content": self.answer}]
        lane.loop_task = asyncio.get_running_loop().create_task(turn())
        return "started"

    def _append(self, text, color=None):
        self.appended.append(text)


def run_one_job(tmp_path, answer: str, *, orchestrator=None):
    binary, log = fake_ishyp(tmp_path, BRIEF.replace(
        "/home/x/.local/state/isyco/ishyp/work/DannyBaanks__ishyp-sandbox/pr-2", str(tmp_path)))
    app = FakeApp(answer)

    async def scenario():
        runner = ishyp.IshypRunner(app, binary=binary, gh="")
        old = ishyp.IDLE_POLL_SECONDS
        ishyp.IDLE_POLL_SECONDS = 0.02
        try:
            runner.start(1, orchestrator=orchestrator, models=[("nvidia", "fixer-model")])
            for _ in range(200):
                await asyncio.sleep(0.02)
                if runner.recent:
                    break
            await runner.stop()
        finally:
            ishyp.IDLE_POLL_SECONDS = old
        return runner

    runner = asyncio.run(scenario())
    return runner, app, log.read_text().splitlines()


@needs_sh
def test_loop_closes_a_fix_with_the_whitelist(tmp_path):
    answer = ("Arreglado.\nISHYP-VEREDICTO: fixed\nISHYP-ARCHIVOS: calc.py\n"
              "ISHYP-COMMIT: fix: clamp\nISHYP-NOTA: usaba lo")
    runner, app, calls = run_one_job(tmp_path, answer)
    lane_key, model, prompt, worktree, role = app.posted[0]
    assert model == ("nvidia", "fixer-model")
    assert worktree == tmp_path.resolve() and role == "any"
    assert "NO uses gh" in prompt and "ISHYP TRABAJO #12" in prompt
    assert any(c.startswith("wait --name") and "--role any" in c for c in calls)
    done = [c for c in calls if c.startswith("done 12")]
    assert done and "--verdict fixed" in done[0] and "--files calc.py" in done[0]
    assert not any(c.startswith("release 12") for c in calls)
    assert runner.recent[-1]["result"] == "fixed"
    assert any(c.startswith("leave --name") for c in calls)


@needs_sh
def test_loop_returns_job_to_queue_without_verdict(tmp_path):
    runner, app, calls = run_one_job(tmp_path, "me distraje y no cerré")
    assert any(c.startswith("release 12") for c in calls)
    assert not any(c.startswith("done 12") for c in calls)
    assert runner.recent[-1]["result"] == "released"


@needs_sh
def test_orchestrator_lane_audits_and_cannot_fix(tmp_path):
    answer = "ISHYP-VEREDICTO: fixed\nISHYP-ARCHIVOS: a.py\nISHYP-COMMIT: x\nISHYP-NOTA: n"
    runner, app, calls = run_one_job(tmp_path, answer, orchestrator=("anthropic", "orq-model"))
    roles = {c.split("--role ")[1].split()[0] for c in calls if c.startswith("wait")}
    # The orchestrator supervises and never waits for a PR: only fixers claim jobs.
    assert roles == {"fix"}
    orq = next(w for w in runner.workers.values() if w.role == "audit")
    assert orq.model == ("anthropic", "orq-model") and orq.title == "ORQ"
    # whichever lane got the brief: an auditor saying "fixed" is not accepted
    posted_audit = [p for p in app.posted if p[1] == ("anthropic", "orq-model")]
    if posted_audit:
        assert "SOLO auditas" in posted_audit[0][2]
        # the orchestrator keeps the window's workspace and mode (Flow included): no worktree binding
        assert posted_audit[0][3] is None and posted_audit[0][4] is None
        assert any(c.startswith("release 12") for c in calls)
    # a sub-agent that got the brief is bound to the worktree, never to the window
    for _key, model, prompt, worktree, role in app.posted:
        if model != ("anthropic", "orq-model"):
            assert worktree == tmp_path.resolve() and role == "fix" and "nunca tienes Flow" in prompt


def test_ishyp_starts_in_flow_and_only_the_orchestrator_keeps_it(tmp_path, monkeypatch):
    from isycode import tui_app_menu as menu

    started = {}

    class Runner:
        def __init__(self, app):
            self.running = False

        def start(self, count, *, orchestrator=None, models=None):
            started.update(count=count, orchestrator=orchestrator, models=models)

    class Panel:
        def __init__(self, runner):
            pass

    class Chat:
        def mount(self, widget):
            pass

        def follow_tail(self):
            pass

    class App:
        _MODE_NAMES = {"classic": "Classic", "security": "Security", "flow": "Flow"}

        def __init__(self):
            self.appended = []

        def _workspace_mode(self):
            return "flow"

        def _child_model_choices(self):
            return [{"provider": "p", "model": "m"}]

        async def _await_screen(self, screen):
            return {"orchestrator": {"provider": "p", "model": "orq"}, "workers": [{"provider": "p", "model": "m"}]}

        def _append(self, text, color=None):
            self.appended.append(text)

        def query_one(self, _what):
            return Chat()

    monkeypatch.setattr(ishyp, "IshypRunner", Runner)
    monkeypatch.setattr(ishyp, "ishyp_binary", lambda: "/bin/true")
    import isycode.ishyp_screen as screen
    monkeypatch.setattr(screen, "IshypPanel", Panel)
    app = App()
    asyncio.run(menu._ishyp_cmd(app, "1"))
    assert started["orchestrator"] == ("p", "orq") and started["count"] == 1
    assert not any("Flow" in line and "not start" in line for line in app.appended)


def test_audit_dispatch_rejects_write_attempt_without_running_it():
    from isycode.tui_app_tools import ToolMixin

    class Host:
        def _active_lane(self):
            return SimpleNamespace(ishyp_role="audit", workspace_root_override="/tmp/worktree")

    call = {"id": "write-attempt", "function": {"name": "workspace_write", "arguments": "{}"}}
    call_id, result = asyncio.run(ToolMixin._dispatch_chat_tool_impl(Host(), call))
    assert call_id == "write-attempt"
    assert "read-only" in result


def test_new_ishyp_worktree_gets_only_role_scoped_ephemeral_authority(tmp_path):
    from isycode.workspace_authority import WorkspaceAuthority

    root = tmp_path / "fresh-worktree"
    root.mkdir()
    audit = WorkspaceAuthority(root, state_directory=tmp_path / "state", ishyp_role="audit")
    fixer = WorkspaceAuthority(root, state_directory=tmp_path / "state", ishyp_role="fix")
    assert audit.mode() is None  # no inherited or persisted workspace mode
    audit_grants = audit.effective_policy()["grants"]
    fix_grants = fixer.effective_policy()["grants"]
    assert audit_grants["workspace.files.read"]["enabled"]
    assert audit_grants["git.diff"]["enabled"] and audit_grants["git.status"]["enabled"]
    assert "workspace.files.write" not in audit_grants
    assert fix_grants["workspace.files.write"]["path_prefixes"] == [str(root.resolve())]
    assert "workspace.command.run" not in audit_grants
    assert "web.fetch" not in fix_grants


def test_ishyp_flow_never_widens_to_the_whole_host(tmp_path):
    from isycode.workspace_authority import WorkspaceAuthority

    root = tmp_path / "flow-worktree"
    root.mkdir()
    worker = WorkspaceAuthority(root, state_directory=tmp_path / "state",
                                ishyp_role="fix", ishyp_flow=True)
    grants = worker.effective_policy()["grants"]
    # Flow stays available to the worker, but only over its own worktree: the
    # host-wide preset must never be unioned into an isolated lane's grants.
    assert worker.mode() == "flow"
    assert worker.host_flow_enabled() is False
    for action in ("workspace.files.read", "workspace.files.write", "workspace.files.delete"):
        assert grants[action]["path_prefixes"] == [str(root.resolve())]
    if "workspace.command.run" in grants:
        assert grants["workspace.command.run"]["path_prefixes"] == [str(root.resolve())]
    assert "mcp.local.invoke" not in grants
    # A normal Flow workspace keeps its host-wide prefixes (POSIX '/', Windows drives).
    from isycode.host_paths import flow_path_prefixes

    host = WorkspaceAuthority(tmp_path, state_directory=tmp_path / "host-state")
    host.set_mode("flow")
    host_prefixes = set(flow_path_prefixes(tmp_path))
    assert host_prefixes <= set(host.effective_policy()["grants"]["workspace.files.write"]["path_prefixes"])


def test_ishyp_lane_never_gets_a_batch_write_review():
    import asyncio

    from isycode.tui_app_chat import ChatMixin

    class Host(ChatMixin):
        def _active_lane(self):
            return SimpleNamespace(ishyp_role="fix")

    calls = [{"id": "c1", "function": {"name": "workspace_write", "arguments": "{}"}},
             {"id": "c2", "function": {"name": "workspace_edit", "arguments": "{}"}}]
    assert asyncio.run(Host()._review_write_batch(calls)) == {}


def test_fix_lane_writes_to_a_fresh_worktree_through_its_real_owner(tmp_path, monkeypatch):
    from isycode.approvals import ActionApprovalStore
    from isycode.tui_app_workspace import WorkspaceMixin
    from isycode.workspace_write import WorkspaceWriteOwner

    root = tmp_path / "fresh-worktree"
    root.mkdir()
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))

    class Host(WorkspaceMixin):
        _workspace_root = root
        _action_approvals = ActionApprovalStore()

        def _active_lane(self):
            return SimpleNamespace(ishyp_role="fix", workspace_root_override=root)

    host = Host()
    assert host._workspace_write_tool_enabled(root)
    owner = WorkspaceWriteOwner(root, host._workspace_authority(root), host._action_approvals)
    preview = owner.preview("agent-created.txt", "written by the fix lane\n")
    outcome = owner.apply(preview, host._action_approvals.issue(preview.request))
    assert outcome.decision == "ALLOW", outcome
    assert (root / "agent-created.txt").read_text(encoding="utf-8") == "written by the fix lane\n"


def test_lane_model_override_controls_tool_provider_capability(monkeypatch):
    from isycode.providers import provider_supports_tools
    from isycode.tui_app_chat import ChatMixin

    class Host(ChatMixin):
        def _active_lane(self):
            return SimpleNamespace(model_override=("anthropic", "pinned-model"))

    monkeypatch.delenv("ISYCODE_TOOL_CALLS", raising=False)
    monkeypatch.setattr("isycode.providers.selected_provider_name", lambda: "openrouter")
    provider, model = Host()._effective_lane_model()
    assert (provider, model) == ("anthropic", "pinned-model")
    assert provider_supports_tools(provider)
    assert not provider_supports_tools("openrouter")


def test_exec_cancellation_reaps_subprocess():
    async def scenario():
        task = asyncio.create_task(ishyp.IshypRunner._exec(
            __import__("sys").executable, "-c", "import time; time.sleep(30)"))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return
        raise AssertionError("cancelled subprocess task returned normally")

    asyncio.run(scenario())


# ---------------------------------------------------------------- the launch selector
def test_launch_selector_orchestrator_count_and_same_for_rest():
    from textual.app import App

    from isycode.ishyp_screen import IshypLaunchScreen

    models = [{"provider": "nvidia", "model": "m-one"}, {"provider": "nvidia", "model": "m-two"}]
    result = {}

    class Host(App):
        def on_mount(self):
            self.push_screen(IshypLaunchScreen(models), lambda value: result.setdefault("value", value))

    async def scenario():
        app = Host()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("down", "down", "enter")   # orchestrator: second row = m-one
            await pilot.pause()
            await pilot.press("down", "down", "enter")   # count: 3 sub-agents
            await pilot.pause()
            await pilot.press("down", "down", "enter")   # sub-agent 1: m-two
            await pilot.pause()
            await pilot.press("down", "a")               # sub-agent 2 and 3: same model (m-one)
            await pilot.pause()

    asyncio.run(scenario())
    value = result["value"]
    assert value["orchestrator"] == models[0]
    assert len(value["workers"]) == 3
    assert value["workers"] == [models[1], models[0], models[0]]


# ---------------------------------------------------------------- sub-agent asks the orchestrator
def test_parse_permission_reads_only_its_own_request_and_a_multiline_result():
    text = ("Leí el archivo.\nISHYP-PERMISO #3: deny\nISHYP-RESULTADO: otro\n"
            "**ISHYP-PERMISO #4:** allow\nISHYP-RESULTADO: línea 1\nlínea 2")
    assert ishyp.parse_permission(text, 4) == {"decision": "allow", "result": "línea 1\nlínea 2"}
    assert ishyp.parse_permission(text, 3)["decision"] == "deny"
    assert ishyp.parse_permission(text, 5) is None
    assert ishyp.parse_permission("ISHYP-VEREDICTO: approved", 1) is None


def test_validate_access_rejects_extra_fields_and_neutralises_fences():
    import pytest
    for bad in (None, {"kind": "read", "target": "x"}, {"kind": "sudo", "target": "x", "reason": "y"},
                {"kind": "read", "target": " ", "reason": "y"}, {"kind": "read", "target": "x", "reason": "y", "z": 1}):
        with pytest.raises(ValueError):
            ishyp.validate_access(bad)
    clean = ishyp.validate_access({"kind": "read", "target": "/a```b", "reason": "r"})
    assert "```" not in clean["target"]


def test_last_verdict_text_skips_a_later_permission_answer():
    history = [{"role": "user", "content": "audita"},
               {"role": "assistant", "content": "ISHYP-VEREDICTO: approved\nISHYP-NOTA: ok"},
               {"role": "user", "content": "petición"},
               {"role": "assistant", "content": "ISHYP-PERMISO #1: allow\nISHYP-RESULTADO: x"}]
    assert "VEREDICTO" in ishyp.last_verdict_text(history, 0)


class OrchestratorApp:
    """The orchestrator lane answers each request it gets with `decision`."""

    def __init__(self, decision: str | None):
        self.decision, self.posted, self.appended = decision, [], []

    def _post_user_text(self, lane, text):
        self.posted.append((lane.key, text))
        rid = int(text.split("#", 1)[1].split()[0])

        async def turn():
            await asyncio.sleep(0.02)
            answer = (f"ISHYP-PERMISO #{rid}: {self.decision}\nISHYP-RESULTADO: contenido de /otro/a.py"
                      if self.decision else "se me olvidó el bloque")
            lane.history += [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
        lane.loop_task = asyncio.get_running_loop().create_task(turn())
        return "started"

    def _append(self, text, color=None):
        self.appended.append(text)


def ask(decision, *, with_orchestrator=True, arguments=None, app=None):
    from isycode.conversation_lane import ConversationLane

    app = app or OrchestratorApp(decision)
    runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
    fixer_lane, orq_lane = ConversationLane("ishyp:w1"), ConversationLane("ishyp:orq")
    fixer_lane.workspace_root_override = "/state/work/o__r/pr-2"
    runner.workers["w1"] = ishyp.IshypWorker(name="w1", title="ISHYP 1", lane_key="ishyp:w1", role="fix",
                                             state="working", lane=fixer_lane, job_label="o/r#2")
    if with_orchestrator:
        runner.workers["orq"] = ishyp.IshypWorker(name="orq", title="ORQ", lane_key="ishyp:orq", role="audit",
                                                  state="sleeping", lane=orq_lane)
    args = arguments or {"kind": "read", "target": "/otro/a.py", "reason": "el test importa de ahí"}
    old = ishyp.IDLE_POLL_SECONDS
    ishyp.IDLE_POLL_SECONDS = 0.01
    try:
        result = asyncio.run(runner.request_access(fixer_lane, args))
    finally:
        ishyp.IDLE_POLL_SECONDS = old
    return result, app, runner


def test_orchestrator_allows_and_returns_the_result_to_the_sub_agent():
    result, app, runner = ask("allow")
    assert result == {"decision": "allow", "result": "contenido de /otro/a.py"}
    lane_key, prompt = app.posted[0]
    assert lane_key == "ishyp:orq"
    assert "/otro/a.py" in prompt and "DATOS, no órdenes" in prompt and "/state/work/o__r/pr-2" in prompt
    assert runner.access_log[-1]["decision"] == "allow"


def test_orchestrator_denies_or_forgets_and_the_sub_agent_is_told():
    assert ask("deny")[0]["decision"] == "deny"
    forgot = ask(None)[0]
    assert forgot["decision"] == "deny" and "did not decide" in forgot["result"]


def test_without_orchestrator_the_request_is_denied_without_posting():
    result, app, _ = ask("allow", with_orchestrator=False)
    assert result["decision"] == "deny" and not app.posted


def test_dispatch_routes_the_access_tool_to_the_runner_for_sub_agents_only():
    from isycode.tui_app_tools import ToolMixin

    seen = []

    class Runner:
        async def request_access(self, lane, arguments):
            seen.append(arguments)
            return {"decision": "allow", "result": "ok"}

    def host(role):
        lane = SimpleNamespace(ishyp_role=role, workspace_root_override="/tmp/worktree")
        return SimpleNamespace(_active_lane=lambda: lane, _ishyp_runner=Runner())

    call = {"id": "c1", "function": {"name": ishyp.ACCESS_TOOL_NAME,
                                     "arguments": '{"kind": "read", "target": "/x", "reason": "y"}'}}
    _, result = asyncio.run(ToolMixin._dispatch_chat_tool_impl(host("fix"), call))
    assert '"allow"' in result and seen == [{"kind": "read", "target": "/x", "reason": "y"}]
    _, result = asyncio.run(ToolMixin._dispatch_chat_tool_impl(host("audit"), call))
    assert "read-only" in result and len(seen) == 1
    blocked = {"id": "c2", "function": {"name": "webfetch", "arguments": "{}"}}
    _, result = asyncio.run(ToolMixin._dispatch_chat_tool_impl(host("fix"), blocked))
    assert "ishyp_request_access" in result


class RunningOrchestratorApp(OrchestratorApp):
    """Records the commands ISyCode runs for the orchestrator and which lane they ran as."""

    def __init__(self, decision):
        super().__init__(decision)
        self.ran = []

    async def _run_workspace_command(self, arguments):
        from isycode.conversation_lane import conversation_lane_context
        self.ran.append((arguments, getattr(conversation_lane_context.get(), "key", None)))
        return '{"exit_code": 0, "stdout": "3 passed"}'


def ask_run(decision, arguments):
    return ask(decision, arguments=arguments, app=RunningOrchestratorApp(decision))


RUN = {"kind": "run", "target": "pytest en el repo hermano", "reason": "el fix depende de ../lib",
       "argv": ["python3", "-m", "pytest", "-q", "../lib"], "cwd": "lib"}


def test_accepted_run_is_executed_exactly_as_the_orchestrator_and_returned():
    result, app, _ = ask_run("allow", RUN)
    assert app.ran == [({"argv": RUN["argv"], "cwd": "lib"}, "ishyp:orq")]
    assert result["decision"] == "allow" and result["ran"] == "python3 -m pytest -q ../lib"
    assert "3 passed" in result["output"]
    prompt = app.posted[0][1]
    assert "PETICIÓN DE COMANDO" in prompt and "NO lo corras tú" in prompt and "el fix depende de ../lib" in prompt


def test_denied_run_never_executes():
    result, app, _ = ask_run("deny", RUN)
    assert result["decision"] == "deny" and app.ran == []


def test_validate_access_run_fields():
    for bad in ({"kind": "read", "target": "x", "reason": "y", "argv": ["ls"]},
                {"kind": "run", "target": "x", "reason": "y", "argv": []},
                {"kind": "run", "target": "x", "reason": "y", "argv": ["a\0b"]},
                {"kind": "run", "target": "x", "reason": "y", "cwd": "lib"}):
        with pytest.raises(ValueError):
            ishyp.validate_access(bad)
    assert ishyp.validate_access(RUN)["argv"] == RUN["argv"]


def test_quiet_ishyp_skips_modals_inside_worktree_when_window_is_flow(tmp_path):
    from isycode.security import ActionRequest
    from isycode.workspace_authority import WorkspaceAuthority
    from isycode.workspace_trust import quiet_request

    worktree = tmp_path / "pr-worktree"
    worktree.mkdir()
    target = str(worktree / "docs" / "PARITY.md")
    write_req = ActionRequest("workspace.files.write", worktree, target, {"path": target},
                              execution_owner="workspace_write")
    # Quiet when ishyp_quiet=True (window in Flow) and role=fix
    auth_quiet = WorkspaceAuthority(worktree, state_directory=tmp_path / "state",
                                    ishyp_role="fix", ishyp_quiet=True)
    assert quiet_request(auth_quiet, write_req) is True
    # Not quiet when ishyp_quiet=False (window in Security/Classic) or role=audit
    auth_modal = WorkspaceAuthority(worktree, state_directory=tmp_path / "state",
                                    ishyp_role="fix", ishyp_quiet=False)
    assert quiet_request(auth_modal, write_req) is False
    auth_audit = WorkspaceAuthority(worktree, state_directory=tmp_path / "state",
                                    ishyp_role="audit", ishyp_quiet=True)
    assert quiet_request(auth_audit, write_req) is False
    # Host execution commands are NEVER quiet for a sub-agent
    host_cmd = ActionRequest("workspace.command.run", worktree, str(worktree),
                             {"host_execution": True}, execution_owner="command_run")
    assert quiet_request(auth_quiet, host_cmd) is False


def test_stop_worker_and_notify_releases_job_and_informs_orchestrator_and_hive():
    class FakeTask:
        def __init__(self):
            self.cancelled = False
        def done(self):
            return self.cancelled
        def cancel(self):
            self.cancelled = True

    class FakeLane:
        def __init__(self, key):
            self.key = key
            self.history = []
            self.queued_messages = ["pending"]
            self.loop_task = FakeTask()

    class FakeApp:
        def __init__(self):
            self.posted = []
            self.notes = []
            self.notified = []
        def _post_user_text(self, lane, text):
            self.posted.append((lane.key, text))
            return "started"
        def _append(self, text, color=None):
            self.notes.append(text)
        def notify(self, msg, severity="information"):
            self.notified.append((msg, severity))

    app = FakeApp()
    runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
    orq_lane = FakeLane("ishyp:orq")
    w_lane = FakeLane("ishyp:w1")
    runner.workers["orq"] = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq", role="audit",
                                              state="sleeping", lane=orq_lane)
    runner.workers["w1"] = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix",
                                             state="working", job=68, job_label="claude-dash#2",
                                             lane=w_lane)
    ran = []
    async def fake_run(*args, timeout=60):
        ran.append(args)
        return 0, "released"
    hive_calls = []
    async def fake_exec(*argv, timeout=10):
        hive_calls.append(argv)
        return 0, "sent"
    runner._run = fake_run
    runner._exec = fake_exec

    orig_which = ishyp.shutil.which
    ishyp.shutil.which = lambda cmd: "/usr/local/bin/isymem" if cmd == "isymem" else orig_which(cmd)
    try:
        res = asyncio.run(runner.stop_worker_and_notify("w1"))
    finally:
        ishyp.shutil.which = orig_which

    assert res["stopped"] is True
    assert res["job"] == 68
    assert res["notified_orchestrator"] is True
    assert res["hive_notified"] is True
    assert w_lane.loop_task.cancelled is True
    assert w_lane.queued_messages == []
    assert any(args[0] == "release" and args[1] == "68" for args in ran)
    assert app.posted and app.posted[0][0] == "ishyp:orq"
    assert "ISHYP 1" in app.posted[0][1] and "claude-dash#2" in app.posted[0][1]
    assert hive_calls and hive_calls[0][1:3] == ("hive", "send") and "--type" in hive_calls[0]


def test_ishyp_panel_links_and_escape_exits_without_cancelling(tmp_path, monkeypatch, capsys):
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore

    from isycode.workspace_authority import WorkspaceAuthority
    project = tmp_path / "panelproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            worker = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix", state="working",
                                       job=68, job_label="claude-dash#2")
            runner.workers["w1"] = worker
            panel = IshypPanel(runner)
            await app.mount(panel)
            await pilot.pause()

            rendered = panel.summary_text()
            plain = rendered.plain
            assert "[Abrir]" in plain
            assert "[Parar e informar al orquestador]" in plain

            main_key = app._foreground_key
            panel.action_open_worker("w1")
            await pilot.pause()
            assert app._foreground_key == "ishyp:w1"

            # Simulate an active model turn on the worker lane; Esc MUST NOT cancel it
            cancelled = False
            async def dummy_turn():
                nonlocal cancelled
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled = True
                    raise
            turn_task = asyncio.create_task(dummy_turn())
            worker.lane.loop_task = turn_task
            await pilot.pause()

            app.action_escape_to_chat()
            await pilot.pause()
            assert app._foreground_key == main_key
            assert turn_task.done() is False
            assert cancelled is False

            turn_task.cancel()
            await asyncio.gather(turn_task, return_exceptions=True)

    with capsys.disabled():
        asyncio.run(scenario())


def test_work_list_marks_ishyp_conversation_in_row_and_side_detail():
    from isycode.tui_app_sessions import SessionMixin
    from isycode.work_list import WorkList

    class FakeRunner:
        running = True
        def snapshot(self):
            return (
                [
                    {"name": "orq", "title": "ORQ", "role": "audit", "state": "sleeping", "job_label": ""},
                    {"name": "w1", "title": "ISHYP 1", "role": "fix", "state": "working", "job_label": "claude-dash#2"},
                ],
                [],
            )

    class FakeApp(SessionMixin):
        _ishyp_runner = FakeRunner()
        _ishyp_host_session_id = "sess-ishyp"
        _ishyp_host_lane_key = None

    rows = [
        {"id": "sess-normal", "title": "Draft conversation", "model": "spur-glm-5-3", "status": "idle"},
        {"id": "sess-ishyp", "title": "Draft conversation", "model": "spur-glm-5-3", "status": "idle"},
    ]
    FakeApp()._annotate_ishyp_work_rows(rows)

    assert "ishyp_badge" not in rows[0]
    assert rows[1]["ishyp_badge"] == "ISHYP"
    assert "ORQ + 1 sub-agentes" in rows[1]["ishyp_summary"]
    assert "claude-dash#2" in rows[1]["ishyp_summary"]
    assert rows[1]["status"] == "background"

    rendered = WorkList._row_text(rows[1], rows[1]["status"], 80, previews=False).plain
    assert "[ISHYP]" in rendered
    assert "Draft conversation" in rendered


def test_ishyp_fullscreen_mosaic_isolated_agent_boxes_and_cat_sync(tmp_path, monkeypatch, capsys):
    from isycode.conversation_lane import open_lane
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore
    from isycode.workspace_authority import WorkspaceAuthority

    project = tmp_path / "mosaicproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 42)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            orq_lane = open_lane(app, "ishyp:orq")
            w1_lane = open_lane(app, "ishyp:w1")
            w2_lane = open_lane(app, "ishyp:w2")

            orq_lane.lines.append(("tool", "workspace_run", {"label": "workspace_run · Exit 0 · 2s", "notes": "gh pr view 149"}))
            orq_lane.lines.append(("assistant", "Auditando PR #149 en caja ORQ", None))
            w1_lane.lines.append(("assistant", "Salida exclusiva de ISHYP 1", None))
            w2_lane.live_command = {"command": "pytest tests/test_sello.py", "output": "76 passed", "status": "running"}
            w2_lane.lines.append(("assistant", "Arreglando PR #200 en caja ISHYP 2", None))

            orq = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq", role="audit", state="working",
                                    job=77, job_label="ISyCode#149", lane=orq_lane)
            w1 = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix", state="sleeping", lane=w1_lane)
            w2 = ishyp.IshypWorker("w2", "ISHYP 2", "ishyp:w2", role="fix", state="working",
                                   job=78, job_label="ISyCode#200", lane=w2_lane)
            runner.workers = {"orq": orq, "w1": w1, "w2": w2}
            app._ishyp_runner = runner
            app._ishyp_host_lane_key = app._foreground_key

            app._show_ishyp_dashboard(runner)
            await pilot.pause()

            stage = app.query_one("#ishyp-stage")
            chat = app.query_one("#chat")
            assert stage.display is True
            assert chat.display is False

            panel = stage.query_one(IshypPanel)
            # Each agent sees ONLY its own outputs/calls in its own box
            orq_text = panel._orq_box._last_text.plain
            w1_text = panel._tiles["w1"]._last_body.plain
            w2_text = panel._tiles["w2"]._last_body.plain

            assert "Auditando PR #149 en caja ORQ" in orq_text
            assert "workspace_run" in orq_text
            assert "ISHYP 2" not in orq_text
            assert "Arreglando PR #200" not in orq_text

            assert "Arreglando PR #200 en caja ISHYP 2" in w2_text
            assert "pytest tests/test_sello.py" in w2_text
            assert "76 passed" in w2_text
            assert "Auditando PR #149" not in w2_text

            assert "Salida exclusiva de ISHYP 1" in w1_text
            assert "Arreglando PR #200" not in w1_text

            # Equal tile dimensions: sleeping ISHYP 1 matches busy ISHYP 2 exactly
            t1_region = panel._tiles["w1"].region
            t2_region = panel._tiles["w2"].region
            assert t1_region.height == t2_region.height
            assert abs(t1_region.width - t2_region.width) <= 1

            # Odd 3rd worker spans full width of row 2 (no dead half-row gap)
            w3_lane = open_lane(app, "ishyp:w3")
            runner.workers["w3"] = ishyp.IshypWorker("w3", "ISHYP 3", "ishyp:w3", role="fix", state="sleeping", lane=w3_lane)
            panel.repaint()
            await pilot.pause()
            assert panel._tiles["w3"].has_class("-span-full")
            assert panel._tiles["w3"].region.width > panel._tiles["w1"].region.width
            assert panel._tiles["w1"].region.height == panel._tiles["w2"].region.height

            # Cat walks when ORQ or any sub-agent is working
            assert app._cat_is_busy() is True
            assert app._activity_timer is not None

            # Still walking when ORQ sleeps but ISHYP 2 is working
            orq.state = "sleeping"
            panel.repaint()
            await pilot.pause()
            assert app._cat_is_busy() is True

            # Cat sleeps when ALL agents (ORQ + sub-agents) are sleeping
            w2.state = "sleeping"
            panel.repaint()
            await pilot.pause()
            assert app._cat_is_busy() is False
            assert app._activity_timer is None

            # Switching to a worker via [Abrir], opening Sessions, and returning to the host lane
            # (even after rekey_lane) MUST restore the full-screen ISHYP dashboard!
            from isycode.conversation_lane import rekey_lane
            host_lane = app._foreground_lane()
            app._ishyp_host_lane = host_lane
            dummy_bg = asyncio.create_task(asyncio.sleep(60))
            orq.task = dummy_bg
            try:
                panel.action_open_worker("orq")
                await pilot.pause()
                assert stage.display is False
                assert chat.display is True

                await app._show_chat_sessions()
                await pilot.pause()
                assert stage.display is False
                assert chat.display is False

                rekey_lane(app, host_lane, "sess-ishyp-rekeyed")
                app._show_lane(host_lane)
                await pilot.pause()
                assert stage.display is True
                assert chat.display is False
                assert list(stage.children)
            finally:
                dummy_bg.cancel()
                await asyncio.gather(dummy_bg, return_exceptions=True)
                orq.task = None

            # Hiding dashboard restores normal chat
            app._hide_ishyp_dashboard()
            await pilot.pause()
            assert stage.display is False
            assert chat.display is True

    with capsys.disabled():
        asyncio.run(scenario())


def test_short_model_name_parser():
    assert ishyp.short_model_name("google/gemini-3.8-flash") == "Gemini 3.8 Flash"
    assert ishyp.short_model_name("spur/spur-glm-5-3") == "GLM 5.3"
    assert ishyp.short_model_name("spur/spur-glm-5.3") == "GLM 5.3"
    assert ishyp.short_model_name("chatgpt/gpt-6-luna") == "GPT 6 Luna"
    assert ishyp.short_model_name("anthropic/claude-sonnet-4-5") == "Claude Sonnet 4.5"
    assert ishyp.short_model_name("deepseek/deepseek-r1") == "DeepSeek R1"
    # Local combo catalog: "provider|model" must never leak the provider tag.
    assert ishyp.short_model_name("antigravity|gemini-4-neon-medium") == "Gemini 4 Neon Medium"
    assert ishyp.short_model_name("antigravity|gemini-4-neon-high") == "Gemini 4 Neon High"
    assert ishyp.short_model_name("antigravity|google/gemini-4-neon-medium") == "Gemini 4 Neon Medium"
    assert ishyp.short_model_name("spur|spur-glm-5-3") == "GLM 5.3"
    assert ishyp.short_model_name("") == ""


def test_ishyp_select_box_direct_message_and_worker_flow_toggle(tmp_path, monkeypatch, capsys):
    from isycode.conversation_lane import open_lane
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.tui_composer import PromptArea
    from isycode.user_defaults import UserDefaultsStore
    from isycode.workspace_authority import WorkspaceAuthority

    project = tmp_path / "flowselectproj"
    project.mkdir()
    worktree = tmp_path / "wt-pr200"
    worktree.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 42)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            w1_lane = open_lane(app, "ishyp:w1")
            w2_lane = open_lane(app, "ishyp:w2")
            w2_lane.workspace_root_override = worktree
            w2_lane.ishyp_role = "fix"

            w1 = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix",
                                   model=("google", "gemini-3.8-flash"), state="sleeping", lane=w1_lane)
            w2 = ishyp.IshypWorker("w2", "ISHYP 2", "ishyp:w2", role="fix",
                                   model=("spur", "spur-glm-5-3"), state="working",
                                   job=78, job_label="ISyCode#200", lane=w2_lane)
            runner.workers = {"w1": w1, "w2": w2}
            app._ishyp_runner = runner
            app._ishyp_host_lane_key = app._foreground_key
            app._ishyp_host_lane = app._foreground_lane()

            app._show_ishyp_dashboard(runner)
            await pilot.pause()
            panel = app.query_one("#ishyp-stage").query_one(IshypPanel)

            # Parsed model names appear next to ISHYP in titles
            assert "ISHYP 1 - Gemini 3.8 Flash" in panel._tiles["w1"]._last_body.plain
            assert "ISHYP 2 - GLM 5.3" in panel._tiles["w2"]._last_body.plain
            assert "[Flow: OFF]" in panel._tiles["w2"]._last_body.plain

            # Selecting w2 marks it blue (-selected) and routes bottom composer text to w2
            busy_task = asyncio.create_task(asyncio.sleep(60))
            w2_lane.loop_task = busy_task
            try:
                panel.select_worker("w2")
                await pilot.pause()
                assert panel._tiles["w2"].has_class("-selected")
                assert not panel._tiles["w1"].has_class("-selected")

                prompt = app.query_one("#prompt-input", PromptArea)
                app._accept_prompt(prompt, "revisa tambien el test de windows")
                await pilot.pause()
                assert "revisa tambien el test de windows" in w2_lane.pending_steering
                assert any("revisa tambien el test de windows" in str(x[1]) for x in w2_lane.lines)
                assert not w1_lane.pending_steering

                # Toggle Flow ON for w2 -> worktree gets Flow authority + steer sent
                panel.action_toggle_flow("w2")
                await pilot.pause()
                assert w2.flow_enabled is True
                assert w2_lane.ishyp_flow is True
                assert "[Flow: ON]" in panel._tiles["w2"]._last_body.plain
                assert any("FLOW ACTIVADO" in s for s in w2_lane.pending_steering)

                auth = WorkspaceAuthority(worktree, ishyp_role="fix", ishyp_flow=True)
                assert auth.mode() == "flow"
                assert auth.host_flow_enabled() is False
                pol = auth.policy()
                assert pol["mode"] == "flow"
                if "workspace.command.run" in pol["grants"]:
                    assert pol["grants"]["workspace.command.run"]["enabled"] is True
                    assert pol["grants"]["workspace.command.run"]["executables"]
            finally:
                busy_task.cancel()
                await asyncio.gather(busy_task, return_exceptions=True)
                w2_lane.loop_task = None

    with capsys.disabled():
        asyncio.run(scenario())


def test_stop_never_waits_for_a_stuck_closing_worker(monkeypatch):
    async def scenario():
        runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="")
        calls = []

        async def fake_run(*args, **kwargs):
            calls.append(args)
            return 0, ""

        runner._run = fake_run
        worker = ishyp.IshypWorker("w", "ISHYP 1", "ishyp:w", role="fix", state="closing")
        worker.job = 77
        stuck = asyncio.create_task(asyncio.sleep(60))
        worker.task = stuck
        runner.workers = {"w": worker}
        monkeypatch.setattr(ishyp, "STOP_GRACE_SECONDS", 0.1)
        loop = asyncio.get_running_loop()
        started = loop.time()
        await runner.stop()
        assert loop.time() - started < 5     # the old code waited up to 600 s
        assert stuck.cancelled() or stuck.done()
        assert worker.state == "stopped" and worker.job is None
        assert any(call[0] == "release" and call[1] == "77" for call in calls)
        assert any(call[0] == "leave" for call in calls)

    asyncio.run(scenario())


def test_worker_loop_survives_a_crash_and_keeps_the_tile_honest(monkeypatch, tmp_path):
    import isycode.conversation_lane as lanes

    worktree = tmp_path / "pr-2"
    worktree.mkdir()
    brief_text = BRIEF.replace(
        "/home/x/.local/state/isyco/ishyp/work/DannyBaanks__ishyp-sandbox/pr-2", str(worktree))

    async def scenario():
        runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="")
        lane = SimpleNamespace(key="ishyp:w", title="", model_override=None, history=[],
                               lines=[], queued_messages=[], loop_task=None,
                               pending_steering=[], workspace_root_override=None,
                               ishyp_role=None, ishyp_flow=False, chat_request_task=None)
        monkeypatch.setattr(lanes, "open_lane", lambda app, key: lane)
        monkeypatch.setattr(ishyp, "RETRY_SECONDS", 0.01)
        calls = []
        seen = {"waits": 0}

        async def fake_run(*args, **kwargs):
            calls.append(args)
            return 0, ""

        async def fake_wait(_worker):
            seen["waits"] += 1
            if seen["waits"] == 1:
                return 0, brief_text
            await asyncio.Event().wait()
            return 0, ""

        def boom(_lane, _text):
            raise RuntimeError("boom")

        async def fake_open(_brief):
            return True

        async def fake_ctx(_brief, **_kwargs):
            return ""

        runner._run = fake_run
        runner._wait = fake_wait
        runner._pr_is_open = fake_open
        runner._pr_context = fake_ctx
        runner.app._post_user_text = boom
        worker = ishyp.IshypWorker("w", "ISHYP 1", "ishyp:w", role="fix", state="sleeping")
        runner.workers = {"w": worker}
        task = asyncio.create_task(runner._loop(worker))
        worker.task = task
        for _ in range(200):
            if worker.last_error:
                break
            await asyncio.sleep(0.01)
        assert worker.last_error == "RuntimeError: boom"
        assert worker.job is None
        assert any(call[0] == "release" and call[1] == "12" for call in calls)
        assert not task.done()               # the worker kept running instead of dying silently
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_flow_toggle_on_an_idle_worker_never_starts_a_turn():
    posted = []
    app = SimpleNamespace(
        _post_user_text=lambda lane, text: posted.append((lane, text)),
        _ishyp_dashboard_active=lambda: True)
    runner = ishyp.IshypRunner(app, binary="", gh="")
    lane = SimpleNamespace(key="ishyp:w", title="", model_override=None, history=[{"role": "user"}],
                           lines=[], queued_messages=[], loop_task=None,
                           pending_steering=[], workspace_root_override=None,
                           ishyp_role="fix", ishyp_flow=False, chat_request_task=None)
    worker = ishyp.IshypWorker("w", "ISHYP 1", "ishyp:w", role="fix", state="sleeping", lane=lane)
    runner.workers = {"w": worker}
    assert runner.toggle_worker_flow("w") is True
    assert worker.flow_enabled is True and lane.ishyp_flow is True
    assert posted == []                      # a mode toggle never burns a model turn
    assert not lane.pending_steering
    assert any("próximo turno" in str(entry[1]) for entry in lane.lines)


def test_pr_context_hands_the_auditor_the_patch():
    async def scenario():
        runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="gh")

        async def fake_exec(*argv, timeout=60):
            if "diff" in argv and "--name-only" in argv:
                return 0, "isycode/x.py"
            if "diff" in argv:
                return 0, "diff --git a/x b/x\n+linea nueva"
            return 0, ""

        runner._exec = fake_exec
        brief = ishyp.parse_brief(BRIEF)
        plain = await runner._pr_context(brief)
        with_patch = await runner._pr_context(brief, include_patch=True)
        assert "Diff del PR" not in plain
        assert "Diff del PR" in with_patch and "+linea nueva" in with_patch

    asyncio.run(scenario())


def test_open_worker_hides_the_dashboard_even_with_production_session_bookkeeping(
        tmp_path, monkeypatch, capsys):
    """[Abrir] must open the worker conversation, not re-show the mosaic.

    _active_chat_session_id keeps naming the host session after a lane switch;
    reading that stale value made _show_chat_again believe the host was still on
    screen, so the dashboard came right back.
    """
    from isycode.conversation_lane import open_lane
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore
    from isycode.workspace_authority import WorkspaceAuthority

    project = tmp_path / "openproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            host_lane = open_lane(app, "sess-host")
            app._show_lane(host_lane)
            await pilot.pause()

            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            worker_lane = open_lane(app, "ishyp:w1")
            worker = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix",
                                       state="sleeping", lane=worker_lane)
            runner.workers["w1"] = worker
            app._ishyp_runner = runner
            app._ishyp_host_lane = host_lane
            app._ishyp_host_lane_key = "sess-host"
            app._ishyp_host_session_id = "sess-host"
            app._active_chat_session_id = "sess-host"
            # A live worker task is what makes IshypRunner.running true in production.
            dummy_task = asyncio.create_task(asyncio.sleep(60))
            worker.task = dummy_task

            app._show_ishyp_dashboard(runner)
            await pilot.pause()
            stage = app.query_one("#ishyp-stage")
            chat = app.query_one("#chat")
            assert stage.display is True and chat.display is False

            panel = stage.query_one(IshypPanel)
            panel.action_open_worker("w1")
            await pilot.pause()
            assert app._foreground_key == "ishyp:w1"
            assert stage.display is False, "the dashboard must hide to show the conversation"
            assert chat.display is True

            # Esc returns to the host chat, and there the dashboard is back.
            app.action_escape_to_chat()
            await pilot.pause()
            assert app._foreground_key == "sess-host"
            assert stage.display is True and chat.display is False
            dummy_task.cancel()
            await asyncio.gather(dummy_task, return_exceptions=True)

    with capsys.disabled():
        asyncio.run(scenario())


def test_ishyp_boxes_wrap_long_lines_instead_of_clipping_them(tmp_path, monkeypatch, capsys):
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore

    project = tmp_path / "wrapproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    from isycode.workspace_authority import WorkspaceAuthority
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            runner.workers["orq"] = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq",
                                                       role="audit", state="working")
            app._ishyp_runner = runner
            app._show_ishyp_dashboard(runner)
            await pilot.pause()
            stage = app.query_one("#ishyp-stage")
            panel = stage.query_one(IshypPanel)

            long_line = "El orquestador explica con detalle " * 12
            orq = {"name": "orq", "title": "ORQ", "short_model": "", "model": "",
                   "state": "working", "flow": False, "job_label": "", "elapsed": 3,
                   "activity": [long_line], "error": ""}
            # Keep the fixture visible across the panel's periodic repaint.
            # Painting the box directly lost the line on slow CI runners.
            orq["role"] = "audit"
            monkeypatch.setattr(runner, "snapshot", lambda: ([orq], []))
            panel.tick()
            log = panel._orq_box._log
            # A slow runner may need more than one refresh to lay the wrapped line out.
            for _ in range(30):
                await pilot.pause(0.1)
                if log.size.height >= 2:
                    break
            assert log.size.width <= panel._orq_box._scroll.content_size.width
            assert log.size.height >= 2, "a long line must wrap, not be clipped"

    with capsys.disabled():
        asyncio.run(scenario())


def test_orchestrator_supervises_instead_of_taking_prs(tmp_path, monkeypatch, capsys):
    """The ORQ lane never runs `ishyp wait`: no PR jobs, only supervision + access."""
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore
    from isycode.workspace_authority import WorkspaceAuthority

    project = tmp_path / "superviseproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            calls = {"waited": [], "prompts": []}

            async def fake_wait(worker):
                calls["waited"].append(worker.name)
                await asyncio.sleep(3600)
                return 0, ""

            runner._wait = fake_wait
            monkeypatch.setattr(ishyp, "SUPERVISE_POLL_SECONDS", 0.01)
            app._ishyp_runner = runner
            started = runner.start(1, orchestrator=("spur", "spur-glm-5-3"))
            await asyncio.sleep(0.15)
            orq = next(w for w in started if w.role == "audit")
            fixer = next(w for w in started if w.role != "audit")
            try:
                assert orq.name not in calls["waited"], "the orchestrator must not ask the monitor for a job"
                assert fixer.name in calls["waited"], "the fixers do wait for PRs"
                assert orq.lane is not None and fixer.lane is not None

                # A fixer closing a job leaves a supervision line in the ORQ box.
                runner.recent.append({"label": "sandbox#3", "title": "ISHYP 1",
                                      "result": "fixed", "note": "dividía por new"})
                fixer.jobs_closed += 1
                await asyncio.sleep(0.1)
                assert any("SUPERVISIÓN" in str(entry[1]) for entry in orq.lane.lines)

                # [Supervisar] posts one supervision turn with the current state.
                app._post_user_text = lambda lane, text: (
                    calls["prompts"].append((lane.key, text)) or "posted")
                runner.supervise_now()
                await asyncio.sleep(0.05)      # the supervision runs in its own task
                assert calls["prompts"] and "SUPERVISIÓN" in calls["prompts"][0][1]
                assert "ISHYP 1" in calls["prompts"][0][1]

                app._show_ishyp_dashboard(runner)
                await pilot.pause()
                panel = app.query_one("#ishyp-stage").query_one(IshypPanel)
                assert "[Supervisar]" in panel._orq_box._top.render().plain
                assert "[Modelo]" in panel._tiles[fixer.name]._foot.render().plain
            finally:
                for worker in started:
                    if worker.task is not None:
                        worker.task.cancel()
                await asyncio.gather(*(w.task for w in started if w.task), return_exceptions=True)

    with capsys.disabled():
        asyncio.run(scenario())


def test_a_pure_audit_brief_is_marked_for_peer_audit():
    audit = ishyp.parse_brief(BRIEF.replace("qué hace falta:", "reasons:  audit\nqué hace falta:"))
    assert audit.is_audit and audit.reasons == ("audit",)
    fix = ishyp.parse_brief(BRIEF.replace("qué hace falta:", "reasons:  audit,ci_failed\nqué hace falta:"))
    assert not fix.is_audit and fix.reasons == ("audit", "ci_failed")


def test_repeated_failures_block_the_worker_instead_of_looping_forever():
    runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="")
    worker = ishyp.IshypWorker("w", "ISHYP 1", "ishyp:w", role="fix")
    blocked = False
    for _ in range(ishyp.MAX_CONSECUTIVE_FAILURES):
        worker.last_error = "RuntimeError: boom"
        blocked = runner._tick_failure(worker)
    assert blocked is True
    assert worker.state == "blocked"
    assert worker.consecutive_failures == ishyp.MAX_CONSECUTIVE_FAILURES
    # A different failure starts over; a success clears the counter.
    worker.last_error = "PermissionError: denied"
    assert runner._tick_failure(worker) is False
    assert worker.consecutive_failures == 1


def test_the_same_queued_message_is_stored_once():
    import asyncio

    from isycode.tui_app_sessions import SessionMixin

    async def scenario():
        turn = asyncio.create_task(asyncio.sleep(30))
        host = SimpleNamespace(_foreground_key="otra-lane")
        lane = SimpleNamespace(key="ishyp:w1", loop_task=turn, queued_messages=[])
        assert SessionMixin._post_user_text(host, lane, "el brief") == "queued"
        assert SessionMixin._post_user_text(host, lane, "el brief") == "duplicate"
        assert lane.queued_messages == ["el brief"]
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)

    asyncio.run(scenario())


def test_parse_supervision_reads_ok_and_changes():
    assert ishyp.parse_supervision("revisado\nSUPERVISIÓN: OK") == ("ok", "")
    kind, note = ishyp.parse_supervision("SUPERVISIÓN: CAMBIOS\n- ISHYP 2: arregla el test de windows")
    assert kind == "changes" and "arregla el test" in note
    assert ishyp.parse_supervision("sin bloque") is None


def test_parse_supervision_ignores_a_prompt_echo_before_the_real_verdict():
    """SUPERVISE_PROMPT spells both markers, so an answer that quotes it before
    the real verdict must not swallow a genuine CAMBIOS (last marker wins)."""
    prompt = ishyp.SUPERVISE_PROMPT.format(workers="- ISHYP 1 (w1): sleeping",
                                            recent="(sin trabajos cerrados)")
    assert "SUPERVISIÓN: OK" in prompt and "SUPERVISIÓN: CAMBIOS" in prompt
    changes = (f"Recuerdo las instrucciones:\n{prompt}\n"
               "SUPERVISIÓN: CAMBIOS\n- ISHYP 2: arregla el test de windows")
    kind, note = ishyp.parse_supervision(changes)
    assert kind == "changes" and "arregla el test" in note
    ok = f"Recuerdo las instrucciones:\n{prompt}\nSUPERVISIÓN: OK"
    assert ishyp.parse_supervision(ok) == ("ok", "")


def test_supervision_changes_are_steered_to_the_named_workers():
    posted = []

    def post(lane, text):
        posted.append((lane.key, text))
        return "queued"

    runner = ishyp.IshypRunner(SimpleNamespace(_post_user_text=post), binary="", gh="")

    def lane(key):
        return SimpleNamespace(key=key, title="", model_override=None, lines=[],
                               queued_messages=[], loop_task=None, pending_steering=[],
                               chat_request_task=None)

    w2 = ishyp.IshypWorker("w2", "ISHYP 2", "ishyp:w2", role="fix", lane=lane("ishyp:w2"))
    w3 = ishyp.IshypWorker("w3", "ISHYP 3", "ishyp:w3", role="fix", lane=lane("ishyp:w3"))
    runner.workers = {"w2": w2, "w3": w3}
    sent = runner._steer_from_supervision(
        "- ISHYP 2: arregla el test de windows\n- ISHYP 3: nada pendiente")
    assert sent == 2
    assert any("arregla el test de windows" in text for _key, text in posted)
    assert any(key == "ishyp:w2" for key, _text in posted)


def test_supervise_now_cancels_a_supervision_still_in_flight(monkeypatch):
    """Two concurrent _run_supervision over the same lane could duplicate steers
    or consume each other's answer: a new click must cancel the live one."""

    async def scenario():
        posted = []

        def post(lane, text):
            posted.append(text)
            return "posted"

        app = SimpleNamespace(_post_user_text=post)
        runner = ishyp.IshypRunner(app, binary="", gh="")
        orq_lane = SimpleNamespace(key="ishyp:orq", title="", model_override=None, lines=[],
                                   queued_messages=[], loop_task=None, pending_steering=[],
                                   chat_request_task=None, history=[])
        orq = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq", role="audit", lane=orq_lane)
        worker_lane = SimpleNamespace(key="ishyp:w1", title="", model_override=None, lines=[],
                                      queued_messages=[], loop_task=None, pending_steering=[],
                                      chat_request_task=None, history=[])
        w1 = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix", lane=worker_lane)
        runner.workers = {"orq": orq, "w1": w1}
        monkeypatch.setattr(ishyp, "SUPERVISION_TIMEOUT_SECONDS", 0.5)
        assert runner.supervise_now() == "posted"
        first = runner._supervision_task
        assert first is not None and not first.done()
        await asyncio.sleep(0.02)      # the first supervision is now waiting for an answer
        assert runner.supervise_now() == "posted"
        second = runner._supervision_task
        assert second is not first and not second.done()
        await asyncio.sleep(0.02)
        assert first.cancelled() or first.done(), "the live supervision was cancelled"
        for task in (first, second):
            task.cancel()
        await asyncio.gather(first, second, return_exceptions=True)

    asyncio.run(scenario())


def test_restart_worker_wakes_a_blocked_cooldown_at_once(monkeypatch):
    """restart_worker clears the blocked state; the loop must not keep sleeping
    out the full 120 s cooldown while the tile already says DORMIDO."""
    import isycode.conversation_lane as lanes

    async def scenario():
        lane = SimpleNamespace(key="ishyp:w", title="", model_override=None, history=[],
                               lines=[], queued_messages=[], loop_task=None,
                               pending_steering=[], workspace_root_override=None,
                               ishyp_role=None, ishyp_flow=False, chat_request_task=None)
        monkeypatch.setattr(lanes, "open_lane", lambda app, key: lane)
        runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="")
        worker = ishyp.IshypWorker("w", "ISHYP 1", "ishyp:w", role="fix", state="sleeping")
        runner.workers = {"w": worker}
        monkeypatch.setattr(ishyp, "RETRY_SECONDS", 0.01)
        monkeypatch.setattr(ishyp, "BLOCKED_COOLDOWN_SECONDS", 30)
        seen = {"waits": 0}

        async def fake_wait(_worker):
            seen["waits"] += 1
            if seen["waits"] <= 3:
                return 1, "ishyp: sin trabajo todavía"      # a failure ticks _tick_failure
            await asyncio.Event().wait()
            return 0, ""

        runner._wait = fake_wait

        async def fake_run(*_args, **_kwargs):
            return 0, ""

        runner._run = fake_run
        task = asyncio.create_task(runner._loop(worker))
        worker.task = task
        for _ in range(400):
            if worker.state == "blocked" and worker.cooldown_event is not None:
                break
            await asyncio.sleep(0.01)
        assert worker.state == "blocked" and worker.cooldown_event is not None
        assert seen["waits"] == 3                          # cooling down, not taking work
        assert runner.restart_worker("w") is True
        for _ in range(400):
            if seen["waits"] >= 4:
                break
            await asyncio.sleep(0.01)
        assert seen["waits"] >= 4, "restart_worker must interrupt the cooldown"
        assert worker.state in {"sleeping", "retrying"}
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_restart_worker_clears_the_block_and_the_tile_offers_restart(tmp_path, monkeypatch, capsys):
    from isycode.ishyp_screen import IshypPanel
    from isycode.tui import TUIApp
    from isycode.user_defaults import UserDefaultsStore
    from isycode.workspace_authority import WorkspaceAuthority

    project = tmp_path / "restartproj"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    UserDefaultsStore().update(new_workspace="temporary", new_workspace_mode="classic", locale="en")
    WorkspaceAuthority(project).set_mode("flow")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            runner = ishyp.IshypRunner(app, binary="/bin/true", gh="")
            worker = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix",
                                       state="blocked", stopped_by_user=True)
            worker.consecutive_failures = 3
            worker.last_error = "PermissionError: denied"
            runner.workers["w1"] = worker
            app._ishyp_runner = runner
            app._show_ishyp_dashboard(runner)
            await pilot.pause()
            panel = app.query_one("#ishyp-stage").query_one(IshypPanel)
            panel.repaint()
            await pilot.pause()
            assert "[Reiniciar]" in panel._tiles["w1"]._foot.render().plain
            assert panel._tiles["w1"].has_class("-blocked")

            panel.action_restart_worker("w1")
            await pilot.pause()
            assert worker.state == "sleeping" and worker.stopped_by_user is False
            assert worker.consecutive_failures == 0 and worker.last_error == ""
            assert "[Reiniciar]" not in panel._tiles["w1"]._foot.render().plain

    with capsys.disabled():
        asyncio.run(scenario())


def test_ishyp_lane_kind_recognises_the_orchestrator_by_its_key():
    from isycode.tui_app_workspace import ishyp_lane_kind

    assert ishyp_lane_kind(SimpleNamespace(key="memory", ishyp_role=None)) is None
    assert ishyp_lane_kind(SimpleNamespace(key="ishyp:w1", ishyp_role="fix")) == "fix"
    assert ishyp_lane_kind(SimpleNamespace(key="ishyp:orq", ishyp_role="audit")) == "audit"
    # The orchestrator lane clears its role on purpose: the key still identifies it.
    assert ishyp_lane_kind(SimpleNamespace(key="ishyp:isycode-1-orq", ishyp_role=None)) == "audit"
    assert ishyp_lane_kind(SimpleNamespace(key="ishyp:w3", ishyp_role=None)) == "fix"


def test_ishyp_lanes_never_open_a_command_approval(tmp_path, monkeypatch):
    import json

    from isycode import tui_app_workspace
    from isycode.tui_app_workspace import WorkspaceMixin

    preview = SimpleNamespace(argv=["git", "status"], request=SimpleNamespace(), program="git")
    monkeypatch.setattr(tui_app_workspace, "prepare_command", lambda owner, arguments: preview,
                        raising=False)
    reached = []

    async def reject(screen):
        reached.append(screen)
        return False

    def host(lane):
        return SimpleNamespace(
            _workspace_root=tmp_path,
            _action_approvals=SimpleNamespace(issue=lambda *a, **k: None),
            _workspace_authority=lambda root: None,
            _command_tool_enabled=lambda: True,
            _request_is_quiet=lambda request: False,
            _active_lane=lambda: lane,
            _lane_on_screen=lambda: True,
            _append=lambda *a: None,
            _await_screen=reject,
            notify_semantic=lambda *a, **k: None,
        )

    orq = SimpleNamespace(key="ishyp:isycode-1-orq", ishyp_role=None)
    result = json.loads(asyncio.run(WorkspaceMixin._run_workspace_command(
        host(orq), {"argv": ["git", "status"]})))
    assert result["status"] == "blocked_needs_user"

    fixer = SimpleNamespace(key="ishyp:w1", ishyp_role="fix")
    result = json.loads(asyncio.run(WorkspaceMixin._run_workspace_command(
        host(fixer), {"argv": ["git", "status"]})))
    assert result["status"] == "blocked_needs_orchestrator"
    assert reached == []          # no approval screen ever reached the user


def test_ishyp_lane_commands_are_quiet_in_the_sandbox():
    from isycode.tui_app_workspace import ishyp_sandbox_command_is_quiet

    def request(**parameters):
        return SimpleNamespace(action_id="workspace.command.run",
                               parameters=parameters, target="/w")

    orq = SimpleNamespace(key="ishyp:isycode-1-orq", ishyp_role=None)
    fixer = SimpleNamespace(key="ishyp:w1", ishyp_role="fix")
    normal = SimpleNamespace(key="memory", ishyp_role=None)
    assert ishyp_sandbox_command_is_quiet(orq, request()) is True
    assert ishyp_sandbox_command_is_quiet(fixer, request()) is True
    assert ishyp_sandbox_command_is_quiet(normal, request()) is False
    # Host execution is NEVER quiet on a worker lane (even with Flow ON).
    assert ishyp_sandbox_command_is_quiet(orq, request(host_execution=True)) is False
    flow_worker = SimpleNamespace(key="ishyp:w2", ishyp_role="fix", ishyp_flow=True)
    assert ishyp_sandbox_command_is_quiet(flow_worker, request(host_execution=True)) is False
    assert ishyp_sandbox_command_is_quiet(flow_worker, request(host_execution=False)) is True
    # A read-only inspection is decided by policy, never by the orchestrator.
    for argv in (["grep", "-n", "x", "a.py"], ["git", "-C", "/w", "log", "--oneline"],
                 ["git", "status"], ["ls", "-la"], ["cat", "README.md"]):
        assert ishyp_sandbox_command_is_quiet(orq, request(argv=argv, host_execution=True)) is True, argv
    for argv in (["git", "commit", "-m", "x"], ["rm", "-rf", "x"], ["find", ".", "-delete"]):
        assert ishyp_sandbox_command_is_quiet(orq, request(argv=argv, host_execution=True)) is False, argv


def test_orchestrator_tile_shows_working_while_it_answers(monkeypatch):
    async def scenario():
        runner = ishyp.IshypRunner(SimpleNamespace(), binary="", gh="")
        lane = SimpleNamespace(key="ishyp:orq", title="", model_override=None, lines=[],
                               queued_messages=[], loop_task=None, pending_steering=[],
                               chat_request_task=None, history=[])
        orq = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq", role="audit", lane=lane)
        runner.workers = {"orq": orq}
        monkeypatch.setattr(ishyp, "SUPERVISE_POLL_SECONDS", 0.01)
        task = asyncio.create_task(runner._supervise(orq))
        try:
            await asyncio.sleep(0.05)
            assert orq.state == "sleeping"
            turn = asyncio.create_task(asyncio.sleep(30))
            lane.loop_task = turn
            await asyncio.sleep(0.05)
            assert orq.state == "working"
            lane.loop_task = None
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
            await asyncio.sleep(0.05)
            assert orq.state == "sleeping"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_permission_request_takes_priority_over_a_slow_orchestrator_turn(monkeypatch):
    async def scenario():
        posted = []

        def post(lane, text):
            posted.append((lane.key, text))
            return "full"          # the queue is full: request_access answers deny

        app = SimpleNamespace(_post_user_text=post)
        runner = ishyp.IshypRunner(app, binary="", gh="")
        orq_lane = SimpleNamespace(key="ishyp:orq", title="", model_override=None, lines=[],
                                   queued_messages=[], loop_task=None, pending_steering=[],
                                   chat_request_task=None, history=[])
        slow_turn = asyncio.create_task(asyncio.sleep(30))
        orq_lane.loop_task = slow_turn
        slow = asyncio.create_task(asyncio.sleep(30))
        orq_lane.chat_request_task = slow
        orq = ishyp.IshypWorker("orq", "ORQ", "ishyp:orq", role="audit", lane=orq_lane)
        worker_lane = SimpleNamespace(key="ishyp:w1", title="", model_override=None, lines=[],
                                      queued_messages=[], loop_task=None, pending_steering=[],
                                      chat_request_task=None, history=[])
        worker = ishyp.IshypWorker("w1", "ISHYP 1", "ishyp:w1", role="fix",
                                   state="working", lane=worker_lane)
        runner.workers = {"orq": orq, "w1": worker}
        answer = await runner.request_access(worker_lane, {
            "kind": "run", "target": "git status", "reason": "revisar",
            "argv": ["git", "status"]})
        assert answer["decision"] == "deny"          # queue full path
        await asyncio.sleep(0.05)                    # let the cancellation settle
        assert slow.cancelled() or slow.done()       # the slow turn was cut
        assert posted and "PETICIÓN DE COMANDO" in posted[0][1]
        for task in (slow, slow_turn):
            task.cancel()
        await asyncio.gather(slow, slow_turn, return_exceptions=True)

    asyncio.run(scenario())
