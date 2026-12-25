"""A long turn stays inside its budget: older messages become a checkpoint, without a model."""
from __future__ import annotations

import asyncio
import json
import stat
import sys

import pytest

import core.agent.run as run_module
from core import isycompact
from core.mincmd import compact_history, estimate_tokens
from tests.test_swarm2_core import _make_agent, _SequenceProvider

REPO_BINARY = isycompact.binary_path()


def _long_turn(steps: int, size: int = 700) -> list[dict]:
    """Every result is already short, so shortening results cannot help."""
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "arregla ide/core/pago.py y corre las pruebas"}]
    for n in range(steps):
        messages += [{"role": "assistant", "content": f"Paso {n}: reviso el módulo {n}.", "tool_calls": [
                          {"id": f"c{n}", "type": "function", "function": {"name": "read", "arguments": json.dumps({"path": f"ide/core/m{n}.py"})}}]},
                     {"role": "tool", "tool_call_id": f"c{n}", "content": f"def f{n}(): pass # " + "x" * size}]
    return messages


@pytest.fixture
def fake_engine(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("the fake engine is a script with a shebang")
    fake = tmp_path / "isycompact-fake"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "messages = json.load(sys.stdin)\n"
        "if sys.argv[1] == 'texto':\n"
        "    print('# Conversación completa (isycompact/1)\\n')\n"
        "    for m in messages: print(json.dumps(m, ensure_ascii=False))\n"
        "else:\n"
        "    note = {'role': 'user', 'content': '<conversation-checkpoint>\\n## Objective\\n</conversation-checkpoint>'}\n"
        "    print(json.dumps([messages[0], note, *messages[-2:]]))\n"
        "    print('corte=9 antes=90000 despues=900', file=sys.stderr)\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", str(fake))


def _agent(tmp_path, monkeypatch, messages, budget=8000):
    monkeypatch.setattr(run_module, "context_budget", lambda config=None: budget)
    agent = _make_agent(tmp_path, _SequenceProvider([]))
    agent.ctx.compact_dir = str(tmp_path / "isycompact")
    agent.messages = messages
    return agent


def test_shortening_results_is_not_enough_for_a_long_turn():
    messages = _long_turn(80)
    assert estimate_tokens(compact_history(messages, 8000)[0]) > 8000


def test_a_long_turn_folds_into_a_checkpoint_and_keeps_its_text(tmp_path, monkeypatch, fake_engine):
    messages = _long_turn(80)
    agent = _agent(tmp_path, monkeypatch, messages)
    assert agent._fit_context(None, None) <= 8000
    assert agent.messages[0] == messages[0] and agent.messages[-2:] == messages[-2:]
    assert "conversation-checkpoint" in agent.messages[1]["content"]
    assert agent.messages[2] == messages[1]  # the request of this turn stays whole
    kept = tmp_path / "isycompact" / f"{agent.session_id}.txt"
    assert "Paso 0" in kept.read_text(encoding="utf-8")


def test_results_that_can_be_shortened_do_not_need_a_checkpoint(tmp_path, monkeypatch, fake_engine):
    agent = _agent(tmp_path, monkeypatch, _long_turn(20, size=4000))
    assert agent._fit_context(None, None) <= 8000
    assert "conversation-checkpoint" not in json.dumps(agent.messages)


@pytest.mark.parametrize("off", ["switch", "folder"])
def test_without_the_engine_or_a_place_for_the_text_nothing_is_dropped(tmp_path, monkeypatch, fake_engine, off):
    messages = _long_turn(80)
    agent = _agent(tmp_path, monkeypatch, messages)
    if off == "switch":
        monkeypatch.setenv("ISYCODE_ISYCOMPACT", "0")
    else:
        agent.ctx.compact_dir = ""
    agent._fit_context(None, None)
    assert len(agent.messages) == len(messages)


def test_compact_first_reaches_the_first_call_of_the_turn(tmp_path, monkeypatch):
    agent = _make_agent(tmp_path, _SequenceProvider([]))
    agent.ctx.compact_first = True
    seen = []

    async def ask(self, final_only):
        seen.append(self._tight_budget)
        raise RuntimeError("stop")
        yield
    monkeypatch.setattr(run_module.Agent, "_ask_model", ask)

    async def go():
        async for _ in agent.run("hola"):
            pass
    with pytest.raises(RuntimeError):
        asyncio.run(go())
    assert seen == [20_000]


def test_only_the_text_of_this_conversation_can_be_read(tmp_path):
    folder = tmp_path / "isycompact"
    folder.mkdir()
    for name in ("mia.txt", "mia-2.txt", "otra.txt"):
        (folder / name).write_text("uno\ndos\x0cdos\ntres\n", encoding="utf-8")
    read = lambda path: isycompact.read_full_text(str(folder), "mia", path)  # noqa: E731
    assert read(str(folder / "mia.txt")).splitlines() == ["uno", "dos dos", "tres"]
    assert read(str(folder / "mia-2.txt"))
    assert read(str(folder / "otra.txt")) is None
    assert read(str(folder / ".." / "isycompact" / "otra.txt")) is None
    assert read(str(tmp_path / "mia.txt")) is None and read(None) is None
    assert isycompact.read_full_text("", "mia", str(folder / "mia.txt")) is None


@pytest.mark.skipif(REPO_BINARY is None, reason="isycompact is not built here")
def test_the_real_engine_fits_a_long_turn_and_cites_its_text(tmp_path, monkeypatch):
    messages = _long_turn(80)
    agent = _agent(tmp_path, monkeypatch, messages)
    assert agent._fit_context(None, None) <= 8000
    again = _agent(tmp_path, monkeypatch, _long_turn(80))
    again.session_id = agent.session_id
    again._fit_context(None, None)
    assert again.messages == agent.messages  # same input, same bytes
    kept = isycompact.read_full_text(agent.ctx.compact_dir, agent.session_id,
                                     str(tmp_path / "isycompact" / f"{agent.session_id}.txt"))
    assert "Paso 0" in kept
    calls = {call["id"] for m in agent.messages for call in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in calls for m in agent.messages if m["role"] == "tool")
