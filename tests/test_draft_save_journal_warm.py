"""Debounced draft saves wait for the startup journal check instead of blocking the UI."""
from types import SimpleNamespace

from isycode.tui import TUIApp


def _fake(warm: bool):
    calls = SimpleNamespace(saved=0, timers=[])
    fake = SimpleNamespace(_journal_warm=warm, _draft_timer=None)
    fake.set_timer = lambda delay, callback: calls.timers.append((delay, callback)) or "timer"
    fake._save_draft = lambda: setattr(calls, "saved", calls.saved + 1)
    fake._save_draft_when_journal_warm = lambda: TUIApp._save_draft_when_journal_warm(fake)
    return fake, calls


def test_draft_save_is_deferred_while_journal_is_verifying():
    fake, calls = _fake(warm=False)
    TUIApp._save_draft_when_journal_warm(fake)
    assert calls.saved == 0
    assert len(calls.timers) == 1 and calls.timers[0][0] == 1.0
    assert fake._draft_timer == "timer"


def test_deferred_draft_save_runs_once_journal_is_warm():
    fake, calls = _fake(warm=False)
    TUIApp._save_draft_when_journal_warm(fake)
    fake._journal_warm = True
    calls.timers[0][1]()  # the rescheduled timer fires
    assert calls.saved == 1
    assert fake._draft_timer is None
    assert len(calls.timers) == 1
