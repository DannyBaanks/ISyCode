import asyncio
from types import SimpleNamespace
from isycode.tui import TUIApp, ShellBox, ShellProcessesScreen
from isycode.command_runner import CommandRunOwner
from test_daily_tui import configure

def test_background_returns_before_completion_and_stop_keeps_chat_alive(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(CommandRunOwner, "prepare", lambda *args, **kwargs: SimpleNamespace(argv=("echo", "fixture"), request=object(), timeout_s=120))
    async def scenario():
        started, stopped = asyncio.Event(), asyncio.Event()
        async def run(self, preview, approval, on_output):
            on_output("live output\n")
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                stopped.set()
                raise
        monkeypatch.setattr(CommandRunOwner, "run", run)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            result = await app._run_workspace_command({"argv": ["echo", "fixture"], "background": True})
            assert 'process-1' in result
            await asyncio.wait_for(started.wait(), 3)
            await pilot.press("ctrl+s")
            assert app.query_one("#shell-box", ShellBox).display
            app._open_shell_box()
            await pilot.pause()
            assert isinstance(app.screen, ShellProcessesScreen)
            app.screen._selected_job = "process-1"
            app.screen.refresh_jobs()
            await pilot.click("#shell-stop")
            await asyncio.wait_for(stopped.wait(), 3)
            await pilot.pause()
            assert app._shell_jobs["process-1"]["status"] == "cancelled"
            await pilot.press("escape", "ctrl+s")
            assert app.query_one("#idea-box").display
    asyncio.run(scenario())


def test_ctrl_b_detaches_foreground_process_without_killing_it(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(CommandRunOwner, "prepare", lambda *args, **kwargs: SimpleNamespace(argv=("echo", "fixture"), request=object(), timeout_s=120))

    async def scenario():
        started, stopped = asyncio.Event(), asyncio.Event()

        async def run(self, preview, approval, on_output):
            on_output("still running\n")
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                stopped.set()
                raise

        monkeypatch.setattr(CommandRunOwner, "run", run)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            sidebar_before = app._rail_visible
            command = asyncio.create_task(app._run_workspace_command({"argv": ["echo", "fixture"]}))
            await asyncio.wait_for(started.wait(), 3)
            app.action_toggle_sidebar()
            result = await asyncio.wait_for(command, 3)
            import json
            payload = json.loads(result)
            assert payload["background"] is True
            assert payload["process_id"] == "process-1"
            assert payload["status"] == "running"
            job = app._shell_jobs["process-1"]
            assert job["background"] is True
            assert not job["task"].done()
            assert not stopped.is_set()
            assert app._rail_visible == sidebar_before

            app._open_shell_box()
            await pilot.pause()
            app.screen._selected_job = "process-1"
            app.screen.refresh_jobs()
            await pilot.click("#shell-stop")
            await asyncio.wait_for(stopped.wait(), 3)
            await pilot.pause()
            assert job["status"] == "cancelled"

    asyncio.run(scenario())


def test_ctrl_b_without_a_foreground_process_still_toggles_sidebar(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            before = app._rail_visible
            app.action_toggle_sidebar()
            assert app._rail_visible is not before
            app.action_toggle_sidebar()
            assert app._rail_visible is before

    asyncio.run(scenario())


def test_background_process_output_can_be_inspected_by_process_id(tmp_path, monkeypatch):
    import json
    from isycode.action_runtime import ActionOutcome, ActionReceipt
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(CommandRunOwner, "prepare", lambda *args, **kwargs: SimpleNamespace(
        argv=("echo", "bg-start"), request=SimpleNamespace(digest="0" * 64), timeout_s=120))

    async def scenario():
        done = asyncio.Event()

        async def run(self, preview, approval, on_output):
            on_output("bg-start\n")
            done.set()
            payload = json.dumps({"exit_code": 0, "timed_out": False, "output": "bg-start\n", "output_truncated": False})
            receipt = ActionReceipt("rcpt_1234567890abcdef", "workspace.command.run", preview.request.digest, "ALLOW", "SUCCESS", "0" * 64)
            return ActionOutcome(payload, "ALLOW", receipt, "ok")

        monkeypatch.setattr(CommandRunOwner, "run", run)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            res = json.loads(await app._run_workspace_command({"argv": ["echo", "bg-start"], "background": True}))
            pid = res["process_id"]
            assert res["argv"] == ["echo", "bg-start"]
            await asyncio.wait_for(done.wait(), 3)
            await asyncio.wait_for(app._shell_jobs[pid]["task"], 3)
            inspected = json.loads(await app._run_workspace_command({"process_id": pid}))
            assert inspected["process_id"] == pid
            assert inspected["argv"] == ["echo", "bg-start"]
            assert inspected["status"] == "completed"
            assert inspected["exit_code"] == 0
            assert inspected["timed_out"] is False
            assert inspected["cancelled"] is False
            assert isinstance(inspected["elapsed_s"], (int, float))
            assert inspected["done"] is True
            assert "bg-start" in inspected["output"]
            missing = json.loads(await app._run_workspace_command({"process_id": "process-999"}))
            assert "unknown process_id" in missing["error"]

    asyncio.run(scenario())


def test_background_process_status_stays_machine_readable_under_spanish_locale(tmp_path, monkeypatch):
    import json
    from isycode.action_runtime import ActionOutcome, ActionReceipt
    from isycode.localization import configure_locale
    from isycode.user_defaults import UserDefaultsStore

    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(locale="es")
    configure_locale("es")
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    argv = ("python3", "-IBuc", "print('start')")
    monkeypatch.setattr(CommandRunOwner, "prepare", lambda *args, **kwargs: SimpleNamespace(
        argv=argv, cwd=str(tmp_path / "project"), request=SimpleNamespace(digest="0" * 64), timeout_s=60))

    async def scenario():
        async def run(self, preview, approval, on_output):
            on_output("start\n")
            payload = json.dumps({"exit_code": 0, "timed_out": False, "output": "start\n", "output_truncated": False})
            receipt = ActionReceipt("rcpt_abcdef1234567890", "workspace.command.run", preview.request.digest, "ALLOW", "SUCCESS", "0" * 64)
            return ActionOutcome(payload, "ALLOW", receipt, "ok")

        monkeypatch.setattr(CommandRunOwner, "run", run)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            configure_locale("es")
            res = json.loads(await app._run_workspace_command({"argv": list(argv), "background": True}))
            pid = res["process_id"]
            await asyncio.wait_for(app._shell_jobs[pid]["task"], 3)
            inspected = json.loads(await app._run_workspace_command({"process_id": pid}))
            assert inspected["argv"] == list(argv)
            assert inspected["status"] == "completed"
            assert inspected["exit_code"] == 0
            assert "código de salida" not in inspected["status"]
            assert app._shell_jobs[pid]["display_status"] == "código de salida 0"

    asyncio.run(scenario())
