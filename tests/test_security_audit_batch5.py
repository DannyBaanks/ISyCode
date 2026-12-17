"""Regression tests for Astra security audit Batch 5: L01, L02, L04."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from isycode import native_journal
from isycode.action_audit import ActionAuditJournal
from isycode.action_runtime import LocalWorkspaceReadOwner
from isycode.approvals import ActionApprovalStore
from isycode.mcp_local import LocalMCPOwner, ServerConfig
from isycode.web_fetch import WebFetchOwner
from isycode.workspace_authority import WorkspaceAuthority


# ── L01: Error responses receive FAILURE receipts ──────────────────────────

def test_web_fetch_error_records_failure_receipt_and_verifies(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "workspace"
    root.mkdir()
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_grant("web.fetch", enabled=True, network_hosts=["example.com"])

    import isycode.web_fetch as wf

    # 1) HTTP 500 error -> FAILURE receipt
    monkeypatch.setattr(wf, "fetch_public", lambda url: {"error": "HTTP request failed", "http_status": 500})
    owner = WebFetchOwner(root, authority)
    res_err = owner.execute("https://example.com/boom")
    assert res_err["http_status"] == 500

    # 2) Transport error -> FAILURE receipt
    def raise_io(url):
        raise OSError("connection reset")

    monkeypatch.setattr(wf, "fetch_public", raise_io)
    res_io = owner.execute("https://example.com/reset")
    assert res_io["decision"] == "ERROR"

    # 3) Success -> SUCCESS receipt
    monkeypatch.setattr(
        wf, "fetch_public",
        lambda url: {"url": url, "http_status": 200, "content_type": "text/plain",
                     "content": "hello", "truncated": False, "untrusted": True},
    )
    res_ok = owner.execute("https://example.com/ok")
    assert res_ok["http_status"] == 200

    report = ActionAuditJournal(root).verify()
    assert report.status == "PASS"
    receipts = [item for item in report.recent if item["kind"] == "receipt"]
    assert [r["outcome"] for r in receipts] == ["FAILURE", "FAILURE", "SUCCESS"]
    # Verify digest matches the serialized error payload
    err_material = json.dumps(res_err, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert receipts[0]["result_digest"] == hashlib.sha256(err_material.encode()).hexdigest()


def test_local_mcp_is_error_records_failure_receipt_and_verifies(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "workspace"
    root.mkdir()
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_grant("mcp.local.invoke", enabled=True, targets=["demo"])
    approvals = ActionApprovalStore()
    owner = LocalMCPOwner(root, authority, approvals)

    cfg = ServerConfig(name="demo", argv=("/bin/true",))

    class FakeSession:
        config = cfg
        process = type("Proc", (), {"returncode": None})()
        tools = [
            {"name": "fail_tool", "description": "fails", "inputSchema": {"type": "object"}},
            {"name": "ok_tool", "description": "ok", "inputSchema": {"type": "object"}},
        ]

        async def request(self, method, params, timeout):
            assert method == "tools/call"
            if params["name"] == "fail_tool":
                return {"isError": True, "content": [{"type": "text", "text": "upstream failed"}]}
            return {"isError": False, "content": [{"type": "text", "text": "all good"}]}

    owner.sessions["demo"] = FakeSession()

    async def scenario():
        prev_fail = owner.prepare_call("demo", "fail_tool", {})
        out_fail = await owner.call(prev_fail, approvals.issue(prev_fail.request))
        assert out_fail.decision == "ALLOW"
        assert out_fail.receipt is not None
        assert out_fail.receipt.outcome == "FAILURE"

        prev_ok = owner.prepare_call("demo", "ok_tool", {})
        out_ok = await owner.call(prev_ok, approvals.issue(prev_ok.request))
        assert out_ok.decision == "ALLOW"
        assert out_ok.receipt is not None
        assert out_ok.receipt.outcome == "SUCCESS"

    asyncio.run(scenario())

    report = ActionAuditJournal(root).verify()
    assert report.status == "PASS"
    receipts = [item for item in report.recent if item["kind"] == "receipt"]
    assert [r["outcome"] for r in receipts] == ["FAILURE", "SUCCESS"]


# ── L02: Image reads require content digest & durable receipt persistence ──

def _png_bytes(marker: bytes) -> bytes:
    from io import BytesIO

    from PIL import Image

    assert len(marker) == 4
    stream = BytesIO()
    Image.frombytes("RGBA", (1, 1), marker).save(stream, format="PNG", compress_level=0)
    return stream.getvalue()


def test_image_read_hashes_content_and_withholds_on_receipt_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "workspace"
    root.mkdir()
    img = root / "sample.png"
    img.write_bytes(_png_bytes(b"AAAA"))

    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_grant("workspace.files.read", enabled=True, path_prefixes=["."])
    owner = LocalWorkspaceReadOwner(root, authority)

    out1, mime1, data1 = owner.execute_image_read("sample.png")
    assert out1.decision == "ALLOW" and out1.receipt is not None
    assert mime1 == "image/png" and data1 == _png_bytes(b"AAAA")
    info1 = json.loads(out1.text)
    assert info1["sha256"] == hashlib.sha256(data1).hexdigest()

    # Same-size, same-path, same-MIME replacement must produce a different receipt digest.
    img.write_bytes(_png_bytes(b"BBBB"))
    out2, mime2, data2 = owner.execute_image_read("sample.png")
    assert out2.decision == "ALLOW" and out2.receipt is not None
    assert len(data1) == len(data2)
    assert out1.receipt.result_digest != out2.receipt.result_digest

    # If receipt persistence fails, image bytes MUST be withheld.
    monkeypatch.setattr(owner.gate, "persist_receipt", lambda *_: False)
    out3, mime3, data3 = owner.execute_image_read("sample.png")
    assert out3.decision == "NOT_VERIFIABLE"
    assert out3.receipt is None
    assert mime3 is None and data3 is None


# ── L04: Unicode line separators across append, verify, and rotation ───────

@pytest.mark.parametrize("use_native", [False, True])
def test_journal_unicode_line_separators_roundtrip_and_rotation(tmp_path, monkeypatch, use_native):
    native_journal._reset_for_tests()
    if use_native:
        if native_journal.load() is None:
            pytest.skip("libisyjournal is not built")
    else:
        monkeypatch.setenv("ISYCODE_NATIVE_JOURNAL", "0")

    try:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        root = tmp_path / "workspace"
        root.mkdir()
        monkeypatch.setattr(ActionAuditJournal, "SEGMENT_BYTES", 1024)
        journal = ActionAuditJournal(root)

        # Write records containing raw U+2028, U+2029, and U+0085 inside JSON strings
        # through valid decision check names so rotation is also exercised.
        from isycode.security import ActionRequest, AuthorityDecision, DecisionCheck, SentinelDecision

        for idx in range(12):
            req = ActionRequest(
                "workspace.files.read", root, f"file-{idx}.txt", {"n": idx},
                execution_owner="workspace_read",
            )
            auth = AuthorityDecision(True, "grant_test", "ok", req.digest)
            check_name = f"Check\u2028Line\u2029Para\u0085Nel-{idx}"
            dec = SentinelDecision(
                req.action_id, req.digest, (DecisionCheck(check_name, True, "ok"),)
            )
            journal.record_decision(req, auth, dec)

        assert len(journal._sealed_segments()) >= 1
        report = ActionAuditJournal(root).verify()
        assert report.status == "PASS", report.detail
        assert report.decisions == 12
    finally:
        native_journal._reset_for_tests()
