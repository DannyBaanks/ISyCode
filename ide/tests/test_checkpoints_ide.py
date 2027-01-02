"""Checkpoints por turno: undo/redo fail-closed, limites, recibos, GUI."""
import os, sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from core import checkpoints as ck


def _turn(ws, fn, **kw):
    turn = ck.begin_turn(ws, session="s1", prompt="prompt secreto xyz",
                         provider="mock", model="mock-model", **kw)
    fn()
    return ck.finish_turn(turn)


def test_create_modify_delete_undo_redo(tmp_path):
    (tmp_path / "a.txt").write_text("antes\n")
    (tmp_path / "b.txt").write_text("borrame\n")
    def change():
        (tmp_path / "a.txt").write_text("despues\n")
        (tmp_path / "b.txt").unlink()
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "c.txt").write_text("nuevo\n")
    record = _turn(tmp_path, change)
    assert record["completeness"] == "complete" and record["state"] == "applied"
    assert {(f["path"], f["kind"]) for f in record["files"]} == {
        ("a.txt", "modified"), ("b.txt", "deleted"), ("sub/c.txt", "created")}
    assert "prompt secreto" not in str(record)  # solo hash+longitud
    assert record["prompt_len"] == len("prompt secreto xyz")
    ck.undo(tmp_path, record["id"], approved=True)
    assert (tmp_path / "a.txt").read_text() == "antes\n"
    assert (tmp_path / "b.txt").read_text() == "borrame\n"
    assert not (tmp_path / "sub" / "c.txt").exists()
    ck.redo(tmp_path, record["id"], approved=True)
    assert (tmp_path / "a.txt").read_text() == "despues\n"
    assert not (tmp_path / "b.txt").exists()
    assert (tmp_path / "sub" / "c.txt").read_text() == "nuevo\n"


