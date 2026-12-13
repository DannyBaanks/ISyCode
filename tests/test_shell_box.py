import asyncio
from types import SimpleNamespace
from isycode.tui import TUIApp, ShellBox, ShellProcessesScreen, LiveShellOutputScreen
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
            await pilot.press("ctrl+b")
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
            await pilot.pause()
            button = app.query_one("#shells-button")
            assert button.display and "1 shell" in str(button.label)

            app._open_shell_box()
            await pilot.pause()
            app.screen._selected_job = "process-1"
            app.screen.refresh_jobs()
            await pilot.click("#shell-stop")
            await asyncio.wait_for(stopped.wait(), 3)
            await pilot.pause()
            assert job["status"] == "cancelled"

    asyncio.run(scenario())


def test_ctrl_b_without_a_foreground_process_does_not_touch_the_sidebar(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            before = app._rail_visible
            await pilot.press("ctrl+b")
            assert app._rail_visible is before
            assert not app.query_one("#shells-button").display

    asyncio.run(scenario())


def test_arrows_toggle_sidebar_only_on_an_empty_composer(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            prompt.focus()
            assert not app._rail_visible
            await pilot.press("left")
            assert app._rail_visible and prompt.has_focus
            await pilot.press("right")
            assert not app._rail_visible and prompt.has_focus
            prompt.load_text("abc")
            await pilot.press("left")
            assert not app._rail_visible and prompt.cursor_location == (0, 2)
            await pilot.press("right")
            assert not app._rail_visible and prompt.cursor_location == (0, 3)

    asyncio.run(scenario())


def test_shells_button_lists_background_shells_and_streams_live_output(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(CommandRunOwner, "prepare", lambda *args, **kwargs: SimpleNamespace(argv=("echo", "fixture"), request=object(), timeout_s=120))

    async def scenario():
        gate = asyncio.Event()
        emitted = []

        async def run(self, preview, approval, on_output):
            on_output("first line\n")
            await gate.wait()
            on_output("second line\n")
            emitted.append(True)
            await asyncio.Event().wait()

        monkeypatch.setattr(CommandRunOwner, "run", run)
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert not app.query_one("#shells-button").display
            await app._run_workspace_command({"argv": ["echo", "fixture"], "background": True})
            await pilot.pause(0.2)
            button = app.query_one("#shells-button")
            assert button.display and "1 shell" in str(button.label)
            await app._run_workspace_command({"argv": ["echo", "fixture"], "background": True})
            await pilot.pause(0.2)
            assert "2 shells" in str(button.label)
            await pilot.click("#shells-button")
            await pilot.pause()
            assert isinstance(app.screen, ShellProcessesScreen) and app.screen.background_only
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, LiveShellOutputScreen)
            assert "first line" in app.screen._text and "second line" not in app.screen._text
            gate.set()
            for _ in range(20):
                await pilot.pause(0.05)
                if "second line" in app.screen._text:
                    break
            assert "second line" in app.screen._text
            job = app.screen._job()
            assert not app.screen.query_one("#live-shell-stop").disabled
            await pilot.click("#live-shell-stop")
            await pilot.pause(0.3)
            assert job["status"] == "cancelled"
            assert app.screen.query_one("#live-shell-stop").disabled
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, ShellProcessesScreen)
            assert not job["listeners"]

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
            assert not app.query_one("#shells-button").display
            assert not app._background_shell_jobs()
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


def test_background_list_tracks_active_ids_and_keeps_history(tmp_path, monkeypatch):
    from textual.widgets import OptionList

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            jobs = app._shell_jobs
            for i, argv in enumerate((
                ["bash", "-c", "cd '/some path' && gh repo create project " + "word " * 200],
                ["/bin/bash", "/tmp/upload_batch.sh", "--quiet"],
                ["python3", "-u", "/tmp/[bold] datos.py", "--private"],
                ["bash", "/tmp/" + "測" * 100 + ".sh"],
            ), start=1):
                jobs[f"process-{i}"] = dict(argv=argv, command=" ".join(argv), background=True,
                                           task=asyncio.get_running_loop().create_future(),
                                           status="running", output=f"result {i}")
            jobs["process-1"]["status"] = "completed"
            app._paint_shell_box()
            button = app.query_one("#shells-button")
            assert "3 shells" in str(button.label)
            app._open_background_shells()
            await pilot.pause()
            screen = app.screen
            options = screen.query_one("#shell-processes", OptionList)
            assert options.option_count == 3
            assert str(options.get_option_at_index(0).prompt) == "upload_batch.sh"
            assert str(options.get_option_at_index(1).prompt) == "[bold] datos.py"
            assert options.virtual_size.height <= 3
            await pilot.press("down")
            assert screen._selected_job == "process-3"
            jobs["process-2"]["status"] = "failed"
            app._paint_shell_box()
            await pilot.pause()
            assert "2 shells" in str(button.label)
            assert options.highlighted == 0 and screen._selected_job == "process-3"
            assert "result 3" in str(screen.query_one("#shell-text").render())
            await pilot.press("enter")
            assert app.screen.job_id == "process-3"
            jobs["process-3"]["status"] = "timed_out"
            app._paint_shell_box()
            await pilot.press("escape")
            assert screen._selected_job == "process-4"
            assert "1 shell" in str(button.label)
            jobs["process-4"]["status"] = "cancelled"
            app._paint_shell_box()
            await pilot.pause()
            assert not button.display and options.option_count == 0
            assert screen._selected_job is None and screen.query_one("#shell-stop").disabled
            assert screen.query_one("#shell-open").disabled
            assert "No background shells" in str(screen.query_one("#shell-text").render())
            await pilot.press("escape", "ctrl+s")
            app.query_one("#shell-box").focus()
            await pilot.press("space")
            await pilot.pause()
            history = app.screen.query_one("#shell-processes", OptionList)
            assert history.option_count == 4
            assert "gh repo create" not in str(history.get_option_at_index(0).prompt)
            assert "result 1" in str(app.screen.query_one("#shell-text").render())
            await pilot.press("escape")
    asyncio.run(scenario())


def test_shell_labels_use_scripts_and_do_not_echo_code_or_arguments():
    from isycode.tui_screens_sessions import _script_label

    assert _script_label(["bash", "-lc", "cd '/some path' && bash /tmp/run.sh --key foo"]) == "run.sh"
    assert _script_label(["bash", "-c", "cd /project && gh repo create project; git push"]) == "gh"
    assert _script_label(["bash", "-c", "echo 'unfinished"]) == "bash"
    assert _script_label(["python3", "-IBuc", "print('private')"]) == "python3"
    assert _script_label(["python3.12", "-m", "pytest", "-x"]) == "pytest"
    assert _script_label(["/bin/bash", "--", "/var/tmp/upload batch.sh", "--verbose"]) == "upload batch.sh"
    assert _script_label(["/usr/bin/git", "status", "--short"]) == "git"
    assert _script_label(["./build.sh", "--verbose"]) == "build.sh"


def test_many_shells_and_large_output_keep_buttons_visible(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            for index in range(10):
                app._shell_jobs[f"process-{index}"] = dict(
                    argv=["bash", f"script-{index}.sh"], task=asyncio.get_running_loop().create_future(),
                    status="running" if not index else "queued", output="sample\n" * 50, background=True)
            app._open_background_shells()
            for size in [(80, 24), (100, 30), (140, 40), (80, 24)]:
                await pilot.resize_terminal(*size)
                await pilot.pause()
                card = app.screen.query_one("#shell-card")
                for button in ("#shell-close", "#shell-stop", "#shell-open"):
                    assert card.region.contains_region(card.query_one(button).region)
            await pilot.press("end")
            assert app.screen._selected_job == "process-9"
            assert "Queued" in str(app.screen.query_one("#shell-output").border_title)
            await pilot.click("#shell-close")
            assert not isinstance(app.screen, ShellProcessesScreen)
    asyncio.run(scenario())
