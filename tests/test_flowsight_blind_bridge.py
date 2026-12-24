"""Tests for ISyCode FlowSight blind-vision fallback + private staging + ask_user prompt."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import stat

from isycode.flowsight_bridge import build_blind_image_guidance
from isycode.image_attachments import ImageAttachments, labels_in_messages, plain_prompt

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII="
)


def test_stage_for_labels_creates_private_file_and_cleans_up():
    images = ImageAttachments()
    label = images.capture("image/png", PNG)
    staged = images.stage_for_labels([label])
    assert len(staged) == 1
    p = Path(str(staged[0]["path"]))
    assert p.is_file()
    assert p.read_bytes() == PNG
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
        assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    stage_dir = p.parent
    images.cleanup()
    assert not p.exists()
    assert not stage_dir.exists()


def test_blind_guidance_includes_flowsight_ask_user_and_private_failure_corpus():
    images = ImageAttachments()
    try:
        label = images.capture("image/png", PNG)
        msgs = [{"role": "user", "content": f"{label} qué botón verde ves?"}]
        assert labels_in_messages(msgs) == [label]

        # Default without_images() remains 100% backward compatible
        plain_only = images.without_images(msgs)
        assert plain_only[0]["content"] == plain_prompt(msgs[0]["content"])

        # With FlowSight blind guidance attached
        staged = images.stage_for_labels([label])
        guidance = build_blind_image_guidance(staged, mcp_running=True, mcp_configured=True)
        enriched = images.without_images(msgs, blind_guidance=guidance)
        body = enriched[0]["content"]
        assert isinstance(body, str)
        assert "image_url" not in body
        assert "qué botón verde ves?" in body
        assert str(staged[0]["path"]) in body
        assert "mcp__flowsight__flowsight_screen_run" in body
        assert "mcp__flowsight__flowsight_inspect_lossless" in body
        assert 'mode="pixels", query="focus"' in body
        assert 'query="landmarks"' in body and 'FSL1' in body
        assert 'query="relations"' in body and 'FSR1' in body
        assert 'query="spatial"' in body and 'query="xyz"' in body and "Z=UNKNOWN" in body
        assert "mcp__flowsight__flowsight_recall" in body and "ejemplos sintéticos" in body
        assert "structure_only=true" in body and "like_id" in body and "boxes" in body
        for action in ("recall", "teach", "reject", "history", "verify", "forget"):
            assert f"visual_{action}" in body
        assert "zona confirmada" in body and "propose_only=true" in body
        assert "locator=baseline" in body and "atención aprendida" in body
        assert "validación antes de enseñar" in body
        assert "visual_teach" not in build_blind_image_guidance(staged, mcp_running=False)
        assert 'query="relations"' not in build_blind_image_guidance(staged, mcp_running=False)
        assert 'query="region", exact=true' in body
        assert "one_shot=true" in body and "VISION_COMPLEMENT" in body
        assert "one_shot" not in build_blind_image_guidance(staged, mcp_running=False)
        assert "FSA1 es aproximado" in body and "3×3" in body
        assert 'query="focus"' not in build_blind_image_guidance(staged, mcp_running=False)
        assert "ask_user" in body
        assert "DEMONSTRATED" in body and "INFERRED" in body
        assert "flowsight_log_failure" in body
    finally:
        images.cleanup()


def test_text_guidance_never_spends_another_image_request():
    images = ImageAttachments()
    try:
        labels = [images.capture("image/png", PNG)]
        guidance = build_blind_image_guidance(images.stage_for_labels(labels))
        messages = images.without_images(
            [{"role": "user", "content": images.content(labels[0] + " Check this")}],
            blind_guidance=guidance,
        )
        assert labels_in_messages(messages) == []
        assert images.account_turn_request(
            messages, requests_sent=4, payload_bytes_sent=100
        ) == (4, 100)
    finally:
        images.cleanup()


def test_native_vision_receives_both_image_and_exact_local_flowsight_path(tmp_path):
    from isycode.flowsight_bridge import build_image_guidance

    images = ImageAttachments()
    try:
        label = images.capture("image/png", PNG)
        meta = images.image_metadata_for_labels([label], directory=tmp_path / "imgs")
        assert len(meta) == 1
        saved = Path(str(meta[0]["path"]))
        assert saved.is_file() and saved.parent == tmp_path / "imgs"

        guidance = build_image_guidance(meta, mcp_running=True, mcp_configured=True, native_vision=True)
        assert "[LOCAL IMAGE PATHS & FLOWSIGHT]" in guidance
        assert str(saved) in guidance
        assert "mcp__flowsight__flowsight_screen_run" in guidance

        prepared = images.prepare(
            [{"role": "user", "content": f"{label} usa vision nativa y luego flowsight"}],
            "nvidia",
            "qwen4.35b",
            image_guidance=guidance,
        )
        parts = prepared[0]["content"]
        assert isinstance(parts, list)
        assert any(p.get("type") == "image_url" for p in parts)
        assert any(p.get("type") == "text" and str(saved) in p.get("text", "") for p in parts)

        retired = images.delivered_as_text(prepared)
        assert isinstance(retired[0]["content"], str)
        assert str(saved) in retired[0]["content"]
    finally:
        images.cleanup()
