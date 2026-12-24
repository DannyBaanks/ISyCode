"""Sistemas ISyCo de primera clase: registro honesto, bucle CI, Malbolgato."""
from __future__ import annotations
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.ci_investigation import Proposal, diagnose, investigation_prompt
from core.malbolgato_states import state_for
from core.systems_registry import CATALOG, probe_system


def _spec(key):
    return next(s for s in CATALOG if s.key == key)


def test_probe_available_and_absent_are_honest(tmp_path):
    ok = probe_system(_spec("zigrep"), which=lambda c: "/bin/zgrep",
                      runner=lambda a: SimpleNamespace(returncode=0, stdout="zgrep 0.7.0\n", stderr=""),
                      home=tmp_path)
    assert ok.status == "disponible" and "0.7.0" in ok.detail
    gone = probe_system(_spec("isywatch"), which=lambda c: None, home=tmp_path)
    assert gone.status == "ausente"


def test_probe_broken_command_is_not_invented(tmp_path):
    def boom(argv):
        raise PermissionError("Permiso denegado")
    state = probe_system(_spec("isyco"), which=lambda c: "/bin/isyco", runner=boom, home=tmp_path)
    assert state.status == "roto"


def test_every_system_declares_a_boundary():
    for spec in CATALOG:
        assert spec.boundary and spec.capabilities


RUNS = [
    {"conclusion": "failure", "head_sha": "bbb", "jobs": [
        {"name": "Tests", "conclusion": "failure", "steps": [
            {"name": "setup", "conclusion": "success"},
            {"name": "pytest", "conclusion": "failure"}]}]},
    {"conclusion": "failure", "head_sha": "aaa", "jobs": []},
    {"conclusion": "success", "head_sha": "verde1", "jobs": []},
]


def test_diagnose_first_step_and_streak():
    diag = diagnose("DannyBaanks/ISyCode", RUNS, context="fallo conocido")
    assert diag.failing == ["Tests"]
    assert diag.first_failing_step == "Tests / pytest"
    assert diag.red_streak == 2 and diag.last_green == "verde1"
    prompt = investigation_prompt(diag, "log")
    assert "isymem recall" in prompt and "zgrep" in prompt and "aprobación" in prompt


def test_proposal_without_approval_applies_nothing():
    applied = []
    proposal = Proposal(diagnose("x/y", RUNS), fix="diff")
    assert proposal.apply(applied.append) is False and applied == []
    proposal.approved = True
    assert proposal.apply(applied.append) is True and applied == ["diff"]


def test_malbolgato_mapping_per_system():
    assert state_for(tool="zgrep_search")[0] == "sniff"
    assert state_for(tool="isymcp_call")[1] == "ISyMCP"
    assert state_for(event="ishyp workers")[0] == "run"
    assert state_for(event="ci_green")[0] == "joy"
    assert state_for(event="ci_red")[0] == "error"
    assert state_for(event="approval")[0] == "ask"
    assert state_for(tool="git_commit")[0] == "type"
    assert state_for()[0] == "sit"
