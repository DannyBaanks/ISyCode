"""Automatic recovery of one chat step after a transport/provider failure (ADR 0008).

Scope. Inside a chat turn, tools run only after a provider response has fully
arrived. A failure while a step's response is being requested or streamed
therefore happens before that step dispatched anything: every earlier tool
effect is already a receipt in the turn's messages, and nothing of the failed
step ran. Re-sending that same step's messages is a guarded continuation: a new
generation (a new provider request, journaled like any other) that cannot
repeat an effect. The partial text of the failed step is discarded, never
committed. OpenAI-compatible chat streams cannot be resumed, so same-response
recovery is not offered.

Policy. Only confirmed connection failures and interrupted streams qualify.
Responses from a reachable provider (including 429 and 5xx) stop immediately.
The UI can show Retry-After for a manual retry. Esc cancels the wait.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    kind: str
    delay_s: float          # fixed: the same before every attempt
    max_attempts: int       # automatic attempts after the original request


POLICIES: dict[str, RetryPolicy] = {
    "STREAM": RetryPolicy("STREAM", 2.0, 2),
    "NETWORK": RetryPolicy("NETWORK", 2.0, 2),
}


def _connection_failure(error: BaseException) -> bool:
    """Some adapters flag all errors as transport, even invalid tool schemas."""
    import errno

    if getattr(error, "status", None) is not None or getattr(error, "status_code", None) is not None:
        return False
    cause = error.__cause__
    if isinstance(error, ConnectionError) or isinstance(cause, ConnectionError):
        return True
    if isinstance(cause, OSError):
        return isinstance(cause, TimeoutError) or cause.errno in {
            errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN, errno.ETIMEDOUT,
        }
    if getattr(error, "connection_failure", False) is True:
        return True
    # Fixed local diagnostics from streaming.py and anthropic_provider.py.
    return str(error) in {
        "provider connection failed", "could not reach the Anthropic API",
        "provider closed a truncated chunked stream", "provider closed a truncated response",
        "provider closed an incomplete completion stream",
    }


@dataclass(frozen=True)
class RecoveryDecision:
    retry: bool
    kind: str
    delay_s: float
    attempt: int          # 1-based number of the attempt about to run
    max_attempts: int
    reason: str


def plan_recovery(error: BaseException, failures_so_far: int) -> RecoveryDecision:
    """Decide whether to re-send the failed step after ``failures_so_far`` failures."""
    from isycode.provider_errors import classify_provider_error

    info = classify_provider_error(error)
    kind = str(info.get("error_kind") or "UNKNOWN")
    policy = POLICIES.get(kind)
    if policy is None or not _connection_failure(error):
        return RecoveryDecision(False, kind, 0.0, failures_so_far, 0, "not retryable")
    if failures_so_far > policy.max_attempts:
        return RecoveryDecision(False, kind, 0.0, failures_so_far, policy.max_attempts,
                                "recovery budget exhausted")
    return RecoveryDecision(True, kind, policy.delay_s, failures_so_far, policy.max_attempts, "scheduled")


async def wait_fixed(delay_s: float) -> None:
    """Sleep the fixed delay; cancelling the turn (Esc) cancels the wait."""
    await asyncio.sleep(delay_s)


__all__ = ["POLICIES", "RecoveryDecision", "RetryPolicy", "plan_recovery", "wait_fixed"]
