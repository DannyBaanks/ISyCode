"""acf_a8a8cd56: GUS model surfaces may only read the shared isymem bank."""
import json


def test_read_only_surface_rejects_write_actions(monkeypatch, tmp_path):
    from isycode.isymem_bridge import execute_isymem_tool, resolve_isymem_dir

    monkeypatch.setenv("ISYMEM_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "mem").mkdir(parents=True, exist_ok=True)
    assert resolve_isymem_dir(tmp_path) is not None

    for action in ("add", "close", "save"):
        result = json.loads(execute_isymem_tool(
            {"action": action, "target": "isycode", "text": "injected fact"},
            workspace_root=tmp_path, allow_writes=False))
        assert "error" in result, action
        assert "memory_remember" in result["error"] or "read" in result["error"]


def test_read_only_surface_allows_reads(monkeypatch, tmp_path):
    from isycode.isymem_bridge import execute_isymem_tool

    monkeypatch.setenv("ISYMEM_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "mem").mkdir(parents=True, exist_ok=True)

    result = json.loads(execute_isymem_tool(
        {"action": "projects"}, workspace_root=tmp_path, allow_writes=False))
    assert "error" not in result


def test_gus_dispatch_passes_allow_writes_false(monkeypatch, tmp_path):
    # The GUS dispatch path must call the bridge in read-only mode.
    import isycode.gus_dispatch as gd

    captured = {}

    class _Roots:
        visible = tmp_path
        target = str(tmp_path / "target.md")

        def authority(self):
            return None

    def fake_execute(arguments, *, workspace_root, allow_writes=True):
        captured["allow_writes"] = allow_writes
        return json.dumps({"ok": True})

    monkeypatch.setattr(gd, "execute_isymem_tool", fake_execute)
    monkeypatch.setattr(gd, "resolve_isymem_dir", lambda root: tmp_path / "mem")
    (tmp_path / "target.md").write_text("x", encoding="utf-8")
    import asyncio
    from isycode.approvals import ActionApprovalStore
    dispatch = gd.GusToolDispatcher(_Roots(), ActionApprovalStore())
    asyncio.run(dispatch._dispatch("isymem", {"action": "list"}))
    assert captured["allow_writes"] is False
