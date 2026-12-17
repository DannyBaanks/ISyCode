"""Sello ISyCo phase A: identity registry, ZiGrep parser and common renderer.

Fixtures under tests/fixtures/ziggrep are real ``ziggrep`` 0.4.0-dev output
(argv, stdout+stderr and exit status), captured on 2026-12-03, including a
file with Rich markup, ANSI colour, a bidi override and CJK text.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from rich.text import Text

from isycode.tool_presentation import identify, present, registered
from isycode.tool_presentation.render import mark, render_collapsed, render_expanded

FIXTURES = Path(__file__).parent / "fixtures" / "ziggrep"


@pytest.fixture
def unicode_glyphs():
    """Exercise Unicode UI states regardless of the runner's NO_COLOR setting."""
    from isycode.tui_theme import ascii_only, set_ascii_only

    previous = ascii_only()
    set_ascii_only(False)
    try:
        yield
    finally:
        set_ascii_only(previous)


def _fixture(name: str):
    # These captures contain UTF-8 Unicode (including CJK and bidi controls).
    # Pin the encoding instead of relying on Windows' cp1252 locale default.
    argv = tuple((FIXTURES / f"{name}.argv").read_text(encoding="utf-8").splitlines())
    output = (FIXTURES / f"{name}.out").read_text(encoding="utf-8")
    code = int((FIXTURES / f"{name}.rc").read_text(encoding="utf-8"))
    return argv, output, code


def _present(name: str):
    argv, output, code = _fixture(name)
    identification = identify(argv, "/home/danny/.local/bin/ziggrep")
    assert identification is not None
    return present(identification, output, code)


# ── identification: only the exact program, never a guess ──────────────

def test_registry_has_ziggrep_with_unicode_and_ascii_marks():
    keys = {identity.key: identity for identity in registered()}
    assert keys["ziggrep"].glyph == "⌕"
    assert keys["ziggrep"].ascii_tag == "[zg]"


@pytest.mark.parametrize("argv, program", [
    (("bash", "-c", "ziggrep -n foo ."), "/bin/bash"),     # a shell is never identified
    (("python3", "ziggrep", "-n"), "/usr/bin/python3"),    # merely named in arguments
    (("zgrep", "-n", "foo", "x.gz"), "/bin/zgrep"),        # gzip's zgrep is not ZiGrep
    (("ziggrep", "-n", "foo", "."), "/usr/bin/grep"),      # argv[0] disagrees with the program
    (("rtk", "ziggrep", "foo"), "/usr/bin/rtk"),           # only "rtk proxy <tool>" is a wrapper
    ((), None),
])
def test_uncertain_commands_keep_the_generic_card(argv, program):
    assert identify(argv, program) is None


def test_rtk_proxy_wrapper_is_unwrapped_once():
    found = identify(("rtk", "proxy", "ziggrep", "-n", "foo", "."), "/usr/local/bin/rtk")
    assert found is not None and found.wrapper == "rtk proxy"
    assert found.argv == ("ziggrep", "-n", "foo", ".")


# ── ZiGrep parser on real output ────────────────────────────────────────

def test_numbered_matches_group_by_file_and_count_lines():
    p = _present("n")
    assert p.outcome == "matches"
    assert [g.path for g in p.groups] == ["a.txt", "hostile.txt", "sub/b-1.txt"]
    assert p.summary == "6 matching lines · 3 files"
    # A path with "-1." and a text with ":9:" still split at the real separator.
    b = p.groups[2]
    assert (b.lines[0].number, b.lines[0].text) == (2, "foo:9:x")


def test_context_before_the_first_match_resolves_its_file():
    p = _present("context")
    a = p.groups[0]
    assert a.path == "a.txt"
    assert (a.lines[0].number, a.lines[0].text, a.lines[0].context) == (1, "alpha", True)
    assert all(g.count > 0 for g in p.groups)
    # The "--" between two files belongs to neither.
    assert all(g.lines[-1].number is not None for g in p.groups)


def test_explicit_filename_with_number_separators_is_not_split_early():
    argv = ("ziggrep", "-n", "foo", "a:2:b")
    p = present(identify(argv, None), "a:2:b:1:foo\n", 0)
    assert p is not None
    assert [(g.path, g.lines[0].number, g.lines[0].text) for g in p.groups] == [
        ("a:2:b", 1, "foo")
    ]


