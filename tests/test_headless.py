"""isycode -p: one answer, the same owners and journal, no approval-gated tools."""
import asyncio
import io
import json
from pathlib import Path

import pytest

from isycode.action_audit import ActionAuditJournal
from isycode.headless import EXIT_DENIED, EXIT_OK, EXIT_USAGE, available_tools, main, run_headless
from isycode.launcher import main as launcher_main
from isycode.workspace_authority import WorkspaceAuthority


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ISYCODE_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setattr("isycode.egress.review_destination", lambda _url: None)
    for name in ("ISYCODE_BASE_URL", "ISYMOTRON_BASE_URL", "ISYCODE_MODEL", "ISYMOTRON_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("ANSWER = 42\n")
    return root.resolve()


def _names(tools):
    return {tool["function"]["name"] for tool in tools}


def test_only_approval_free_granted_tools_are_offered(workspace):
    authority = WorkspaceAuthority(workspace)
    assert available_tools(workspace, authority) == []
    authority.set_mode("classic")
    names = _names(available_tools(workspace, authority))
    assert {"workspace_read", "workspace_grep"} <= names
    assert not names & {"workspace_write", "workspace_edit", "workspace_run", "git_commit"}


def test_a_tool_round_trip_is_owned_and_journaled(workspace, monkeypatch):
    from isycode.credentials import set_saved_secret_reader

    # This test uses only the fake environment key above, never a developer's
    # OS keyring or saved credential store.
    monkeypatch.setattr(
        "isycode.headless._register_saved_key_reader",
        lambda root: set_saved_secret_reader(None),
    )
    WorkspaceAuthority(workspace).set_mode("classic")
    requests = []

    async def transport(messages, tools, on_chunk):
        requests.append((list(messages), tools))
        if len(requests) == 1:
            return {"text": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "workspace_read", "arguments": json.dumps({"path": "app.py"})}}]}
        on_chunk("content", "It is 42.")
        return {"text": "It is 42.", "tool_calls": []}

    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless("What is ANSWER?", root=workspace, out=out, log=log,
                                    transport=transport))
    assert code == EXIT_OK and out.getvalue() == "It is 42.\n"
    assert "workspace_read ALLOW" in log.getvalue()
    tool_message = requests[1][0][-1]
    assert tool_message["role"] == "tool" and "ANSWER = 42" in tool_message["content"]
    # Two provider requests and one workspace read are each decided and receipted.
    assert ActionAuditJournal(workspace).verify().receipts == 3


def test_gated_tools_requested_by_the_model_are_refused(workspace):
    WorkspaceAuthority(workspace).set_mode("classic")
    calls = []

    async def transport(messages, tools, on_chunk):
        calls.append(messages[-1])
        if len(calls) == 1:
            return {"text": "", "tool_calls": [{"id": "c1", "function": {
                "name": "workspace_write", "arguments": json.dumps({"path": "x", "content": "y"})}}]}
        return {"text": "done", "tool_calls": []}

    out, log = io.StringIO(), io.StringIO()
    assert asyncio.run(run_headless("write", root=workspace, out=out, log=log,
                                    transport=transport, json_output=True)) == EXIT_OK
    assert "not available in non-interactive mode" in calls[1]["content"]
    assert not (workspace / "x").exists()
    result = json.loads(out.getvalue())
    assert result["answer"] == "done" and len(result["provider_receipts"]) == 2


def test_without_a_provider_grant_nothing_is_sent(workspace):
    async def transport(messages, tools, on_chunk):
        raise AssertionError("no request may be sent")

    log = io.StringIO()
    code = asyncio.run(run_headless("hi", root=workspace, out=io.StringIO(), log=log,
                                    transport=transport))
    assert code == EXIT_DENIED and "provider request DENY" in log.getvalue()


