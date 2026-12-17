"""Side-by-side diff view: parser, alignment, line numbers, approval screens."""

import pytest

from isycode.diff_view import hunk_rows, parse_unified_diff, side_by_side_table

SAMPLE = """--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@
 import os
-value = 1
+value = 2
 print(value)
+print("done")
@@ -10 +11 @@
-x = 1
+x = 2
"""


def test_parser_keeps_kinds_and_line_numbers():
    hunks = parse_unified_diff(SAMPLE)
    assert len(hunks) == 2
    first = hunks[0]
    assert (first.old_start, first.new_start) == (1, 1)
    kinds = [row.kind for row in first.rows]
    assert kinds == ["context", "del", "add", "context", "add"]
    assert first.rows[1].old_no == 2 and first.rows[1].new_no is None
    assert first.rows[2].new_no == 2 and first.rows[2].old_no is None
    assert first.rows[3].old_no == 3 and first.rows[3].new_no == 3
    assert first.rows[4].new_no == 4


def test_rows_align_with_padding_on_the_other_side():
    pairs = hunk_rows(parse_unified_diff(SAMPLE)[0])
    assert pairs[1][0].plain.startswith("   2") and "value = 1" in pairs[1][0].plain
    assert "value = 2" in pairs[1][1].plain and pairs[1][1].plain.startswith("   2")
    assert pairs[2][0].plain.startswith("   3") and pairs[2][1].plain.startswith("   3")
    assert not pairs[3][0].plain.strip() and 'print("done")' in pairs[3][1].plain


def test_table_has_path_header_and_hunks():
    table = side_by_side_table(SAMPLE, "app.py")
    assert table.row_count >= 4


def test_new_file_is_all_additions():
    diff = "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,2 @@\n+one\n+two\n"
    hunks = parse_unified_diff(diff)
    assert [row.kind for row in hunks[0].rows] == ["add", "add"]
    assert [row.new_no for row in hunks[0].rows] == [1, 2]


@pytest.mark.asyncio
async def test_write_approval_shows_side_by_side(tmp_path, monkeypatch):
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    from isycode.approvals import ActionApprovalStore
    from isycode.tui import TUIApp, WriteApprovalScreen
    from isycode.workspace_authority import WorkspaceAuthority
    from isycode.workspace_write import WorkspaceWriteOwner

    app = TUIApp()
    async with app.run_test(size=(120, 40)) as pilot:
        root = app._workspace_root
        (root / "app.py").write_text("value = 1\nprint(value)\n")
        owner = WorkspaceWriteOwner(root, WorkspaceAuthority(root), ActionApprovalStore())
        preview = owner.preview_edit("app.py", "value = 1", "value = 2")
        await app.push_screen(WriteApprovalScreen(preview))
        await pilot.pause()
        from isycode.tui_diff import DiffView

        view = app.screen.query_one(DiffView)
        assert "value = 1" in view.content.plain and "value = 2" in view.content.plain
        assert any(
            "value = 1" in row and "value = 2" in row for row in view.content.plain.splitlines()
        )


def test_side_by_side_wraps_and_preserves_patch_edge_cases():
    from rich.cells import cell_len

    from isycode.diff_view import change_counts
    from isycode.tui_diff import comparison

    patch = (
        "--- a/f\n+++ b/f\n@@ -4,2 +4,3 @@\n---literal\n-"
        + "界" * 46
        + "OLD_END\n\\ No newline at end of file\n"
        + "+++literal\n+"
        + "a" * 90
        + "NEW_END\n+extra\n"
    )
    assert change_counts(patch) == (3, 2)
    split, mapping = comparison(patch, 110, show_paths=False)
    lines = split.plain.splitlines()
    assert mapping and all(cell_len(row) == 110 for row in lines)
    assert "--literal" in lines[1] and "++literal" in lines[1]
    for side, expected in enumerate(("界" * 46 + "OLD_END", "a" * 90 + "NEW_END")):
        wrapped = "".join(
            row[side].source[row[side].start : row[side].end]
            for row in mapping
            if row[side] and row[side].source == expected
        )
        assert wrapped == expected
    assert "No newline at end of file" in split.plain
    assert "extra" in lines[-1] and not lines[-1][:54].strip()
    assert comparison(patch, 62)[0].plain == patch
    for raw in ("Binary files differ", "@@ malformed @@\n+data", patch + "truncated"):
        assert comparison(raw, 120)[0].plain == raw


@pytest.mark.asyncio
async def test_applied_diff_and_slash_resize_and_select(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from textual.geometry import Offset
    from textual.selection import Selection

    from isycode.tui import TUIApp
    from isycode.tui_app_menu import _diff_cmd
    from isycode.tui_diff import DiffView
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    old = "old = 100"
    new = "\tvalue = 200" + "x" * 100 + "_END"
    patch = f"--- a/demo.py\n+++ b/demo.py\n@@ -1 +1 @@\n-{old}\n+{new}\n"

    async def fake_git(name, arguments, *, paginate):
        assert not paginate
        assert name == "git_diff" and arguments["staged"]
        return json.dumps({"diff": SAMPLE})

    async with app.run_test(size=(190, 41)) as pilot:
        await app.wait_for_ready(timeout=30)
        app._show_applied_diff(SimpleNamespace(path="demo.py", diff=patch))
        app._git_tool = fake_git
        await _diff_cmd(app, "--staged")
        await pilot.pause()
        view, git = app.query(DiffView)
        assert old in view.content.plain.splitlines()[1]
        assert "value = 200" in view.content.plain.splitlines()[1]
        assert "_END" in view.content.plain
        assert any(
            "value = 1" in row and "value = 2" in row for row in git.content.plain.splitlines()
        )
        width = view.content_size.width
        start = (width - 1) // 2 + 1 + 6
        selection = Selection.from_offsets(Offset(width - 1, 2), Offset(start, 1))
        assert view.get_selection(selection)[0] == new
        assert view.get_selection(Selection.from_offsets(Offset(6, 1), Offset(9, 1)))[0] == "old"
        assert view.content_size.height == 3
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert view.content.plain == patch
        await pilot.resize_terminal(190, 41)
        await pilot.pause(0.3)
        assert view._width == view.content_size.width
        assert len(view.content.plain.splitlines()) == 3
        assert view.content_size.height == 3