def test_heading_json_and_counts_agree_on_totals():
    heading, json_, counts = _present("heading"), _present("json"), _present("count")
    assert heading.summary == json_.summary == counts.summary == "6 matching lines · 3 files"
    assert counts.outcome == "counts"


def test_files_mode_none_and_error_are_distinct_outcomes():
    assert _present("files").outcome == "files"
    none = _present("none")
    assert (none.outcome, none.summary) == ("no_matches", "no matches")
    error = _present("error")
    assert error.outcome == "error"
    assert error.diagnostics == ("zgrep: /nope: FileNotFound",)


def test_files_mode_counts_groups_beyond_the_display_limit():
    output = "\n".join(f"src/file-{i:03}.txt" for i in range(205))
    argv = ("ziggrep", "-l", "foo", ".")
    p = present(identify(argv, None), output, 0)
    assert p is not None
    assert p.summary == "205 files"
    assert len(p.groups) == 200
    assert p.groups[0].path == "src/file-000.txt"
    assert p.groups[-1].path == "src/file-199.txt"
    assert p.hidden_groups == 5


@pytest.mark.parametrize("argv, output", [
    (("ziggrep", "-n", "foo", "."),
     "\n".join(f"src/file-{i:03}.txt:1:foo" for i in range(205))),
    (("ziggrep", "-c", "foo", "."),
     "\n".join(f"src/file-{i:03}.txt:1" for i in range(205))),
])
def test_numbered_and_count_modes_report_groups_beyond_display_limit(argv, output):
    p = present(identify(argv, None), output, 0)
    assert p is not None
    assert p.summary == "205 matching lines · 205 files"
    assert len(p.groups) == 200
    assert p.hidden_groups == 5
    expanded = render_expanded(p, ascii_only=False)
    assert "5 more" in expanded.plain


def test_output_without_line_numbers_is_ambiguous_so_generic():
    assert _present("plain") is None


def test_hostile_markup_ansi_and_bidi_are_shown_as_inert_text():
    p = _present("n")
    hostile = next(g for g in p.groups if g.path == "hostile.txt")
    texts = [line.text for line in hostile.lines]
    assert texts[0] == "[bold red]foo[/] ansi foo"           # ANSI stripped, markup kept literal
    assert "‮" not in texts[1] and texts[1].endswith("foo evil")
    rendered = render_expanded(p, ascii_only=False)
    assert "[bold red]foo[/]" in rendered.plain                # never interpreted as markup
    assert "\x1b" not in rendered.plain


def test_highlight_spans_are_exact_even_in_cjk():
    p = _present("n")
    cjk = next(g for g in p.groups if g.path == "hostile.txt").lines[2]
    assert [cjk.text[a:b] for a, b in cjk.spans] == ["foo"]


def test_exit_one_with_parsed_matches_is_not_trusted():
    argv, output, _ = _fixture("n")
    assert present(identify(argv, None), output, 1) is None


def test_huge_output_is_bounded_and_says_the_count_is_partial():
    line = "src/m.py:{}:  value = foo(x) + bar  # -3- and :4: inside"
    big = "\n".join(line.format(i) for i in range(1, 40001))
    p = present(identify(("ziggrep", "-n", "foo", "."), None), big, 0)
    assert p is not None
    assert "partial count" in p.summary
    assert sum(len(g.lines) for g in p.groups) <= 800
    assert p.notes  # says the raw output has all of it


def test_malformed_output_falls_back():
    argv = ("ziggrep", "-n", "foo", ".")
    assert present(identify(argv, None), "this is not grep output\n", 0) is None
    assert present(identify(("ziggrep", "--json", "foo", "."), None), '{"schema":"other/9"}\n', 0) is None


# ── renderer ────────────────────────────────────────────────────────────

def test_mark_has_unicode_and_ascii_forms_with_stable_width():
    from rich.cells import cell_len
    p = _present("n")
    identity = p.identification.identity
    assert mark(identity, ascii_only=True).plain == "[zg] ZiGrep"
    frames = {mark(identity, ascii_only=False, frame=f).plain for f in range(3)}
    assert frames == {"⌕ ZiGrep"}                               # motion is style only
    assert len({cell_len(mark(identity, ascii_only=False, frame=f).plain) for f in range(3)}) == 1


