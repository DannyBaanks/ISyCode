"""One slow question off the window's thread, one answer back on it.

A daemon thread and a signal: closing the panel or the window meanwhile is harmless,
which a parented QThread is not (Qt aborts when a running one is destroyed).
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal


class _Answer(QObject):
    ready = Signal(object, object)


def ask(owner: QObject, work, done) -> None:
    """Run ``work()`` elsewhere and call ``done(result, error)`` in the owner's thread."""
    answer = _Answer(owner)
    answer.ready.connect(done)
    answer.ready.connect(answer.deleteLater)

    def run():
        result = error = None
        try:
            result = work()
        except Exception as exc:  # the caller decides what to say about it
            error = exc
        try:
            answer.ready.emit(result, error)
        except RuntimeError:
            pass  # The owner is gone: nobody is waiting for this any more.

    threading.Thread(target=run, daemon=True).start()


__all__ = ["ask"]