def test_no_changes_no_checkpoint(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    assert _turn(tmp_path, lambda: None) is None
    assert ck.list_checkpoints(tmp_path) == []


def test_manual_conflict_touches_nothing(tmp_path):
    (tmp_path / "a.txt").write_text("antes")
    (tmp_path / "b.txt").write_text("antes-b")
    def change():
        (tmp_path / "a.txt").write_text("turno")
        (tmp_path / "b.txt").write_text("turno-b")
    record = _turn(tmp_path, change)
    (tmp_path / "b.txt").write_text("manual posterior")
    with pytest.raises(ck.CheckpointError, match="conflicto"):
        ck.undo(tmp_path, record["id"], approved=True)
    # Ni siquiera el archivo sin conflicto se toco.
    assert (tmp_path / "a.txt").read_text() == "turno"
    assert (tmp_path / "b.txt").read_text() == "manual posterior"
    assert ck.load_checkpoint(tmp_path, record["id"])["state"] == "applied"


def test_undo_requires_approval_and_state(tmp_path):
    record = _turn(tmp_path, lambda: (tmp_path / "a.txt").write_text("x"))
    with pytest.raises(ck.CheckpointError, match="aprobación"):
        ck.undo(tmp_path, record["id"], approved=False)
    with pytest.raises(ck.CheckpointError):
        ck.redo(tmp_path, record["id"], approved=True)  # aun applied
    assert (tmp_path / "a.txt").exists()


def test_sensitive_git_generated_excluded(tmp_path):
    (tmp_path / ".env").write_text("SECRET=1")
    (tmp_path / ".git").mkdir(); (tmp_path / ".git" / "config").write_text("g")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("x")
    (tmp_path / "key.pem").write_text("pem")
    def change():
        (tmp_path / ".env").write_text("SECRET=2")
        (tmp_path / ".git" / "config").write_text("g2")
        (tmp_path / "node_modules" / "x.js").write_text("y")
        (tmp_path / "key.pem").write_text("pem2")
        (tmp_path / "ok.txt").write_text("ok")
    record = _turn(tmp_path, change)
    assert [f["path"] for f in record["files"]] == ["ok.txt"]
    assert record["completeness"] == "complete"
    blob_text = b"".join(p.read_bytes() for p in
                         ck.store_dir(tmp_path).rglob("*") if p.is_file())
    assert b"SECRET" not in blob_text and b"pem" not in blob_text


def test_symlink_and_large_change_make_partial(tmp_path):
    (tmp_path / "real.txt").write_text("r")
    (tmp_path / "link.txt").symlink_to("real.txt")
    (tmp_path / "big.bin").write_bytes(b"x" * (ck.MAX_FILE_BYTES + 1))
    def change():
        (tmp_path / "link.txt").unlink()
        (tmp_path / "link.txt").symlink_to("otro.txt")
        (tmp_path / "a.txt").write_text("a")
    record = _turn(tmp_path, change)
    assert record["completeness"] == "partial"
    assert any(r.startswith("excluded-changed:link.txt")
               for r in record["reasons"])
    with pytest.raises(ck.CheckpointError, match="incompleto"):
        ck.undo(tmp_path, record["id"], approved=True)
    assert (tmp_path / "a.txt").exists()


def test_limits_partial_and_overlap(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_SCAN_FILES", 3)
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("x")
    record = _turn(tmp_path, lambda: (tmp_path / "f0.txt").write_text("y"))
    assert record["completeness"] == "partial"
    assert any("scan-limit" in r for r in record["reasons"])
    monkeypatch.setattr(ck, "MAX_SCAN_FILES", 20_000)
    record2 = _turn(tmp_path, lambda: (tmp_path / "f0.txt").write_text("z"),
                    overlapped=True)
    assert record2["completeness"] == "partial"
    assert "overlap-same-workspace" in record2["reasons"]


def test_receipt_chain_and_diff(tmp_path):
    (tmp_path / "a.txt").write_text("linea antes\n")
    record = _turn(tmp_path,
                   lambda: (tmp_path / "a.txt").write_text("linea despues\n"))
    diff = ck.diff_preview(tmp_path, record["id"])
    assert "-linea antes" in diff and "+linea despues" in diff
    assert "a/a.txt" in diff and "b/a.txt" in diff
    ck.undo(tmp_path, record["id"], approved=True)
    with pytest.raises(ck.CheckpointError):
        ck.undo(tmp_path, record["id"], approved=True)  # reject receipt
    ok, count, err = ck.verify_receipt_chain(tmp_path)
    assert ok and count == 3 and err == ""
    raw = ck.receipts_path(tmp_path).read_text()
    assert "prompt secreto" not in raw and "linea" not in raw
    # Cadena editada se detecta.
    ck.receipts_path(tmp_path).write_text(raw.replace('"ok"', '"editado"', 1))
    assert not ck.verify_receipt_chain(tmp_path)[0]


def test_retention_prunes_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(ck, "MAX_CHECKPOINTS", 2)
    ids = []
    for i in range(3):
        record = _turn(tmp_path,
                       lambda i=i: (tmp_path / "a.txt").write_text(str(i)))
        ids.append(record["id"])
    remaining = [r["id"] for r in ck.list_checkpoints(tmp_path)]
    assert len(remaining) == 2 and ids[0] not in remaining


# --- smoke GUI offscreen ----------------------------------------------------

@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_mainwindow_panel_and_slash(qapp, monkeypatch, tmp_path):
    from PySide6.QtCore import QObject, Signal
    import ui.main_window as mw
    from ui.app import AppController

    class FakeWorker(QObject):
        text_chunk = Signal(str); usage_reported = Signal(dict)
        traffic = Signal(int); progress = Signal(dict)
        reasoning_chunk = Signal(str); tool_call = Signal(dict)
        tool_result = Signal(dict)
        approval_requested = Signal(str, str, dict, str)
        agent_error = Signal(str); session_done = Signal(str)
        steer_applied = Signal(str); steer_leftover = Signal(str)
        finished = Signal()
        instances = []
        def __init__(self, controller, prompt, provider, model, **kw):
            super().__init__()
            self.working_dir = controller.working_dir
            self.session_id = kw.get("session_id", "")
            self.last_diagnostic = {}; self._cancelled = False
            self._running = False
            FakeWorker.instances.append(self)
        def isRunning(self): return self._running
        def isFinished(self): return not self._running
        def start(self):
            self._running = True
            (Path(self.working_dir) / "hecho.txt").write_text("por el turno")
        def queue_steer(self, text, attachments=None): return False
        def cancel(self): self._running = False; self.finished.emit()
        def finish(self): self._running = False; self.finished.emit()

    monkeypatch.setattr(mw, "AgentWorker", FakeWorker)
    controller = AppController(tmp_path)
    controller.provider_registry.get_config = lambda name, model=None: \
        SimpleNamespace(provider_type="openai", name=name, model=model)
    win = mw.MainWindow(controller=controller)
    for combo in (win.provider_combo, win.model_combo):
        combo.blockSignals(True)
    win.provider_combo.clear(); win.provider_combo.addItem("mock", "mock")
    win.provider_combo.setCurrentIndex(0)
    win.model_combo.clear(); win.model_combo.addItem("mock-model")
    win.model_combo.setCurrentText("mock-model")
    for combo in (win.provider_combo, win.model_combo):
        combo.blockSignals(False)

    registry = win._refresh_command_registry()
    assert {"checkpoints", "undo", "redo"} <= registry.names()
    assert "Checkpoints" in [p.title() for p in win.panel_bar.panels()]

    win._start_agent("crea hecho.txt")
    from PySide6.QtWidgets import QLabel
    assert FakeWorker.instances, [l.text() for l in win.chat.findChildren(QLabel)]
    worker = FakeWorker.instances[-1]
    assert worker.checkpoint_turn is not None  # captura antes de start
    worker.finish()  # _worker_finished cierra el checkpoint
    records = ck.list_checkpoints(tmp_path)
    assert len(records) == 1
    assert [f["path"] for f in records[0]["files"]] == ["hecho.txt"]

    win._handle_prompt_submitted("/undo")  # abre panel, no ejecuta a ciegas
    assert (tmp_path / "hecho.txt").exists()
    assert win.checkpoints_panel._selected()["id"] == records[0]["id"]
    assert win.checkpoints_panel.undo_button.isEnabled()
    win.close()
