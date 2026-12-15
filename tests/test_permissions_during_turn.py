"""A live permission change stays in the composer and still needs consent."""

import asyncio
import json

import pytest

from isycode.tui import TUIApp
from isycode.tui_screens_approval import ConfirmScreen, MemoryConfirmScreen
from isycode.workspace_authority import WorkspaceAuthority
from test_daily_tui import configure


@pytest.mark.asyncio
async def test_live_permissions_are_local_and_cover_memory(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(150, 41)) as pilot:
        await app.wait_for_ready(timeout=30)
        WorkspaceAuthority(root).set_mode("flow")
        gate = asyncio.Event()
        app._start_operation(gate.wait(), "Chat · working")
        task = app._loop_task
        app._chat_turn_task = task
        prompt = app.query_one("#prompt-input")
        screens = []

        async def decide(screen):
            screens.append(type(screen))
            return isinstance(screen, ConfirmScreen) and len(screens) > 1

        app._await_screen = decide

        async def submit(command):
            prompt.load_text(command)
            app._accept_prompt(prompt, command)
            await asyncio.gather(*app._live_command_tasks)
            assert app._loop_task is task and not task.done()
            assert not app._pending_steering
            assert not app._queued_messages
            assert not prompt.text

        try:
            await submit("/steer /permissions full")
            assert screens == [ConfirmScreen] and not app._flow_full_access()
            await submit("/steer /permissions full")
            assert app._flow_full_access()
            await submit("/permissions status")
            from isycode.localization import tr

            chip = app.query_one("#mode-button")
            assert tr("Flow · Full") in str(chip.label)
            # Flow runs host commands without a sandbox: its tooltip says so.
            assert "sandbox" in str(chip.tooltip)
            topics = await app._call_workspace_memory("memory_list_topics", {})
            assert "topics" in json.loads(topics)["data"]
            reply = await app._call_workspace_memory(
                "memory_store", {"topic": "example", "content": "test"}
            )
            memory_id = json.loads(reply)["id"]

            async def call(tool_name, **args):
                return json.loads(await app._call_workspace_memory(tool_name, args))

            assert (await call("memory_update", id=memory_id, content="new"))["updated"]
            graph = await call("memoir_create", name="sample", description="test")
            nodes = []
            for node in ("A", "B"):
                concept = await call(
                    "memoir_add_concept",
                    memoir="sample",
                    name=node,
                    definition="fixture",
                    labels=["test"],
                )
                nodes.append(concept["id"])
            link = await call(
                "memoir_link",
                memoir="sample",
                source_id=nodes[0],
                target_id=nodes[1],
                relation="checks",
            )
            assert "error" not in link
            assert (await call("memoir_forget", id=graph["id"], name="sample"))["forgotten"]
            assert (await call("memory_forget", id=memory_id))["forgotten"]
            (root / "sample.txt").write_text("compare this")
            packed = await app._call_workspace_pack({"paths": ["sample.txt"], "token_budget": 1000})
            assert "compare this" in packed
            assert screens == [ConfirmScreen, ConfirmScreen]
            await submit("/permissions off")
            assert not app._flow_full_access()
            # Normal Flow stores memory directly; only forgetting asks for review.
            before = list(screens)
            stored = await call("memory_store", topic="demo", content="test")
            assert stored["stored"] and screens == before
            assert (await call("memory_forget", id=stored["id"]))["status"] == "rejected_by_user"
            assert screens[-1] == MemoryConfirmScreen
            await submit("/permissions yolo")
            assert app._flow_full_access()
            authority = WorkspaceAuthority(root)
            authority.set_grant("workspace.memory.write", enabled=False)
            await submit("/permissions full")
            assert (await call("memory_store", topic="demo", content="test"))["decision"] == "DENY"
        finally:
            gate.set()
            await task
            app._chat_turn_task = None
            await pilot.pause()
