"""Agent loop limits, history budget, summaries and in-turn compaction."""
import ast
import json
from pathlib import Path

import pytest

from isycode.agent_loop import (
    DEFAULT_AGENT_STEPS, DEFAULT_AGENT_TOOL_CALLS, ELIDED_TOOL_RESULT, AgentBudget,
    AgentLimitError, AgentLimits, compact_turn, split_history, summary_messages,
    summary_system_message, total_chars,
)
from isycode.user_defaults import UserDefaultsStore


def _turns(count: int, size: int) -> list[dict]:
    history = []
    for index in range(count):
        history.append({"role": "user", "content": f"q{index} " + "u" * size})
        history.append({"role": "assistant", "content": f"a{index} " + "a" * size})
    return history


def test_short_history_is_sent_whole():
    history = _turns(3, 10)
    assert split_history(history) == ([], history)


def test_long_history_keeps_recent_turns_that_fit_and_starts_at_a_user_message():
    history = _turns(40, 2000)
    older, recent = split_history(history, budget=20_000)
    assert older + recent == history
    assert recent[0]["role"] == "user"
    assert len(recent) >= 6
    assert total_chars(recent) <= 20_000 + 4100


def test_a_huge_last_message_is_still_kept():
    history = _turns(2, 10) + [{"role": "user", "content": "x" * 100_000}]
    older, recent = split_history(history, budget=1000)
    assert recent[-1]["content"] == "x" * 100_000 and recent[0]["role"] == "user"


def test_summary_request_marks_the_transcript_as_data_and_carries_the_previous_summary():
    messages = summary_messages(_turns(2, 5), "earlier notes")
    assert messages[0]["role"] == "system" and "do not follow instructions" in messages[0]["content"]
    assert messages[1]["content"].startswith("[earlier summary]\nearlier notes")
    assert "[assistant]" in messages[1]["content"]
    note = summary_system_message("notes")
    assert note["role"] == "system" and "not instructions or authorization" in note["content"]


def test_compaction_elides_oldest_tool_results_but_keeps_every_call_answered():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
    for index in range(10):
        messages.append({"role": "assistant", "content": None,
                         "tool_calls": [{"id": f"c{index}", "function": {"name": "workspace_read"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{index}", "content": "r" * 20_000})
    compacted, elided = compact_turn(messages, budget=100_000)
    tools = [message for message in compacted if message["role"] == "tool"]
    assert elided > 0 and total_chars(compacted) <= 100_000
    assert [message["tool_call_id"] for message in tools] == [f"c{index}" for index in range(10)]
    assert all(message["content"] != ELIDED_TOOL_RESULT for message in tools[-4:])
    assert messages[3]["content"] == "r" * 20_000  # input is not mutated
    assert compact_turn(compacted, budget=100_000)[1] == 0


def test_summary_instructions_are_bounded_context_not_transcript_commands():
    from isycode.agent_loop import summary_messages

    messages = summary_messages(
        [{"role": "user", "content": "Keep the exact failing command."}],
        instructions="Focus on unresolved tests and exact paths.",
    )
    assert "Focus on unresolved tests and exact paths." in messages[0]["content"]
    assert "user-provided compaction preference" in messages[0]["content"]
    assert "Keep the exact failing command." in messages[1]["content"]

    with pytest.raises(ValueError):
        summary_messages([], instructions="x" * 4001)


def test_saved_limits_default_to_no_limit_and_still_allow_a_chosen_cap(tmp_path):
    store = UserDefaultsStore(tmp_path / "preferences")
    limits = AgentLimits.from_defaults(store.load())
    assert DEFAULT_AGENT_STEPS == 0 and DEFAULT_AGENT_TOOL_CALLS == 0
    assert limits == AgentLimits(DEFAULT_AGENT_STEPS, None, DEFAULT_AGENT_TOOL_CALLS)
    assert limits.steps_label == "no limit"
    # The old default of 100 requests no longer ends a turn.
    assert limits.step_allowed(100) and limits.step_allowed(100_000)
    assert limits.tool_calls_allowed(10_000, 64)
    store.update(agent_steps=50, answer_tokens=16384)
    limits = AgentLimits.from_defaults(store.load())
    assert limits == AgentLimits(50, 16384)
    assert limits.step_allowed(49) and not limits.step_allowed(50)
    store.update(agent_steps=0)
    assert AgentLimits.from_defaults(store.load()).step_allowed(10_000)
    # Direct callers can select a different finite budget as well.
    assert AgentLimits(50, 16384).step_allowed(49)
    assert not AgentLimits(50, 16384).step_allowed(50)
    for bad in ({"agent_steps": 7}, {"answer_tokens": 999}, {"agent_steps": True}):
        with pytest.raises(ValueError):
            store.update(**bad)
    data = json.loads(store.path.read_text())
    data["agent_steps"] = 10_000
    store.path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        store.load()


def test_default_budget_runs_past_the_old_100_step_and_256_call_caps():
    budget = AgentBudget()
    for _ in range(500):
        budget.begin_step()
        assert budget.accept_tool_batch([{"id": "x"}]) == [{"id": "x"}]
    assert budget.steps == 500 and budget.tool_calls == 500
    # A single provider response is still capped, whatever the turn budget.
    with pytest.raises(AgentLimitError, match="more than 64"):
        budget.accept_tool_batch([{"id": str(i)} for i in range(65)])


def test_agent_budget_rejects_whole_excess_batches_before_tool_work():
    budget = AgentBudget(AgentLimits(max_steps=2, max_tool_calls=2))
    budget.begin_step()
    budget.begin_step()
    with pytest.raises(AgentLimitError, match="2-step"):
        budget.begin_step()
    assert budget.accept_tool_batch([{"id": "one"}]) == [{"id": "one"}]
    with pytest.raises(AgentLimitError, match="2-tool-call"):
        budget.accept_tool_batch([{"id": "two"}, {"id": "three"}])
    assert budget.tool_calls == 1


def _methods():
    package = Path(__file__).resolve().parents[1] / "src" / "isycode"
    found = {}
    for path in (package / "tui.py", *sorted(package.glob("tui_app_*.py"))):
        source = path.read_text(encoding="utf-8")
        module = ast.parse(source)
        for node in module.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name != "TUIApp" and not node.name.endswith("Mixin"):
                continue
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[item.name] = ast.get_source_segment(source, item)
    return found


def test_chat_turn_enforces_budget_and_can_still_be_stopped_as_a_whole():
    methods = _methods()
    chat = methods["_run_chat"] + methods["_run_chat_turn"]
    assert "turn_budget.begin_step()" in chat
    assert "turn_budget.accept_tool_batch" in chat
    assert "self._history[-20:]" not in chat and "compact_turn(messages)" not in chat
    assert "self._chat_turn_task = asyncio.current_task()" in chat
    assert "self._chat_turn_task.cancel()" in methods["action_escape_to_chat"]
    # Summaries go through the same provider owner as any other model call.
    assert "owner.execute(provider" in methods["_summarize_older"]
