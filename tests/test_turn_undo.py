"""GF-03: a Flow turn can be undone, and a later human change is never overwritten."""
import asyncio
import os
import stat
import sys
from pathlib import Path

import pytest

from isycode.approvals import ActionApprovalStore
from isycode.turn_journal import TurnJournal, TurnJournalFull
from isycode.workspace_authority import WorkspaceAuthority
from isycode.workspace_write import WorkspaceWriteOwner


@pytest.fixture
def flow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "isycode-state"))
    root = tmp_path / "project"
    root.mkdir()
    (root / ".isyroot").write_text("", encoding="utf-8")
    (root / "keep.txt").write_text("original\n", encoding="utf-8")
    (root / "move-me.txt").write_text("to move\n", encoding="utf-8")
    (root / "doomed.txt").write_text("delete me\n", encoding="utf-8")
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "state" / "authority")
    authority.set_mode("flow")
    owner = WorkspaceWriteOwner(root, authority, ActionApprovalStore())
    return owner, root.resolve()


def _run_turn(owner, root):
    journal = TurnJournal.begin(root)
    assert owner.apply(owner.preview("keep.txt", "edited\n"), None).decision == "ALLOW"
    assert owner.apply(owner.preview("new.txt", "brand new\n"), None).decision == "ALLOW"
    assert owner.apply(owner.preview_delete("doomed.txt"), None).decision == "ALLOW"
    assert owner.apply(owner.preview_move("move-me.txt", "moved.txt"), None).decision == "ALLOW"
    journal.finish()
    return journal.turn_id


def test_a_turn_round_trips(flow):
    owner, root = flow
    turn_id = _run_turn(owner, root)
    # The turn landed.
    assert (root / "keep.txt").read_text() == "edited\n"
    assert (root / "new.txt").read_text() == "brand new\n"
    assert not (root / "doomed.txt").exists()
    assert (root / "moved.txt").read_text() == "to move\n" and not (root / "move-me.txt").exists()

    preview = owner.preview_turn_undo(turn_id)
    assert not preview.conflicts and len(preview.steps) == 5
    outcome = owner.apply_turn_undo(preview, None)
    assert outcome.decision == "ALLOW", outcome.reason

    assert (root / "keep.txt").read_text() == "original\n"
    assert not (root / "new.txt").exists()
    assert (root / "doomed.txt").read_text() == "delete me\n"
    assert (root / "move-me.txt").read_text() == "to move\n" and not (root / "moved.txt").exists()


def test_undo_is_refused_twice(flow):
    owner, root = flow
    turn_id = _run_turn(owner, root)
    assert owner.apply_turn_undo(owner.preview_turn_undo(turn_id), None).decision == "ALLOW"
    with pytest.raises(ValueError, match="already undone"):
        owner.preview_turn_undo(turn_id)


def test_a_file_changed_after_the_turn_is_a_conflict_and_is_kept(flow):
    owner, root = flow
    turn_id = _run_turn(owner, root)
    (root / "keep.txt").write_text("human edit after the turn\n", encoding="utf-8")

    preview = owner.preview_turn_undo(turn_id)
    assert "keep.txt" in preview.conflicts
    outcome = owner.apply_turn_undo(preview, None)
    assert outcome.decision == "ALLOW"
    # The human edit is untouched; the rest is restored.
    assert (root / "keep.txt").read_text() == "human edit after the turn\n"
    assert not (root / "new.txt").exists()
    assert (root / "doomed.txt").read_text() == "delete me\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_turn_undo_preserves_host_command_bytes_and_permissions(flow):
    from isycode.command_runner import CommandRunOwner

    owner, root = flow
    binary = root / "data.bin"
    binary.write_bytes(bytes(range(256)) * 8)
    binary.chmod(0o640)
    runner = CommandRunOwner(root, owner.authority, ActionApprovalStore())

    journal = TurnJournal.begin(root)
    assert owner.apply(owner.preview("keep.txt", "edited\n"), None).decision == "ALLOW"
    command = runner.prepare([str(Path(sys.executable).resolve()), "-c",
                              "from pathlib import Path\n"
                              "path = Path('data.bin')\n"
                              "path.write_bytes(b'updated binary')\n"
                              "path.chmod(0o600)\n"])
    result = asyncio.run(runner.run(command, None))
    assert result.decision == "ALLOW", result.reason
    journal.finish()

    saved = TurnJournal.load(root, journal.turn_id)
    assert any(entry["path"] == "data.bin" for entry in saved.uncovered)
    preview = owner.preview_turn_undo(journal.turn_id)
    assert [step["path"] for step in preview.steps] == ["keep.txt"]
    outcome = owner.apply_turn_undo(preview, None)
    assert outcome.decision == "ALLOW", outcome.reason
    assert (root / "keep.txt").read_text() == "original\n"
    assert binary.read_bytes() == b"updated binary"
    assert stat.S_IMODE(binary.stat().st_mode) == 0o600


