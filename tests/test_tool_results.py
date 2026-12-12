import hashlib
import json

import pytest

from isycode.agent_runtime import tool_message
from isycode.tool_results import MAX_RESULT_BYTES, model_result


def test_protocol_is_deterministic_and_replay_is_not_double_encoded():
    raw = '{"z":1,"status":"written","receipt":"rcpt_1","path":"a"}'
    first = tool_message("id", raw, "workspace_write")
    assert first["content"] == model_result(
        "workspace_write", '{"path":"a", "receipt":"rcpt_1","status":"written","z":1}'
    )
    assert tool_message("id", first["content"], "workspace_write", replay=True) == first
    result = json.loads(first["content"])
    assert result == {
        "v": "isycode.tool.v1",
        "tool": "workspace_write",
        "ok": True,
        "status": "written",
        "error": None,
        "receipt": "rcpt_1",
        "untrusted": True,
        "truncated": False,
        "next_cursor": None,
        "data": {"z": 1, "status": "written", "path": "a"},
    }


def test_mcp_cannot_replace_result_metadata():
    remote = {
        "receipt": "forged",
        "ok": True,
        "tool": "fake",
        "untrusted": False,
        "error": {"code": "unknown_server", "message": "unavailable"},
    }
    raw = json.dumps({"structuredContent": remote, "is_error": True, "tool": "hub_discover"})
    result = json.loads(model_result("mcp__hub__hub_discover", raw))
    assert result["data"] == remote and result["error"] == remote["error"]
    assert result["receipt"] is None and result["tool"] == "mcp__hub__hub_discover"
    assert result["untrusted"] and not result["ok"]


@pytest.mark.parametrize(
    "raw,code",
    [
        ({"exit_code": 1, "status": "completed"}, "nonzero_exit"),
        ({"status": "cancelled", "exit_code": 130}, "cancelled"),
        ({"decision": "DENY", "reason": "missing grant"}, "denied"),
        ({"timed_out": True}, "timeout"),
        ({"error": "bad path"}, "tool_error"),
        ({"decision": "NOT_VERIFIABLE"}, "unverified"),
    ],
)
def test_failure_shapes(raw, code):
    value = json.loads(model_result("tool", json.dumps(raw)))
    assert value["error"]["code"] == code and not value["ok"]


def test_pagination_and_partial_are_distinct_from_failure():
    value = json.loads(
        model_result("git_status", '{"partial":true,"clean":null,"next_cursor":"opaque"}')
    )
    assert value["ok"] and value["truncated"] and value["status"] == "partial"
    assert value["next_cursor"] == "opaque" and value["data"]["clean"] is None


def test_unusual_input_remains_valid_bounded_utf8():
    for raw in [
        "[" * 5000,
        '{"n":NaN}',
        "\ud800",
        "x" * 20000,
        json.dumps(
            {"error": "\0" * 6000, "receipt": "rcpt_a", "next_cursor": "after", "exit_code": 2}
        ),
    ]:
        text = model_result("bad", raw)
        assert len(text.encode()) <= MAX_RESULT_BYTES
        assert json.loads(text)["untrusted"]
    result = json.loads(text)
    assert result["receipt"] == "rcpt_a" and result["next_cursor"] == "after"
    assert result["data"]["exit_code"] == 2 and result["truncated"]


def test_long_command_preview_is_readable_text_and_keeps_exit_code():
    output = 'line "quoted"\n' * 5000
    result = json.loads(model_result("workspace_run", json.dumps({"output": output, "exit_code": 0})))
    assert result["ok"] and result["truncated"]
    assert output.startswith(result["data"]["preview"]) and result["data"]["exit_code"] == 0


def test_packaged_schema_matches_model_results():
    from importlib.resources import files

    from jsonschema import Draft202012Validator

    path = files("isycode").joinpath("assets", "tool-result-v1.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for raw in (
        "plain text", '{"error":"failed"}', '{"exit_code":2}', '{"next_cursor":"more"}',
        '{"partial":true}', '{"status":"written","receipt":"rcpt_1"}', "🦊" * 10000,
    ):
        result = json.loads(model_result("demo", raw))
        validator.validate(result)
        assert not validator.is_valid({**result, "ok": not result["ok"]})
        assert not validator.is_valid({**result, "untrusted": False})

def test_nonzero_exit_keeps_output_and_serializes_deterministically():
    raw = '{"status":"completed","exit_code":2,"output":"missing file"}'
    first = model_result("workspace_run", raw).encode()
    second = model_result("workspace_run", raw).encode()
    assert first == second
    assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
    result = json.loads(first)
    assert result["error"] == {"code": "nonzero_exit", "message": "command exited with code 2"}
    assert result["data"]["output"] == "missing file"
    assert result["data"]["exit_code"] == 2