def test_collapsed_is_two_rows_and_expanded_is_grouped():
    p = _present("n")
    collapsed = render_collapsed(p, ascii_only=False)
    assert collapsed.plain.splitlines() == ["6 matching lines · 3 files", "a.txt:2  foo bar"]
    expanded = render_expanded(p, ascii_only=True)
    assert "a.txt  2\n  2 | foo bar\n  4 | foo foo" in expanded.plain
    assert "│" not in expanded.plain                              # ASCII mode has no box glyphs


# ── the card in a real Textual app ──────────────────────────────────────

def _app():
    from textual.app import App
    return App()


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_card_cycles_structured_raw_and_collapsed_views(size, unicode_glyphs):
    from isycode.tui_widgets import CommandOutputCard

    argv, output, code = _fixture("n")
    app = _app()

    async def run():
        async with app.run_test(size=size) as pilot:
            card = CommandOutputCard(" ".join(argv), argv=argv, program="/usr/bin/ziggrep")
            await app.mount(card)
            card.mark_started()
            card.append_output(output)
            presentation = card.present(output, code)
            card.finish("exit code 0", output=output, presentation=presentation)
            await pilot.pause()
            assert isinstance(card.title_text, Text)
            assert card.title_text.plain.startswith("⌕ ZiGrep  ziggrep -n foo .")
            assert card._body.selection_text.startswith("6 matching lines")
            card.focus()
            await pilot.press("space")
            assert card.view == "structured" and "a.txt  2" in card._body.selection_text
            await pilot.press("space")
            assert card.view == "raw" and card._body.selection_text.startswith("a.txt:2:foo bar")
            await pilot.press("space")
            assert card.view == "collapsed"
            assert card.copy_text() == output                      # copy is always the raw output
            assert "c copy" in str(card.border_subtitle) or size[0] == 80
            await pilot.press("enter")
            assert card.view == "structured"
            await pilot.press("enter")
            assert card.view == "collapsed"

    asyncio.run(run())


def test_unrecognised_command_keeps_the_generic_two_state_card():
    from isycode.tui_widgets import CommandOutputCard

    app = _app()

    async def run():
        async with app.run_test(size=(80, 24)) as pilot:
            card = CommandOutputCard("ls -la", argv=("ls", "-la"), program="/bin/ls")
            await app.mount(card)
            card.finish("exit code 0", output="a\nb\n")
            card.focus()
            await pilot.press("space")
            assert card.view == "raw" and card.expanded
            await pilot.press("space")
            assert card.view == "collapsed" and not card.expanded
            assert card.title_text.plain == "ls -la"

    asyncio.run(run())


def test_glyph_pulses_only_while_running_and_not_with_reduced_motion(unicode_glyphs):
    from isycode.tui_widgets import CommandOutputCard

    argv = ("ziggrep", "-n", "foo", ".")
    app = _app()

    async def run():
        async with app.run_test(size=(80, 24)) as pilot:
            card = CommandOutputCard("ziggrep -n foo .", argv=argv, program="/usr/bin/ziggrep")
            await app.mount(card)
            assert card._spinner_timer is not None
            styles = set()
            for _ in range(10):
                card._tick_spinner()
                styles.add(str(card.title_text.spans[0].style))
            assert len(styles) == 3                                # three frames, glyph only
            card.finish("Cancelled")
            await pilot.pause()
            assert card._spinner_timer is None                     # no timer once it stopped
            assert card.presentation is None and card.view == "collapsed"
            app._reduced_motion = True
            other = CommandOutputCard("ziggrep -n foo .", argv=argv, program="/usr/bin/ziggrep")
            await app.mount(other)
            assert other._spinner_timer is None

    asyncio.run(run())


@pytest.mark.parametrize("name", ["ziggrep", "zigrep"])
def test_direct_zigrep_search_gets_a_card_without_guessing_from_shell_text(name):
    argv = (name, "-nH", "-F", "-e", "literal", ".")
    found = identify(argv, "/usr/local/bin/" + name)
    assert found.identity.key == "ziggrep"
    assert present(found, "src/main.py:7:literal\n", 0) is not None
    assert identify(("bash", "-c", " ".join(argv)), "/bin/bash") is None
