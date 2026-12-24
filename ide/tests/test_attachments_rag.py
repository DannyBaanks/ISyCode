"""Tests for universal attachment staging, semantic extension-to-tool RAG, and ChatPanel preview strip."""

from __future__ import annotations

import json
import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from core.attachment_router import (
    build_hidden_attachment_prompt,
    inspect_attachment,
    route_attachment,
    stage_attachment,
)
from ui.panels.chat import ChatPanel


def _make_tiny_png() -> bytes:
    # Minimal valid PNG header with 16x12 IHDR dimensions
    ihdr_data = struct.pack(">IIBBBBB", 16, 12, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"


def test_semantic_extension_router_covers_all_categories(tmp_path):
    assert route_attachment(tmp_path / "shot.png").category == "image"
    assert "flowsight" in route_attachment(tmp_path / "shot.png").mcp_servers
    assert "IGNORA FlowSight" in route_attachment(tmp_path / "shot.png").instruction

    assert route_attachment(tmp_path / "clip.mp4").mcp_servers == ("isymcp-media",)
    assert "office-bridge" in route_attachment(tmp_path / "doc.pdf").mcp_servers
    assert route_attachment(tmp_path / "app.exe").mcp_servers == ("rea",)
    assert route_attachment(tmp_path / "bundle.zip").category == "archive"
    assert route_attachment(tmp_path / "script.py").category == "code"
    assert route_attachment(tmp_path / "mystery.xyz123").category == "other"


def test_stage_inspect_and_hidden_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()

    # Stage pasted PNG bytes -> stored outside repo working tree (git-clean!)
    staged_png = stage_attachment(ws, raw_bytes=_make_tiny_png(), filename="captura.png")
    assert staged_png.is_file()
    assert not (ws / "captura.png").exists()

    res_png = inspect_attachment(ws, str(staged_png))
    assert res_png.success
    data_png = json.loads(res_png.stdout)
    assert data_png["dimensions"] == {"width": 16, "height": 12}
    assert data_png["route"]["category"] == "image"

    # Stage a ZIP archive and inspect entries safely
    zpath = tmp_path / "pack.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("hello.txt", "world")
    staged_zip = stage_attachment(ws, source_path=zpath)
    res_zip = inspect_attachment(ws, str(staged_zip))
    assert res_zip.success
    data_zip = json.loads(res_zip.stdout)
    assert "hello.txt" in data_zip["zip_entries_preview"]

    hidden = build_hidden_attachment_prompt([staged_png, staged_zip])
    assert "HIDDEN ATTACHMENT TOOL-ROUTER" in hidden
    assert "flowsight" in hidden
    assert "pack.zip" in hidden


def test_chat_panel_attachments_strip_preview_and_take(tmp_path):
    app = QApplication.instance() or QApplication([])
    chat = ChatPanel()
    assert chat.attachments_strip.isHidden() is True

    sample_file = tmp_path / "notes.pdf"
    sample_file.write_bytes(b"%PDF-1.4\n")
    chat.attach_image_bytes(_make_tiny_png(), "screen.png")
    chat.attach_files([str(sample_file)])
    assert chat.attachments_strip.isHidden() is False
    assert len(chat._pending_attachments) == 2

    taken = chat.take_pending_attachments()
    assert len(taken) == 2
    assert chat.attachments_strip.isHidden() is True


def test_think_stream_splitter_routes_reasoning_and_strips_stray_tags():
    from core.agent.providers.openai import _ThinkStreamSplitter
    sp = _ThinkStreamSplitter()
    events = []
    for chunk in ("<thi", "nk>razonamiento interno</th", "ink></function></tool_call>Respuesta limpia."):
        events.extend(sp.feed(chunk))
    events.extend(sp.flush())
    reasoning = "".join(t for k, t in events if k == "reasoning")
    visible = "".join(t for k, t in events if k == "text")
    assert "razonamiento interno" in reasoning
    assert visible == "Respuesta limpia."
    assert "</function>" not in visible
    assert "</tool_call>" not in visible


@pytest.mark.parametrize("live", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.getenv("ISYCODE_IDE_LIVE") != "1", reason="requires local FlowSight"))])
def test_attachment_token_and_one_step_flowsight(tmp_path, monkeypatch, live):
    import asyncio
    from PySide6.QtGui import QImage, QColor
    from core.attachment_router import (
        build_hidden_attachment_prompt,
        issue_attachment_token,
        resolve_attachment_token,
        see_image_with_flowsight,
    )

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    img_path = ws / "demo.png"
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(QColor(30, 120, 220))
    assert img.save(str(img_path), "PNG")

    tok = issue_attachment_token(ws, img_path)
    assert tok.startswith("att_")
    assert resolve_attachment_token(ws, tok) == img_path.resolve()

    hidden = build_hidden_attachment_prompt([img_path], workspace=ws)
    assert f"isycode_see_image(token='{tok}')" in hidden

    if not live:
        # Exercise actual stdio framing and caching with a deterministic peer.
        peer = tmp_path / "screen_peer.py"
        peer.write_text("""import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {}
    if request["method"] == "tools/call":
        assert request["params"]["name"] == "flowsight_screen_run"
        assert request["params"]["arguments"]["image_path"].endswith("demo.png")
        result = {"content": [{"type": "text", "text": "FLOWSIGHT SCREEN fixture"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
""", encoding="utf-8")
        monkeypatch.setattr("core.isymcp_hub_client.load_local_mcp_servers",
                            lambda: {"flowsight": {"command": [sys.executable, str(peer)]}})
    res = asyncio.run(see_image_with_flowsight(ws, token=tok))
    assert res.success, res.stderr
    assert res.stdout.startswith("ISYCODE VISION (FlowSight, 1 llamada)")
    assert f"token={tok}" in res.stdout
    assert "FLOWSIGHT SCREEN" in res.stdout
    assert "[FIN DE LA VISIÓN]" in res.stdout
    again = asyncio.run(see_image_with_flowsight(ws, token=tok))
    assert again.success and "caché" in again.stdout


