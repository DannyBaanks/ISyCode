"""Deshacer sirve en un proyecto grande, no borra la historia y respeta lo que guardó la persona."""
import os
import subprocess

import pytest

from core import checkpoints as ck


def turn(ws, change, note=None):
    capture = ck.begin_turn(ws, session="s", prompt="p", provider="x", model="m")
    change()
    if note:
        ck.note_person_edit(capture, note)
    return ck.finish_turn(capture)


def git(ws, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=ws, check=True,
                   capture_output=True)


def size(folder):
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def test_a_project_over_the_limit_can_still_be_undone(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_SNAPSHOT_BYTES", 5_000)
    (tmp_path / "a.txt").write_text("antes")
    for i in range(20):
        (tmp_path / f"z{i:02}.txt").write_text("x" * 1000 + str(i))
    record = turn(tmp_path, lambda: (tmp_path / "a.txt").write_text("después"))
    assert record["completeness"] == "complete"
    ck.undo(tmp_path, record["id"])
    assert (tmp_path / "a.txt").read_text() == "antes"
    # What did not fit is watched: touching it is said, never undone by halves.
    record = turn(tmp_path, lambda: (tmp_path / "z19.txt").write_text("otra cosa"))
    assert record["completeness"] == "partial"
    assert "z19.txt" in ck.explain(record["reasons"])


def test_what_git_already_keeps_is_not_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_SNAPSHOT_BYTES", 5_000)
    for i in range(20):
        (tmp_path / f"f{i:02}.txt").write_text("y" * 1000 + str(i))
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "uno")
    before = (tmp_path / "f19.txt").read_text()
    record = turn(tmp_path, lambda: ((tmp_path / "f19.txt").write_text("nuevo"), (tmp_path / "f18.txt").unlink()))
    assert record["completeness"] == "complete"
    assert size(ck.store_dir(tmp_path) / "blobs") < 3_000
    ck.undo(tmp_path, record["id"])
    assert (tmp_path / "f19.txt").read_text() == before and (tmp_path / "f18.txt").exists()
    ck.redo(tmp_path, record["id"])
    assert (tmp_path / "f19.txt").read_text() == "nuevo"
    # Even when the agent commits its own change, the turn can go back.
    record = turn(tmp_path, lambda: ((tmp_path / "f01.txt").write_text("c"), git(tmp_path, "commit", "-qam", "dos")))
    ck.undo(tmp_path, record["id"])
    assert (tmp_path / "f01.txt").read_text() == "y" * 1000 + "1"


def test_the_copy_of_a_medium_project_does_not_push_out_the_history(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_STORE_BYTES", 50_000)
    for i in range(80):
        (tmp_path / f"m{i:02}.txt").write_text(str(i) * 1000)
    ids = [turn(tmp_path, lambda i=i: (tmp_path / "a.txt").write_text(f"v{i}"))["id"] for i in range(6)]
    assert [r["id"] for r in ck.list_checkpoints(tmp_path)] == ids[::-1]
    for cid in reversed(ids):
        ck.undo(tmp_path, cid)
    assert not (tmp_path / "a.txt").exists()


def test_the_history_still_has_a_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_STORE_BYTES", 50_000)
    for i in range(9):
        last = turn(tmp_path, lambda i=i: (tmp_path / "a.txt").write_text(str(i) * 20_000))["id"]
    left = [r["id"] for r in ck.list_checkpoints(tmp_path)]
    assert left[0] == last and 1 <= len(left) <= 3
    assert size(ck.store_dir(tmp_path) / "blobs") <= 70_000


def test_what_the_person_saved_meanwhile_stays(tmp_path):
    (tmp_path / "agente.txt").write_text("a0")
    (tmp_path / "mio.txt").write_text("m0")

    def change():
        (tmp_path / "agente.txt").write_text("a1")
        (tmp_path / "mio.txt").write_text("m1")
    record = turn(tmp_path, change, note=tmp_path / "mio.txt")
    assert {e["path"]: e.get("by") for e in record["files"]} == {"agente.txt": None, "mio.txt": "you"}
    ck.undo(tmp_path, record["id"])
    assert (tmp_path / "agente.txt").read_text() == "a0"
    assert (tmp_path / "mio.txt").read_text() == "m1"


def test_an_unchanged_project_is_not_read_again(tmp_path, monkeypatch):
    for i in range(30):
        (tmp_path / f"f{i}.txt").write_text(str(i))
    real = ck.time.time_ns
    monkeypatch.setattr(ck.time, "time_ns", lambda: real() + 10_000_000_000)
    assert turn(tmp_path, lambda: None) is None
    read, original = [], ck.Path.read_bytes
    monkeypatch.setattr(ck.Path, "read_bytes", lambda self: (read.append(self.name), original(self))[1])
    # The same size and date with another content is still seen.
    info = (tmp_path / "f7.txt").stat()
    record = turn(tmp_path, lambda: ((tmp_path / "f7.txt").write_text("9"),
                                     os.utime(tmp_path / "f7.txt", ns=(info.st_atime_ns, info.st_mtime_ns))))
    assert [e["path"] for e in record["files"]] == ["f7.txt"]
    assert set(read) == {"f7.txt"}


def test_the_editor_tells_who_saved(qtbot, tmp_path):
    from ui.app import AppController
    from ui.main_window import MainWindow
    (tmp_path / "mio.txt").write_text("m0")
    window = MainWindow(AppController(tmp_path))
    qtbot.addWidget(window)

    class Worker:
        checkpoint_turn = ck.begin_turn(tmp_path)
    window._workers["x"] = Worker
    window.editor_panel.open_file(str(tmp_path / "mio.txt"))
    window.editor_panel.editor.setPlainText("m1")
    assert window.editor_panel.save()
    window._workers.clear()
    assert [e.get("by") for e in ck.finish_turn(Worker.checkpoint_turn)["files"]] == ["you"]


def test_the_panel_speaks_plainly(qtbot, tmp_path):
    from types import SimpleNamespace
    from ui.panels.checkpoints import CheckpointsPanel
    turn(tmp_path, lambda: (tmp_path / "a.txt").write_text("1"))
    panel = CheckpointsPanel(SimpleNamespace(working_dir=tmp_path))
    qtbot.addWidget(panel)
    row = panel.tree.topLevelItem(0)
    assert row.text(1) == "Aplicado" and "UTC" not in row.text(0)
    assert (panel.undo_button.text(), panel.redo_button.text()) == ("Deshacer", "Rehacer")
    assert "nuevo: a.txt" in panel.details.toPlainText()


@pytest.mark.parametrize("reason,words", [("overlap-same-workspace", "a la vez"), ("scan-limit>20000", "demasiados"),
                                          ("excluded-changed:x.bin", "x.bin"), ("raro:1", "raro")])
def test_the_reasons_are_words(reason, words):
    assert words in ck.explain([reason])
