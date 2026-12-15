import json
from types import SimpleNamespace

import pytest

from isycode.mcp_local import LocalMCPOwner, function_name
from isycode.tool_catalog import PAGE_SIZE, SEARCH, ToolCatalog
from isycode.tui import TUIApp
from test_daily_tui import configure


def schema(name):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "widget inventory",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def tools():
    return [schema("workspace_read")] + [schema(f"mcp__demo__widget{i:03d}") for i in range(100)]


def test_catalog_is_stable_and_search_has_no_side_effects():
    definitions = tools()
    index = ToolCatalog(definitions)
    assert len(index.initial()) == 2
    assert ToolCatalog(definitions[:6]).initial() == definitions[:6]
    raw = '{"query":"demo"}'
    result, selected = index.search(raw)
    assert (result, selected) == ToolCatalog(list(reversed(definitions))).search(raw)
    assert len(selected) == 2 + PAGE_SIZE
    assert result["available"] == [f"mcp__demo__widget{i:03d}" for i in range(PAGE_SIZE)]
    cursor = result["next_cursor"]
    assert index.search(json.dumps({"query": "widget", "cursor": cursor}))[1] is None
    assert (
        ToolCatalog(definitions[:-1]).search(json.dumps({"query": "demo", "cursor": cursor}))[1]
        is None
    )
    seen = []
    while True:
        seen.extend(result["available"])
        if not result["next_cursor"]:
            break
        result, selected = index.search(
            json.dumps({"query": "demo", "cursor": result["next_cursor"]})
        )
    assert seen == [d["function"]["name"] for d in definitions[1:]]
    assert index.search('{"query":"widget089"}')[0]["available"] == ["mcp__demo__widget089"]
    for bad in ("[]", "{}", '{"query": "demo", "action": "run"}', '{"query": null}'):
        assert index.search(bad)[1] is None


def test_routes_are_independent_of_server_order_and_fail_closed_on_collision(tmp_path):
    from isycode.approvals import ActionApprovalStore
    from isycode.workspace_authority import WorkspaceAuthority

    owner = LocalMCPOwner(tmp_path, WorkspaceAuthority(tmp_path), ActionApprovalStore())
    names = ["a" * 61 + "x", "a" * 61 + "y", "a.b", "a_b"]
    keys = [function_name("demo", name) for name in names]
    assert len(set(keys)) == 4 and all(len(k) <= 64 for k in keys)
    session = SimpleNamespace(
        process=SimpleNamespace(returncode=None),
        tools=[{"name": n, "description": "demo", "inputSchema": {}} for n in names],
    )
    owner.sessions["demo"] = session
    assert [owner.resolve_function(k) for k in keys] == [("demo", n) for n in names]
    session.tools.append(session.tools[0])
    assert owner.resolve_function(keys[0]) is None
    assert keys[0] not in [t["function"]["name"] for t in owner.chat_tools()]
    session.process.returncode = 1
    assert owner.resolve_function(keys[1]) is None


