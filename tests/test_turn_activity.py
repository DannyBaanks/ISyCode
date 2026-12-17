"""Per-turn disclosure keeps individual tool owners and chronological output."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from isycode.conversation_lane import ConversationLane
from isycode.tui import TUIApp
from isycode.tui_widgets import (
    ChatArea,
    CommandOutputCard,
    SelectableText,
    ThoughtBlock,
    ToolActivityGroup,
    TurnActivity,
)
from test_command_runner_tui import _preview
from test_daily_tui import configure


def call(index, name="workspace_read"):
    args = {"argv": ["echo", "hi there"]} if name == "workspace_run" else {"path": f"{index}.py"}
    return {"id": str(index), "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "switch"), [
    ((80, 24), "never"),
    ((140, 40), "during"),
    ((100, 30), "entire_command"),
])
async def test_call_opens_in_place_and_search_reveals_it(tmp_path, monkeypatch, size, switch):
    configure(tmp_path, monkeypatch)
    runs = []
    started, resume = asyncio.Event(), asyncio.Event()

    class Owner:
        def __init__(self, *args):
            pass

        def prepare(self, *args, **kwargs):
            return _preview(tmp_path)

        async def run(self, preview, approval, on_output):
            runs.append(preview.argv)
            output = "primer marcador\nsegunda línea\ntercera línea"
            on_output("primer marcador")
            started.set()
            await resume.wait()
            on_output(output[len("primer marcador"):])
            result = {"output": output, "exit_code": 0, "timed_out": False}
            return SimpleNamespace(decision="ALLOW", text=json.dumps(result),
                                   receipt=SimpleNamespace(receipt_id="example"), reason="")

    async def dispatch(self, item):
        if item["function"]["name"] == "workspace_run":
            return item["id"], await self._run_workspace_command({"argv": ["echo", "hi there"]})
        self._append("Lectura de " + item["id"])
        return item["id"], '{"status":"ok"}'

    monkeypatch.setattr("isycode.tui_app_workspace.CommandRunOwner", Owner)
    monkeypatch.setattr(TUIApp, "_command_tool_enabled", lambda self: True)
    monkeypatch.setattr(TUIApp, "_request_is_quiet", lambda *args: True)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool_impl", dispatch)
    app = TUIApp()
    async with app.run_test(size=size) as pilot:
        await app.wait_for_ready()
        app._mount_user_turn("Inspect")
        chat = app.query_one(ChatArea)
        original = app._foreground_lane()
        original.lines.append(("reasoning", "Choose files", 2))
        thought, _ = app._mount_thought()
        thought.set_text("Choose files")
        thought.collapse_to(2)
        await app._dispatch_chat_tool(call(1))
        other = ConversationLane("other")
        app._lanes[other.key] = other
        if switch == "entire_command":
            app._show_lane(other)
            await pilot.pause()
        task = app._pin_task(app._dispatch_chat_tool(call(2, "workspace_run")), original)
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            if switch == "during":
                app._show_lane(other)
                await pilot.pause()
                assert not chat.query(TurnActivity)
                app._show_lane(original)
                await pilot.pause()
                assert chat.query_one(CommandOutputCard).output == "primer marcador"
        finally:
            resume.set()
            await task
        if switch == "entire_command":
            assert not chat.query(CommandOutputCard)
            assert not chat.query(TurnActivity)
            assert not any(kind == "note" and "primer marcador" in text
                           for kind, text, *_ in original.lines)
            app._show_lane(original)
            await pilot.pause()
        thought = chat.query_one(ThoughtBlock)
        await app._dispatch_chat_tool(call(3))
        await app._dispatch_chat_tool(call(4))
        answer = SelectableText("Final answer", classes="assistant-turn")
        await chat.mount(answer)
        await pilot.pause()
        work = chat.query_one(TurnActivity)
        assert work.collapsed and work.region.height == 1
        assert len(work.events) == 4
        assert thought.display and thought.collapsed and answer.display
        assert thought.region.y < work.region.y < answer.region.y
        thought.focus()
        await pilot.press("space")
        assert not thought.collapsed and work.collapsed
        await pilot.press("space")
        assert thought.collapsed and work.collapsed
        first, command, last, fourth = chat.query(ToolActivityGroup)
        card = chat.query_one(CommandOutputCard)
        assert command in card.ancestors
        assert not any(isinstance(row, SelectableText) and "primer marcador" in row.selection_text
                       for row in chat.children)
        assert not any(row.display for row in (first, command, last, fourth))
        await pilot.click(work, offset=(2, 0))
        await pilot.pause()
        assert not work.collapsed and thought.display
        assert command.region.height == 1
        assert await pilot.click(command._title, offset=(2, 0))
        await pilot.pause()
        assert not command.collapsed and first.collapsed and last.collapsed
        assert command._title.region.y < card.region.y < last.region.y
        assert "tercera línea" in card._body.selection_text
        await pilot.press("space")
        await pilot.pause()
        assert command.collapsed
        work.focus()
        await pilot.press("space")
        assert work.collapsed
        app._search_console("primer marcador", Mock())
        await pilot.pause()
        assert not work.collapsed and not command.collapsed and card.expanded
        assert len(runs) == 1
        app._repaint_conversation()
        await pilot.pause()
        assert chat.query_one(TurnActivity).collapsed
        assert chat.query_one(ThoughtBlock).display
        assert len(chat.query(ToolActivityGroup)) == 4
        assert "primer marcador" in chat.query_one(CommandOutputCard).output
        assert len(runs) == 1


@pytest.mark.asyncio
async def test_saved_calls_open_independently_without_replay(tmp_path, monkeypatch):
    from test_sello_phase_f import _ziggrep_note

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await app.wait_for_ready()
        lane = app._foreground_lane()
        lane.lines = [("user", "Review", None), ("assistant", "Done", None)]
        generic = {"name": "workspace_read", "arguments": '{"path":"data.txt"}',
                   "result": '{"text":"saved output"}'}
        lane.tool_history = [dict(item, after_message=1) for item in (generic, _ziggrep_note(), generic)]
        app._repaint_conversation()
        await pilot.pause()
        chat = app.query_one(ChatArea)
        work = chat.query_one(TurnActivity)
        assert work.earlier == 3 and work.collapsed
        assert all(not row.display for row in work.rows)
        work.focus()
        await pilot.press("space")
        await pilot.pause()
        first, last = chat.query(".tool-activity")
        native = chat.query_one(CommandOutputCard)
        assert first.region.height == native.region.height == last.region.height == 1
        assert first.region.y < native.region.y < last.region.y
        await pilot.click(first._title, offset=(1, 0))
        await pilot.pause()
        assert not first.collapsed and last.collapsed
        assert first.query_one(SelectableText).selection_text == "saved output"
        await pilot.click(native.query_one(".command-line"), offset=(1, 0))
        await pilot.pause()
        assert native.expanded and native.status == "Earlier · not run again"
        assert native._spinner_timer is None
        assert not first.collapsed and last.collapsed
        assert not app._shell_jobs


@pytest.mark.asyncio
async def test_consecutive_turns_keep_all_messages_and_alerts_visible(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    replies = ["Entendido. Revisaré los archivos.", "Encontré un cambio.", "Final response",
               "Checking the files", "Second response"]
    rounds = iter(zip(replies, (1, 2, None, 3, None), strict=True))

    async def complete(provider, messages, **kwargs):
        text, tool = next(rounds)
        kwargs["on_chunk"]("reasoning", "checking")
        kwargs["on_chunk"]("content", text)
        return {"text": text, "tool_calls": [call(tool)] if tool else []}

    async def dispatch(self, item):
        return item["id"], '{"error":"tool is not registered by ISyCode"}'

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool_impl", dispatch)
    app = TUIApp()
    async with app.run_test(size=(100, 30)) as pilot:
        await app.wait_for_ready()
        for prompt in ("First", "Second"):
            app._mount_user_turn(prompt)
            await app._run_chat(prompt)
        await pilot.pause()
        chat = app.query_one(ChatArea)
        first_a, first_b, second = chat.query(TurnActivity)
        assert first_a.collapsed and first_b.collapsed and second.collapsed
        assert "Issues 1" in app._render_searchable_text(first_a)
        assert "Issues 1" in app._render_searchable_text(first_b)

        def check_transcript():
            assert [row.selection_text for row in chat.query(".assistant-turn") if row.display] == replies
            assert len([row for row in chat.query(ThoughtBlock) if row.display and row.collapsed]) == len(replies)
            clocks = list(chat.query(".message-clock"))
            assert clocks and all(row.display for row in clocks)
            assert any("Tool blocked" in row.selection_text and row.display for row in chat.query(SelectableText))

        check_transcript()
        first_a.expand()
        await pilot.pause()
        assert [row.display for row in chat.query(ToolActivityGroup)] == [True, False, False]
        first_b.expand()
        await pilot.pause()
        assert [row.display for row in chat.query(ToolActivityGroup)] == [True, True, False]
        check_transcript()
        first_a.action_toggle_work()
        first_b.action_toggle_work()
        await pilot.pause()
        assert all(not row.display for row in chat.query(ToolActivityGroup))
        check_transcript()
        original = app._foreground_lane()
        other = ConversationLane("other")
        app._lanes[other.key] = other
        app._show_lane(other)
        await pilot.pause()
        assert not chat.query(".assistant-turn")
        app._show_lane(original)
        await pilot.pause()
        assert [work.collapsed for work in chat.query(TurnActivity)] == [True, True, True]
        check_transcript()


@pytest.mark.asyncio
async def test_fold_during_followup_keeps_both_updates_on_screen(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda *_: None)
    updates = ("Entendido, dejo ese proyecto para luego.", "El proceso sigue activo.")
    replies = iter([("", 1), (updates[0], 2), (updates[1], 3), ("Listo.", None)])
    followup = "Ese proyecto déjalo para luego"
    started, resume = asyncio.Event(), asyncio.Event()
    running, finish = asyncio.Event(), asyncio.Event()

    async def complete(provider, messages, **kwargs):
        text, index = next(replies)
        if text:
            kwargs["on_chunk"]("reasoning", "Revisión del estado")
            kwargs["on_chunk"]("content", text)
        return {"text": text, "tool_calls": [call(index, "workspace_run")] if index else []}

    async def dispatch(self, item):
        if item["id"] == "1":
            started.set()
            await resume.wait()
        elif item["id"] == "3":
            running.set()
            await finish.wait()
        return item["id"], '{"status":"ok"}'

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(TUIApp, "_dispatch_chat_tool_impl", dispatch)
    app = TUIApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await app.wait_for_ready()
        prompt = app.query_one("#prompt-input")
        app._accept_prompt(prompt, "Revisa los proyectos")
        task = app._loop_task
        try:
            await asyncio.wait_for(started.wait(), 5)
            prompt.load_text(followup)
            await pilot.press("enter")
            resume.set()
            await asyncio.wait_for(running.wait(), 5)
            await pilot.pause()
            activities = list(app.query_one(ChatArea).query(TurnActivity))
            assert len(activities) == 3
            work = activities[-1]
            assert len(work.events) == 1

            def check_screen(collapsed):
                assert work.collapsed == collapsed
                screen = "\n".join(strip.text for strip in app.screen._compositor.render_strips())
                assert all(screen.count(text) == 1 for text in (followup, *updates))
                assert screen.index(followup) < screen.index(updates[0]) < screen.index(updates[1])
                assert all(row.display != collapsed for row in work.rows)

            check_screen(True)
            await pilot.click(work, offset=(2, 0))
            await pilot.pause()
            check_screen(False)
            await pilot.press("space")
            await pilot.pause()
            check_screen(True)
        finally:
            resume.set()
            finish.set()
            await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_git_log_and_branches_stay_inside_their_calls_while_away(tmp_path, monkeypatch):
    from isycode.git_owner import git_executable
    from isycode.tui import CommandApprovalScreen
    from isycode.workspace_authority import WorkspaceAuthority
    from test_flow_commit import _git

    if git_executable() is None:
        pytest.skip("git is not installed")
    project = configure(tmp_path, monkeypatch)
    _git(project, "init", "-q")
    (project / "sample.txt").write_text("sample", encoding="utf-8")
    _git(project, "add", "sample.txt")
    _git(project, "commit", "-qm", "sample-history", "--", "sample.txt")
    _git(project, "branch", "sample-branch")
    WorkspaceAuthority(project).set_mode("flow")
    app = TUIApp()

    async def review(screen):
        assert isinstance(screen, CommandApprovalScreen)
        return True

    monkeypatch.setattr(app, "_await_screen", review)
    async with app.run_test(size=(120, 36)) as pilot:
        await app.wait_for_ready()
        app._mount_user_turn("Show history and branches")
        original = app._foreground_lane()
        other = ConversationLane("other")
        app._lanes[other.key] = other
        app._show_lane(other)
        await pilot.pause()
        chat = app.query_one(ChatArea)
        commands = [(["git", "log", "--oneline", "-30", "--no-decorate"], "sample-history"),
                    (["git", "branch", "-a"], "sample-branch")]
        for argv, marker in commands:
            item = {"id": marker, "function": {"name": "workspace_run",
                                               "arguments": json.dumps({"argv": argv})}}
            _, result = await app._pin_task(app._dispatch_chat_tool(item), original)
            assert marker in json.loads(result).get("output", ""), result
            assert not chat.query(CommandOutputCard)
        app._show_lane(original)
        await pilot.pause()
        work = chat.query_one(TurnActivity)
        assert work.collapsed and len(work.events) == len(commands)
        assert not any(kind == "note" and "sample-" in text for kind, text, *_ in original.lines)
        await pilot.click(work, offset=(2, 0))
        await pilot.pause()
        groups = list(chat.query(ToolActivityGroup))
        assert len(groups) == len(commands)
        for group, (argv, marker) in zip(groups, commands, strict=True):
            assert group.collapsed and group.region.height == 1
            assert " ".join(argv) in group.title
            await pilot.click(group._title, offset=(2, 0))
            await pilot.pause()
            assert not group.collapsed
            assert marker in group.query_one(CommandOutputCard).output
            await pilot.press("space")
            await pilot.pause()
            assert group.collapsed
        assert len(app._shell_jobs) == len(commands)
