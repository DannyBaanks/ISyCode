import base64
import pytest
import isycode.image_attachments as image_attachments
from isycode.image_attachments import ImageAttachments, record_image_capability
from isycode.anthropic_provider import to_anthropic

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")

def test_image_is_real_payload_and_unknown_support_can_be_tried(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    images = ImageAttachments()
    label = images.capture("image/png", PNG)
    assert label == "[IMAGE#1]"
    messages = [{"role": "user", "content": "Explain " + label}]
    assert images.prepare(messages, "nvidia", "unknown")[0]["content"][-1]["type"] == "image_url"
    record_image_capability("test", "text-only", {"inputModalities": ["text"]})
    with pytest.raises(ValueError, match="no image support"):
        images.prepare(messages, "test", "text-only")
    record_image_capability("test", "vision", {"inputModalities": ["text", "image"]})
    result = images.prepare(messages, "test", "vision")
    url = result[0]["content"][-1]["image_url"]["url"]
    assert base64.b64decode(url.split(",")[1]) == PNG
    assert messages[0]["content"] == "Explain " + label
    _, anthropic = to_anthropic(result)
    assert anthropic[0]["content"][-1]["source"]["media_type"] == "image/png"
    assert base64.b64decode(anthropic[0]["content"][-1]["source"]["data"]) == PNG


def test_missing_or_invalid_images_are_not_fake_attachments():
    images = ImageAttachments()
    with pytest.raises(ValueError):
        images.capture("image/png", b"not an image")
    with pytest.raises(ValueError, match="unavailable"):
        images.content("[IMAGE#1]")
    assert images.content("plain text") == "plain text"


def test_repeated_images_are_deduplicated_before_session_accounting(monkeypatch):
    monkeypatch.setattr(image_attachments, "MAX_SESSION_IMAGE_COUNT", 1)
    monkeypatch.setattr(image_attachments, "MAX_SESSION_IMAGE_BYTES", len(PNG))
    images = ImageAttachments()

    first = images.capture("image/png", PNG)

    assert images.capture("image/png", PNG) == first
    assert list(images.items) == [first]


def test_distinct_images_stop_at_the_session_budget(monkeypatch):
    monkeypatch.setattr(image_attachments, "MAX_SESSION_IMAGE_COUNT", 2)
    monkeypatch.setattr(image_attachments, "MAX_SESSION_IMAGE_BYTES", len(PNG) + 1)
    images = ImageAttachments()

    images.capture("image/png", PNG)

    with pytest.raises(ValueError, match="session limit"):
        images.capture("image/png", PNG + b"different")


def test_prepare_rejects_aggregate_image_payload_before_encoding(monkeypatch):
    images = ImageAttachments()
    first = images.capture("image/png", PNG)
    second = images.capture("image/png", PNG + b"different")
    one_payload = images._payload_size("image/png", PNG)
    monkeypatch.setattr(image_attachments, "MAX_REQUEST_IMAGE_PAYLOAD_BYTES", one_payload)
    messages = [{"role": "user", "content": f"Compare {first} with {second}"}]

    with pytest.raises(ValueError, match="request limit"):
        images.prepare(messages, "openai", "unknown")
    assert messages[0]["content"] == f"Compare {first} with {second}"


def test_tool_image_references_share_the_request_budget(monkeypatch):
    monkeypatch.setattr(image_attachments, "MAX_REQUEST_IMAGE_COUNT", 1)
    images = ImageAttachments()
    label = images.capture("image/png", PNG)
    first = images.content_for_label(label, "First read")
    messages = [{"role": "user", "content": first}]

    with pytest.raises(ValueError, match="request limit"):
        images.content_for_label(label, "Repeated read", messages=messages)


def test_repeated_multimodal_requests_stop_at_the_turn_budget(monkeypatch):
    monkeypatch.setattr(image_attachments, "MAX_TURN_IMAGE_REQUESTS", 1)
    images = ImageAttachments()
    label = images.capture("image/png", PNG)
    messages = images.prepare(
        [{"role": "user", "content": f"Inspect {label}"}], "openai", "unknown")

    requests_sent, payload_bytes_sent = images.account_turn_request(
        messages, requests_sent=0, payload_bytes_sent=0)
    with pytest.raises(ValueError, match="turn limit"):
        images.account_turn_request(
            messages,
            requests_sent=requests_sent,
            payload_bytes_sent=payload_bytes_sent,
        )


def test_delivered_image_references_are_idempotent_and_do_not_mutate_originals():
    images = ImageAttachments()
    first = images.capture("image/png", PNG)
    second = images.capture("image/png", PNG + b"different")
    prompt = f"Compare {first} with {second}"
    original = [
        {"role": "user", "content": images.content(prompt)},
        {"role": "assistant", "content": "Checking the file."},
        {"role": "tool", "content": first, "tool_call_id": "img"},
        {"role": "user", "content": images.content_for_label(first, "File shot.png.")},
    ]
    delivered = images.delivered_as_text(original)
    assert images.delivered_as_text(delivered) == delivered
    assert images.validate_request(delivered) == (0, 0)
    assert images.validate_request(original)[0] == 3
    assert original[0]["content"][0]["text"] == prompt
    assert delivered[0]["content"].count("earlier image #") == 2
    assert "Compare" in delivered[0]["content"]
    assert delivered[1:3] == original[1:3]
    assert "shot.png" in delivered[3]["content"] and "not attached" in delivered[3]["content"]


def test_image_turn_can_continue_as_text_once():
    from isycode.image_attachments import image_failure_should_continue, plain_prompt
    from isycode.providers import ProviderError
    from isycode.streaming import StreamError

    images = ImageAttachments()
    label = images.capture("image/png", PNG)
    original = [{"role": "user", "content": f"{label} puedes ver la imagen?"}]
    stripped = images.without_images(images.prepare(original, "openai", "unknown"))
    assert isinstance(stripped[0]["content"], str)
    assert "image_url" not in stripped[0]["content"]
    assert stripped[0]["content"] == plain_prompt(original[0]["content"])
    assert original[0]["content"].startswith("[IMAGE#")
    broken = StreamError("provider closed an incomplete completion stream")
    assert image_failure_should_continue(broken, sent=True, used=False, saw_output=False)
    assert not image_failure_should_continue(broken, sent=True, used=True, saw_output=False)
    assert not image_failure_should_continue(broken, sent=True, used=False, saw_output=True)
    assert not image_failure_should_continue(
        ProviderError("connection failed", transport=True), sent=True, used=False, saw_output=False)
    assert not image_failure_should_continue(
        ProviderError("rejected", status=401), sent=True, used=False, saw_output=False)


def test_clipboard_read_is_denied_before_os_access(tmp_path, monkeypatch):
    from isycode.clipboard_owner import ClipboardOwner
    from isycode.workspace_authority import WorkspaceAuthority
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    authority = WorkspaceAuthority(root)
    def unexpected():
        pytest.fail("clipboard read before grant")
    monkeypatch.setattr("isycode.clipboard_owner.read_system_clipboard", unexpected)
    outcome, mime, data = ClipboardOwner(root, authority).paste()
    assert outcome.decision == "DENY" and not mime and not data


def test_clipboard_read_has_receipt_and_keeps_payload_out_of_journal(tmp_path, monkeypatch):
    from isycode.clipboard_owner import ClipboardOwner
    from isycode.workspace_authority import WorkspaceAuthority
    from isycode.action_audit import ActionAuditJournal
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    authority = WorkspaceAuthority(root)
    authority.set_grant("clipboard.paste", enabled=True, targets=["clipboard"])
    monkeypatch.setattr(
        "isycode.clipboard_owner.read_system_clipboard",
        lambda helper: ("image/png", PNG),
    )
    outcome, mime, data = ClipboardOwner(root, authority).paste()
    assert outcome.decision == "ALLOW" and outcome.receipt and data == PNG
    assert ActionAuditJournal(root).verify().receipts == 1
    assert base64.b64encode(PNG).decode() not in ActionAuditJournal(root).path.read_text()


def test_workspace_read_image_tool_is_exposed_and_reads_valid_images(tmp_path, monkeypatch):
    from isycode.action_runtime import CHAT_WORKSPACE_TOOLS, LocalWorkspaceReadOwner, workspace_tools_for_mode
    from isycode.workspace_authority import WorkspaceAuthority
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "shot.png").write_bytes(PNG)
    (root / "note.txt").write_text("not an image")
    assert any(t["function"]["name"] == "workspace_read_image" for t in CHAT_WORKSPACE_TOOLS)
    assert any(t["function"]["name"] == "workspace_read_image" for t in workspace_tools_for_mode("flow"))

    authority = WorkspaceAuthority(root)
    authority.set_grant("workspace.files.read", enabled=True, path_prefixes=[str(root)])
    owner = LocalWorkspaceReadOwner(root, authority)
    outcome, mime, data = owner.execute_image_read("shot.png")
    assert outcome.decision == "ALLOW" and outcome.receipt is not None
    assert mime == "image/png" and data == PNG

    bad, bad_mime, bad_data = owner.execute_image_read("note.txt")
    assert bad.decision == "ERROR" and bad_mime is None and bad_data is None


