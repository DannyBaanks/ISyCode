"""Explicit copying: owned, granted, journaled without the text, never from the model."""
import ast
import os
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
    clip = tmp_path / "clip.txt"
    helper = "/usr/bin/wl-copy"

    def copy_tool(command, **kwargs):
        assert command == [helper]
        clip.write_text(kwargs["input"].decode("utf-8"), encoding="utf-8")

    monkeypatch.setattr("isycode.clipboard_owner.system_clipboard_command", lambda: [helper])
    monkeypatch.setattr("isycode.clipboard_owner.subprocess.run", copy_tool)
    monkeypatch.setattr(
        "isycode.platform_clipboard.clipboard_helper_is_trusted",
        lambda selected, *, write: (
            selected in {helper, "terminal", "unavailable"}
            if write else selected == "unavailable"
        ),
    )
    return ClipboardOwner(root, authority), authority, written, clip, root.resolve()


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
    assert outcome.decision == "ALLOW" and outcome.text == "wl-copy"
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


def test_terminal_copy_remains_available_without_a_native_helper(owner, monkeypatch):
    clipboard, authority, written, clip, _ = owner
    authority.set_grant("clipboard.copy", enabled=True, targets=[CLIPBOARD_TARGET])
    monkeypatch.setattr("isycode.clipboard_owner.system_clipboard_command", lambda: None)

    outcome = clipboard.copy("hello", source="selection", terminal_write=written.append)

    assert outcome.decision == "ALLOW" and outcome.text == "terminal"
    assert written == ["hello"] and not clip.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX helper selection")
def test_posix_clipboard_ignores_ambient_path(tmp_path, monkeypatch):
    from isycode import platform_posix_clipboard as clipboard

    attacker = tmp_path / "bin"
    attacker.mkdir()
    (attacker / "wl-copy").write_text("attacker controlled", encoding="utf-8")
    monkeypatch.setenv("PATH", str(attacker))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(
        clipboard, "_trusted_executable",
        lambda name: f"/usr/bin/{name}" if name == "wl-copy" else None,
    )

    assert clipboard.system_clipboard_command() == ["/usr/bin/wl-copy"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX helper metadata")
def test_posix_clipboard_rejects_writable_parent(tmp_path):
    from isycode import platform_posix_clipboard as clipboard

    helper = tmp_path / "wl-copy"
    helper.write_text("not a trusted executable", encoding="utf-8")
    helper.chmod(0o755)

    assert clipboard._protected_executable(helper) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX helper environment")
def test_posix_clipboard_drops_ambient_credentials(monkeypatch):
    from isycode import platform_posix_clipboard as clipboard

    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("PATH", "/attacker/bin")
    monkeypatch.setenv("ISYCODE_TEST_SECRET", "not-for-child")

    options = clipboard.clipboard_subprocess_options()

    assert options["env"]["DISPLAY"] == ":1"
    assert "PATH" not in options["env"] and "ISYCODE_TEST_SECRET" not in options["env"]
    assert options["cwd"] == "/" and options["close_fds"] and options["start_new_session"]


def test_clipboard_boundary_rejects_unprotected_helper(tmp_path):
    from isycode.action_runtime import ClipboardSystembility
    from isycode.security import ActionRequest, AuthorityDecision

    root = tmp_path / "workspace"
    root.mkdir()
    helper = tmp_path / "wl-copy"
    helper.write_text("attacker controlled", encoding="utf-8")
    helper.chmod(0o755)
    request = ActionRequest(
        "clipboard.copy", root, "clipboard",
        {"source": "selection", "size": 5, "sha256": "0" * 64,
         "helper": str(helper)},
        execution_owner="clipboard",
    )
    authority = AuthorityDecision(True, "grant:test", "test", request.digest)

    result = ClipboardSystembility().evaluate(request, authority)

    assert not result.passed and "helper identity" in result.reason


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
