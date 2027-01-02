"""The state lock where there is no fcntl: without it the IDE did not open on Windows at all."""
import asyncio
import os
import sys
import types

import pytest

from core.ide_state import async_state_lock, state_lock


@pytest.fixture
def windows(monkeypatch):
    """A machine without fcntl, whose msvcrt refuses a byte that is taken."""
    held, calls = {}, []

    def locking(fd, mode, size):
        assert size == 1 and os.lseek(fd, 0, os.SEEK_CUR) == 0
        calls.append(mode)
        if held.get(mode):
            raise PermissionError(13, "Permission denied")
    monkeypatch.setitem(sys.modules, "fcntl", None)     # import fcntl raises ImportError
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(locking=locking, LK_NBLCK=2, LK_UNLCK=3))
    return types.SimpleNamespace(held=held, calls=calls)


def test_the_lock_is_taken_and_given_back(windows, tmp_path):
    with state_lock(tmp_path / "estado" / "x.lock"):
        assert windows.calls == [2]
    assert windows.calls == [2, 3]
    with pytest.raises(RuntimeError), state_lock(tmp_path / "x.lock"):
        raise RuntimeError("falla de adentro")
    assert windows.calls == [2, 3, 2, 3]


def test_a_lock_that_is_taken_says_so(windows, tmp_path):
    windows.held[2] = True
    with pytest.raises(ValueError, match="otra operación en curso"), state_lock(tmp_path / "x.lock", blocking=False):
        raise AssertionError("no debía entrar")

    async def wait():
        async with async_state_lock(tmp_path / "x.lock", timeout=0.1):
            raise AssertionError("no debía entrar")
    with pytest.raises(TimeoutError):
        asyncio.run(wait())
    assert 3 not in windows.calls


def test_a_person_waits_until_it_is_free(windows, tmp_path, monkeypatch):
    windows.held[2] = True
    monkeypatch.setattr("core.ide_state.time.sleep", lambda _seconds: windows.held.clear())
    with state_lock(tmp_path / "x.lock"):
        assert windows.calls == [2, 2]
