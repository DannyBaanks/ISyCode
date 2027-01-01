"""One share, one pending draft. Decisions survive retries until revocation."""
import re
from threading import Lock
from uuid import UUID


class Conflict(ValueError):
    pass


def _key(value):
    if not isinstance(value, str) or len(value) != 36 or str(UUID(value)) != value.lower():
        raise ValueError("Expected a canonical UUID")
    return value.lower()


class MobileInbox:
    def __init__(self):
        self._lock = Lock()
        self._items = {}
        self._waiting = None
        self._closed = False

    def submit(self, request_id: str, text: str) -> str:
        key = _key(request_id)
        if (not isinstance(text, str) or len(text) > 4000 or not text.strip()
                or text.lstrip().startswith(("/", "!")) or "\0" in text
                or re.search(r"(?:^|\s)@\S", text)):
            raise ValueError("Expected plain text")
        text.encode("utf-8")
        with self._lock:
            if self._closed:
                raise BufferError
            if key in self._items:
                previous, status = self._items[key]
                if previous != text:
                    raise Conflict
                return status
            if self._waiting or len(self._items) >= 256:
                raise BufferError
            self._items[key] = (text, "pending")
            self._waiting = key
            return "pending"

    def pending(self):
        with self._lock:
            if self._waiting:
                return self._waiting, self._items[self._waiting][0]
            return None

    def status(self, request_id: str):
        with self._lock:
            return self._items.get(_key(request_id), (None, None))[1]

    def decide(self, request_id: str, accepted: bool) -> bool:
        key = _key(request_id)
        with self._lock:
            if key != self._waiting:
                return False
            text, _ = self._items[key]
            self._items[key] = (text, "accepted" if accepted else "rejected")
            self._waiting = None
            return True

    def close(self):
        with self._lock:
            self._closed = True
            self._items.clear()
            self._waiting = None
