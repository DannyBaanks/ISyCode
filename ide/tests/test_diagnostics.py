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