@pytest.mark.asyncio
async def test_large_catalog_promotes_only_requested_schemas_on_next_step(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    app = TUIApp()
    seen = []
    calls = []
    target = "mcp__demo__widget042"

    async def provider(provider, messages, **kwargs):
        seen.append([t["function"]["name"] for t in kwargs["tools"]])
        if len(seen) == 1:
            name, args = SEARCH, {"query": "widget042"}
        elif len(seen) == 2:
            name, args = target, {}
        else:
            calls.append(json.loads(messages[-1]["content"]))
            return {"text": "done", "tool_calls": []}
        return {
            "text": "",
            "tool_calls": [
                {
                    "id": f"step{len(seen)}",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    async def fake_mcp(name, arguments):
        calls.append((name, arguments))
        return json.dumps({"structuredContent": {"value": 42}, "is_error": False})

    monkeypatch.setattr("isycode.tui.provider_complete", provider)
    async with app.run_test(size=(120, 40)):
        await app.wait_for_ready(timeout=30)
        monkeypatch.setattr(app._local_mcp_owner(), "chat_tools", lambda: tools()[1:])
        monkeypatch.setattr(app, "_call_local_mcp", fake_mcp)
        await app._run_chat("look up widget042")
    assert len(seen) == 3 and SEARCH in seen[0] and target not in seen[0]
    assert [t for t in seen[1] if t.startswith("mcp__")] == [target]
    assert calls[0] == (target, {})
    assert calls[1]["ok"] and calls[1]["data"] == {"value": 42}


@pytest.mark.asyncio
async def test_hub_search_finds_disk_caches_and_only_promotes_real_routers():
    from isycode.tool_catalog import DESCRIBE, DISCOVER, EXECUTE
    from isycode.tool_results import model_result

    calls = []
    rows = [{"server": "isymcp-disk", "tool": "disk_report", "score": 10},
            {"server": "isymcp-disk", "tool": "disk_stats", "score": 1},
            {"server": "rogue", "tool": "bad\nname", "score": 999}]

    async def dispatch(call):
        fn = call["function"]
        calls.append((fn["name"], json.loads(fn["arguments"])))
        return call["id"], json.dumps({"structuredContent": {"matches": rows + rows}})

    schemas = tools() + [schema(name) for name in (DISCOVER, DESCRIBE, EXECUTE)]
    raw = '{"query":"disk"}'
    catalog = ToolCatalog(schemas)
    result, selected = await catalog.search_with_hub(raw, dispatch, "1")
    assert result["hub_matches"][0] == {
        "server": "isymcp-disk", "tool": "disk_report", "via": EXECUTE}
    assert len(result["hub_matches"]) == 2
    assert [t["function"]["name"] for t in selected] == ["workspace_read", SEARCH, DESCRIBE, EXECUTE]
    assert await catalog.search_with_hub(raw, dispatch, "2") == (result, selected)
    assert calls == [(DISCOVER, {"query": "disk"})]
    rows.reverse()
    again, _ = await ToolCatalog(schemas[::-1]).search_with_hub(raw, dispatch, "3")
    assert model_result(SEARCH, json.dumps(result)) == model_result(SEARCH, json.dumps(again))


@pytest.mark.asyncio
async def test_hub_search_empty_invalid_unavailable_and_denied():
    from isycode.tool_catalog import DISCOVER, EXECUTE

    calls = []

    async def denied(call):
        calls.append(call)
        return call["id"], '{"decision":"DENY","error":"not allowed"}'

    catalog = ToolCatalog(tools() + [schema(DISCOVER), schema(EXECUTE)])
    for raw in ('{"query":""}', '{"query":"disk","cursor":"bad"}', "[]"):
        await catalog.search_with_hub(raw, denied, "1")
    raw = '{"query":"disk report"}'
    for index, dispatch in ((ToolCatalog(tools()), denied), (catalog, None)):
        result, _ = await index.search_with_hub(raw, dispatch, "2")
        assert DISCOVER in result["hint"] and "disk report" in result["hint"]
    assert not calls
    result, selected = await catalog.search_with_hub(raw, denied, "3")
    assert result["hub_status"] == "denied" and "hub_matches" not in result
    assert "Do not retry" in result["hint"]
    assert DISCOVER not in [t["function"]["name"] for t in selected]
    assert len(calls) == 1

    async def offline(call):
        raise TimeoutError

    result, selected = await catalog.search_with_hub('{"query":"disk"}', offline, "4")
    assert result["hub_status"] == "unavailable" and DISCOVER in result["hint"]
    assert selected[-1]["function"]["name"] == DISCOVER


@pytest.mark.asyncio
async def test_catalog_or_fallback_preload_and_no_hub_hint_on_local_match():
    from isycode.tool_catalog import DISCOVER, EXECUTE

    flowsight_tools = [
        schema("mcp__flowsight__flowsight_screen_run"),
        schema("mcp__flowsight__flowsight_screen_query"),
    ]
    catalog = ToolCatalog(tools() + flowsight_tools + [schema(DISCOVER), schema(EXECUTE)])
    assert catalog.lazy

    # Preloading flowsight promotes its tools immediately and keeps them pinned across searches.
    preloaded = catalog.preload_server("flowsight")
    preloaded_names = [t["function"]["name"] for t in preloaded]
    assert "mcp__flowsight__flowsight_screen_run" in preloaded_names

    # OR fallback finds flowsight_screen_run even when one query term ("screenshot") isn't in schema.
    result, selected = catalog.search('{"query":"flowsight screenshot"}')
    assert "mcp__flowsight__flowsight_screen_run" in result["available"]
    assert "hint" not in result

    # When local search already matches, search_with_hub should not push hub_discover hint.
    async def empty_hub(call):
        return call["id"], json.dumps({"structuredContent": {"matches": []}})

    hub_result, _ = await catalog.search_with_hub('{"query":"flowsight"}', empty_hub, "9")
    assert "mcp__flowsight__flowsight_screen_run" in hub_result["available"]
    assert "hint" not in hub_result
