"""Durable opt-in scheduling policy. It never grants tool, network or workspace authority."""

from dataclasses import dataclass
import hashlib
import json
import time


class Suspended(RuntimeError):
    pass


@dataclass(frozen=True)
class CycleLimits:
    calls: int = 3
    seconds: int = 300
    output_per_call: int = 4096
    actions: int = 1

    def __post_init__(self):
        if not all(type(n) is int and n > 0 for n in vars(self).values()):
            raise ValueError("limits must be positive integers")


class AutonomyController:
    """One operator-selected project and mission per database. No text command channel."""

    def __init__(self, db, project, mission, *, limits=CycleLimits(), clock=time.monotonic):
        self.db, self.clock, self.limits = db, clock, limits
        self.identity = hashlib.sha256(json.dumps([project, mission]).encode()).hexdigest()
        self.epoch = None
        self.deadline = None
        db.execute("""CREATE TABLE IF NOT EXISTS autonomy(
            id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT, epoch INTEGER, status TEXT, reason TEXT)""")

    def state(self):
        row = self.db.execute("SELECT identity,epoch,status,reason FROM autonomy").fetchone()
        if not row:
            return 0, "INACTIVE", ""
        if row[0] != self.identity:
            raise Suspended("project_or_mission_changed")
        return row[1:]

    def start(self, *, resume=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            epoch, status, reason = self.state()
            if status != "INACTIVE" and not resume:
                raise Suspended(reason or "explicit_resume_required")
            self.epoch = epoch + 1
            self.db.execute(
                "INSERT INTO autonomy VALUES(1,?,?,'ACTIVE','') "
                "ON CONFLICT(id) DO UPDATE SET epoch=excluded.epoch,status='ACTIVE',reason=''",
                (self.identity, self.epoch),
            )

    def stop(self, reason="operator_stop"):
        with self.db:
            self.db.execute(
                """UPDATE autonomy SET status='STOPPED', reason=?, epoch=epoch+1
                               WHERE id=1 AND status='ACTIVE'""",
                (reason,),
            )

    def check(self):
        epoch, status, reason = self.state()
        if status != "ACTIVE" or self.epoch != epoch:
            raise Suspended(reason or "not_authorized")

    def begin_cycle(self):
        self.check()
        self.deadline = self.clock() + self.limits.seconds
        self.calls = self.actions = 0

    def consume(self, kind, *, output=0):
        self.check()
        if self.deadline is None or self.clock() >= self.deadline:
            raise Suspended("cycle_expired")
        if (
            kind == "inference"
            and self.calls < self.limits.calls
            and 0 < output <= self.limits.output_per_call
        ):
            self.calls += 1
        elif kind == "action" and self.actions < self.limits.actions:
            self.actions += 1
        else:
            raise Suspended("cycle_limit")

    @staticmethod
    def halt_reason(previous, current):
        """Compare receipts, independent of provider request IDs and model claims."""
        if current.get("error") in {
            "interrupted",
            "invalid_plan",
            "sandbox_unavailable_or_timeout",
        }:
            return current["error"]
        if current.get("error") and current.get("error") == previous.get("error"):
            return "repeated_failure"
        if current.get("kind") in {"rest", "ran"} and previous == current:
            return "no_new_evidence"
        return ""
