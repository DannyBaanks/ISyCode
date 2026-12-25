"""Superficie mínima: raíces, descubrimiento progresivo y compactación."""
import asyncio
import json

import pytest

from core.agent.run import AVAILABLE_TOOLS
from core.desktop_tools import DESKTOP
from core.mincmd import (
    ROOT_ACTIONS, compact_history, compact_payload, compact_text,
    estimate_tokens, root_schemas, translate,
)
from core.runtime import ToolCall


def test_model_sees_a_few_roots_not_every_schema():
    allowed = {t["function"]["name"] for t in AVAILABLE_TOOLS + DESKTOP}
    roots = root_schemas(allowed)
    assert [r["function"]["name"] for r in roots] == list(ROOT_ACTIONS)
    # Antes: 29 schemas; después: 8 raíces con catálogo corto.
    assert estimate_tokens(roots) < estimate_tokens(AVAILABLE_TOOLS + DESKTOP) // 2


def test_progressive_discovery_actions_exist():
    # Catálogo corto -> schema exacto -> delegar, todo vía sistemas/hub.
    assert translate("sistemas", {"accion": "descubrir", "args": {"query": "git"}})[0] == "isycode_mcp_discover"
    assert translate("sistemas", {"accion": "describir", "args": {"server": "s", "tool": "t"}})[0] == "isycode_mcp_describe"
    assert translate("sistemas", {"accion": "delegar", "args": {"server": "s", "tool": "t"}})[0] == "isycode_mcp_execute"
    assert translate("buscar", {"accion": "texto", "args": {"pattern": "x"}}) == ("grep", {"pattern": "x"})
    assert translate("read", {"path": "x"}) is None  # nombre real sigue válido internamente


def test_the_persons_systems_have_their_own_name():
    assert translate("isymcp", {"accion": "buscar", "args": {"query": "disk"}}) == ("isycode_mcp_discover", {"query": "disk"})
    assert translate("isymcp", {"accion": "usar", "server": "s", "tool": "t"}) == ("isycode_mcp_execute", {"server": "s", "tool": "t"})
    assert translate("isymem", {"accion": "cerrar", "args": {"id": "31cb", "note": "x"}}) == (
        "isycode_isymem_note", {"id": "31cb", "note": "x", "kind": "close"})
    # Conversations saved before the change keep working.
    assert translate("sistemas", {"accion": "memoria", "args": {"query": "x"}}) == ("isycode_isymem_recall", {"query": "x"})
    shown = {r["function"]["name"]: r for r in root_schemas({t["function"]["name"] for t in AVAILABLE_TOOLS})}
    assert "hub" not in shown["sistemas"]["function"]["parameters"]["properties"]["accion"]["enum"]
    assert "kind=fail|todo|rule|state|idea" in shown["isymem"]["function"]["description"]


def test_invalid_action_names_valid_catalog():
    with pytest.raises(ValueError, match="Válidas"):
        translate("git", {"accion": "mergear", "args": {}})


def test_plan_surface_hides_mutating_roots():
    allowed = {"read", "glob", "grep", "project_tree", "verify"}
    roots = {r["function"]["name"]: r for r in root_schemas(allowed)}
    assert "editar" not in roots
    assert roots["ejecutar"]["function"]["parameters"]["properties"]["accion"]["enum"] == ["verificar"]


def test_result_compaction_marks_omission():
    payload = compact_payload({"stdout": "a" * 20000, "stderr": "ok"})
    assert len(payload["stdout"]) < 13000  # RESULT_LIMIT=12000 desde 08260458
    assert "compactado" in payload["stdout"] and "sha256:" in payload["stdout"]
    assert payload["stderr"] == "ok"
    assert compact_text("corto") == "corto"


def test_history_compaction_is_marked_and_keeps_tail():
    messages = [{"role": "system", "content": "sys"}]
    messages += [{"role": "tool", "content": "x" * 8000} for _ in range(30)]
    messages += [{"role": "user", "content": "continua"}]
    out, report = compact_history(messages, budget_tokens=5000)
    assert report and report["after_tokens_est"] < report["before_tokens_est"]
    assert "contexto compactado" in out[0]["content"]
    assert out[-1]["content"] == "continua"
    assert compact_history(messages[:2], budget_tokens=5000)[1] is None


def test_agent_executes_root_through_real_tool(tmp_path):
    from tests.test_modes import make_agent
    from core.mode import CODER
    (tmp_path / "nota.txt").write_text("hola mincmd", encoding="utf-8")
    agent = make_agent(tmp_path, CODER)
    result = asyncio.run(agent._execute_tool(
        ToolCall("leer", {"accion": "archivo", "args": {"path": "nota.txt"}}, "root-read")))
    assert result.success and "hola mincmd" in result.stdout
    denied = asyncio.run(agent._execute_tool(
        ToolCall("git", {"accion": "mergear", "args": {}}, "root-bad")))
    assert not denied.success and denied.error_code == "INVALID_ROOT_ACTION"