@pytest.mark.parametrize("bad_bytes", [
    b"not a PNG at all",
    PNG[:24],  # magic + IHDR, but missing the pixels and IEND
    PNG[:-8],
    PNG[:-4],  # Pillow verify() alone accepts missing IEND CRC
    PNG[:45] + bytes([PNG[45] ^ 1]) + PNG[46:],
])
def test_read_image_rejects_invalid_png_before_attachment(tmp_path, monkeypatch, bad_bytes):
    from isycode.action_runtime import LocalWorkspaceReadOwner
    from isycode.workspace_authority import WorkspaceAuthority

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "bad.png").write_bytes(bad_bytes)
    authority = WorkspaceAuthority(root)
    authority.set_grant("workspace.files.read", enabled=True, path_prefixes=[str(root)])
    outcome, mime, data = LocalWorkspaceReadOwner(root, authority).execute_image_read("bad.png")
    assert outcome.decision == "ERROR" and "invalid image" in outcome.reason
    assert outcome.receipt is None and mime is None and data is None


def test_reopened_history_image_labels_do_not_block_new_turns_or_collide():
    images = ImageAttachments()
    reopened = [
        {"role": "user", "content": "[IMAGE#1]puedes ver la imagen?"},
        {"role": "assistant", "content": "Sí, puedo ver la captura."},
    ]
    images.reserve_labels(reopened)
    assert images.sequence == 1

    # Plain-text follow-up in reopened session must succeed even though [IMAGE#1] is gone.
    follow_up = reopened + [{"role": "user", "content": "ya arreglamos todo, prueba de nuevo"}]
    cleaned = images.strip_unavailable_history(follow_up)
    prepared = images.prepare(cleaned, "claude", "claude-opus-5-5")
    assert "[IMAGE#1]" not in prepared[0]["content"]
    assert "earlier image #1 unavailable" in prepared[0]["content"]
    assert "puedes ver la imagen?" in prepared[0]["content"]
    assert prepared[-1] == {"role": "user", "content": "ya arreglamos todo, prueba de nuevo"}

    # Pasting a new image must allocate [IMAGE#2] and never collide with historical [IMAGE#1].
    new_label = images.capture("image/png", PNG)
    assert new_label == "[IMAGE#2]"
    with_new = reopened + [{"role": "user", "content": f"ahora mira {new_label}"}]
    prepared_new = images.prepare(images.strip_unavailable_history(with_new), "claude", "claude-opus-5-5")
    assert isinstance(prepared_new[0]["content"], str)
    assert isinstance(prepared_new[-1]["content"], list)
    assert any(part.get("type") == "image_url" for part in prepared_new[-1]["content"])

    # Missing image label in the CURRENT prompt must still fail closed.
    broken_active = reopened + [{"role": "user", "content": "[IMAGE#9] revisa esto"}]
    with pytest.raises(ValueError, match="unavailable"):
        images.prepare(images.strip_unavailable_history(broken_active), "claude", "claude-opus-5-5")

    # Switching to a text-only model after an earlier live image turn still allows plain text.
    record_image_capability("test-reopen", "text-only", {"inputModalities": ["text"]})
    live_history = [
        {"role": "user", "content": f"mira {new_label}"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "ahora solo texto"},
    ]
    cleaned_blind = images.strip_unavailable_history(live_history, model_accepts_images=False)
    prepared_blind = images.prepare(cleaned_blind, "test-reopen", "text-only")
    assert "[IMAGE#2]" not in prepared_blind[0]["content"]
    assert prepared_blind[-1]["content"] == "ahora solo texto"


