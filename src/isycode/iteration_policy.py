"""Shared round scheduler. The owner of each session controls execution and receipts."""
from dataclasses import dataclass


@dataclass(frozen=True)
class IterationPolicy:
    autonomous: bool = False
    blind_pair: bool = False
    conditional: bool = False

    @property
    def final_status(self):
        return "DECISION_READY" if self.autonomous else "WAITING_FOR_HUMAN"


HUMAN = IterationPolicy()
MALBOLGITO = IterationPolicy(autonomous=True)


class Round:
    """One ordered pass with explicit acknowledgement and optional independent proposals."""

    def __init__(self, participants, *, policy=HUMAN, status="READY"):
        self.participants = tuple(participants)
        if not 1 <= len(self.participants) <= 3:
            raise ValueError("invalid participant count")
        self.policy = policy
        self.status = status
        self.contributions = []
        self.active = None

    def __iter__(self):
        if self.status in ("ABORTED", "WAITING_FOR_HUMAN", "DECISION_READY", "TRUNCATED"):
            return
        for index, participant in enumerate(self.participants):
            if participant.get("last_completed_turn"):
                continue
            if self.active is not None:
                raise RuntimeError("participant has not finished")
            self.active = index
            self.status = "RUNNING"
            visible = () if self.policy.blind_pair and index == 1 else tuple(self.contributions)
            yield participant, visible
            if self.active is not None:
                raise RuntimeError("missing contribution")
            if self.status != "READY":
                return
        self.status = self.policy.final_status

    def finish(self, content, *, request_peer=True, truncated=False):
        if self.active is None:
            raise RuntimeError("no pending participant")
        actor = self.participants[self.active]
        self.contributions.append({"model": actor["model"], "summary": content})
        last = self.active == len(self.participants) - 1
        self.active = None
        if truncated:
            self.status = "TRUNCATED"
        elif last or (self.policy.conditional and not request_peer):
            self.status = self.policy.final_status
        else:
            self.status = "READY"