@pytest.mark.parametrize("offers", [True, False])
def test_whole_image_uses_one_shot_when_flowsight_has_it(tmp_path, monkeypatch, offers):
    import asyncio
    from core.attachment_router import see_image_with_flowsight

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    properties = {"image_path": {}, "vf": {}, **({"one_shot": {}} if offers else {})}
    peer = tmp_path / "peer.py"
    peer.write_text(f"""import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {{}}
    if request["method"] == "tools/list":
        result = {{"tools": [{{"name": "flowsight_screen_run", "inputSchema": {{"properties": {properties!r}}}}}]}}
    if request["method"] == "tools/call":
        result = {{"content": [{{"type": "text", "text": "ARGS " + json.dumps(request["params"]["arguments"])}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": request["id"], "result": result}}), flush=True)
""", encoding="utf-8")
    monkeypatch.setattr("core.isymcp_hub_client.load_local_mcp_servers",
                        lambda: {"flowsight": {"command": [sys.executable, str(peer)]}})
    whole = asyncio.run(see_image_with_flowsight(ws, path="a.png"))
    assert whole.success, whole.stderr
    assert ('"one_shot": true' in whole.stdout) is offers
    # one_shot ignores vf, so a crop must keep its own filter chain
    crop = asyncio.run(see_image_with_flowsight(ws, path="a.png", crop="0:0:8:8"))
    assert '"vf": "crop=0:0:8:8,' in crop.stdout and '"one_shot"' not in crop.stdout


@pytest.mark.skipif(os.name != "posix", reason="POSIX home layout")
@pytest.mark.parametrize("folder", ["ISyCo_Git", "ISyCo Git"])
def test_flowsight_without_mcp_entry_is_found_in_both_folder_names(tmp_path, monkeypatch, folder):
    import asyncio
    from core.attachment_router import see_image_with_flowsight

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    monkeypatch.setattr("core.isymcp_hub_client.load_local_mcp_servers", lambda: {})
    missing = asyncio.run(see_image_with_flowsight(ws, path="a.png"))
    assert missing.error_code == "FLOWSIGHT_UNAVAILABLE"
    script = tmp_path / "home" / "Development" / folder / "FlowSight" / "flowsight_mcp.py"
    script.parent.mkdir(parents=True)
    script.write_text("raise SystemExit(1)\n", encoding="utf-8")
    found = asyncio.run(see_image_with_flowsight(ws, path="a.png"))
    assert found.error_code == "FLOWSIGHT_ERROR"      # it was started, not reported missing


def test_flowsight_session_regex_and_crop_validation(tmp_path, monkeypatch):
    import asyncio
    from core.attachment_router import _SESSION_RE, see_image_with_flowsight

    line = "FLOWSIGHT BLOCKS v1 | session=0123456789abcdef | image=x.png (1920x1080)"
    assert _SESSION_RE.search(line).group(1) == "0123456789abcdef"
    assert _SESSION_RE.search('{"session_id": "abcdef123456"}').group(1) == "abcdef123456"

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    res = asyncio.run(see_image_with_flowsight(ws, path="a.png", crop="10;10"))
    assert not res.success and res.error_code == "INVALID_CROP"