def test_reopened_tui_session_with_historical_image_sends_plain_followup(tmp_path, monkeypatch):
    import asyncio
    from isycode.chat_sessions import ChatSession
    from isycode.tui import TUIApp
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    seen_messages = []

    async def complete(provider, messages, **kwargs):
        seen_messages.append(messages)
        return {"text": "listo, probando de nuevo", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 36)) as pilot:
            await pilot.pause()
            saved = ChatSession(
                session_id="imgreopen1",
                title="Con imagen vieja",
                messages=[
                    {"role": "user", "content": "[IMAGE#1]puedes ver la imagen?"},
                    {"role": "assistant", "content": "Sí, veo la captura."},
                ],
                created_at=1.0,
                updated_at=2.0,
                state={},
            )
            await app._load_session_into_lane(app._foreground_lane(), saved)
            await pilot.pause()
            assert app._image_attachments.sequence == 1
            await app._run_chat("ya arreglamos todo, prueba de nuevo")
            assert len(seen_messages) == 1
            assert app._history[-1] == {"role": "assistant", "content": "listo, probando de nuevo"}
            # Saved historical entry keeps original text in memory while outbound payload sanitized it.
            user_msgs = [m for m in seen_messages[0] if m.get("role") == "user"]
            assert any("earlier image #1 unavailable" in str(m.get("content")) for m in user_msgs)
            assert user_msgs[-1]["content"] == "ya arreglamos todo, prueba de nuevo"

    asyncio.run(scenario())
