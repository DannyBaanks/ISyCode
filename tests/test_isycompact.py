"""isycompact bridge: deterministic compaction, fail-closed to the old path."""
from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from isycode import isycompact

MESSAGES = [
    {"role": "system", "content": "Eres ISyCode."},
    {"role": "user", "content": "Arregla src/isycode/tui_app_chat.py sin pasar de 96000 caracteres."},
    {"role": "assistant", "content": "Reviso el archivo.",
     "tool_calls": [{"id": "c1", "type": "function", "function": {
         "name": "read_file",
         "arguments": json.dumps({"path": "src/isycode/tui_app_chat.py"})}}]},
    {"role": "tool", "tool_call_id": "c1",
     "content": json.dumps({"success": False, "stderr": "PermissionError"})},
    {"role": "user", "content": "Y conecta el motor Zig al IDE y a la TUI sin IA. " + "x" * 4000},
]


def _fake_binary(tmp_path, monkeypatch, body: str):
    """A runnable fake isycompact, portable to Windows.

    A shebang script only starts on POSIX; on Windows the same Python body runs
    through a .cmd launcher so the contract is exercised there too instead of
    the fake silently failing to start.
    """
    script = tmp_path / "isycompact-fake.py"
    script.write_text(body, encoding="utf-8")
    if os.name == "nt":
        launcher = tmp_path / "isycompact-fake.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
                            encoding="utf-8")
    else:
        launcher = tmp_path / "isycompact-fake"
        launcher.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", str(launcher))
    monkeypatch.delenv("ISYCODE_ISYCOMPACT", raising=False)
    return launcher


def test_disabled_or_missing_binary_falls_back(monkeypatch):
    monkeypatch.setenv("ISYCODE_ISYCOMPACT", "0")
    assert isycompact.binary_path() is None
    assert isycompact.summarize(MESSAGES) is None
    assert isycompact.history(MESSAGES) is None
    monkeypatch.delenv("ISYCODE_ISYCOMPACT")
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", "/nonexistent/isycompact")
    # An override that does not exist must not silently pick another binary
    # from the repo: binary_path falls through to zig-out/PATH, so only
    # assert the override itself is never returned.
    found = isycompact.binary_path()
    assert found is None or str(found) != "/nonexistent/isycompact"


def test_bad_output_is_rejected(tmp_path, monkeypatch):
    _fake_binary(tmp_path, monkeypatch, "print('not a checkpoint')\n")
    assert isycompact.summarize(MESSAGES) is None
    assert isycompact.full_text(MESSAGES) is None
    assert isycompact.history(MESSAGES) is None


def test_history_requires_a_real_cut_and_keeps_the_newest(tmp_path, monkeypatch):
    body = '''
import json, sys
messages = json.load(sys.stdin)
print(json.dumps([messages[0], {"role": "user", "content": "<conversation-checkpoint>\\n<summary>\\n## Objective\\n- x\\n</summary>\\n</conversation-checkpoint>"}, messages[-1]]))
print("corte=2 antes=9000 despues=300", file=sys.stderr)
'''
    _fake_binary(tmp_path, monkeypatch, body)
    compacted = isycompact.history(MESSAGES)
    assert compacted is not None
    assert compacted[-1] == MESSAGES[-1]
    assert "conversation-checkpoint" in compacted[1]["content"]


def test_write_full_text_only_grows_and_never_breaks_citations(tmp_path):
    first = isycompact.write_full_text(tmp_path, "sess.compact", "linea 1\n")
    assert first is not None and first.name == "sess.compact.txt"
    grown = isycompact.write_full_text(tmp_path, "sess.compact", "linea 1\nlinea 2\n")
    assert grown == first
    assert first.read_text(encoding="utf-8") == "linea 1\nlinea 2\n"
    # After a compaction the numbering restarts: a new file, old one intact.
    restarted = isycompact.write_full_text(tmp_path, "sess.compact", "otra linea 1\n")
    assert restarted is not None and restarted.name == "sess.compact-2.txt"
    assert first.read_text(encoding="utf-8") == "linea 1\nlinea 2\n"
    if os.name == "posix":
        assert stat.S_IMODE(first.stat().st_mode) == 0o600


@pytest.mark.skipif(isycompact.binary_path() is None,
                    reason="isycompact binary not built (python -m isycode.isycompact build)")
def test_real_engine_keeps_requests_files_and_open_errors():
    summary = isycompact.summarize(MESSAGES, max_chars=4000)
    assert summary is not None
    assert "## Objective" in summary
    assert "conecta el motor Zig" in summary
    assert "tui_app_chat.py" in summary
    assert "PermissionError" in summary
    assert len(summary) <= 4000 + 512


@pytest.mark.skipif(isycompact.binary_path() is None,
                    reason="isycompact binary not built (python -m isycode.isycompact build)")
def test_real_engine_history_fits_and_is_deterministic():
    long_messages = [
        {"role": "user", "content": f"Pedido {i}: revisa src/modulo_{i}.py " + "relleno " * 400}
        if i % 2 == 0 else
        {"role": "assistant", "content": f"Hecho {i}. " + "detalle " * 400}
        for i in range(40)
    ]
    first = isycompact.history(long_messages, limite_chars=20_000,
                               reciente_chars=4_000)
    second = isycompact.history(long_messages, limite_chars=20_000,
                                reciente_chars=4_000)
    assert first is not None and first == second
    assert first[-1] == long_messages[-1]
    assert len(json.dumps(first)) < len(json.dumps(long_messages)) // 2
    assert "conversation-checkpoint" in first[0]["content"]
