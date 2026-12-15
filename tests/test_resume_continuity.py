"""Tests for seamless interrupted-turn continuation, persistence, and excerpts."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from isycode import continuity_recovery
from isycode.anthropic_provider import to_anthropic
from isycode.session_context import MAX_FIELD_CHARS, MAX_REASONING_CHARS, SessionContextFile
from isycode.streaming import StreamError
from isycode.tui import TUIApp, plain_text
from isycode.tui_app_menu import _clear_cmd
from isycode.turn_resume import (
    InterruptedTurn,
    MAX_RESUME_BYTES,
    load_interrupted,
    save_interrupted,
)
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


def _patch_no_wait(monkeypatch) -> list[float]:
    waits: list[float] = []

    async def no_wait(delay: float) -> None:
        waits.append(delay)

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    return waits


def test_auto_continue_carries_tool_result_and_persists_followup(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "target.py").write_text("MARKER_FLOWSIGHT_42 = True\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    dispatches: list[str] = []
    phase = {"step": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        phase["step"] += 1
        if phase["step"] == 1:
            return {
                "text": "Reading target.py first.",
                "tool_calls": [
                    {
                        "id": "call_read_1",
                        "function": {
                            "name": "workspace_read",
                            "arguments": '{"path":"target.py"}',
                        },
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            }
        if phase["step"] == 2:
            raise StreamError("provider returned HTTP 400", status=400)
        return {
            "text": "Finished polishing FlowSight.",
            "tool_calls": [],
            "usage": {"prompt_tokens": 30, "completion_tokens": 15},
        }

    orig_dispatch = TUIApp._dispatch_chat_tool

    async def spy_dispatch(self, call):
        dispatches.append(call.get("id", ""))
        return await orig_dispatch(self, call)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool", spy_dispatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            await app._run_chat("Polish FlowSight")
            sid = app._active_chat_session_id
            assert sid
            assert app._interrupted_turn is not None
            resume_path = app._session_context_file().resume_path
            assert resume_path.exists()
            assert dispatches == ["call_read_1"]
            assert app._history == []

            await app._run_chat("CONTINUA")
            await pilot.pause()

            # Tool was NOT executed a second time.
            assert dispatches == ["call_read_1"]
            assert len(app._tool_history) == 1

            # Request sent to provider contained original prompt, tool result marker, and followup.
            last_serialized = json.dumps(requests[-1], ensure_ascii=False)
            assert "Polish FlowSight" in last_serialized
            assert "MARKER_FLOWSIGHT_42" in last_serialized
            assert "CONTINUA" in last_serialized
            assert requests[-1][-1] == {"role": "user", "content": "CONTINUA"}

            # Saved session transcript keeps [prompt, followup, answer].
            outcome, stored = app._chat_session_owner.resume(sid)
            assert outcome.decision == "ALLOW" and stored is not None
            assert [(m["role"], m["content"]) for m in stored.messages] == [
                ("user", "Polish FlowSight"),
                ("user", "CONTINUA"),
                ("assistant", "Finished polishing FlowSight."),
            ]
            assert app._interrupted_turn is None
            assert not resume_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_interrupted_turn_survives_restart_and_auto_continues(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "notes.py").write_text("RESTART_SURVIVAL_MARKER = 99\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    dispatches: list[str] = []
    state = {"mode": "interrupt", "calls": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        state["calls"] += 1
        if state["mode"] == "interrupt":
            if state["calls"] == 1:
                return {
                    "text": "Inspecting notes.py.",
                    "tool_calls": [
                        {
                            "id": "call_restart_1",
                            "function": {
                                "name": "workspace_read",
                                "arguments": '{"path":"notes.py"}',
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 8},
                }
            raise StreamError("provider returned HTTP 400", status=400)
        return {
            "text": "Resumed after restart cleanly.",
            "tool_calls": [],
            "usage": {"prompt_tokens": 25, "completion_tokens": 12},
        }

    orig_dispatch = TUIApp._dispatch_chat_tool

    async def spy_dispatch(self, call):
        dispatches.append(call.get("id", ""))
        return await orig_dispatch(self, call)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool", spy_dispatch)

    async def scenario():
        app1 = TUIApp()
        async with app1.run_test(size=(120, 40)) as pilot:
            await app1.wait_for_ready()
            await pilot.pause()
            await app1._run_chat("Check notes.py")
            sid = app1._active_chat_session_id
            assert sid
            assert app1._interrupted_turn is not None
            resume_path = app1._session_context_file().resume_path
            assert resume_path.exists()
            assert dispatches == ["call_restart_1"]

        # Brand-new TUIApp simulates process restart.
        state["mode"] = "continue"
        app2 = TUIApp()
        async with app2.run_test(size=(120, 40)) as pilot:
            await app2.wait_for_ready()
            await pilot.pause()
            await app2._resume_chat_session(sid)
            await pilot.pause()

            lane = app2._active_lane()
            assert lane.interrupted_turn is not None
            assert lane.interrupted_turn.prompt == "Check notes.py"
            assert "call_restart_1" in lane.interrupted_turn.executed_tools

            transcript = "\n".join(plain_text(w) for w in app2.query_one("ChatArea").walk_children())
            assert "/resume" in transcript

            await app2._run_chat("CONTINUA")
            await pilot.pause()

            # Tool was NOT re-run after restart; its marker reached the provider.
            assert dispatches == ["call_restart_1"]
            last_serialized = json.dumps(requests[-1], ensure_ascii=False)
            assert "Check notes.py" in last_serialized
            assert "RESTART_SURVIVAL_MARKER" in last_serialized
            assert "CONTINUA" in last_serialized

            outcome, stored = app2._chat_session_owner.resume(sid)
            assert outcome.decision == "ALLOW" and stored is not None
            assert [(m["role"], m["content"]) for m in stored.messages] == [
                ("user", "Check notes.py"),
                ("user", "CONTINUA"),
                ("assistant", "Resumed after restart cleanly."),
            ]
            assert not resume_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_multi_failure_continuation_preserves_followups_and_pops_history(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "data.txt").write_text("MULTI_FAIL_MARKER\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    step = {"n": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        step["n"] += 1
        if step["n"] == 1:
            return {
                "text": "",
                "tool_calls": [
                    {
                        "id": "call_multi",
                        "function": {
                            "name": "workspace_read",
                            "arguments": '{"path":"data.txt"}',
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        if step["n"] in (2, 3):
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "Third time works.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            await app._run_chat("Read data.txt")
            assert app._interrupted_turn is not None
            assert app._history == []

            # First continuation also fails: history must be cleanly popped (both prompt and followup).
            await app._run_chat("CONTINUA 1")
            assert app._interrupted_turn is not None
            assert app._interrupted_turn.prompt == "Read data.txt"
            assert app._interrupted_turn.followups == ["CONTINUA 1"]
            assert app._history == []
            assert app._retry_prompt == "CONTINUA 1"

            # Second continuation succeeds: all user messages persisted in order.
            await app._run_chat("CONTINUA 2")
            sid = app._active_chat_session_id
            outcome, stored = app._chat_session_owner.resume(sid)
            assert outcome.decision == "ALLOW" and stored is not None
            assert [(m["role"], m["content"]) for m in stored.messages] == [
                ("user", "Read data.txt"),
                ("user", "CONTINUA 1"),
                ("user", "CONTINUA 2"),
                ("assistant", "Third time works."),
            ]
            last_serialized = json.dumps(requests[-1], ensure_ascii=False)
            assert "MULTI_FAIL_MARKER" in last_serialized
            assert "CONTINUA 1" in last_serialized
            assert "CONTINUA 2" in last_serialized

    with capsys.disabled():
        asyncio.run(scenario())


def test_stale_and_malformed_resume_files_return_none(tmp_path):
    resume_path = tmp_path / "sess.resume.json"
    turn = InterruptedTurn(
        prompt="Original task",
        messages=[{"role": "user", "content": "Original task"}],
        partial_text="partial",
        partial_reasoning="reason",
        executed_tools={"c1": "ok"},
        denied_tools={"c2"},
        created_at=1.0,
        error_reason="stream_error",
        tool_history_start=2,
        followups=["CONTINUA"],
    )
    assert save_interrupted(resume_path, turn, persisted_messages=4) is True
    assert resume_path.exists()

    # Exact persisted_messages loads and resets created_at.
    before = time.monotonic()
    loaded = load_interrupted(resume_path, expected_persisted_messages=4)
    assert loaded is not None
    assert loaded.prompt == "Original task"
    assert loaded.messages == [{"role": "user", "content": "Original task"}]
    assert loaded.executed_tools == {"c1": "ok"}
    assert loaded.denied_tools == {"c2"}
    assert loaded.tool_history_start == 2
    assert loaded.followups == ["CONTINUA"]
    assert loaded.created_at >= before - 1.0 and loaded.created_at != 1.0

    # Stale persisted_messages count is rejected.
    assert load_interrupted(resume_path, expected_persisted_messages=5) is None
    assert load_interrupted(resume_path, expected_persisted_messages=3) is None
    assert load_interrupted(resume_path, expected_persisted_messages=True) is None  # type: ignore[arg-type]

    # Malformed payloads never crash and always return None.
    bad_payloads = [
        "{not json",
        json.dumps([1, 2, 3]),
        json.dumps({"version": 999, "persisted_messages": 4, "turn": turn.to_state()}),
        json.dumps({"version": 1, "persisted_messages": "4", "turn": turn.to_state()}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": 123, "messages": [{"role": "user"}]}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": []}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": [{"role": 1}]}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": [{"role": "user"}], "executed_tools": {"a": 1}}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": [{"role": "user"}], "denied_tools": [123]}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": [{"role": "user"}], "tool_history_start": True}}),
        json.dumps({"version": 1, "persisted_messages": 4, "turn": {"prompt": "ok", "messages": [{"role": "user"}], "followups": [42]}}),
    ]
    for raw in bad_payloads:
        resume_path.write_text(raw, encoding="utf-8")
        assert load_interrupted(resume_path, expected_persisted_messages=4) is None

    # Oversized snapshot (> 8 MiB) is skipped and removes any stale file.
    assert save_interrupted(resume_path, turn, persisted_messages=4) is True
    assert resume_path.exists()
    huge = InterruptedTurn(
        prompt="huge",
        messages=[{"role": "user", "content": "x" * (MAX_RESUME_BYTES + 1024)}],
    )
    assert save_interrupted(resume_path, huge, persisted_messages=4) is False
    assert not resume_path.exists()

    # Missing file returns None.
    assert load_interrupted(tmp_path / "missing.resume.json", expected_persisted_messages=0) is None


def test_append_interrupted_keeps_tail_and_collapses_blank_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    ctx = SessionContextFile(tmp_path, "sess-excerpt")

    head_marker = "START_OF_DIAGNOSIS_HEAD"
    tail_marker = "FINAL_DIAGNOSIS_CONCLUSION_AT_TAIL"
    reasoning_tail = "LATEST_REASONING_DECISION_AT_TAIL"
    long_answer = (
        f"{head_marker}\n\n\n\n\nStep 1 output.\n\n\n\n"
        + ("middle filler line\n" * 350)
        + f"\n\n\n\n{tail_marker}"
    )
    long_reasoning = ("earlier thought\n\n\n\n" * 150) + reasoning_tail

    assert ctx.append_interrupted(
        "stream_error",
        provider="nvidia",
        model="test-model",
        partial_text=long_answer,
        partial_reasoning=long_reasoning,
        error_reason="network timeout",
    )
    content = ctx.path.read_text(encoding="utf-8")
    assert head_marker in content
    assert tail_marker in content
    assert "…[middle omitted]…" in content
    assert reasoning_tail in content
    assert "…[earlier omitted]…" in content
    assert "\n\n\n" not in content

    # Verify bounded sizes inside the recorded sections.
    _, _, after_answer = content.partition("Partial answer:\n")
    assert len(after_answer.strip()) <= MAX_FIELD_CHARS
    _, _, after_reason = content.partition("Partial reasoning:\n")
    reason_section, _, _ = after_reason.partition("\n\nPartial answer:\n")
    assert len(reason_section.strip()) <= MAX_REASONING_CHARS


def test_anthropic_to_anthropic_merges_consecutive_user_messages():
    # String + string user messages merge cleanly.
    _, conv1 = to_anthropic([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Polish FlowSight"},
        {"role": "user", "content": "CONTINUA"},
    ])
    assert conv1 == [{"role": "user", "content": "Polish FlowSight\n\nCONTINUA"}]

    # Tool result (becomes user block list) + string followup merges into one user message.
    _, conv2 = to_anthropic([
        {"role": "user", "content": "Polish FlowSight"},
        {
            "role": "assistant",
            "content": "Reading.",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "workspace_read", "arguments": '{"path":"a.py"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "file_body"},
        {"role": "user", "content": "CONTINUA"},
    ])
    assert len(conv2) == 3
    assert [m["role"] for m in conv2] == ["user", "assistant", "user"]
    assert conv2[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": "file_body"},
        {"type": "text", "text": "CONTINUA"},
    ]

    # Multimodal content list + string followup merges into one user block list.
    _, conv3 = to_anthropic([
        {"role": "user", "content": [{"type": "text", "text": "First"}]},
        {"role": "user", "content": "Second"},
    ])
    assert conv3 == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "First"},
                {"type": "text", "text": "Second"},
            ],
        }
    ]


def test_clear_command_removes_resume_file(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "file.py").write_text("x = 1\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    calls = {"n": 0}

    async def complete(provider, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "text": "",
                "tool_calls": [
                    {
                        "id": "call_clear_1",
                        "function": {
                            "name": "workspace_read",
                            "arguments": '{"path":"file.py"}',
                        },
                    }
                ],
            }
        raise StreamError("provider returned HTTP 400", status=400)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            await app._run_chat("Read file.py")
            resume_path = app._session_context_file().resume_path
            assert app._interrupted_turn is not None
            assert resume_path.exists()

            await _clear_cmd(app, "")
            await pilot.pause()

            assert app._interrupted_turn is None
            assert not resume_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())
