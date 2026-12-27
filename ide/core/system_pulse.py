"""How hard the computer is working right now, as one number for Malbolgato.

A steady load is not news: what counts is the jump. Memory is compared with its own recent
average, so 80 % all day is calm and 6 points in a few seconds is not. A processor that is
really busy, or a memory that is almost full, counts by itself.
"""
from __future__ import annotations

import psutil


def spike(cpu: float, memory: float, usual: float) -> tuple[float, str]:
    """(0 to 1, what to say). ``usual`` is the recent average of the memory in use."""
    jump = max(0.0, memory - usual - 1.0) / 6.0
    ram = min(1.0, max(jump, (memory - 90.0) / 8.0))
    processor = min(1.0, max(0.0, (cpu - 65.0) / 30.0))
    strength = max(ram, processor)
    if strength < 0.15:
        return 0.0, ""
    return strength, f"RAM {memory:.0f}%" if ram >= processor else f"CPU {cpu:.0f}%"


class SystemPulse:
    """Call ``read`` about once a second; it never blocks."""

    def __init__(self, source=None):
        self._source = source or (lambda: (psutil.cpu_percent(None), psutil.virtual_memory().percent))
        self._usual: float | None = None

    def read(self) -> tuple[float, str]:
        try:
            cpu, memory = self._source()
        except (OSError, psutil.Error):
            return 0.0, ""
        if self._usual is None:
            self._usual = memory
        found = spike(cpu, memory, self._usual)
        self._usual += (memory - self._usual) * 0.08  # about twelve seconds to call it normal
        return found
