"""Regressions for crash tracebacks, shutdown IndexError, Ctrl+C confirmation, and Esc cancel telemetry."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from types import SimpleNamespace

from isycode.command_runner import CommandRunOwner
from isycode.crash_log import crash_directory, write_crash_log
from isycode.localization import configure_locale
from isycode.tui import PromptArea, TUIApp
from test_daily_tui import configure


def test_write_crash_log_persists_redacted_private_traceback(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    try:
        raise IndexError("list index out of range bearer sk-secret1234567890abcdef123456")
    except IndexError as exc:
        path = write_crash_log(
            exc,
            context="chat_turn",
            provider="claude",
            model="claude-opus-5-5",
        )
    assert path is not None and path.is_file()
    assert path.parent == crash_directory()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    body = path.read_text(encoding="utf-8")
    assert "exception: IndexError" in body
    assert "context: chat_turn" in body
    assert "Traceback (most recent call last):" in body
    assert "test_write_crash_log_persists_redacted_private_traceback" in body
    assert "sk-secret1234567890abcdef123456" not in body


def test_chat_turn_exception_saves_crash_log_and_records_path_in_session(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def boom(*args, **kwargs):
        raise IndexError("synthetic list index out of range")

    monkeypatch.setattr("isycode.tui_app_chat.provider_step", boom)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 36)) as pilot:
            await app.wait_for_ready()
            await app._run_chat_turn("hello")
            await pilot.pause()

            crashes = sorted(crash_directory().glob("crash-*.log"))
            assert len(crashes) == 1
            crash_text = crashes[0].read_text(encoding="utf-8")
            assert "IndexError: synthetic list index out of range" in crash_text
            assert "provider_step" in crash_text or "boom" in crash_text

            ctx_text = app._session_context_file().path.read_text(encoding="utf-8")
            assert f"- crash_log: {crashes[0]}" in ctx_text
            assert "IndexError" in ctx_text
            assert any(str(crashes[0]) in line[1] for line in app._active_lane().lines if line[0] == "note")

    asyncio.run(scenario())


def test_app_handle_exception_writes_crash_log(tmp_path, monkeypatch):
    from textual.app import App

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    delegated = []
    monkeypatch.setattr(App, "_handle_exception", lambda self, err: delegated.append(err))
    try:
        raise RuntimeError("boom in textual handler")
    except RuntimeError as exc:
        app._handle_exception(exc)
    assert len(delegated) == 1
    crashes = sorted(crash_directory().glob("crash-*.log"))
    assert len(crashes) == 1
    body = crashes[0].read_text(encoding="utf-8")
    assert "context: textual_app" in body
    assert "RuntimeError: boom in textual handler" in body


def test_ctrl_c_stops_active_turn_without_exiting_and_double_ctrl_c_exits_when_idle(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_chat(self, text: str, *, resume=None):
        self._chat_turn_task = asyncio.current_task()
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        finally:
            self._chat_turn_task = None

    monkeypatch.setattr(TUIApp, "_run_chat", slow_chat)

    async def scenario():
        app = TUIApp()
        exited = []
        monkeypatch.setattr(app, "exit", lambda *a, **kw: exited.append(True))
        async with app.run_test(size=(120, 36)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one(PromptArea)
            prompt.load_text("run long work")
            await pilot.press("enter")
            await asyncio.wait_for(started.wait(), 5)

            # Ctrl+C while busy stops the running turn and must NOT exit the app.
            await pilot.press("ctrl+c")
            await asyncio.wait_for(cancelled.wait(), 5)
            await pilot.pause(0.05)
            assert exited == []
            assert app._quit_armed_until == 0.0

            # First Ctrl+C while idle asks for confirmation and does NOT exit.
            await pilot.press("ctrl+c")
            await pilot.pause(0.05)
            assert exited == []
            assert app._quit_armed_until > 0.0

            # Second Ctrl+C within the confirmation window exits the app.
            await pilot.press("ctrl+c")
            await pilot.pause(0.05)
            assert exited == [True]

    asyncio.run(scenario())


def test_exit_slash_command_exits_immediately(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        exited = []
        monkeypatch.setattr(app, "exit", lambda *a, **kw: exited.append(True))
        async with app.run_test(size=(120, 36)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one(PromptArea)
            prompt.load_text("/exit")
            app._accept_prompt(prompt, prompt.text)
            await pilot.pause(0.05)
            assert exited == [True]

    asyncio.run(scenario())


def test_shutdown_with_empty_screen_stack_does_not_raise_index_error(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(
        CommandRunOwner,
        "prepare",
        lambda *args, **kwargs: SimpleNamespace(
            argv=("python3", "-c", "import time; time.sleep(30)"),
            cwd=str(tmp_path / "project"),
            request=SimpleNamespace(digest="0" * 64),
            timeout_s=60,
        ),
    )

    started = asyncio.Event()

    async def fake_run(self, preview, approval, on_output=None):
        self._last_cancelled_result = None
        if on_output:
            on_output("started\n")
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self._last_cancelled_result = {
                "argv": list(preview.argv),
                "cwd": preview.cwd,
                "exit_code": -9,
                "cancelled": True,
                "output": "started\n",
                "output_truncated": False,
                "output_bytes": 8,
            }
            raise

    monkeypatch.setattr(CommandRunOwner, "run", fake_run)

    async def fake_provider_step(owner, provider, material, send):
        return (
            {
                "text": "",
                "tool_calls": [
                    {
                        "id": "call_shutdown_1",
                        "type": "function",
                        "function": {
                            "name": "workspace_run",
                            "arguments": json.dumps({"argv": ["python3", "-c", "import time; time.sleep(30)"]}),
                        },
                    }
                ],
            },
            SimpleNamespace(decision="ALLOW", reason="ok"),
        )

    monkeypatch.setattr("isycode.tui_app_chat.provider_step", fake_provider_step)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 36)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one(PromptArea)
            prompt.load_text("start sleep")
            await pilot.press("enter")
            await asyncio.wait_for(started.wait(), 5)
            # Directly verify helpers stay safe if screen_stack is empty during teardown.
            saved_stack = list(app._screen_stack)
            app._screen_stack.clear()
            try:
                app._paint_idea_box()
                app._paint_shell_box()
                app._paint_queued_messages()
            finally:
                app._screen_stack[:] = saved_stack
        # Exiting the run_test context triggers on_unmount while the command is active.
        crashes = list(crash_directory().glob("crash-*.log"))
        assert crashes == []
        ctx_path = app._session_context_file().path
        if ctx_path.exists():
            ctx_text = ctx_path.read_text(encoding="utf-8")
            assert "IndexError" not in ctx_text

    asyncio.run(scenario())


def test_escape_cancellation_records_structured_command_telemetry(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    configure_locale("es")
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(
        CommandRunOwner,
        "prepare",
        lambda *args, **kwargs: SimpleNamespace(
            argv=("python3", "-u", "-c", "import time; print('partial'); time.sleep(30)"),
            cwd=str(tmp_path / "project"),
            request=SimpleNamespace(digest="0" * 64),
            timeout_s=60,
        ),
    )

    started = asyncio.Event()

    async def fake_run(self, preview, approval, on_output=None):
        self._last_cancelled_result = None
        if on_output:
            on_output("partial line\n")
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self._last_cancelled_result = {
                "argv": list(preview.argv),
                "cwd": preview.cwd,
                "exit_code": -9,
                "cancelled": True,
                "output": "partial line\n",
                "output_truncated": False,
                "output_bytes": 13,
            }
            raise

    monkeypatch.setattr(CommandRunOwner, "run", fake_run)

    async def fake_provider_step(owner, provider, material, send):
        return (
            {
                "text": "",
                "tool_calls": [
                    {
                        "id": "call_esc_1",
                        "type": "function",
                        "function": {
                            "name": "workspace_run",
                            "arguments": json.dumps({"argv": ["python3", "-u", "-c", "import time; print('partial'); time.sleep(30)"]}),
                        },
                    }
                ],
            },
            SimpleNamespace(decision="ALLOW", reason="ok"),
        )

    monkeypatch.setattr("isycode.tui_app_chat.provider_step", fake_provider_step)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 36)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one(PromptArea)
            prompt.load_text("sleep for esc test")
            await pilot.press("enter")
            await asyncio.wait_for(started.wait(), 5)
            await pilot.press("escape")
            for _ in range(60):
                await pilot.pause(0.05)
                if app._loop_task is None or app._loop_task.done():
                    break
            assert app._tool_history
            last_tool = app._tool_history[-1]
            payload = json.loads(last_tool["result"])
            assert payload["cancelled"] is True
            assert payload["status"] == "cancelled"
            assert payload["exit_code"] == -9
            assert payload["output"] == "partial line\n"
            assert isinstance(payload["elapsed_s"], (int, float))
            assert payload["argv"] == ["python3", "-u", "-c", "import time; print('partial'); time.sleep(30)"]

            # Inspecting the cancelled job via process_id returns the same structured telemetry.
            inspected = json.loads(await app._run_workspace_command({"process_id": payload["process_id"]}))
            assert inspected["cancelled"] is True
            assert inspected["status"] == "cancelled"
            assert inspected["exit_code"] == -9
            assert inspected["output"] == "partial line\n"
            assert inspected["argv"] == payload["argv"]

            # Canonical session context on disk also keeps the cancelled tool telemetry.
            ctx_text = app._session_context_file().path.read_text(encoding="utf-8")
            # Session context persists sanitized canonical JSON (compact
            # separators) since acf_d44f8a33; values are unchanged.
            assert '"cancelled":true' in ctx_text
            assert '"exit_code":-9' in ctx_text
            assert "partial line" in ctx_text

    asyncio.run(scenario())


def test_real_host_command_cancellation_records_exit_code_and_partial_output(tmp_path, monkeypatch):
    import sys
    from isycode.approvals import ActionApprovalStore
    from isycode.workspace_authority import WorkspaceAuthority

    configure(tmp_path, monkeypatch)
    project = tmp_path / "project"
    authority = WorkspaceAuthority(project)
    authority.set_mode("flow")
    owner = CommandRunOwner(project, authority, ActionApprovalStore())
    argv = [sys.executable, "-IBuc", "import time; print('real_partial', flush=True); time.sleep(30)"]
    preview = owner.prepare(argv, timeout_s=30)

    async def scenario():
        saw_output = asyncio.Event()

        def on_output(chunk: str) -> None:
            if "real_partial" in chunk:
                saw_output.set()

        task = asyncio.create_task(owner.run(preview, None, on_output=on_output))
        await asyncio.wait_for(saw_output.wait(), 5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("expected CancelledError")
        cancelled = owner._last_cancelled_result
        assert isinstance(cancelled, dict)
        assert cancelled["cancelled"] is True
        assert cancelled["argv"] == argv
        assert "real_partial" in cancelled["output"]
        assert isinstance(cancelled["exit_code"], int) and cancelled["exit_code"] != 0

    asyncio.run(scenario())
