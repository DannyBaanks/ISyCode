from core.conversations import ConversationStore
from core.mobile_transcript import snapshot


def test_only_pinned_text_and_stable_partial_response(tmp_path):
    store = ConversationStore(tmp_path)
    store.create_seeded([{"role": "user", "content": "other thread"}])
    session = store.create()
    turn = store.begin(session, "Hola", "p", "m", "protocol")
    store.append_response(session, turn, "Un")
    first = snapshot(store, session, "share")
    store.append_response(session, turn, "o")
    store.finish(turn, "completed", wire=[{"role": "tool", "content": "private"}])
    last = snapshot(store, session, "share")
    assert (first["state"], last["state"]) == ("running", "completed")
    assert first["messages"][-1]["id"] == last["messages"][-1]["id"]
    assert [m["text"] for m in last["messages"]] == ["Hola", "Uno"]
    assert last["id"] == "share" and session not in str(last)


def test_recent_limits_and_secrets(tmp_path):
    store = ConversationStore(tmp_path)
    def seed(texts):
        session = store.create_seeded([{"role": "user", "content": t} for t in texts])
        return snapshot(store, session, "x")["messages"]
    rows = seed(map(str, range(85)))
    assert len(rows) == 80 and rows[0]["text"] == "5"
    assert len(seed(["x" * 70000])[0]["text"]) == 64000
    rows = seed(["api_key=hidden", "Bearer hidden", "data:image/png;base64,hidden"])
    assert "hidden" not in str(rows)
