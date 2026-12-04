"""Tests for ``isycode ishyp encender|apagar|off|status`` CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from isycode import ishyp_cli
from isycode.launcher import main as launcher_main


def _fake_ishyp_bin(tmp_path: Path) -> tuple[str, Path]:
    log = tmp_path / "ishyp_calls.log"
    script = tmp_path / "fake_ishyp.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"$@\" >> {str(log)!r}\n"
        "if [ \"$1\" = \"status\" ]; then echo 'monitor: corriendo'; fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return str(script), log


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fake script")
def test_ishyp_cli_encender_with_models_and_apagar_off(tmp_path):
    cfg = tmp_path / "config.json"
    fake_bin, log = _fake_ishyp_bin(tmp_path)
    out: list[str] = []

    rc = ishyp_cli.main(
        ["encender", "--orchestrator", "spur/spur-glm-5-3", "--models", "spur/spur-glm-5-3,nvapi/glm-5.3-flash"],
        cfg_path=cfg,
        ishyp_bin=fake_bin,
        emit=out.append,
    )
    assert rc == 0
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert len(saved["dispatch"]) == 3
    assert saved["dispatch"][0]["name"] == "isycode-bg-orq"
    assert saved["dispatch"][0]["role"] == "audit"
    assert saved["dispatch"][0]["provider"] == "spur"
    assert saved["dispatch"][1]["name"] == "isycode-bg-1"
    assert saved["dispatch"][2]["provider"] == "nvapi"
    assert "--mode flow" in saved["dispatch"][1]["spec"]
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "start" in calls and "poke" in calls

    status_out: list[str] = []
    assert ishyp_cli.main(["status"], cfg_path=cfg, ishyp_bin=fake_bin, emit=status_out.append) == 0
    assert any("ENCENDIDO" in line for line in status_out)

    off_out: list[str] = []
    assert ishyp_cli.main(["off"], cfg_path=cfg, ishyp_bin=fake_bin, emit=off_out.append) == 0
    saved_after = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved_after["dispatch"] == []
    assert any("APAGADO" in line for line in off_out)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fake script")
def test_ishyp_cli_plain_wizard_selection(tmp_path):
    cfg = tmp_path / "config.json"
    fake_bin, _ = _fake_ishyp_bin(tmp_path)
    models = [
        {"provider": "spur", "model": "spur-glm-5-3"},
        {"provider": "opencode", "model": "big-pickle"},
    ]
    answers = iter(["1", "2", "2", "a"])  # orq=1, count=2, worker1=2, worker2=same
    out: list[str] = []

    rc = ishyp_cli.main(
        ["on", "--plain"],
        cfg_path=cfg,
        ishyp_bin=fake_bin,
        models=models,
        ask=lambda _prompt: next(answers),
        emit=out.append,
    )
    assert rc == 0
    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert [s["provider"] for s in saved["dispatch"]] == ["spur", "opencode", "opencode"]


def test_launcher_dispatches_ishyp_help(capsys):
    rc = launcher_main(["ishyp", "--help"])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "isycode ishyp encender" in captured
    assert "isycode ishyp apagar" in captured
