"""Sello ISyCo phases B–E: native tool-call channel and the integration parsers.

Display only: these tests check identity, bounded parsing and that anything
unrecognised keeps today's generic rendering. Fixtures are real captures
(see ``tests/fixtures/sello/README.md``).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import isycode.tool_presentation as tp
from isycode.tool_presentation.render import render_collapsed, render_expanded

FIX = Path(__file__).resolve().parent / "fixtures" / "sello"


def _text(rel: str) -> str:
    return (FIX / rel).read_text(encoding="utf-8")


# ── registry: the call channel ──────────────────────────────────────────────

def test_every_integration_is_registered_once():
    keys = [identity.key for identity in tp.registered()]
    assert keys == ["ziggrep", "isymem", "rtk", "mcp", "ishyp", "bridge", "evo", "swarm-ext", "claude-dash"]
    tags = [identity.ascii_tag for identity in tp.registered()]
    assert len(set(tags)) == len(tags)  # ASCII mode still tells every tool apart


@pytest.mark.parametrize("name,arguments,key,subject", [
    ("mcp__isymcp-hub__hub_execute", {"server": "rea", "tool": "re_scan"}, "mcp",
     "isymcp-hub › hub_execute › rea › re_scan"),
    ("mcp__rea__re_scan", {"path": "x"}, "mcp", "rea › re_scan"),
    ("gateway__search", {}, "mcp", "gateway › search"),
    ("ishyp_request_access", {"kind": "run", "argv": ["git", "fetch"]}, "ishyp", "asks to run git fetch"),
    ("bridge_send", {"to": "codex_a", "topic": "t", "message": "m"}, "bridge", "send message → codex_a · t"),
    ("bridge_peers", {}, "bridge", "peers"),
    ("isymem", {"action": "recall", "target": "sello"}, "isymem", "recall sello"),
])
def test_identify_call_names_the_route(name, arguments, key, subject):
    found = tp.identify_call(name, arguments)
    assert found is not None
    assert found.identity.key == key and found.subject == subject
    assert found.tool_name == name and found.argv == ()


@pytest.mark.parametrize("name,arguments", [
    ("workspace_read", {"path": "a"}),          # not an ISyCo integration
    ("mcp__", {}),                              # bare prefix
    ("mcp__noseparator", {}),                   # no server › tool split
    ("ishyp_request_access", {}),               # arguments that do not validate
    ("bridge_send", {"message": "no recipient"}),
    ("isymem", {"action": "rm -rf"}),
    ("isymem", "not a dict"),
    (None, {}),
    ("x" * 500, {}),
])
def test_uncertain_calls_keep_the_generic_card(name, arguments):
    assert tp.identify_call(name, arguments) is None


def test_registration_refuses_ambiguous_names_and_prefixes():
    identity = tp.ToolIdentity("dup", "?", "[dup]", "Dup", "#ffffff")
    with pytest.raises(ValueError):
        tp.register(tp.ToolSpec(identity, frozenset(), None, tool_names=frozenset({"isymem"}),
                                parse_call=lambda *_: None))
    with pytest.raises(ValueError):
        tp.register(tp.ToolSpec(identity, frozenset(), None, tool_prefixes=("mcp__x",),
                                parse_call=lambda *_: None))
    assert "dup" not in {item.key for item in tp.registered()}


def test_rtk_proxy_still_presents_the_wrapped_tool_not_rtk():
    found = tp.identify(["rtk", "proxy", "ziggrep", "-n", "x", "."], None)
    assert found.identity.key == "ziggrep" and found.wrapper == "rtk proxy"
    assert tp.identify(["rtk", "proxy"], None) is None
    assert tp.identify(["rtk", "gain"], None).identity.key == "rtk"


def test_a_shell_or_interpreter_is_never_an_isyco_tool():
    assert tp.identify(["bash", "-c", "isymem isycode"], "/bin/bash") is None
    assert tp.identify(["python3", "ishyp.py", "status"], "/usr/bin/python3") is None
    assert tp.identify(["evo.exe", "x.evo"], "/usr/bin/other") is None


def test_unknown_result_shapes_fall_back():
    found = tp.identify_call("mcp__rea__re_scan", {})
    assert tp.present_call(found, "not json") is None
    assert tp.present_call(found, json.dumps({"unexpected": 1})) is None
    assert tp.present_call(found, json.dumps([1, 2])) is None
    # argv parsers are never used for a tool call and vice versa
    assert tp.present(found, "x", 0) is None


# ── phase B: ISyMem + RTK ──────────────────────────────────────────────────

@pytest.mark.parametrize("argv,fixture,summary,first", [
    (["isymem", "isycode"], "isymem/card.txt", "isycode · 6 open todo · 7 open fail · 3 memories",
     "isycode-sello-isyco-fases-b-f-20261203"),
    (["isymem", "isycode", "--open"], "isymem/open.txt", "2 fail · 1 todo", "@fail#967a"),
    (["isymem", "recall", "sello ziggrep"], "isymem/recall.txt", "2 memories for 'sello ziggrep'", "27.60"),
    (["isymem", "projects"], "isymem/projects.txt", "3 projects", "agents"),
    (["rtk", "gain"], "rtk/gain.txt", "790.6M tokens saved (95.1%) · 45134 commands", "rtk read"),
    (["rtk", "ls", "src"], "rtk/filtered.txt", "rtk ls src · exit code 0 · filtered by RTK · 1 hidden lines",
     "__init__.py"),
])
def test_phase_b_parsers(argv, fixture, summary, first):
    presentation = tp.present(tp.identify(argv, None), _text(fixture), 0)
    assert presentation is not None and presentation.outcome == "ok"
    assert presentation.summary == summary
    assert first in render_collapsed(presentation, ascii_only=False).plain


def test_rtk_reports_its_own_recall_id_and_never_counts_twice():
    presentation = tp.present(tp.identify(["rtk", "ls", "src"], None), _text("rtk/filtered.txt"), 0)
    assert presentation.notes == ("Hidden lines: rtk recall 69e70bccb82e",)
    rows = [line.text for group in presentation.groups for line in group.lines]
    assert not any("rtk recall" in text for text in rows)


def test_isymem_anchor_list_with_a_foreign_line_is_not_structured():
    output = _text("isymem/open.txt") + "something that is not an anchor\n"
    presentation = tp.present(tp.identify(["isymem", "isycode", "--open"], None), output, 0)
    # recognised tool, unrecognised shape: plain bounded lines, never a false structure
    assert presentation.summary.startswith("isymem isycode · ")
    assert all(line.bullet == "" for group in presentation.groups for line in group.lines)


def test_isymem_failure_is_an_error_card():
    presentation = tp.present(tp.identify(["isymem", "nope"], None), "isymem: unknown project\n", 2)
    assert presentation.outcome == "error" and "exit code 2" in presentation.summary


def test_isymem_tool_call_reuses_the_cli_parser():
    found = tp.identify_call("isymem", {"action": "card", "target": "isycode"})
    presentation = tp.present_call(found, _text("isymem/call_card.json"))
    assert presentation.summary == "isycode · 6 open todo · 7 open fail · 3 memories"
    error = tp.present_call(found, json.dumps({"error": "no shared isymem memory directory configured"}))
    assert error.outcome == "error"


# ── phase C: MCP ────────────────────────────────────────────────────────────

def test_mcp_local_result_is_inert_and_bounded():
    found = tp.identify_call("mcp__isymcp-hub__hub_execute", {"server": "rea", "tool": "re_scan"})
    presentation = tp.present_call(found, _text("mcp/local_ok.json"))
    assert presentation.outcome == "ok" and presentation.summary == "Result · 3 lines"
    plain = render_expanded(presentation, ascii_only=False).plain
    assert "\x1b" not in plain and "[bold]markup[/bold]" in plain  # ANSI gone, markup literal


@pytest.mark.parametrize("fixture,outcome,summary", [
    ("mcp/local_error.json", "error", "Server returned an error"),
    ("mcp/denied.json", "denied", "MCP call did not run"),
    ("mcp/rejected.json", "cancelled", "Declined · nothing was sent"),
    ("mcp/standard.json", "ok", "Result · 3 lines"),
])
def test_mcp_outcomes_are_distinguished(fixture, outcome, summary):
    presentation = tp.present_call(tp.identify_call("mcp__rea__re_scan", {}), _text(fixture))
    assert (presentation.outcome, presentation.summary) == (outcome, summary)


def test_mcp_images_are_named_not_shown():
    presentation = tp.present_call(tp.identify_call("gateway__search", {}), _text("mcp/standard.json"))
    texts = [line.text for group in presentation.groups for line in group.lines]
    assert "image omitted" in texts and not any("AAAA" in text for text in texts)


def test_mcp_huge_result_is_cut_with_a_note():
    big = json.dumps({"content": [{"type": "text", "text": "\n".join(f"row {i}" for i in range(500))}]})
    presentation = tp.present_call(tp.identify_call("gateway__dump", {}), big)
    assert sum(len(group.lines) for group in presentation.groups) <= 40
    assert presentation.groups[0].hidden_lines > 0 and presentation.notes


# ── phase D: ISHYP + Bridge ─────────────────────────────────────────────────

def test_ishyp_status_spells_states_and_keeps_ci_separate_from_audit():
    presentation = tp.present(tp.identify(["ishyp", "status", "--recent", "4"], None), _text("ishyp/status.txt"), 0)
    assert presentation.summary == "monitor running · 1 open PRs · 0 active jobs"
    bullets = [line.bullet for group in presentation.groups for line in group.lines]
    assert bullets == ["BLOCKED", "FIXED", "CHANGES"]
    pr_row = presentation.groups[0].lines[0].text
    assert "CI=PENDING" in pr_row and "APPROVED" not in pr_row


def test_ishyp_access_allow_and_deny():
    found = tp.identify_call("ishyp_request_access", {"kind": "run", "argv": ["git", "fetch", "origin"]})
    allow = tp.present_call(found, _text("ishyp/access_allow.json"))
    assert allow.outcome == "ok" and allow.summary.startswith("Orchestrator: ALLOW")
    assert allow.groups[0].path == "$ git fetch origin"
    deny = tp.present_call(found, _text("ishyp/access_deny.json"))
    assert deny.outcome == "denied" and deny.summary == "Orchestrator: DENY"


@pytest.mark.parametrize("command,outcome,summary", [
    ({"exit_code": 2, "output": "failed"}, "error", "Orchestrator: ALLOW · exit code 2"),
    ({"error": "command did not run", "decision": "DENY", "reason": "policy"},
     "denied", "Orchestrator: ALLOW · Denied before dispatch"),
    ({"exit_code": 0, "timed_out": True, "output": "partial"},
     "timed_out", "Orchestrator: ALLOW · Timed out"),
])
def test_ishyp_access_distinguishes_orchestrator_approval_from_command_result(command, outcome, summary):
    found = tp.identify_call("ishyp_request_access", {"kind": "run", "argv": ["git", "fetch"]})
    result = json.dumps({"decision": "allow", "ran": "git fetch", "output": json.dumps(command)})
    presentation = tp.present_call(found, result)
    assert presentation.outcome == outcome
    assert presentation.summary == summary
    assert json.dumps(command) in render_expanded(presentation, ascii_only=True).plain


@pytest.mark.parametrize("name,arguments,fixture,outcome,summary", [
    ("bridge_peers", {}, "bridge/peers.json", "ok", "2 peers"),
    ("bridge_send", {"to": "codex_a", "message": "m"}, "bridge/send_allow.json", "ok", "Delivered · ALLOW"),
    ("bridge_wake", {"to": "codex_a"}, "bridge/declined.json", "cancelled", "Declined · nothing was sent"),
])
def test_bridge_calls(name, arguments, fixture, outcome, summary):
    presentation = tp.present_call(tp.identify_call(name, arguments), _text(fixture))
    assert (presentation.outcome, presentation.summary) == (outcome, summary)


# ── phase E: evo, swarm-ext, claude-dash ────────────────────────────────────

def test_evo_reads_runtime_blocks_and_the_engine_contract():
    found = tp.identify(["evidence/assets/root-intake/evo.exe", "context.evo"], None)
    assert found.identity.key == "evo"
    ok = tp.present(found, _text("evo/context.txt"), 0)
    assert ok.outcome == "ok" and ok.summary == "status OK · law PASS · 2 runtimes · exit code 0"
    assert [line.bullet for line in ok.groups[0].lines] == ["python.bootstrap", "zig"]
    failed = tp.present(found, _text("evo/failed.txt"), 2)
    assert failed.outcome == "error" and "law FAIL" in failed.summary


def test_claude_dash_and_swarm_ext():
    dash = tp.present(tp.identify(["claude-dash", "sbx", "list"], None), _text("claude-dash/sbx_list.txt"), 0)
    assert dash.summary == "2 sandbox jobs · 1 running"
    assert dash.groups[0].lines[0].bullet == "1202-200959-9111"
    swarm = tp.present(tp.identify(["swarm-ext", "run", "--name", "w1"], None), _text("swarm-ext/run.txt"), 0)
    assert swarm.summary.startswith("swarm-ext run · exit code 0 · w1: codex:gpt-6-luna")


def test_ascii_mode_uses_the_tags():
    from isycode.tool_presentation.render import mark
    for identity in tp.registered():
        assert mark(identity, ascii_only=True).plain.startswith(identity.ascii_tag)


# ── TUI: the card replaces the generic leaf only for registered calls ───────

def test_tui_mounts_a_sello_card_for_a_registered_call_and_keeps_others(tmp_path, monkeypatch):
    from isycode.tui import TUIApp, ToolActivityGroup
    from isycode.tui_widgets import CommandOutputCard
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    results = {"bridge_peers": json.dumps({"status": "ok", "peers": [{"name": "a", "state": "idle"}]}),
               "workspace_read": json.dumps({"status": "ok"})}

    async def impl(self, call):
        return call["id"], results[call["function"]["name"]]
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool_impl", impl)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            startup = tuple(w for w in app.workers if w.group == "workspace-startup")
            if startup:
                await app.workers.wait_for_complete(startup)
            answer = await app._dispatch_chat_tool(
                {"id": "1", "function": {"name": "bridge_peers", "arguments": "{}"}})
            await app._dispatch_chat_tool(
                {"id": "2", "function": {"name": "workspace_read", "arguments": json.dumps({"path": "a.py"})}})
            await pilot.pause()
            # the agent gets exactly the owner's result
            assert answer == ("1", results["bridge_peers"])
            cards = list(app.query(CommandOutputCard))
            assert len(cards) == 1
            card = cards[0]
            assert card.identification.identity.key == "bridge"
            assert card.presentation is not None and card.presentation.summary == "1 peers"
            assert card.copy_text() == results["bridge_peers"]
            assert "Bridge" in card.title_text.plain
            card.action_toggle_output()
            assert card.view == "structured"
            card.action_toggle_output()
            assert card.view == "raw"
            groups = list(app.query(ToolActivityGroup))
            assert [group.operation for group in groups] == ["workspace_read"]
    asyncio.run(scenario())