def test_terminal_writes_drop_controls_and_json_keeps_the_answer(workspace):
    raw = "ok \x1b[2J\x1b]52;c;cHdu\x07 tail"
    WorkspaceAuthority(workspace).set_mode("classic")

    async def transport(messages, tools, on_chunk):
        on_chunk("content", raw)
        return {"text": "", "tool_calls": []}

    out, log = io.StringIO(), io.StringIO()
    assert asyncio.run(run_headless("hi", root=workspace, out=out, log=log,
                                    transport=transport)) == EXIT_OK
    shown = out.getvalue()
    assert "\x1b" not in shown and "\x07" not in shown
    assert shown.startswith("ok ") and shown.endswith(" tail\n")

    out = io.StringIO()
    assert asyncio.run(run_headless("hi", root=workspace, out=out, log=io.StringIO(),
                                    transport=transport, json_output=True)) == EXIT_OK
    encoded = out.getvalue()
    assert "\x1b" not in encoded and "\x07" not in encoded
    assert json.loads(encoded)["answer"] == raw


def test_stderr_drops_controls_from_provider_and_tool_text(workspace):
    from isycode.providers import ProviderError
    WorkspaceAuthority(workspace).set_mode("classic")
    calls = {"n": 0}

    async def transport(messages, tools, on_chunk):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"text": "", "tool_calls": [{"id": "c1", "function": {
                "name": "tool\x1b[2J", "arguments": "{}"}}]}
        raise ProviderError("boom \x1b]52;c;cHdu\x07")

    log = io.StringIO()
    assert asyncio.run(run_headless("hi", root=workspace, out=io.StringIO(), log=log,
                                    transport=transport)) == 1
    text = log.getvalue()
    assert "\x1b" not in text and "\x07" not in text
    assert "tool" in text and "ProviderError" in text


def test_usage_errors_and_launcher_routing(monkeypatch):
    assert main(["--json"]) == EXIT_USAGE
    assert main(["-p"], stdin=io.StringIO("   ")) == EXIT_USAGE
    seen = []
    monkeypatch.setattr("isycode.headless.main", lambda arguments: seen.append(arguments) or 0)
    assert launcher_main(["-p", "hello"]) == 0 and launcher_main(["--json", "-p", "x"]) == 0
    assert launcher_main(["--mode", "flow", "--provider", "openai", "--model", "gpt-5.4", "-p", "w"]) == 0
    assert seen == [
        ["-p", "hello"],
        ["--json", "-p", "x"],
        ["--mode", "flow", "--provider", "openai", "--model", "gpt-5.4", "-p", "w"],
    ]


def test_flow_headless_allows_writes_and_commands_without_approval(workspace):
    import sys
    seen_tools = []
    calls = []

    async def transport(messages, tools, on_chunk):
        seen_tools.append([t["function"]["name"] for t in tools])
        calls.append(messages[-1])
        if len(calls) == 1:
            return {"text": "", "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "workspace_write",
                    "arguments": json.dumps({"path": "hello.txt", "content": "from flow\n"}),
                },
            }]}
        if len(calls) == 2:
            return {"text": "", "tool_calls": [{
                "id": "c2",
                "type": "function",
                "function": {
                    "name": "workspace_run",
                    "arguments": json.dumps({"argv": [sys.executable, "-c", "print('ok-cmd')"]}),
                },
            }]}
        on_chunk("content", "flow done")
        return {"text": "flow done", "tool_calls": []}

    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless(
        "write and run",
        root=workspace,
        out=out,
        log=log,
        transport=transport,
        tool_profile="flow",
        mode="flow",
    ))
    assert code == EXIT_OK
    assert out.getvalue() == "flow done\n"
    assert {"workspace_write", "workspace_edit", "workspace_run"} <= set(seen_tools[0])
    assert (workspace / "hello.txt").read_text(encoding="utf-8") == "from flow\n"
    assert "ok-cmd" in calls[2]["content"]


def test_headless_main_parses_flow_mode_and_provider_model(monkeypatch):
    captured = []

    async def fake_run_headless(prompt, **kwargs):
        captured.append((prompt, kwargs))
        return EXIT_OK

    monkeypatch.setattr("isycode.headless.run_headless", fake_run_headless)
    assert main(["--mode", "flow", "--provider", "openai", "--model", "gpt-5.4", "-p", "worker"]) == EXIT_OK
    assert main(["-p", "readonly"]) == EXIT_OK
    assert captured[0][0] == "worker"
    assert captured[0][1]["mode"] == "flow"
    assert captured[0][1]["tool_profile"] == "flow"
    assert captured[0][1]["provider_name"] == "openai"
    assert captured[0][1]["model_name"] == "gpt-5.4"
    assert captured[1][0] == "readonly"
    assert captured[1][1]["mode"] is None
    assert captured[1][1]["tool_profile"] == "read-only"


