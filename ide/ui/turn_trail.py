"""What a running turn has shown so far, so its conversation can be drawn again on return.

Turns run in parallel and only one conversation is on screen. The store keeps the text of a
running turn but not its calls (their arguments and results are saved when it ends), so going
back mid-turn lost the open card and cut the answer in two. The trail lives with its worker,
is written in the GUI thread as each signal arrives and disappears with the turn.
"""
from __future__ import annotations


class TurnTrail:
    def __init__(self):
        self.items: list[tuple[str, object]] = []
        self.progress: dict = {}
        #: The turn has said its last word, even if its thread is still closing.
        self.closed = False

    def _stream(self, kind: str, chunk: str) -> None:
        if self.items and self.items[-1][0] == kind:
            self.items[-1][1].append(chunk)
        else:
            self.items.append((kind, [chunk]))

    def text(self, chunk: str) -> None:
        self._stream("text", chunk)

    def reasoning(self, chunk: str) -> None:
        self._stream("reasoning", chunk)

    def tool_call(self, event: dict) -> None:
        self.items.append(("tool_call", event))

    def tool_result(self, event: dict) -> None:
        self.items.append(("tool_result", event))

    def steer(self, text: str) -> None:
        self.items.append(("steer", text))

    def note_progress(self, event: dict) -> None:
        self.progress = event

    def close(self, *_ignored) -> None:
        self.closed = True

    def follow(self, worker) -> "TurnTrail":
        """Listen before the window does: what it draws is already written here."""
        worker.text_chunk.connect(lambda chunk: self.text(chunk))
        worker.reasoning_chunk.connect(lambda chunk: self.reasoning(chunk))
        worker.tool_call.connect(lambda event: self.tool_call(event))
        worker.tool_result.connect(lambda event: self.tool_result(event))
        worker.steer_applied.connect(lambda text: self.steer(text))
        worker.progress.connect(lambda event: self.note_progress(event))
        worker.session_done.connect(lambda _session: self.close())
        worker.agent_error.connect(lambda _message: self.close())
        return self
