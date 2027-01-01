"""Explicit copying: owned, granted, journaled without the text, never from the model."""
import ast
import sys
from pathlib import Path

import pytest

from isycode.action_audit import ActionAuditJournal
from isycode.clipboard_owner import CLIPBOARD_TARGET, ClipboardOwner
from isycode.workspace_authority import WorkspaceAuthority

SOURCE = Path(__file__).resolve().parents[1] / "src" / "isycode" / "tui.py"


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "state" / "authority")
    written = []
    tool = tmp_path / "fake-copy.py"
    tool.write_text("import os,sys; from pathlib import Path; "
                    f"Path({str(tmp_path / 'clip.txt')!r}).write_text("
                    "sys.stdin.buffer.read().decode('utf-16-le' if os.name=='nt' else 'utf-8'),encoding='utf-8')",encoding='utf-8')
    return (ClipboardOwner(root, authority, command_finder=lambda: [sys.executable, str(tool)]), authority,
            written, tmp_path / "clip.txt", root.resolve())


@pytest.mark.parametrize("source", ["selection", "file_path", "content_box"])
def test_copy_needs_the_grant(owner, source):
    clipboard, authority, written, clip, _ = owner
    outcome = clipboard.copy("hello", source=source, terminal_write=written.append)
    assert outcome.decision == "DENY" and "grant" in outcome.reason
    assert written == [] and not clip.exists()


@pytest.mark.parametrize("source", ["selection", "file_path", "content_box"])
def test_copy_uses_the_system_tool_and_never_journals_the_text(owner, source):
    clipboard, authority, written, clip, root = owner
    authority.set_grant("clipboard.copy", enabled=True, targets=[CLIPBOARD_TARGET])
    secret_looking = "my selected text 12345"
    outcome = clipboard.copy(secret_looking, source=source, terminal_write=written.append)
    assert outcome.decision == "ALLOW" and outcome.text == Path(sys.executable).name
    assert clip.read_text(encoding="utf-8") == secret_looking and written == [secret_looking]
    assert ActionAuditJournal(root).verify().receipts == 1
    journal = "".join(path.read_text(errors="ignore")
                      for path in Path(ActionAuditJournal(root).path).parent.rglob("*") if path.is_file())
    assert secret_looking not in journal


@pytest.mark.parametrize("text, source", [("", "selection"), ("x", "model"), ("x" * (1024 * 1024 + 1), "selection")], ids=['empty', 'model-source', 'oversize'])
def test_invalid_copies_are_refused(owner, text, source):
    clipboard, authority, written, _, _ = owner
    authority.set_grant("clipboard.copy", enabled=True, targets=[CLIPBOARD_TARGET])
    assert clipboard.copy(text, source=source, terminal_write=written.append).decision == "DENY"
    assert written == []


def _methods():
    found = {}
    for path in (SOURCE, *sorted(SOURCE.parent.glob("tui_app_*.py"))):
        source = path.read_text(encoding="utf-8")
        module = ast.parse(source)
        for node in module.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name != "TUIApp" and not node.name.endswith("Mixin"):
                continue
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[item.name] = ast.get_source_segment(source, item)
    return found


def test_every_copy_goes_through_the_owner_and_never_copies_the_key_field():
    methods = _methods()
    assert "_copy_through_owner" in methods["copy_to_clipboard"]
    assert "_copy_through_owner" not in methods["on_text_selected"]
    helper = methods["_copy_through_owner"]
    assert helper.index('"#provider-key-input"') < helper.index("owner.copy(")
    assert "API keys are never copied" in helper
    # The model has no clipboard tool.
    assert "clipboard" not in methods["_dispatch_chat_tool"]


def test_posix_helpers_in_other_writable_dirs_are_rejected(tmp_path, monkeypatch):
    """acf: a clipboard helper planted in a group/other-writable PATH dir must
    never be selected; the copy falls back to the terminal instead."""
    import os
    import stat as statmod
    from isycode.platform_posix_clipboard import _trusted_executable
    if os.name != "posix":
        pytest.skip("posix only")
    planted_dir = tmp_path / "planted"
    planted_dir.mkdir()
    os.chmod(planted_dir, 0o777)
    planted = planted_dir / "xclip"
    planted.write_text("#!/bin/sh\nexit 0\n")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(planted_dir) + os.pathsep + os.environ.get("PATH", ""))
    assert _trusted_executable("xclip") is None
    # Same binary in a private dir is trusted.
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir(mode=0o700)
    safe = safe_dir / "xclip"
    safe.write_text("#!/bin/sh\nexit 0\n")
    safe.chmod(0o755)
    monkeypatch.setenv("PATH", str(safe_dir) + os.pathsep + str(planted_dir))
    assert _trusted_executable("xclip") == str(safe)
