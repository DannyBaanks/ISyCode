import sqlite3
import pytest
from isycode.autonomy import AutonomyController, Suspended


def test_greeting_and_unauthorized_resume(tmp_path):
    db = sqlite3.connect(tmp_path / "agent.db")
    a = AutonomyController(db, "p", "HOLA")
    with pytest.raises(Suspended):
        a.begin_cycle()
    assert a.state()[1] == "INACTIVE"
    a.start()
    b = AutonomyController(db, "p", "HOLA")
    with pytest.raises(Suspended):
        b.begin_cycle()
    b.stop()
    reopened = sqlite3.connect(tmp_path / "agent.db")
    c = AutonomyController(reopened, "p", "HOLA")
    with pytest.raises(Suspended):
        c.start()
    c.start(resume=True)
    with pytest.raises(Suspended):
        a.begin_cycle()
    for p, m in [("copy", "HOLA"), ("p", "new goal")]:
        with pytest.raises(Suspended):
            AutonomyController(reopened, p, m).start(resume=True)
    reopened.close()
    db.close()


def test_limits_and_equivalence():
    db = sqlite3.connect(":memory:")
    now = [0]
    a = AutonomyController(db, "p", "m", clock=lambda: now[0])
    a.start()
    a.begin_cycle()
    with pytest.raises(Suspended):
        a.consume("inference", output=4097)
    for _ in range(3):
        a.consume("inference", output=4096)
    with pytest.raises(Suspended):
        a.consume("inference", output=1)
    a.consume("action")
    with pytest.raises(Suspended):
        a.consume("action")
    a.begin_cycle()
    now[0] = 300
    with pytest.raises(Suspended):
        a.consume("inference", output=1)
    assert a.halt_reason({"error": "missing", "run": 1}, {"error": "missing", "run": 2})
    assert a.halt_reason({"kind": "rest"}, {"kind": "rest"})
    assert not a.halt_reason({"kind": "rest"}, {"kind": "created"})
    db.close()
