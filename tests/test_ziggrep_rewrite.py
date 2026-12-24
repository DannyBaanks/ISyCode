"""Recursive grep/rg become ziggrep in the preview, only under the RTK opt-in."""
import os
import posixpath
from pathlib import Path
import types

import pytest

from isycode.ziggrep_rewrite import needs_glob, rewrite, supports_glob

REWRITES = {
    ('grep', '-rn', 'foo', '.'): ('ziggrep', '-G', '-n', 'foo', '.'),
    ('grep', '-r', 'foo'): ('ziggrep', '-G', '-n', 'foo', '.'),
    ('grep', '-rniE', 'a|b', 'src', 'lib'): ('ziggrep', '-n', '-i', '-E', 'a|b', 'src', 'lib'),
    ('grep', '-rl', 'TODO', '.'): ('ziggrep', '-G', '-l', 'TODO', '.'),
    ('grep', '-rn', '--include=*.py', 'foo', '.'): ('ziggrep', '-G', '-n', '--include=*.py', 'foo', '.'),
    ('grep', '-rnA', '2', 'foo', '.'): ('ziggrep', '-G', '-n', '-A', '2', 'foo', '.'),
    ('grep', '-rn', '--regexp', '-x', '.'): ('ziggrep', '-G', '-n', '-e', '-x', '.'),
    ('grep', '-rI', 'foo', '.'): ('ziggrep', '-G', '-n', 'foo', '.'),
    ('rg', 'foo'): ('ziggrep', '--no-hidden', '-n', 'foo', '.'),
    ('rg', '-g', '!*.lock', '-g', '*.ts', 'foo'):
        ('ziggrep', '--no-hidden', '-n', '--glob=!*.lock', '--glob=*.ts', 'foo', '.'),
    ('rg', '-n', '--glob', '!vendor/', 'foo', '.'):
        ('ziggrep', '--no-hidden', '-n', '--glob=!vendor/', 'foo', '.'),
    ('rg', '--hidden', '-i', 'foo', '.'): ('ziggrep', '-n', '-i', 'foo', '.'),
    ('rg', '-tpy', '-l', 'foo'): ('ziggrep', '--no-hidden', '-t', 'py', '-l', 'foo', '.'),
}

UNTOUCHED = [
    ('grep', '-n', 'foo', 'file.txt'),        # not recursive
    ('grep', '-rnP', 'a(?=b)', '.'),          # PCRE
    ('grep', '-rn', 'foo', '-'),              # stdin
    ('grep', '-rn', 'foo', '--', '-dir'),     # dash-led path
    ('./grep', '-rn', 'foo', '.'),            # someone's own program
    ('/opt/x/grep', '-rn', 'foo', '.'),
    ('rg', '-s', 'foo'),                      # rg -s != ziggrep -s
    ('rg', '-L', 'foo'),
    ('rg', '-u', 'foo'),
    ('rg', '--iglob', '*.PY', 'foo'),         # ziggrep globs respect case
    ('git', 'grep', 'foo'),
    ('ziggrep', '-n', 'foo', '.'),
]


@pytest.mark.parametrize('argv,want', REWRITES.items())
def test_rewrites(argv, want):
    assert rewrite(argv) == want


@pytest.mark.parametrize('argv', UNTOUCHED)
def test_untouched(argv):
    assert rewrite(argv) is None


def test_env_off(monkeypatch):
    monkeypatch.setenv('ZIGGREP_RTK', '0')
    assert rewrite(('grep', '-rn', 'foo', '.')) is None


