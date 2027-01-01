from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from core.mobile_inbox import Conflict, MobileInbox


def test_retry_contention_and_close():
    box = MobileInbox()
    key = str(uuid4())
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(lambda _: box.submit(key, "Hola"), range(32))) == {"pending"}
        assert box.pending() == (key, "Hola")
        with pytest.raises(Conflict):
            box.submit(key, "Otro texto")
        with pytest.raises(BufferError):
            box.submit(str(uuid4()), "Otro")
        assert sum(pool.map(lambda _: box.decide(key, True), range(32))) == 1
    assert box.submit(key.upper(), "Hola") == "accepted"
    assert box.pending() is None
    box.close()
    assert box.status(key) is None
    with pytest.raises(BufferError):
        box.submit(key, "Hola")


def test_no_eviction():
    box = MobileInbox()
    keys = [str(uuid4()) for _ in range(256)]
    for key in keys:
        box.submit(key, "texto")
        assert box.decide(key, False)
    with pytest.raises(BufferError):
        box.submit(str(uuid4()), "texto")
    assert box.submit(keys[0], "texto") == "rejected"


@pytest.mark.parametrize("text", ["", " ", "\0", "/run", " !sh", "lee @file", "🙂" * 4001])
def test_invalid_text(text):
    with pytest.raises(ValueError):
        MobileInbox().submit(str(uuid4()), text)
