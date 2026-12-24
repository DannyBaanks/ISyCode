"""Tokens sent to each host in the last minute, so a turn can pace itself.

Some gateways cap *tokens per minute per user*, across all their models (measured
on Adaption, December 2026: about 100k). An agent resends its whole context at each
step, so a 45k conversation meets that cap at the third step. The cap is learned from
a refusal, never assumed, and only shared by the turns of this process.
"""
from __future__ import annotations

import threading
import time
from collections import deque

import httpx

WINDOW = 60.0
#: Below this, a refusal says more about other programs on the same key than about us.
TRUSTED = 30_000
MIN_BUDGET = 16_000


class Pace:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._sent: dict[str, deque] = {}
        self._ceiling: dict[str, int] = {}

    @staticmethod
    def host(config) -> str:
        try:
            return httpx.URL(config.endpoint).host or config.name
        except (httpx.InvalidURL, TypeError):
            return config.name

    def _used(self, host: str) -> int:
        rows, now = self._sent.setdefault(host, deque(maxlen=500)), self._clock()
        while rows and now - rows[0][0] >= WINDOW:
            rows.popleft()
        return sum(tokens for _, tokens in rows)

    def sent(self, config, tokens: int) -> None:
        with self._lock:
            host = self.host(config)
            used = self._used(host) + max(0, int(tokens))
            self._sent[host].append((self._clock(), max(0, int(tokens))))
            if host in self._ceiling:  # it let more through than we believed
                self._ceiling[host] = max(self._ceiling[host], used)

    def refused(self, config, tokens: int) -> None:
        """A rate refusal: the cap lies between what went through and that plus this request."""
        with self._lock:
            host = self.host(config)
            used = self._used(host)
            if used >= TRUSTED:
                self._ceiling[host] = max(self._ceiling.get(host, 0), used + max(0, int(tokens)) // 4)

    def ceiling(self, config) -> int | None:
        with self._lock:
            return self._ceiling.get(self.host(config))

    def snapshot(self, config) -> dict:
        """What this process sent in the last minute, and the learned cap.

        An estimate from completed calls of this IDE only: other programs on
        the same key are invisible here, and the cap stays None until a
        refusal teaches it. Callers must label both as estimates.
        """
        with self._lock:
            host = self.host(config)
            return {"used_last_minute": self._used(host), "ceiling": self._ceiling.get(host)}

    def delay(self, config, tokens: int) -> float:
        """Seconds until ``tokens`` fit under the learned cap; 0 when nothing is known."""
        with self._lock:
            host = self.host(config)
            ceiling = self._ceiling.get(host)
            used = self._used(host)
            if ceiling is None or not used or used + tokens <= ceiling:
                return 0.0
            now = self._clock()
            for sent_at, amount in self._sent[host]:
                used -= amount
                if used + tokens <= ceiling or not used:
                    return max(0.0, WINDOW - (now - sent_at) + 0.5)
            return 0.0

    def budget(self, config) -> int | None:
        """Context that leaves room for about four steps a minute under the cap."""
        ceiling = self.ceiling(config)
        return None if ceiling is None else max(MIN_BUDGET, ceiling // 4)


PACE = Pace()

__all__ = ["PACE", "Pace", "WINDOW"]
