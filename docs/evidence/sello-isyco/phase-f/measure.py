"""Sello phase F measurement: idle CPU, shared motion clock vs per-card timers,
and the cost of repainting a restored session.

Run from the repository root:  PYTHONPATH=src:tests python3 docs/evidence/sello-isyco/phase-f/measure.py
Writes measurements.json beside this script. Headless Textual (run_test), so
numbers compare the two variants on the same host; they are not terminal
frame timings.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOW_S = float(os.environ.get("SELLO_F_WINDOW", "6"))
CARDS = 8
RUNS = 3


def _configure():
    import pytest
    from test_daily_tui import configure
    tmp = Path(tempfile.mkdtemp(prefix="sello-f-"))
    mp = pytest.MonkeyPatch()
    configure(tmp, mp)
    return mp


def _notes():
    fix = HERE.parents[3] / "tests" / "fixtures"
    argv = (fix / "ziggrep" / "n.argv").read_text(encoding="utf-8").splitlines()
    out = (fix / "ziggrep" / "n.out").read_text(encoding="utf-8")
    zig = {"name": "workspace_run", "arguments": json.dumps({"argv": argv}),
           "result": json.dumps({"exit_code": 0, "output": out, "timed_out": False})}
    mem = {"name": "isymem", "arguments": json.dumps({"action": "card", "target": "isycode"}),
           "result": (fix / "sello" / "isymem" / "call_card.json").read_text(encoding="utf-8")}
    generic = {"name": "workspace_read", "arguments": json.dumps({"path": "a.py"}),
               "result": json.dumps({"status": "ok"})}
    return zig, mem, generic


async def _window(app, pilot, seconds):
    cpu0, wall0 = time.process_time(), time.monotonic()
    await pilot.pause(seconds)
    return (time.process_time() - cpu0) / (time.monotonic() - wall0) * 100.0


async def _scenario(shared: bool):
    import isycode.tui_widgets as widgets
    from isycode.tui import TUIApp
    from isycode.tui_widgets import CommandOutputCard
    original = widgets.motion_tick
    if not shared:
        # The pre-phase-F behaviour: one 0.12 s interval per animated widget.
        widgets.motion_tick = lambda widget, callback: widget.set_interval(0.12, callback)
    try:
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(1.0)
            app._reduced_motion = False
            idle = await _window(app, pilot, WINDOW_S)
            chat = app.query_one("ChatArea")
            cards = [CommandOutputCard(f"ziggrep -n foo{i} .", argv=("ziggrep", "-n", f"foo{i}", "."))
                     for i in range(CARDS)]
            for card in cards:
                await chat.mount(card)
            await pilot.pause()
            timers = len({id(card._spinner_timer) for card in cards})
            clock = getattr(app, "_motion_clock", None)
            os_timers = 1 if (shared and clock is not None and clock.timer is not None) else timers
            running = await _window(app, pilot, WINDOW_S)
            for card in cards:
                card.finish("Completed", output="")
            await pilot.pause(0.3)
            after = await _window(app, pilot, WINDOW_S)
            idle_clock = None if clock is None else clock.timer
            return {"idle_cpu_pct": round(idle, 2), "running_cpu_pct": round(running, 2),
                    "after_cpu_pct": round(after, 2), "interval_timers_while_running": os_timers,
                    "clock_timer_after_finish": idle_clock is not None}
    finally:
        widgets.motion_tick = original


async def _restore_cost():
    from isycode.tui import TUIApp
    zig, mem, generic = _notes()
    out = {}
    for label, history in (("generic_24", [generic] * 24), ("sello_24", [zig, mem] * 12)):
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            lane = app._foreground_lane()
            lane.tool_history = list(history)
            samples = []
            for _ in range(5):
                t0 = time.perf_counter()
                app._repaint_conversation()
                await pilot.pause()
                samples.append((time.perf_counter() - t0) * 1000)
            out[label] = {"median_ms": round(statistics.median(samples), 1),
                          "max_ms": round(max(samples), 1)}
    return out


def main():
    mp = _configure()
    try:
        result = {"host": {"python": sys.version.split()[0], "platform": platform.platform(),
                           "cpus": os.cpu_count()},
                  "window_s": WINDOW_S, "running_cards": CARDS, "runs": RUNS,
                  "shared_clock": [], "per_card_timers": []}
        for _ in range(RUNS):
            result["per_card_timers"].append(asyncio.run(_scenario(shared=False)))
            result["shared_clock"].append(asyncio.run(_scenario(shared=True)))
        result["restore_repaint"] = asyncio.run(_restore_cost())
        for key in ("shared_clock", "per_card_timers"):
            rows = result[key]
            result[key + "_median"] = {f: round(statistics.median(r[f] for r in rows), 2)
                                       for f in ("idle_cpu_pct", "running_cpu_pct", "after_cpu_pct")}
    finally:
        mp.undo()
    (HERE / "measurements.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
