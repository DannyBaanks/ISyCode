#!/usr/bin/env python3
"""G9-04 soak: >=2h, >=100 cycles, 3 restarts; orphans and RSS tracked.

Each cycle runs a chat turn with a mocked provider (write via the
real owners), an undo, and a journal verification. Every 34 cycles the
process exits and the wrapper restarts it (3 restarts total). RSS is
sampled per cycle from /proc; surviving descendants are checked after unmount.
Warm baseline is current RSS after ten cycles in each worker.
Legacy state is rejected; shortened diagnostic runs cannot pass the 2h gate.
Targets (recorded, evaluated at the end): no orphans, no lost work,
final RSS <= warm baseline +25% and <= 500 MiB.

Run: python3 scripts/soak_g9.py /tmp/NEW-UNIQUE-soak.json
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
import json
import os
import hashlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

DURATION_S = int(os.environ.get("G9_SOAK_SECONDS", str(2 * 60 * 60)))
RESTART_EVERY = 34
OUT_PATH = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/g9-soak-v2.json").resolve()
STATE_PATH = Path(os.environ.get("G9_SOAK_STATE", str(OUT_PATH.with_suffix(".state.json")))).resolve()


def rss_mib() -> float | None:
    """Current resident memory, or None where this host does not report it.

    macOS has no /proc, and what its standard library offers there is a peak,
    which cannot be compared against a warm baseline. The soak says nothing
    about memory rather than guessing at it.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]

        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        api = ctypes.WinDLL("psapi", use_last_error=True)
        api.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE,
                                             ctypes.POINTER(MemoryCounters),
                                             wintypes.DWORD]
        api.GetProcessMemoryInfo.restype = wintypes.BOOL
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        if not api.GetProcessMemoryInfo(kernel32.GetCurrentProcess(),
                                        ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.WorkingSetSize / 1024**2
    statm = Path("/proc/self/statm")
    if not statm.exists():
        return None
    return int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1024**2


def sample_rss() -> float | None:
    """The measured RSS rounded for reporting, or None when it is unmeasurable."""
    measured = rss_mib()
    return None if measured is None else round(measured, 1)


def load_state() -> dict:
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if state.get("format") != "g9-soak-v2":
            raise RuntimeError("legacy soak state cannot establish new checks; use a new output path")
        return state
    except FileNotFoundError:
        return {"format": "g9-soak-v2", "active_seconds": 0, "worker_cycles": 0, "warm_baselines": {}, "cycles": 0, "restarts": 0, "rss_samples": [], "failures": [], "started": time.time()}


def save_state(state: dict) -> None:
    # The state is polled during a run and handed to the next worker. A
    # concurrent reader must see the previous or the new complete snapshot.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE_PATH.parent,
                                     prefix=STATE_PATH.name + ".", delete=False) as pending:
        json.dump(state, pending, ensure_ascii=False, indent=2)
        pending.write("\n")
    os.replace(pending.name, STATE_PATH)


def orphans() -> list[str] | None:
    # These are actual surviving descendants of this worker, not matches of a
    # never-used command-line marker. Read after the TUI cycle has unmounted.
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ProcessEntry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        children: dict[int, list[int]] = {}
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
                    if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                        break
        finally:
            kernel32.CloseHandle(snapshot)
        pending, found = [os.getpid()], []
        while pending:
            parent = pending.pop()
            descendants = children.get(parent, [])
            found.extend(str(pid) for pid in descendants)
            pending.extend(descendants)
        return found
    if not Path("/proc/self").exists():
        # Nothing on this host lists a process's children, so an empty list
        # here would be the absence of a measurement, not the absence of
        # orphans.
        return None
    found, pending = [], [os.getpid()]
    while pending:
        pid = pending.pop()
        try:
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        except FileNotFoundError:
            continue
        found.extend(children)
        pending.extend(int(child) for child in children)
    return found


def sample_orphans() -> int | None:
    """Descendant count, or None where the host cannot list children at all."""
    listed = orphans()
    return None if listed is None else len(listed)


async def one_cycle(index: int) -> dict:
    import pytest
    monkey = pytest.MonkeyPatch()
    try:
        return await _cycle(index, monkey)
    finally:
        monkey.undo()


