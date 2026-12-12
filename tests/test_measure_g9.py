"""Measurements must exercise a real foreground command and keep failed samples visible."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from isycode.command_runner import sandbox_executable


def _measurement():
    path = Path(__file__).parents[1] / "scripts" / "measure_g9.py"
    spec = importlib.util.spec_from_file_location("measure_g9", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process tree observation")
def test_measurement_aborts_and_preserves_partial_evidence(tmp_path, monkeypatch):
    measure = _measurement()
    output = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["measure_g9.py", str(output)])

    async def warm_start(_):
        return 1.0, 20.0

    async def failed(_):
        raise RuntimeError("no command observed")

    monkeypatch.setattr(measure, "one_warm_start", warm_start)
    monkeypatch.setattr(measure, "one_cancellation", failed)
    with pytest.raises(RuntimeError, match="no command observed"):
        measure.main()
    data = json.loads(output.read_text())
    assert data["warm_starts"] == [1.0] * 30
    assert data["cancel_tree_s"] == []
    assert "p95" not in data and data["error"] == "RuntimeError"
    with pytest.raises(FileExistsError):
        measure.main()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux process tree observation")
def test_escape_cancels_a_live_sandbox_tree(tmp_path):
    if sandbox_executable() is None:
        pytest.skip("requires bubblewrap")
    measure = _measurement()
    before = measure._descendants()
    ack, tree = asyncio.run(measure.one_cancellation(tmp_path))
    assert 0 <= ack / 1000 <= tree
    assert not (measure._descendants() - before)
