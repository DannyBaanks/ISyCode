from dataclasses import replace

import pytest

from isycode.iteration_policy import MALBOLGITO, Round

ACTORS = [{"model": name} for name in ("qwen", "deepseek", "glm")]


def test_human_default_and_resume():
    cycle = Round([dict(ACTORS[0], last_completed_turn="done"), *ACTORS[1:]])
    for actor, _ in cycle:
        cycle.finish(actor["model"])
    assert len(cycle.contributions) == 2
    assert cycle.status == "WAITING_FOR_HUMAN"
    assert list(cycle) == []
    assert list(Round(ACTORS, status="ABORTED")) == []


def test_autonomous_is_opt_in_and_can_only_propose():
    cycle = Round(ACTORS, policy=replace(MALBOLGITO, blind_pair=True))
    reads = []
    for actor, visible in cycle:
        reads.append(len(visible))
        cycle.finish(actor["model"])
    assert reads == [0, 0, 2]
    assert cycle.status == "DECISION_READY"
    assert list(cycle) == []
    with pytest.raises(RuntimeError):
        cycle.finish("duplicate")


def test_conditional_and_truncation():
    cycle = Round(ACTORS, policy=replace(MALBOLGITO, conditional=True))
    for actor, _ in cycle:
        cycle.finish("ok", request_peer=False)
    assert len(cycle.contributions) == 1
    cycle = Round(ACTORS, policy=MALBOLGITO)
    for actor, _ in cycle:
        cycle.finish("partial", truncated=True)
    assert cycle.status == "TRUNCATED"
    assert len(cycle.contributions) == 1
