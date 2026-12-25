"""A known local refusal must be named, not hidden as an internal error."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.agent.diagnostics import agent_failure


def test_missing_key_is_named_not_internal():
    failure = agent_failure(ValueError("Configura una clave API para UTIM."))
    assert failure["code"] == "LOCAL_CONFIG_ERROR"
    assert "clave API" in failure["message"]


def test_busy_conversation_is_named_not_internal():
    failure = agent_failure(ValueError("Esta conversación ya tiene un turno activo."))
    assert failure["code"] == "LOCAL_CONFIG_ERROR"


def test_local_state_error_is_named_without_paths():
    failure = agent_failure(sqlite3.OperationalError("database is locked"))
    assert failure["code"] == "LOCAL_STATE_ERROR"
    assert "locked" not in failure["message"]


def test_arbitrary_value_error_stays_generic():
    failure = agent_failure(ValueError("secreto-que-no-debe-salir"))
    assert failure["code"] == "AGENT_INTERNAL_ERROR"
    assert "secreto" not in failure["message"]

def test_internal_error_names_type_and_frame():
    try:
        raise KeyError("x")
    except KeyError as exc:
        failure = agent_failure(exc)
    assert failure["code"] == "AGENT_INTERNAL_ERROR"
    assert failure["exc_type"] == "KeyError"
    assert "KeyError" in failure["message"] and "test_diagnostics.py" in failure["message"]

def test_diagnostic_persists_without_a_turn(tmp_path):
    from core.conversations import ConversationStore
    store = ConversationStore(tmp_path)
    session = store.create()
    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        store.append_diagnostic(session, agent_failure(exc))
    events = store.events(session)
    assert len(events) == 1 and events[0]["payload"]["exc_type"] == "RuntimeError"