def _looping_transport(counter):
    async def transport(messages, tools, on_chunk):
        counter.append(1)
        if len(counter) <= 120:
            return {"text": "", "tool_calls": [{"id": f"c{len(counter)}", "type": "function",
                    "function": {"name": "workspace_read",
                                 "arguments": json.dumps({"path": "app.py"})}}]}
        on_chunk("content", "done")
        return {"text": "done", "tool_calls": []}
    return transport


def _no_saved_keys(monkeypatch):
    from isycode.credentials import set_saved_secret_reader
    monkeypatch.setattr(
        "isycode.headless._register_saved_key_reader",
        lambda root: set_saved_secret_reader(None),
    )


def test_headless_turn_has_no_step_limit_by_default(workspace, monkeypatch):
    _no_saved_keys(monkeypatch)
    WorkspaceAuthority(workspace).set_mode("classic")
    requests = []
    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless("loop", root=workspace, out=out, log=log,
                                    transport=_looping_transport(requests)))
    assert code == EXIT_OK, log.getvalue()
    assert len(requests) == 121
    assert "step limit" not in log.getvalue()


def test_headless_max_steps_flag_still_caps_a_turn(workspace, monkeypatch):
    from isycode.headless import EXIT_FAILED
    _no_saved_keys(monkeypatch)
    WorkspaceAuthority(workspace).set_mode("classic")
    requests = []
    log = io.StringIO()
    code = asyncio.run(run_headless("loop", root=workspace, out=io.StringIO(), log=log,
                                    transport=_looping_transport(requests), max_steps=5))
    assert code == EXIT_FAILED
    assert len(requests) == 5
    assert "5-step limit" in log.getvalue()


def test_headless_follows_a_saved_step_cap_when_no_flag_is_given(workspace, monkeypatch):
    from isycode.headless import EXIT_FAILED
    from isycode.user_defaults import UserDefaultsStore
    _no_saved_keys(monkeypatch)
    UserDefaultsStore().update(agent_steps=10)
    WorkspaceAuthority(workspace).set_mode("classic")
    requests = []
    log = io.StringIO()
    code = asyncio.run(run_headless("loop", root=workspace, out=io.StringIO(), log=log,
                                    transport=_looping_transport(requests)))
    assert code == EXIT_FAILED and len(requests) == 10
    # The flag wins over the saved cap, and 0 lifts it.
    requests.clear()
    code = asyncio.run(run_headless("loop", root=workspace, out=io.StringIO(), log=io.StringIO(),
                                    transport=_looping_transport(requests), max_steps=0))
    assert code == EXIT_OK and len(requests) == 121


def test_headless_main_parses_max_steps(monkeypatch, capsys):
    captured = []

    async def fake_run_headless(prompt, **kwargs):
        captured.append(kwargs)
        return EXIT_OK

    monkeypatch.setattr("isycode.headless.run_headless", fake_run_headless)
    assert main(["-p", "a"]) == EXIT_OK
    assert main(["--max-steps", "300", "-p", "b"]) == EXIT_OK
    assert main(["--max-steps=0", "-p", "c"]) == EXIT_OK
    assert [c["max_steps"] for c in captured] == [None, 300, 0]
    for bad in (["--max-steps", "-1", "-p", "x"], ["--max-steps=many", "-p", "x"]):
        assert main(bad) == EXIT_USAGE
    assert len(captured) == 3
    assert "--max-steps" in capsys.readouterr().err


