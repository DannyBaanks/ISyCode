import unittest
from pathlib import PureWindowsPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from isycode.isyhive_lab import parse_lab_command


@pytest.mark.parametrize("program, accepted", [
    (r"C:\Program Files\nodejs\node.exe", True),
    (r"C:node.exe", False),
    (r"\node.exe", False),
    ("node.exe", False),
])
def test_local_mcp_start_requires_native_absolute_path(tmp_path, monkeypatch, program, accepted):
    from isycode import action_runtime
    from isycode.security import ActionRequest, AuthorityDecision

    root = tmp_path.resolve()
    request = ActionRequest("mcp.local.start", root, "isyhive_lab", {
        "server": "isyhive_lab", "argv": ("node", "hive.mjs"), "executable": program,
        "env_keys": (), "cwd": str(root), "config_sha256": "a" * 64,
    }, execution_owner="mcp_local")
    authority = AuthorityDecision(True, "test", "reviewed", request.digest)
    monkeypatch.setattr(action_runtime, "Path", PureWindowsPath)
    assert action_runtime.LocalMCPSystembility().evaluate(request, authority).passed is accepted


@pytest.mark.asyncio
async def test_lab_command_uses_local_mcp_and_renders_one_json_layer():
    from isycode.tui_app_menu import _isyco_cmd

    app = SimpleNamespace(_call_local_mcp=AsyncMock(return_value='{"status":"ready"}'), _append=Mock())
    await _isyco_cmd(app, "status")
    app._call_local_mcp.assert_awaited_once_with("mcp__isyhive_lab__isyco_status", {})
    assert app._append.call_args.args[0] == 'ISyHive lab · {"status":"ready"}'
    await _isyco_cmd(app, "unknown")
    assert app._call_local_mcp.await_count == 1


class LabCommands(unittest.TestCase):
    def test_allowed(self):
        for cmd in ("link", "status", "unlink"):
            self.assertEqual(parse_lab_command(cmd), ("isyco_" + cmd, {}))
        self.assertEqual(parse_lab_command("accept 123456"), ("isyco_accept", {"code": "123456"}))
        self.assertEqual(parse_lab_command("claim 5"), ("isyco_claim", {"id": 5}))
        self.assertEqual(parse_lab_command("send x two words"), ("isyco_send", {"ref": "x", "title": "two words"}))
        self.assertEqual(parse_lab_command("reply 2 all good"), ("isyco_reply", {"id": 2, "result": "all good"}))

    def test_rejected(self):
        for cmd in ("", "link extra", "claim 0", "accept 123", "reply x title", "send x", "start", "exec"):
            with self.assertRaises(ValueError):
                parse_lab_command(cmd)
