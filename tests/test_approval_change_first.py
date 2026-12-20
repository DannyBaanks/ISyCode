"""Approval dialogs show the change before the structural details."""
from __future__ import annotations

import asyncio
from pathlib import Path

from textual.app import App

from isycode.security import ActionRequest
from isycode.tui_diff import unified
from isycode.tui_screens_approval import WriteApprovalScreen
from isycode.workspace_write import WritePreview

DIFF = "--- a/src/helper.py\n+++ b/src/helper.py\n@@ -1,2 +1,2 @@\n def helper():\n-    return 1\n+    return 2\n"


def test_narrow_view_can_drop_the_file_header_the_card_already_names():
    assert unified(DIFF).plain.startswith("--- a/src/helper.py")
    assert unified(DIFF, show_paths=False).plain.startswith("@@ -1,2 +1,2 @@")


def test_write_review_puts_the_diff_above_the_structural_fields(tmp_path: Path):
    request = ActionRequest("workspace.files.write", tmp_path, "src/helper.py")
    preview = WritePreview(request, "src/helper.py", DIFF, False, "def helper():\n    return 2\n")

    class Host(App):
        async def on_mount(self):
            await self.push_screen(WriteApprovalScreen(preview))

    async def scenario():
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            body = app.screen.query_one("#write-approval-body")
            ids = [child.id or " ".join(child.classes) for child in body.children]
            diff_at = ids.index("write-approval-diff")
            structural_at = next(i for i, name in enumerate(ids) if "isy-dialog-structural" in name)
            assert diff_at < structural_at
            # The diff starts inside the visible part of the review on 80x24.
            diff = app.screen.query_one("#write-approval-diff")
            assert diff.region.y < body.region.bottom

    asyncio.run(scenario())


def test_api_key_form_shows_every_field_with_its_name_on_80x24():
    from textual.widgets import Input
    from isycode.tui_screens_grants import AddCredentialScreen

    class Host(App):
        async def on_mount(self):
            await self.push_screen(AddCredentialScreen())

    async def scenario():
        app = Host()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            body = app.screen.query_one("#credential-body")
            for field_id in ("credential-name", "credential-service", "credential-secret",
                             "credential-purpose"):
                field = app.screen.query_one("#" + field_id, Input)
                assert field.border_title
                # The field's text row is inside the visible review area.
                assert body.region.y <= field.region.y + 1 < body.region.bottom, field_id

    asyncio.run(scenario())