def test_headless_fails_fast_when_required_api_key_is_missing(workspace, monkeypatch):
    from isycode.credentials import set_saved_secret_reader
    from isycode.headless import EXIT_FAILED

    monkeypatch.setattr(
        "isycode.headless._register_saved_key_reader",
        lambda root: set_saved_secret_reader(None),
    )
    for var in ("NVIDIA_NIM_API_KEY", "NVIDIA_API_KEY", "ISYMOTRON_API_KEY", "ISYMOTRON_API_KEY_FILE"):
        monkeypatch.delenv(var, raising=False)

    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless(
        "hi",
        root=workspace,
        out=out,
        log=log,
        provider_name="nvidia",
        model_name="nvidia/nemotron-3.5-lightning-30b-a3b",
        mode="flow",
        tool_profile="flow",
    ))
    assert code == EXIT_FAILED
    assert "no API key configured for nvidia" in log.getvalue()
    assert "NVIDIA_NIM_API_KEY or NVIDIA_API_KEY" in log.getvalue()


@pytest.mark.parametrize("flag", [["-p"], ["-p", "-"]])
def test_stdin_limit_counts_unicode_and_rejects_before_send(monkeypatch, capsys, flag):
    from isycode.headless import MAX_STDIN_CHARS
    received = []

    async def send(prompt, **kwargs):
        received.append(prompt)
        return EXIT_OK

    monkeypatch.setattr("isycode.headless.run_headless", send)
    exact = "ñ" * MAX_STDIN_CHARS
    assert main(flag, stdin=io.StringIO(exact)) == EXIT_OK
    assert main(flag, stdin=io.StringIO(exact + "Z")) == EXIT_USAGE
    assert received == [exact]
    assert str(MAX_STDIN_CHARS) in capsys.readouterr().err


def _fake_key_only(monkeypatch, workspace):
    from isycode.credentials import set_saved_secret_reader
    WorkspaceAuthority(workspace).set_mode("classic")
    monkeypatch.setattr("isycode.headless._register_saved_key_reader",
                        lambda root: set_saved_secret_reader(None))


def test_rate_limit_is_retried_and_usage_reported(workspace, monkeypatch):
    """A 429 waits and re-sends the step instead of killing the worker (swarm-ext, 2026-12-16)."""
    from isycode import continuity_recovery
    from isycode.streaming import StreamError

    _fake_key_only(monkeypatch, workspace)
    waits = []

    async def no_wait(delay):
        waits.append(delay)

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    calls = []

    async def transport(messages, tools, on_chunk):
        calls.append(1)
        if len(calls) == 1:
            on_chunk("content", "partial that must not survive")
            raise StreamError("provider returned HTTP 429", status=429, retry_after=7)
        on_chunk("content", "done")
        return {"text": "done", "usage": {"prompt_tokens": 120, "completion_tokens": 8,
                                          "prompt_tokens_details": {"cached_tokens": 100}}}

    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless("hi", root=workspace, out=out, log=log,
                                    json_output=True, transport=transport, tool_profile="none"))
    assert code == EXIT_OK, log.getvalue()
    assert len(calls) == 2 and waits == [7]
    result = json.loads(out.getvalue())
    assert result["answer"] == "done"
    assert result["usage"]["input_tokens"] == 120 and result["usage"]["output_tokens"] == 8
    types = [e["type"] for e in result["events"]]
    assert "provider.retry" in types
    done = [e for e in result["events"] if e["type"] == "provider.result"][0]
    assert done["payload"]["usage"] == {"prompt_tokens": 120, "completion_tokens": 8, "cached_tokens": 100}
    assert "RATE_LIMIT" in log.getvalue()


def test_terminal_errors_are_not_retried_and_json_still_reports(workspace, monkeypatch):
    from isycode import continuity_recovery
    from isycode.streaming import StreamError

    _fake_key_only(monkeypatch, workspace)

    async def must_not_wait(delay):
        raise AssertionError("a 402 must not be retried")

    monkeypatch.setattr(continuity_recovery, "wait_fixed", must_not_wait)

    async def transport(messages, tools, on_chunk):
        raise StreamError("provider returned HTTP 402", status=402)

    out, log = io.StringIO(), io.StringIO()
    code = asyncio.run(run_headless("hi", root=workspace, out=out, log=log,
                                    json_output=True, transport=transport, tool_profile="none"))
    assert code == 1
    result = json.loads(out.getvalue())
    assert "402" in result["error"] and result["usage"]["requests"] == 0