async def _cycle(index, monkey):
    from test_daily_tui import configure
    original_cwd = Path.cwd()
    with ExitStack() as cleanup:
        raw = cleanup.enter_context(tempfile.TemporaryDirectory())
        # Restore cwd before TemporaryDirectory removes the workspace; Windows
        # refuses to delete the process's current directory.
        cleanup.callback(os.chdir, original_cwd)
        # The private-state checks refuse a folder reached through a symlink,
        # and macOS names its temp folder through /var, so the cycle works in
        # the folder's link-free name.
        tmp = Path(raw).resolve()
        root = configure(tmp, monkey)
        (root / "note.txt").write_text("original fixture\n")
        from isycode.tui import TUIApp
        seen = []

        async def complete(provider, messages, **kwargs):
            if not seen:
                seen.append(1)
                return {"text": "", "tool_calls": [{"id": "c0", "type": "function",
                        "function": {"name": "workspace_write",
                                     "arguments": json.dumps({"path": "note.txt", "content": f"cycle {index}\n"})}}]}
            kwargs["on_chunk"]("content", "done")
            return {"text": "done", "tool_calls": []}

        monkey.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            from isycode.tui import WriteApprovalScreen
            task = asyncio.create_task(app._run_chat(f"cycle {index}"))
            approved = set()
            for _ in range(60):
                await pilot.pause(0.05)
                if isinstance(app.screen, WriteApprovalScreen) and id(app.screen) not in approved:
                    approved.add(id(app.screen))
                    await pilot.press("y")
                if task.done():
                    break
            await asyncio.wait_for(task, timeout=10)
            from isycode.workspace_write import WorkspaceWriteOwner
            from isycode.approvals import ActionApprovalStore
            from isycode.workspace_authority import WorkspaceAuthority
            writer = WorkspaceWriteOwner(app._workspace_root, WorkspaceAuthority(app._workspace_root),
                                         ActionApprovalStore())
            target = root / "note.txt"
            require(target.read_text() == f"cycle {index}\n", "write not verified")
            require(any(n["name"] == "workspace_write" for n in app._tool_history), "write result missing")
            undo = writer.preview_undo()
            # Simulated explicit user approval, still through the real owner/gates.
            result = writer.apply(undo, writer.approvals.issue(undo.request))
            require(result.decision == "ALLOW", f"undo not allowed: {result.decision}")
            require(result.receipt is not None, "undo receipt missing")
            require(target.read_text() == "original fixture\n", "undo not verified")
            from isycode.action_audit import ActionAuditJournal
            require(ActionAuditJournal(root).verify().status == "PASS", "journal verification failed")
    return {"cycle": index, "rss_mib": sample_rss(), "orphans": sample_orphans(), "write_verified": True, "undo_verified": True, "journal_verified": True}



def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def evaluate(state):
    samples = state["rss_samples"]
    baseline = state["warm_baselines"].get(str(state["restarts"]))
    final = state.get("final_rss_mib")
    return {
        "duration": state["finished"] - state["started"] >= 7200 and state.get("active_seconds", 0) >= 7200,
        "cycles": state["cycles"] >= 100,
        "restarts": state["restarts"] == 3,
        "no_failures": not state["failures"],
        "no_orphans": bool(samples) and all(s.get("orphans") == 0 for s in samples),
        "effects": bool(samples) and all(all(s.get(k) is True for k in
                    ("write_verified", "undo_verified", "journal_verified")) for s in samples),
        # A host that cannot report memory is not a host that leaked.
        "rss": baseline is not None and final is not None and final <= min(500, baseline * 1.25),
    }


def main() -> int:
    if OUT_PATH.exists() or (STATE_PATH.exists() and "--resume-worker" not in sys.argv):
        raise RuntimeError("existing output state: use a new unique run path")
    if "--resume-worker" in sys.argv and not STATE_PATH.is_file():
        raise RuntimeError("cannot resume without a saved state")
    state = load_state()
    source_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if state.get("source_sha256", source_hash) != source_hash:
        raise RuntimeError("soak source changed; start a fresh run")
    state["source_sha256"] = source_hash
    state["restarts"] = state.get("restarts", 0)
    loop = asyncio.new_event_loop()
    worker_started = time.monotonic()
    deadline = worker_started + max(0, DURATION_S - state["active_seconds"])
    try:
        while time.monotonic() < deadline:
            index = state["cycles"]
            try:
                sample = loop.run_until_complete(one_cycle(index))
            except Exception as exc:
                sample = {"cycle": index, "rss_mib": sample_rss(),
                          "orphans": sample_orphans(), "error": f"{type(exc).__name__}: {exc}"}
                state["failures"].append(sample)
            state["worker_cycles"] += 1
            worker = str(state["restarts"])
            if state["worker_cycles"] == 10:
                state["warm_baselines"][worker] = sample["rss_mib"]
            sample["worker"] = worker
            state["cycles"] = index + 1
            state["rss_samples"].append(sample)
            save_state(state)
            if (index + 1) % RESTART_EVERY == 0 and state["restarts"] < 3:
                state["restarts"] += 1
                state["worker_cycles"] = 0
                state["active_seconds"] += time.monotonic() - worker_started
                save_state(state)
                subprocess.Popen([sys.executable, __file__, str(OUT_PATH), "--resume-worker"],
                                 stdout=open(str(OUT_PATH) + ".workers.log", "a"),
                                 stderr=subprocess.STDOUT,
                                 start_new_session=True, cwd=ROOT)
                return 0
    finally:
        loop.close()
    state["active_seconds"] += time.monotonic() - worker_started
    state["finished"] = time.time()
    state["final_rss_mib"] = sample_rss()
    state["checks"] = evaluate(state)
    state["status"] = "PASS" if all(state["checks"].values()) else "FAIL"
    save_state(state)
    with OUT_PATH.open("x", encoding="utf-8") as output:
        json.dump(state, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"cycles": state["cycles"], "restarts": state["restarts"],
                      "final_rss_mib": state["final_rss_mib"], "failures": len(state["failures"])}))
    return 0 if state["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
