"""Replacing a saved file while somebody reads it, which Windows refuses."""
import os

import pytest


def test_replace_waits_for_a_windows_reader_to_let_go(tmp_path, monkeypatch):
    """Windows refuses to replace a file somebody is reading at that moment."""
    from types import SimpleNamespace
    from isycode import winfs
    source, target = tmp_path / "new", tmp_path / "saved"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    real, refusals = os.replace, []

    def busy_twice(old, new):
        if len(refusals) < 2:
            refusals.append(new)
            raise PermissionError(13, "Access is denied")
        real(old, new)

    monkeypatch.setattr(winfs, "os", SimpleNamespace(name="nt", replace=busy_twice))
    winfs.replace_when_free(source, target)
    assert len(refusals) == 2
    assert target.read_text(encoding="utf-8") == "new" and not source.exists()


@pytest.mark.parametrize("system", ["nt", "posix"])
def test_a_lasting_refusal_to_replace_is_still_reported(tmp_path, monkeypatch, system):
    from types import SimpleNamespace
    from isycode import winfs
    calls = []

    def denied(old, new):
        calls.append(new)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(winfs, "os", SimpleNamespace(name=system, replace=denied))
    with pytest.raises(PermissionError):
        winfs.replace_when_free(tmp_path / "a", tmp_path / "b", timeout_s=0.05)
    assert (len(calls) > 1) == (system == "nt")


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks a file that is being read")
def test_a_file_being_read_on_windows_is_replaced_once_released(tmp_path):
    import threading
    from isycode.winfs import replace_when_free
    source, target = tmp_path / "new", tmp_path / "saved"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    reader = target.open(encoding="utf-8")
    release = threading.Timer(0.2, reader.close)
    release.start()
    try:
        replace_when_free(source, target)
    finally:
        release.join()
        reader.close()
    assert target.read_text(encoding="utf-8") == "new"