def test_preview_keeps_grep_without_rtk_opt_in(tmp_path, monkeypatch):
    from isycode import command_runner
    monkeypatch.setenv('ISYCODE_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    argv = ('grep', '-rn', 'foo', '.')
    assert command_runner._ziggrep(argv, '/usr/bin/grep', lambda n: f'/usr/local/bin/{n}') == (argv, '/usr/bin/grep')


def test_preview_shows_ziggrep_with_opt_in(tmp_path, monkeypatch):
    from isycode import command_runner, rtk_integration
    monkeypatch.setenv('ISYCODE_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    monkeypatch.setattr(rtk_integration.Settings, 'load', lambda self: {'enabled': True})
    argv = ('grep', '-rn', 'foo', '.')
    new, program = command_runner._ziggrep(argv, '/usr/bin/grep', lambda n: f'/usr/local/bin/{n}')
    assert new == ('ziggrep', '-G', '-n', 'foo', '.')
    assert program == '/usr/local/bin/ziggrep'


@pytest.mark.parametrize('help_text, glob', [
    (b'  -g, --glob=GLOB   include files, or use !GLOB', True),
    (b'      --pre-glob=GLOB\n      --include=GLOB', False),   # 0.5: exits 2 on -g
])
def test_folder_exclusion_uses_ziggrep_only_when_it_has_glob(tmp_path, monkeypatch, help_text, glob):
    from isycode import command_runner, rtk_integration
    monkeypatch.setattr(rtk_integration.Settings, 'load', lambda self: {'enabled': True})
    binary = tmp_path / 'ziggrep'
    binary.write_bytes(b'\x7fELF\0' + help_text + b'\0')
    argv = ('rg', '-n', '-g', '!vendor/', 'foo', '.')
    new, program = command_runner._ziggrep(argv, '/usr/bin/rg', lambda name: str(binary))
    if glob:
        assert (new, program) == (rewrite(argv), str(binary))
        assert '--glob=!vendor/' in new
    else:
        assert (new, program) == (argv, '/usr/bin/rg')
    # searches without globs do not depend on the version
    assert command_runner._ziggrep(('rg', 'foo'), '/usr/bin/rg', lambda name: str(binary))[1] == str(binary)


def test_glob_support_follows_an_upgrade_and_never_guesses(tmp_path):
    binary = tmp_path / 'ziggrep'
    assert supports_glob(str(binary)) is False
    assert supports_glob(str(tmp_path)) is False
    binary.write_bytes(b'zgrep 0.5.0-dev')
    assert supports_glob(str(binary)) is False
    binary.write_bytes(b'zgrep 0.7.0 -g, --glob=GLOB')
    assert supports_glob(str(binary)) is True
    assert not needs_glob(('ziggrep', '-e', '--globe', '.'))


@pytest.mark.skipif(not os.environ.get('ISYCODE_ZIGGREP'), reason='set ISYCODE_ZIGGREP to a ziggrep >= 0.6')
def test_real_ziggrep_skips_the_excluded_folder(tmp_path):
    import subprocess
    for name in ('main.py', 'vendor/deep/x.py', 'src/a.py'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('TODO\n', encoding='utf-8')
    ziggrep = os.environ['ISYCODE_ZIGGREP']
    assert supports_glob(ziggrep)
    argv = rewrite(('rg', '-n', '-g', '!vendor/', 'TODO', '.'))
    found = subprocess.run([ziggrep, *argv[1:]], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    assert sorted(Path(line.split(':')[0]).as_posix() for line in found.splitlines()) == ['main.py', 'src/a.py']


def test_preview_keeps_grep_when_ziggrep_cannot_run_there(tmp_path, monkeypatch):
    from isycode import command_runner, rtk_integration
    monkeypatch.setattr(rtk_integration.Settings, 'load', lambda self: {'enabled': True})

    def missing(name):
        raise ValueError(f'program {name!r} is not installed')
    argv = ('rg', 'foo')
    assert command_runner._ziggrep(argv, '/usr/bin/rg', missing) == (argv, '/usr/bin/rg')


def test_plan_routes_ziggrep_output_to_rtk_grep_filter(tmp_path, monkeypatch):
    from isycode import rtk_integration as rtk
    identity = {'enabled': True, 'path': '/usr/local/bin/rtk', 'sha256': 'a' * 64, 'version': 'rtk 0.51.0'}
    # Do not mutate the process-wide os module: pathlib depends on os.name.
    # The plan path is POSIX-only, so its path module must be posixpath; on
    # Windows ntpath.normpath would rewrite the POSIX identity to backslashes
    # and reject a valid identity.
    monkeypatch.setattr(rtk, 'os', types.SimpleNamespace(name='posix', path=posixpath))
    monkeypatch.setattr(rtk.Settings, 'load', lambda self: identity)
    monkeypatch.setattr(rtk, '_binary', lambda identity: b'')
    monkeypatch.setattr(rtk, '_cli', lambda *a: pytest.fail('ziggrep needs no rtk rewrite call'))
    value = rtk.plan(('ziggrep', '-G', '-n', 'foo', '.'), '/home/u/.local/bin/ziggrep')
    assert value['rewrite_argv'] == ('rtk', 'grep', '-G', '-n', 'foo', '.')
    assert value['decision'] == 'ask'
    assert rtk._filter_args(value) == ('pipe', '--filter', 'grep')
    # a pattern that looks like a shell operator is never smuggled into a plan
    assert rtk.plan(('ziggrep', '-n', '|', '.'), '/home/u/.local/bin/ziggrep') is None


@pytest.mark.parametrize("installed, preferred", [
    ({"ziggrep", "zigrep"}, "ziggrep"), ({"zigrep"}, "zigrep"), (set(), None),
])
def test_flow_direct_search_example_depends_on_host_path(monkeypatch, installed, preferred):
    from isycode.command_runner import command_tool

    monkeypatch.delenv("ZIGGREP_RTK", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: "/bin/" + name if name in installed else None)
    description = command_tool("flow")["function"]["description"]
    if preferred:
        assert f'"argv":["{preferred}","-nH","-F","-e","literal","."]' in description
        assert '"cwd":"src"' in description
    else:
        assert "ZiGrep" not in description
    assert "ZiGrep" not in command_tool("classic")["function"]["description"]
    monkeypatch.setenv("ZIGGREP_RTK", "0")
    assert "ZiGrep" not in command_tool("flow")["function"]["description"]
    assert rewrite(("bash", "-c", "cd src && grep -n foo app.py | head")) is None
