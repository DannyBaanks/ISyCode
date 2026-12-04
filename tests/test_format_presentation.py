"""Tests for universal aesthetic format presentation (JSON, Diff, Code)."""
from __future__ import annotations

import json

from isycode.tool_presentation.formats import FormatPresentation, present_format
from isycode.tui_widgets import CommandOutputCard


def test_json_object_expands_multiline_body_and_highlights_summary():
    payload = json.dumps({
        "additions": 160,
        "baseRefName": "master",
        "body": "Follow-up to #16.\n\n## What\n- Read DYLD_LIBRARY_PATH\n- [bold red]not markup[/]",
        "changedFiles": 6,
        "deletions": 4,
        "mergeable": "MERGEABLE",
        "number": 17,
        "state": "OPEN",
        "title": "feat(wins-macho): DYLD_LIBRARY_PATH support",
    })
    pres = present_format(payload, command="bash -c 'gh pr view 17 --json ...'")
    assert isinstance(pres, FormatPresentation)
    assert pres.identity.key == "format-json"
    assert "9 campos" in pres.summary
    assert "number=17" in pres.summary
    assert "state=OPEN" in pres.summary

    expanded = pres.expanded.plain
    # Multiline body is expanded into real lines, not literal `\n`
    assert "\\n" not in expanded
    assert "## What" in expanded
    assert "- Read DYLD_LIBRARY_PATH" in expanded
    # Hostile Rich markup stays literal text
    assert "[bold red]not markup[/]" in expanded


def test_json_with_prefix_header_and_jsonl():
    mixed = '=== CI head sha ===\n{"conclusion":"success","name":"claude-dash CI","sha":"8c93923"}'
    pres = present_format(mixed, command="bash -c 'echo === CI === && gh ...'")
    assert pres is not None
    assert pres.identity.key == "format-json"
    assert "conclusion=success" in pres.summary
    assert "=== CI head sha ===" in pres.expanded.plain

    jsonl = '{"id":1,"ok":true}\n{"id":2,"ok":false}\n'
    pres_l = present_format(jsonl)
    assert pres_l is not None
    assert "2 elementos" in pres_l.summary


def test_unified_diff_presentation():
    diff_text = (
        "diff --git a/src/app.py b/src/app.py\n"
        "index 111..222 100644\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,3 +1,4 @@\n"
        " def hello():\n"
        "-    return 'old'\n"
        "+    return 'new'\n"
        "+    # extra\n"
    )
    pres = present_format(diff_text, command="git diff")
    assert pres is not None
    assert pres.identity.key == "format-diff"
    assert "+2 / -1" in pres.summary
    assert "src/app.py" in pres.expanded.plain


def test_code_presentation_by_command_extension_and_content():
    py_code = "import os\n\ndef greet(name: str) -> str:\n    return f'hi {name}'\n"
    pres = present_format(py_code, command="cat src/demo.py")
    assert pres is not None
    assert pres.identity.key == "format-python"
    assert "Python" in pres.summary
    assert "src/demo.py" in pres.summary
    assert "│" in pres.expanded.plain

    zig_code = 'const std = @import("std");\npub fn main() void {}\n'
    pres_zig = present_format(zig_code, command="bash -c 'head -n 20'")
    assert pres_zig is not None
    assert pres_zig.identity.key == "format-zig"


def test_plain_text_falls_back_to_none():
    assert present_format("hola mundo\nsolo texto normal\n", command="echo hola") is None


def test_command_output_card_cycles_structured_format_and_raw():
    import asyncio
    from textual.app import App

    async def scenario():
        class _Host(App):
            def compose(self):
                self.card = CommandOutputCard("bash -c 'gh pr view 17 --json number,state'",
                                              argv=("bash", "-c", "gh pr view 17 --json number,state"),
                                              program="/bin/bash")
                yield self.card

        host = _Host()
        async with host.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            card = host.card
            assert card.identification is None
            raw = '{"number":17,"state":"OPEN","title":"Test PR"}'
            pres = card.present(raw, 0)
            assert isinstance(pres, FormatPresentation)
            card.finish("exit code 0", output=raw, presentation=pres)
            assert card.view == "collapsed"
            assert "JSON" in card.title_text.plain

            card.action_toggle_output()
            assert card.view == "structured"
            assert card.expanded is True

            card.action_toggle_output()
            assert card.view == "raw"
            assert card.expanded is True

            card.action_toggle_output()
            assert card.view == "collapsed"
            assert card.expanded is False

    asyncio.run(scenario())
