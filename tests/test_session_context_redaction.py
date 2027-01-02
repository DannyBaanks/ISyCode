"""acf_d44f8a33: raw tool data must be redacted before session-context persistence."""
import json


def test_session_context_redacts_raw_tool_data_before_persisting(monkeypatch, tmp_path):
    # The canonical file is replayed as a system message to later providers,
    # so raw tool args/results and exception text are redacted at write time.
    from isycode.session_context import SessionContextFile

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    ctx = SessionContextFile(tmp_path / "ws", "sess-redact")
    ctx.ensure_initialized()
    secret = "sk-secret-not-for-chat-0123456789abcdef"
    ctx.append_tool("workspace_read",
                    json.dumps({"path": "x.txt", "token": secret}),
                    json.dumps({"content": secret}))
    ctx.append_interrupted("RuntimeError", error_reason=f"auth failed for {secret}")
    tail = ctx.read_tail()

    assert secret not in tail
    assert "workspace_read" in tail


def test_session_context_keeps_ordinary_tool_data(monkeypatch, tmp_path):
    from isycode.session_context import SessionContextFile

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    ctx = SessionContextFile(tmp_path / "ws", "sess-plain")
    ctx.ensure_initialized()
    ctx.append_tool("workspace_read", json.dumps({"path": "ok.txt"}),
                    json.dumps({"content": "plain data"}))
    ctx.append_interrupted("RuntimeError", error_reason="connection reset")
    tail = ctx.read_tail()

    assert "ok.txt" in tail and "plain data" in tail and "connection reset" in tail
