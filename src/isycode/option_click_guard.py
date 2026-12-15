"""Keep an ``OptionList`` click from dying on a stale painted index.

Textual 8.2.8 ``OptionList._on_click`` reads ``event.style.meta["option"]`` —
the index recorded in the *last painted* strip — and indexes ``self._options``
with it. ``clear_options()`` empties the list synchronously but the repaint
lands one frame later, so a click delivered inside that window (the queued
message box after a turn drained it, slash suggestions after a keystroke, a
menu that just lost its entries) raises ``IndexError`` and ends the whole app.

The guard only drops an index that is no longer in the list. Every in-range
click keeps Textual's own behavior untouched.
"""
from __future__ import annotations

from textual import events
from textual.widgets import OptionList

_INSTALLED = "_isycode_stale_click_guard"


def install() -> None:
    """Wrap ``OptionList._on_click`` once per process; safe to call repeatedly."""
    if getattr(OptionList, _INSTALLED, False):
        return
    original = OptionList._on_click

    async def guarded_on_click(self: OptionList, event: events.Click) -> None:
        clicked = event.style.meta.get("option")
        if isinstance(clicked, int) and not 0 <= clicked < len(self._options):
            # The strip the pointer hit belongs to an older frame; repaint.
            self.refresh()
            return
        await original(self, event)

    setattr(OptionList, _INSTALLED, True)
    OptionList._on_click = guarded_on_click


__all__ = ["install"]