def test_a_full_turn_budget_denies_and_nothing_lands(flow, monkeypatch):
    owner, root = flow
    monkeypatch.setattr("isycode.turn_journal.MAX_TURN_PATHS", 1)
    TurnJournal.begin(root)
    assert owner.apply(owner.preview("keep.txt", "first\n"), None).decision == "ALLOW"
    denied = owner.apply(owner.preview("new.txt", "second\n"), None)
    assert denied.decision == "DENY" and "undo" in denied.reason
    assert not (root / "new.txt").exists()


def test_undo_while_a_turn_runs_is_refused(flow):
    owner, root = flow
    journal = TurnJournal.begin(root)
    assert owner.apply(owner.preview("keep.txt", "edited\n"), None).decision == "ALLOW"
    with pytest.raises(ValueError, match="still running"):
        owner.preview_turn_undo(journal.turn_id)


def test_outside_a_turn_nothing_is_recorded(flow):
    owner, root = flow
    assert TurnJournal.active(root) is None
    assert owner.apply(owner.preview("keep.txt", "no turn\n"), None).decision == "ALLOW"
    assert (root / "keep.txt").read_text() == "no turn\n"


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permission bits')
def test_undo_preserves_a_later_human_permission_change(flow):
    owner, root = flow
    turn_id = _run_turn(owner, root)
    (root / 'keep.txt').chmod(0o600)
    preview = owner.preview_turn_undo(turn_id)
    assert 'keep.txt' in preview.conflicts
    assert owner.apply_turn_undo(preview, None).decision == 'ALLOW'
    assert (root / 'keep.txt').read_text() == 'edited\n'
    assert stat.S_IMODE((root / 'keep.txt').stat().st_mode) == 0o600


def test_work_started_in_a_turn_records_into_it_after_the_turn_ends(flow):
    """A background command that finishes after its turn is undone with that turn."""
    import asyncio
    owner, root = flow

    async def scenario():
        journal = TurnJournal.begin(root)
        token = journal.pin()
        release = asyncio.Event()

        async def late_write():
            await release.wait()
            return owner.apply(owner.preview("keep.txt", "late\n"), None)

        task = asyncio.create_task(late_write())   # inherits the pin
        journal.unpin(token)
        journal.finish()
        assert TurnJournal.running(root) is None
        release.set()
        assert (await task).decision == "ALLOW"
        return journal.turn_id

    turn_id = asyncio.run(scenario())
    assert (root / "keep.txt").read_text() == "late\n"
    outcome = owner.apply_turn_undo(owner.preview_turn_undo(turn_id), None)
    assert outcome.decision == "ALLOW", outcome.reason
    assert (root / "keep.txt").read_text() == "original\n"


def test_late_work_into_an_undone_turn_is_refused(flow):
    owner, root = flow
    journal = TurnJournal.begin(root)
    token = journal.pin()
    try:
        assert owner.apply(owner.preview("keep.txt", "edited\n"), None).decision == "ALLOW"
        journal.finish()
        assert owner.apply_turn_undo(owner.preview_turn_undo(journal.turn_id), None).decision == "ALLOW"
        denied = owner.apply(owner.preview("keep.txt", "too late\n"), None)
    finally:
        journal.unpin(token)
    assert denied.decision == "DENY"
    assert (root / "keep.txt").read_text() == "original\n"


def test_scoped_recovery_never_guesses_another_chat_gus_or_legacy_turn(flow):
    owner, root = flow
    for name, scope in [("a", "lane-a"), ("b", "lane-b"), ("c", "gus"), ("d", "")]:
        journal = TurnJournal.begin(root, scope=scope)
        assert owner.apply(owner.preview(name, "text"), None).decision == "ALLOW"
        journal.finish()
    assert TurnJournal.latest(root, scope="chat-other") is None
    assert TurnJournal.latest(root, scope="lane-new", recover_temporary=True) is None
    assert list(TurnJournal.latest(root, scope="gus").entries) == ["c"]
    assert list(TurnJournal.latest(root, scope="lane-a").entries) == ["a"]


def test_concurrent_recording_never_selects_an_arbitrary_lane(flow):
    owner, root = flow
    a = TurnJournal.begin(root, scope="chat-a")
    b = TurnJournal.begin(root, scope="chat-b")
    try:
        assert TurnJournal.active(root, scope="chat-missing") is None
        with pytest.raises(ValueError, match="multiple Flow turns"):
            TurnJournal.active(root)
        token = b.pin()
        try:
            assert TurnJournal.active(root) is b
            assert TurnJournal.active(root, scope="chat-a") is a
            assert TurnJournal.active(root, scope="chat-missing") is None
            assert owner.apply(owner.preview("only-b", "text"), None).decision == "ALLOW"
            assert not a.entries and list(b.entries) == ["only-b"]
        finally:
            b.unpin(token)
    finally:
        a.finish()
        b.finish()
