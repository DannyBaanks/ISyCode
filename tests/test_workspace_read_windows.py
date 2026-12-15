"""A file over 128 KiB is paged with offset/limit instead of being refused."""
import json

from isycode.action_runtime import LocalWorkspaceReadOwner
from isycode.workspace_authority import WorkspaceAuthority


def _owner(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    content = "".join(f"line {index:05d}\n" for index in range(20000))  # > 128 KiB
    (root / "big.txt").write_bytes(content.encode("utf-8"))
    (root / "small.txt").write_bytes(b"hola\n")
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_grant("workspace.files.read", enabled=True, path_prefixes=[root])
    return LocalWorkspaceReadOwner(root, authority), content


def test_a_whole_big_file_is_refused_with_the_paging_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    owner, _content = _owner(tmp_path)

    outcome = owner.execute("workspace.files.read", {"path": "big.txt"})

    assert outcome.decision == "ERROR"
    assert "offset/limit" in outcome.reason


def test_a_big_file_is_read_in_byte_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    owner, content = _owner(tmp_path)
    raw = content.encode("utf-8")

    outcome = owner.execute("workspace.files.read",
                            {"path": "big.txt", "offset": 1000, "limit": 64})

    assert outcome.decision == "ALLOW"
    payload = json.loads(outcome.text)
    assert payload["offset"] == 1000
    assert payload["bytes"] == 64
    assert payload["size"] == len(raw)
    assert payload["truncated"] is True
    assert payload["text"] == raw[1000:1064].decode("utf-8")

    # Offset alone pages with the default window.
    default = json.loads(owner.execute(
        "workspace.files.read", {"path": "big.txt", "offset": 0}).text)
    assert default["bytes"] == 16 * 1024


def test_small_files_still_come_back_whole_and_bad_windows_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    owner, content = _owner(tmp_path)

    small = json.loads(owner.execute("workspace.files.read", {"path": "small.txt"}).text)
    assert small["text"] == "hola\n"

    past_end = owner.execute("workspace.files.read",
                             {"path": "big.txt", "offset": len(content.encode()) + 1, "limit": 8})
    assert past_end.decision == "ERROR"
    assert "past the end" in past_end.reason

    for bad in ({"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 10 ** 9}):
        outcome = owner.execute("workspace.files.read", {"path": "big.txt", **bad})
        assert outcome.decision == "ERROR", bad


def test_pages_preserve_split_characters_and_refuse_binary(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    owner, _ = _owner(tmp_path)
    path = tmp_path / "workspace" / "small.txt"
    path.write_bytes("ab🐈é".encode())

    def page(offset):
        return owner.execute("workspace.files.read",
                             {"path": path.name, "offset": offset, "limit": 4})

    first = json.loads(page(0).text)
    second = json.loads(page(first["bytes"]).text)
    last = json.loads(page(first["bytes"] + second["bytes"]).text)
    assert first["text"] + second["text"] + last["text"] == "ab🐈é"
    assert not last["truncated"]
    assert page(3).decision == "ERROR"
    for bad in (b"a\x00b", b"a\xffb", b"a\xe2"):
        path.write_bytes(bad)
        assert page(0).decision == "ERROR"
