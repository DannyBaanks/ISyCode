"""The isymem tool can require where an add/save lands (isymem >= 2026-12-11)."""
import json

import pytest

from isycode import isymem_bridge
from isycode.isymem_bridge import ISYMEM_TOOL, _build_isymem_tokens, execute_isymem_tool


@pytest.mark.parametrize("arguments, tail", [
    ({"action": "add", "target": "isycode", "kind": "todo", "text": "x", "destination": "shared"},
     ["--todo", "x", "--destination", "shared"]),
    ({"action": "save", "target": "slug", "text": "x", "project": "isycode", "destination": "private"},
     ["--project", "isycode", "--destination", "private"]),
    ({"action": "add", "target": "isycode", "kind": "todo", "text": "x"}, ["--todo", "x"]),
])
def test_destination_is_the_last_contract_and_stays_optional(arguments, tail):
    assert _build_isymem_tokens(arguments)[-len(tail):] == tail


@pytest.mark.parametrize("arguments", [
    {"action": "add", "target": "isycode", "text": "x", "destination": "public"},
    {"action": "recall", "target": "x", "destination": "shared"},
])
def test_wrong_destination_never_reaches_isymem(tmp_path, monkeypatch, arguments):
    monkeypatch.setattr(isymem_bridge, "resolve_isymem_dir", lambda root: tmp_path)
    monkeypatch.setattr(isymem_bridge, "_run_tokens", lambda *a, **k: pytest.fail("isymem ran"))
    assert "destination" in json.loads(execute_isymem_tool(arguments, workspace_root=tmp_path))["error"]


def test_refused_destination_is_reported_as_a_failed_write(tmp_path, monkeypatch):
    refusal = "REFUSED: DESTINATION_MISMATCH expected=shared actual=private. Nothing was written."
    monkeypatch.setattr(isymem_bridge, "resolve_isymem_dir", lambda root: tmp_path)
    monkeypatch.setattr(isymem_bridge, "_run_tokens", lambda *a, **k: (3, refusal))
    result = json.loads(execute_isymem_tool(
        {"action": "add", "target": "isycode", "text": "x", "destination": "shared"}, workspace_root=tmp_path))
    assert result["ok"] is False and result["exit_code"] == 3 and refusal in result["output"]


def test_schema_offers_only_the_two_destinations():
    schema = ISYMEM_TOOL["function"]["parameters"]
    assert schema["properties"]["destination"]["enum"] == ["shared", "private"]
    assert schema["required"] == ["action"]
