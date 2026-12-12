"""Automatic recovery of one chat step after a transient transport/provider failure (ADR 0008).

Scope. Inside a chat turn, tools run only after a provider response has fully
arrived. A failure while a step's response is being requested or streamed
therefore happens before that step dispatched anything: every earlier tool
effect is already a receipt in the turn's messages, and nothing of the failed
step ran. Re-sending that same step's messages is a guarded continuation: a new
generation (a new provider request, journaled like any other) that cannot
repeat an effect. The partial text of the failed step is discarded, never
committed. OpenAI-compatible chat streams cannot be resumed, so same-response
recovery is not offered.

Policy. Transient failures (dropped connections, transient DNS resolution
failures, interrupted streams, timeouts, HTTP 429 rate limits, and HTTP 5xx
provider errors) retry on a stepped schedule: fast probes every 3-4s first,
then every 10s up to a 10-minute (600s) total wait budget. A valid Retry-After
is honoured up to the remaining budget; a longer one stops immediately and is
shown to the user. Exhausted quota (QUOTA), credentials, permissions, bad
requests, private-IP/authority denials, and unknown failures stop immediately
with zero retries. Esc cancels the wait.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

# Stepped backoff: 3s, 4s, 4s for brief blips, then every 10s up to 10 minutes.
_STEPPED_DELAYS: tuple[float, ...] = (3.0, 4.0, 4.0, 10.0)
MAX_RECOVERY_BUDGET_S: float = 600.0


@dataclass(frozen=True)
class RetryPolicy:
    kind: str
    delays: tuple[float, ...]       # stepped waits; final value repeats until max_total_s
    max_total_s: float = MAX_RECOVERY_BUDGET_S
    retry_after_cap_s: float = 0.0  # 0: Retry-After is not consulted

    @property
    def delay_s(self) -> float:
        return self.delays[0]

    def delay_for_attempt(self, attempt: int) -> float:
        index = max(0, attempt - 1)
        return self.delays[min(index, len(self.delays) - 1)]

    def schedule(self) -> list[float]:
        """Return every scheduled wait that fits within ``max_total_s``."""
        waits: list[float] = []
        total = 0.0
        attempt = 1
        while True:
            step = self.delay_for_attempt(attempt)
            if total + step > self.max_total_s:
                break
            waits.append(step)
            total += step
            attempt += 1
        return waits

    @property
    def max_attempts(self) -> int:
        return len(self.schedule())


POLICIES: dict[str, RetryPolicy] = {
    "STREAM": RetryPolicy("STREAM", _STEPPED_DELAYS, MAX_RECOVERY_BUDGET_S),
    "NETWORK": RetryPolicy("NETWORK", _STEPPED_DELAYS, MAX_RECOVERY_BUDGET_S),
    "TIMEOUT": RetryPolicy("TIMEOUT", _STEPPED_DELAYS, MAX_RECOVERY_BUDGET_S),
    "PROVIDER": RetryPolicy("PROVIDER", _STEPPED_DELAYS, MAX_RECOVERY_BUDGET_S, retry_after_cap_s=300.0),
    "RATE_LIMIT": RetryPolicy("RATE_LIMIT", _STEPPED_DELAYS, MAX_RECOVERY_BUDGET_S, retry_after_cap_s=300.0),
}


def _connection_failure(error: BaseException) -> bool:
    """Some adapters flag all errors as transport, even invalid tool schemas."""
    import errno
    import ssl

    if getattr(error, "status", None) is not None or getattr(error, "status_code", None) is not None:
        return False
    cause = error.__cause__
    if isinstance(error, ConnectionError) or isinstance(cause, ConnectionError):
        return True
    if isinstance(cause, ssl.SSLEOFError):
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


def plan_recovery(error: BaseException, failures_so_far: int, *,
                  elapsed_s: float | None = None) -> RecoveryDecision:
    """Decide whether to re-send the failed step after ``failures_so_far`` failures."""
    from isycode.provider_errors import classify_provider_error

    info = classify_provider_error(error)
    kind = str(info.get("error_kind") or "UNKNOWN")
    policy = POLICIES.get(kind)
    if policy is None:
        return RecoveryDecision(False, kind, 0.0, failures_so_far, 0, "not retryable")
    if kind in {"STREAM", "NETWORK"} and not _connection_failure(error):
        return RecoveryDecision(False, kind, 0.0, failures_so_far, 0, "not retryable")
    if kind == "TIMEOUT" and isinstance(error.__cause__, PermissionError):
        return RecoveryDecision(False, kind, 0.0, failures_so_far, 0, "not retryable")

    max_attempts = policy.max_attempts
    waited = (
        float(elapsed_s)
        if elapsed_s is not None
        else sum(policy.delay_for_attempt(i) for i in range(1, max(1, failures_so_far)))
    )
    delay = policy.delay_for_attempt(failures_so_far)
    hinted = info.get("retry_after_s")
    if (policy.retry_after_cap_s and isinstance(hinted, (int, float))
            and not isinstance(hinted, bool) and hinted >= 0):
        if hinted > policy.retry_after_cap_s or waited + float(hinted) > policy.max_total_s:
            return RecoveryDecision(False, kind, float(hinted), failures_so_far, max_attempts,
                                    f"provider asks to wait {hinted:.0f}s")
        delay = max(delay, float(hinted))

    if failures_so_far > max_attempts or waited + delay > policy.max_total_s:
        return RecoveryDecision(False, kind, 0.0, failures_so_far, max_attempts,
                                "recovery budget exhausted")
    return RecoveryDecision(True, kind, delay, failures_so_far, max_attempts, "scheduled")


async def wait_fixed(delay_s: float) -> None:
    """Sleep the scheduled delay; cancelling the turn (Esc) cancels the wait."""
    await asyncio.sleep(delay_s)


__all__ = ["MAX_RECOVERY_BUDGET_S", "POLICIES", "RecoveryDecision", "RetryPolicy", "plan_recovery", "wait_fixed"]
