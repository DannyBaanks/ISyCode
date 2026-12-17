#!/usr/bin/env python3
"""G9-02/G9-03 raw measurements: warm starts, keyboard echo, cancellation.

30 warm TUI starts measure time-to-usable-composer (prompt mounted and
focused, first paint done). Keyboard interaction latency is the pilot's
press-to-visible-echo time inside the running app. 30 cancellations of a
live sandboxed command measure UI acknowledgement and full process-tree
termination. Output: raw samples + percentiles as JSON, methodology in
the manifest. Run from the repo root: python3 <this file> <out.json>.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import pytest  # noqa: E402

from test_daily_tui import configure  # noqa: E402


def p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    index = min(len(ordered) - 1, int(0.95 * len(ordered)))
    return ordered[index]


async def one_warm_start(tmp: Path) -> tuple[float, float]:
    from isycode.tui import TUIApp
    with pytest.MonkeyPatch.context() as monkey:
        configure(tmp, monkey)
        started = time.perf_counter()
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            if not prompt.has_focus:
                raise RuntimeError("composer is not focused")
            usable_s = time.perf_counter() - started
            echo_start = time.perf_counter()
            key = asyncio.create_task(pilot.press("x"))
            try:
                # Pilot.press also waits for unrelated animations to finish.
                # Record the first refresh with the new text, then drain the key.
                while prompt.text != "x":
                    if time.perf_counter() - echo_start >= 5:
                        raise RuntimeError("key did not reach the composer")
                    await asyncio.sleep(0.001)
                painted = asyncio.Event()
                app.call_after_refresh(painted.set)
                await asyncio.wait_for(painted.wait(), timeout=5)
                echo_ms = (time.perf_counter() - echo_start) * 1000
            finally:
                await key
            return usable_s, echo_ms


def _descendants() -> set[int]:
    """Linux child tree for this measurement process, including worker threads."""
    found: set[int] = set()
    todo = [os.getpid()]
    while todo:
        for children in Path(f"/proc/{todo.pop()}/task").glob("*/children"):
            try:
                pids = {int(pid) for pid in children.read_text().split()}
            except (FileNotFoundError, ProcessLookupError):
                continue
            todo.extend(pids - found)
            found.update(pids)
    return found


def _sleeping(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip() == "sleep"
    except (FileNotFoundError, ProcessLookupError):
        return False


async def one_cancellation(tmp: Path) -> tuple[float, float]:
    from isycode.tui import TUIApp
    from isycode.workspace_authority import WorkspaceAuthority
    from isycode.workspace_trust import ACCEPT_PHRASE, WorkspaceTrust

    with pytest.MonkeyPatch.context() as monkey:
        root = configure(tmp, monkey)
        WorkspaceTrust().accept(WorkspaceAuthority(root), ACCEPT_PHRASE)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()
            initial = _descendants()
            task = asyncio.create_task(app._run_workspace_command({"argv": ["sleep", "30"]}))
            app._chat_turn_task = task
            try:
                deadline = time.perf_counter() + 10
                while True:
                    pids = _descendants() - initial
                    if any(_sleeping(pid) for pid in pids):
                        break
                    if task.done() or time.perf_counter() >= deadline:
                        raise RuntimeError("sandboxed sleep did not start")
                    await asyncio.sleep(0.01)
                start = time.perf_counter()
                key = asyncio.create_task(pilot.press("escape"))
                try:
                    while app._activity_message != "Stopping response…":
                        if time.perf_counter() - start >= 5:
                            raise RuntimeError("Escape was not acknowledged")
                        await asyncio.sleep(0.001)
                    ack_ms = (time.perf_counter() - start) * 1000
                    while (not task.cancelled() or _descendants() - initial
                           or any(Path(f"/proc/{pid}").exists() for pid in pids)):
                        if time.perf_counter() - start >= 5:
                            raise RuntimeError("cancellation or process-tree exit unverified")
                        await asyncio.sleep(0.005)
                    done_s = time.perf_counter() - start
                finally:
                    await key
                return ack_ms, done_s
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)


def main() -> int:
    out_path = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/g9-measurements.json")
    if not Path("/proc/self/task").is_dir():
        raise RuntimeError("Linux /proc required for process-tree measurements")
    if out_path.exists():
        raise FileExistsError("choose a new measurement output path")
    report: dict = {"methodology": {
        "host": platform.platform(), "logical_cpu": os.cpu_count(),
        "ram_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "python": platform.python_version(), "fixture": "empty temporary Classic workspace",
        "warm_start": "TUIApp().run_test until prompt mounted+paused, perf_counter",
        "keyboard_echo": "pilot.press('x') to first refresh with updated composer text",
        "cancel": "Textual pilot Escape during sandboxed sleep, activity status updated, cancelled task and child tree gone via /proc",
        "note": "pilot harness, not a physical terminal; provider latency excluded by construction",
    }, "warm_starts": [], "keyboard_ms": [], "cancel_ack_ms": [], "cancel_tree_s": []}
    loop = asyncio.new_event_loop()
    try:
        for _ in range(30):
            with tempfile.TemporaryDirectory() as raw:
                usable, echo = loop.run_until_complete(one_warm_start(Path(raw)))
            report["warm_starts"].append(round(usable, 4))
            report["keyboard_ms"].append(round(echo, 2))
        for _ in range(30):
            with tempfile.TemporaryDirectory() as raw:
                ack, done = loop.run_until_complete(one_cancellation(Path(raw)))
            report["cancel_ack_ms"].append(round(ack, 2))
            report["cancel_tree_s"].append(round(done, 3))
    except Exception as exc:
        report["error"] = type(exc).__name__
        with out_path.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
        raise
    finally:
        loop.close()
    report["p95"] = {
        "warm_start_s": round(p95(report["warm_starts"]), 4),
        "keyboard_ms": round(p95(report["keyboard_ms"]), 2),
        "cancel_ack_ms": round(p95(report["cancel_ack_ms"]), 2),
        "cancel_tree_s": round(p95(report["cancel_tree_s"]), 3),
    }
    with out_path.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps(report["p95"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
