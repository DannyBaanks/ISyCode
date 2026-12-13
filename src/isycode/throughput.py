"""Request-local throughput. Only provider counts enter measured rates.

The display also supports explicitly approximate UTF-8-based rates. These
never enter session accounting, provider budgets or compaction decisions.
"""
from __future__ import annotations

MAX_TOKENS = 10**12
MAX_ELAPSED_S = 24 * 60 * 60


def completion_tokens(usage: object) -> int | None:
    """Provider-reported output tokens, or None when the count is missing."""
    if not isinstance(usage, dict):
        return None
    if "completion_tokens" in usage:
        value = usage.get("completion_tokens")
    elif "output_tokens" in usage:
        value = usage.get("output_tokens")
    else:
        return None
    if type(value) is int and 0 <= value <= MAX_TOKENS:
        return value
    return None


def measure_rate(usage: object, elapsed_s: object) -> float | None:
    """Output tokens divided by the completion's wall clock.

    Returns None when either side was not actually measured.
    """
    tokens = completion_tokens(usage)
    if tokens is None or isinstance(elapsed_s, bool) or type(elapsed_s) not in {int, float}:
        return None
    if not 0 < float(elapsed_s) <= MAX_ELAPSED_S:
        return None
    return tokens / float(elapsed_s)


def format_rate(rate: float | None, *, measuring: bool = False) -> str:
    if measuring:
        return "measuring t/s"
    if rate is None:
        return "t/s —"
    if rate >= 100:
        return f"{rate:.0f} t/s"
    return f"{rate:.1f} t/s"


def prompt_tokens(usage: object) -> int | None:
    """Full reported input. Native Anthropic cache counts are additive."""
    if not isinstance(usage, dict):
        return None
    if "input_tokens" in usage:
        values = [usage["input_tokens"], usage.get("cache_read_input_tokens", 0),
                  usage.get("cache_creation_input_tokens", 0)]
    else:
        values = [usage.get("prompt_tokens")]
    if not all(type(n) is int and 0 <= n <= MAX_TOKENS for n in values):
        return None
    total = sum(values)
    return total if total <= MAX_TOKENS else None


class ThroughputMeter:
    """One request per sample. Bucket traffic by elapsed time, never by SSE frame."""

    def __init__(self) -> None:
        self.measured_turns = 0
        self.clear_sample()

    def clear_sample(self) -> None:
        self.last_rate: float | None = None
        self.last_tokens: int | None = None
        self.last_elapsed_s: float | None = None
        self.first_delta_s: float | None = None
        self.started_at: float | None = None
        self.model: tuple[str, str] | None = None
        self.reported_input: int | None = None
        self.estimated_input: int | None = None
        self.output_bytes = 0
        self.samples: list[int] = []
        self._bucket = -1
        self._painted_at = 0.0
        self.measuring = False

    def begin(self, model: tuple[str, str], estimated_input: int) -> None:
        self.clear_sample()
        self.model = model
        self.estimated_input = estimated_input
        self.measuring = True

    def observe(self, kind: str, chunk: str, elapsed_s: float) -> bool:
        """Return whether a live repaint is due. Retain no text or reasoning."""
        if not self.measuring or kind not in {"content", "reasoning"} or not chunk:
            return False
        size = len(chunk.encode("utf-8", errors="replace"))
        self.output_bytes += size
        if self.first_delta_s is None:
            self.first_delta_s = elapsed_s
        return self._advance(elapsed_s, size)

    def tick(self, now: float) -> bool:
        """Advance the live average during a gap without counting phantom bytes."""
        if not self.measuring or self.started_at is None or not self.output_bytes:
            return False
        return self._advance(now - self.started_at, 0)

    def _advance(self, elapsed_s: float, size: int) -> bool:
        bucket = int(elapsed_s * 2)
        if bucket > self._bucket:
            self.samples.extend([0] * min(16, bucket - self._bucket))
            del self.samples[:-16]
            self._bucket = bucket
        self.samples[-1] += size
        self.last_elapsed_s = elapsed_s
        if elapsed_s - self._painted_at < 0.25:
            return False
        self._painted_at = elapsed_s
        return True

    def finish(self, usage: object, elapsed_s: float) -> None:
        if self.samples:
            self._advance(elapsed_s, 0)
        self.measuring = False
        self.last_elapsed_s = elapsed_s
        self.reported_input = prompt_tokens(usage)
        self.note(usage, elapsed_s)

    def display_rate(self) -> str:
        if self.last_rate is not None:
            return format_rate(self.last_rate)
        elapsed = self.last_elapsed_s
        if self.output_bytes and elapsed and 0 < elapsed <= MAX_ELAPSED_S:
            return "~" + format_rate(self.output_bytes / (4 * elapsed))
        return format_rate(None, measuring=self.measuring)

    def note(self, usage: object, elapsed_s: object) -> float | None:
        rate = measure_rate(usage, elapsed_s)
        if rate is None:
            return None
        self.last_rate = rate
        self.last_tokens = completion_tokens(usage)
        self.last_elapsed_s = float(elapsed_s)
        self.measured_turns += 1
        return rate

    def rate_line(self, total_tokens: int, unknown: bool) -> str:
        mark = " +?" if unknown else ""
        if total_tokens >= 1_000_000:
            tokens = f"{total_tokens / 1_000_000:.2f}M"
        else:
            tokens = f"{total_tokens / 1000:.0f}k" if total_tokens >= 10_000 else f"{total_tokens:,}"
        return f"{self.display_rate()} · {tokens}{mark} tok"

    def widget_text(self, total_tokens: int, unknown: bool, context: str) -> str:
        mark = " +?" if unknown else ""
        return f"{self.display_rate()}\n{total_tokens:,}{mark} tok\n{context}"
