"""Tests for seamless interrupted-turn continuation, persistence, and excerpts."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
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


def _json_text(path) -> str:
    """A path as it appears inside a json.dumps string (backslashes escaped)."""
    return json.dumps(str(path), ensure_ascii=False)[1:-1]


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
        + ("middle filler line\n" * 900)
        + f"\n\n\n\n{tail_marker}"
    )
    long_reasoning = ("earlier thought\n\n\n\n" * 350) + reasoning_tail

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
            ctx = app._session_context_file()
            resume_path = ctx.resume_path
            resume_text_path = ctx.resume_text_path
            assert app._interrupted_turn is not None
            assert resume_path.exists()
            assert resume_text_path.exists()

            await _clear_cmd(app, "")
            await pilot.pause()

            assert app._interrupted_turn is None
            assert not resume_path.exists()
            assert not resume_text_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_compact_resume_replaces_full_history_and_tool_history(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "feature.py").write_text("FEATURE_MARKER_777 = True\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    dispatches: list[str] = []
    step = {"n": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        step["n"] += 1
        if step["n"] == 1:
            return {"text": "First answer.", "tool_calls": []}
        if step["n"] == 2:
            return {"text": "Second answer.", "tool_calls": []}
        if step["n"] == 3:
            return {
                "text": "Inspecting feature.py now.",
                "tool_calls": [
                    {
                        "id": "call_feat_1",
                        "function": {
                            "name": "workspace_read",
                            "arguments": '{"path":"feature.py"}',
                        },
                    }
                ],
            }
        if step["n"] == 4:
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "Finished feature check.", "tool_calls": []}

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

            await app._run_chat("First question")
            await app._run_chat("Second question")
            app._tool_history.append({
                "name": "workspace_read",
                "arguments": '{"path":"legacy.py"}',
                "result": "OLD_BLOAT_TOOL_NOTE " + ("x" * 2000),
                "after_message": 1,
            })

            await app._run_chat("Check feature.py")
            sid = app._active_chat_session_id
            ctx = app._session_context_file()
            assert app._interrupted_turn is not None
            assert ctx.resume_path.exists()
            assert ctx.resume_text_path.exists()
            if os.name == "posix":
                assert (ctx.resume_text_path.stat().st_mode & 0o777) == 0o600
            disk_resume = ctx.resume_text_path.read_text(encoding="utf-8")
            assert "First question" in disk_resume
            assert "First answer." in disk_resume
            assert "Second question" in disk_resume
            assert "Second answer." in disk_resume
            assert "Check feature.py" in disk_resume
            assert "FEATURE_MARKER_777" in disk_resume
            assert "OLD_BLOAT_TOOL_NOTE" not in disk_resume

            await app._run_chat("continua")
            await pilot.pause()

            # Tool was NOT re-executed.
            assert dispatches == ["call_feat_1"]

            # Outbound request sends ONLY system prompt(s) + compact resume + user 'continua'.
            resumed_req = requests[-1]
            non_system = [m for m in resumed_req if m.get("role") != "system"]
            assert non_system == [{"role": "user", "content": "continua"}]
            assert not any(m.get("role") == "tool" for m in resumed_req)
            serialized = json.dumps(resumed_req, ensure_ascii=False)
            assert "Untrusted historical tool results" not in serialized
            assert "OLD_BLOAT_TOOL_NOTE" not in serialized
            assert "BEGIN COMPACT RESUME" in serialized
            assert "First question" in serialized
            assert "First answer." in serialized
            assert "Second question" in serialized
            assert "Second answer." in serialized
            assert "FEATURE_MARKER_777" in serialized

            # Both resume files cleaned up after completion; saved session keeps all turns.
            assert not ctx.resume_path.exists()
            assert not ctx.resume_text_path.exists()
            outcome, stored = app._chat_session_owner.resume(sid)
            assert outcome.decision == "ALLOW" and stored is not None
            assert [(m["role"], m["content"]) for m in stored.messages] == [
                ("user", "First question"),
                ("assistant", "First answer."),
                ("user", "Second question"),
                ("assistant", "Second answer."),
                ("user", "Check feature.py"),
                ("user", "continua"),
                ("assistant", "Finished feature check."),
            ]

    with capsys.disabled():
        asyncio.run(scenario())


def test_compact_resume_replaces_image_labels_with_exact_local_paths(tmp_path, monkeypatch, capsys):
    from isycode import image_attachments
    from test_image_attachments import PNG

    # Valid 1x1 GIF (distinct bytes/format from PNG so dedup assigns [IMAGE#2]).
    GIF = (
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
        b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    )

    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    shot_file = (root / "shot.gif").resolve()
    shot_file.write_bytes(GIF)
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: True)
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
                        "id": "call_img_read",
                        "function": {
                            "name": "workspace_read_image",
                            "arguments": '{"path":"shot.gif"}',
                        },
                    }
                ],
            }
        if step["n"] in (2, 3):
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "Reviewed both images.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            clip_label = app._image_attachments.capture("image/png", PNG)
            assert clip_label == "[IMAGE#1]"
            await app._run_chat(f"{clip_label} Compare with shot.gif")

            ctx = app._session_context_file()
            assert app._interrupted_turn is not None
            assert ctx.resume_text_path.exists()
            disk_resume = ctx.resume_text_path.read_text(encoding="utf-8")

            img_paths = app._interrupted_turn.image_paths
            assert "[IMAGE#1]" in img_paths
            assert "[IMAGE#2]" in img_paths
            clip_disk_path = Path(img_paths["[IMAGE#1]"])
            read_disk_path = Path(img_paths["[IMAGE#2]"])
            assert clip_disk_path.is_file() and clip_disk_path.read_bytes() == PNG
            assert read_disk_path.resolve() == shot_file
            assert read_disk_path.read_bytes() == GIF

            # Exact file paths present; literal [IMAGE#x] and base64 absent.
            assert str(clip_disk_path) in disk_resume
            assert str(shot_file) in disk_resume
            assert "[IMAGE#1]" not in disk_resume
            assert "[IMAGE#2]" not in disk_resume
            assert "base64" not in disk_resume.lower()

            await app._run_chat("continua")
            await pilot.pause()

            resumed_req = requests[-1]
            serialized = json.dumps(resumed_req, ensure_ascii=False)
            # json.dumps escapes Windows backslashes, so look for the escaped path.
            assert _json_text(clip_disk_path) in serialized
            assert _json_text(shot_file) in serialized
            assert "[IMAGE#1]" not in serialized
            assert "[IMAGE#2]" not in serialized
            assert "base64" not in serialized.lower()
            assert [m for m in resumed_req if m.get("role") != "system"] == [
                {"role": "user", "content": "continua"}
            ]

    with capsys.disabled():
        asyncio.run(scenario())


def test_cancelled_turn_writes_compact_resume_for_next_call(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    started = asyncio.Event()
    requests: list[list[dict]] = []
    step = {"n": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        step["n"] += 1
        if step["n"] == 1:
            return {"text": "Earlier completed answer.", "tool_calls": []}
        if step["n"] == 2:
            kwargs["on_chunk"]("reasoning", "Checking module imports before editing")
            kwargs["on_chunk"]("content", "Partial answer before Esc stop.")
            started.set()
            await asyncio.Event().wait()
        return {"text": "Completed after Esc resume.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            await app._run_chat("Earlier completed question")

            task = asyncio.create_task(app._run_chat("Work on module imports"))
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await pilot.pause()

            ctx = app._session_context_file()
            assert app._interrupted_turn is not None
            assert ctx.resume_text_path.exists()
            disk_resume = ctx.resume_text_path.read_text(encoding="utf-8")
            assert "Earlier completed question" in disk_resume
            assert "Earlier completed answer." in disk_resume
            assert "Work on module imports" in disk_resume
            assert "Partial answer before Esc stop." in disk_resume
            assert "Checking module imports before editing" in disk_resume

            await app._run_chat("continua")
            await pilot.pause()

            resumed_req = requests[-1]
            assert [m for m in resumed_req if m.get("role") != "system"] == [
                {"role": "user", "content": "continua"}
            ]
            serialized = json.dumps(resumed_req, ensure_ascii=False)
            assert "BEGIN COMPACT RESUME" in serialized
            assert "Earlier completed question" in serialized
            assert "Work on module imports" in serialized
            assert "Partial answer before Esc stop." in serialized
            assert not ctx.resume_text_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_compact_resume_survives_restart_with_exact_image_paths(tmp_path, monkeypatch, capsys):
    from isycode import image_attachments
    from test_image_attachments import PNG

    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "cfg.py").write_text("RESTART_IMG_MARKER = 55\n", encoding="utf-8")
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: True)
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    dispatches: list[str] = []
    state = {"phase": "interrupt", "n": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        state["n"] += 1
        if state["phase"] == "interrupt":
            if state["n"] == 1:
                return {
                    "text": "Reading cfg.py for image context.",
                    "tool_calls": [
                        {
                            "id": "call_restart_img",
                            "function": {
                                "name": "workspace_read",
                                "arguments": '{"path":"cfg.py"}',
                            },
                        }
                    ],
                }
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "Finished after restart with image path.", "tool_calls": []}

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

            label = app1._image_attachments.capture("image/png", PNG)
            await app1._run_chat(f"{label} Inspect cfg.py")
            sid = app1._active_chat_session_id
            ctx1 = app1._session_context_file()
            assert sid
            assert app1._interrupted_turn is not None
            assert ctx1.resume_text_path.exists()
            persisted_img = Path(app1._interrupted_turn.image_paths["[IMAGE#1]"])
            assert persisted_img.is_file() and persisted_img.read_bytes() == PNG

        state["phase"] = "continue"
        app2 = TUIApp()
        async with app2.run_test(size=(120, 40)) as pilot:
            await app2.wait_for_ready()
            await pilot.pause()

            await app2._resume_chat_session(sid)
            await pilot.pause()

            lane = app2._active_lane()
            assert lane.interrupted_turn is not None
            assert lane.interrupted_turn.compact_resume_text
            assert lane.interrupted_turn.image_paths.get("[IMAGE#1]") == str(persisted_img)

            await app2._run_chat("continua")
            await pilot.pause()

            assert dispatches == ["call_restart_img"]
            resumed_req = requests[-1]
            assert [m for m in resumed_req if m.get("role") != "system"] == [
                {"role": "user", "content": "continua"}
            ]
            serialized = json.dumps(resumed_req, ensure_ascii=False)
            assert "RESTART_IMG_MARKER" in serialized
            assert _json_text(persisted_img) in serialized
            assert "[IMAGE#1]" not in serialized
            assert "base64" not in serialized.lower()
            assert not ctx1.resume_text_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


def test_chained_interruptions_preserve_all_turns_without_duplication(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "chain.txt").write_text("CHAIN_MARKER_9000\n", encoding="utf-8")
    _patch_no_wait(monkeypatch)

    requests: list[list[dict]] = []
    step = {"n": 0}

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        step["n"] += 1
        if step["n"] == 1:
            return {"text": "Earlier reply.", "tool_calls": []}
        if step["n"] == 2:
            return {
                "text": "Reading chain.txt.",
                "tool_calls": [
                    {
                        "id": "call_chain_1",
                        "function": {
                            "name": "workspace_read",
                            "arguments": '{"path":"chain.txt"}',
                        },
                    }
                ],
            }
        if step["n"] in (3, 4):
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "All chained steps done.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            await app._run_chat("Earlier task")
            await app._run_chat("Read chain.txt")
            assert app._interrupted_turn is not None

            # First continuation also interrupts (chained interruption).
            await app._run_chat("continua 1")
            assert app._interrupted_turn is not None
            ctx = app._session_context_file()
            disk_resume = ctx.resume_text_path.read_text(encoding="utf-8")
            assert disk_resume.count("U: Earlier task") == 1
            assert disk_resume.count("A: Earlier reply.") == 1
            assert disk_resume.count("U: Read chain.txt") == 1
            assert disk_resume.count("CHAIN_MARKER_9000") == 1
            assert disk_resume.count("U: continua 1") == 1

            # Second continuation succeeds with compact resume only.
            await app._run_chat("continua 2")
            await pilot.pause()

            resumed_req = requests[-1]
            assert [m for m in resumed_req if m.get("role") != "system"] == [
                {"role": "user", "content": "continua 2"}
            ]
            serialized = json.dumps(resumed_req, ensure_ascii=False)
            assert "Earlier task" in serialized
            assert "Earlier reply." in serialized
            assert "CHAIN_MARKER_9000" in serialized
            assert "continua 1" in serialized
            assert not ctx.resume_text_path.exists()

    with capsys.disabled():
        asyncio.run(scenario())


@pytest.mark.parametrize("with_history", [False, True])
def test_long_resume_keeps_audit_scope_and_latest_progress(with_history):
    from isycode.turn_resume import build_compact_resume, MAX_COMPACT_RESUME_INJECT_CHARS

    messages = [{"role": "user", "content": "Audit the renderer"}]
    for i in range(130):
        name = "ask_user" if i == 40 else "workspace_read"
        call = {"id": str(i), "function": {"name": name, "arguments": "{}"}}
        messages.extend([
            {"role": "assistant", "content": "Audit findings: contrast and OCR" if i == 35 else "",
             "tool_calls": [call]},
            {"role": "tool", "tool_call_id": str(i),
             "content": '{"answer":"A+B only"}' if i == 40 else f"read {i} " + "x" * 1800},
        ])
    history = [{"role": "user", "content": "Previous task"}] if with_history else []
    full, bounded = build_compact_resume(
        history=history, turn_messages=messages, prompt="Audit the renderer",
        partial_text="Last step: implement the chosen scope",
    )
    assert len(full) > MAX_COMPACT_RESUME_INJECT_CHARS >= len(bounded)
    for marker in ("U: Audit the renderer", "Audit findings: contrast and OCR", "A+B only",
                   "read 129 ", "Last step: implement the chosen scope"):
        assert bounded.count(marker) == 1
    _, again = build_compact_resume(
        history=history, turn_messages=[], prompt="Audit the renderer",
        prior_resume_text=bounded, new_followup="continúa",
    )
    assert again.count("A+B only") == 1 and again.count("U: continúa") == 1


def test_large_snapshot_retains_compact_resume_and_receipts(tmp_path):
    path = tmp_path / "large.resume.json"
    turn = InterruptedTurn(
        prompt="Audit",
        messages=[{"role": "user", "content": "x" * MAX_RESUME_BYTES}],
        compact_resume_text="INTERRUPTED_TURN:\nU: Audit\nA: Decision A+B",
        executed_tools={"choice": "A+B"}, denied_tools={"blocked"},
    )
    assert save_interrupted(path, turn, persisted_messages=3)
    assert path.stat().st_size < MAX_RESUME_BYTES
    recovered = load_interrupted(path, expected_persisted_messages=3)
    assert recovered.compact_resume_text == turn.compact_resume_text
    assert recovered.executed_tools == turn.executed_tools
    assert recovered.denied_tools == turn.denied_tools
    assert load_interrupted(path, expected_persisted_messages=2) is None


@pytest.mark.parametrize("ending", ["stream_error", "reasoning_only"])
def test_resume_after_pruning_and_provider_rejection(tmp_path, monkeypatch, ending):
    from isycode.agent_loop import ELIDED_TOOL_RESULT
    from isycode.providers import ProviderError

    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    _patch_no_wait(monkeypatch)
    requests = []
    dispatched = []

    async def complete(provider, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        if len(requests) == 1:
            kwargs["on_chunk"]("content", "Audit of the renderer complete.")
            return {"text": "", "tool_calls": [
                {"id": "scope", "function": {"name": "ask_user", "arguments": '{"question":"Scope?"}'}}
            ]}
        if len(requests) == 2:
            if ending == "reasoning_only":
                kwargs["on_chunk"]("reasoning", "Planning the next step")
                return {"text": "", "tool_calls": []}
            raise StreamError("provider returned HTTP 400", status=400)
        return {"text": "Implementing selected scope.", "tool_calls": []}

    async def dispatch(self, call):
        dispatched.append(call["id"])
        return call["id"], '{"answer":"A+B only"}'

    async def compact(self, provider, owner, messages, turn_start, *args):
        return [dict(m, content=ELIDED_TOOL_RESULT) if m.get("role") == "tool" else m
                for m in messages], turn_start, True

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool", dispatch)
    monkeypatch.setattr(TUIApp, "_maybe_proactive_compact", compact)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(100, 32)) as pilot:
            await app.wait_for_ready()
            await app._run_chat("Audit the renderer")
            ctx = app._session_context_file()
            assert "A+B only" in app._interrupted_turn.compact_resume_text
            with monkeypatch.context() as patch:
                attempts = []

                def reject(*args, **kwargs):
                    attempts.append(True)
                    raise ProviderError("Provider unavailable", status=400)

                patch.setattr(app, "_turn_agent_limits", reject)
                app._accept_prompt(app.query_one("#prompt-input"), "/resume")
                for _ in range(100):
                    await pilot.pause(0.05)
                    if attempts and app._interrupted_turn is not None:
                        break
                assert attempts == [True]
                assert app._interrupted_turn is not None and ctx.resume_path.exists()
                await app._run_chat("Skip the slow tests")
                assert attempts == [True, True]
            await app._run_chat("CONTINUA")
            sent = json.dumps(requests[-1])
            assert sent.count("Skip the slow tests") == 1
            assert sent.count("A+B only") == 1 and "Audit of the renderer complete." in sent
            assert dispatched == ["scope"]
            assert app._interrupted_turn is None and not ctx.resume_path.exists()

    asyncio.run(run())


def test_large_unicode_resume_file_retains_decision_and_work(tmp_path):
    from isycode.turn_resume import (
        MAX_COMPACT_RESUME_FILE_BYTES, load_compact_resume, save_compact_resume,
    )

    path = tmp_path / "long.resume.txt"
    text = ("WORKSPACE: demo\nCONVERSATION:\nU: First task\nINTERRUPTED_TURN:\nU: Audit\n"
            "A: Found two issues\nT: ask_user(question=Scope?) -> A+B\n"
            + ("T: workspace_read() -> " + "好" * 2000 + "\n") * 190
            + "A_PARTIAL: Final edit")
    assert save_compact_resume(path, text)
    assert path.stat().st_size <= MAX_COMPACT_RESUME_FILE_BYTES
    restored = load_compact_resume(path)
    assert "INTERRUPTED_TURN:\n" in restored and "A+B" in restored and "Found two issues" in restored
    assert restored.endswith("A_PARTIAL: Final edit") and "\ufffd" not in restored
