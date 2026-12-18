"""GUS conversations (ADR 0011, ADR 0015): enablement, three roots, own transcript, receipts."""
import asyncio
import shutil
from pathlib import Path

import pytest

from isycode.action_audit import ActionAuditJournal
from isycode.gus_context_pack import PACK_FILES, ContextPackError, ContextPackReader
from isycode.gus_roots import GusRoots, GusSettingsStore
from isycode.gus_memory import MAX_CONVERSATION_ENTRIES
from isycode.gus_session import GusState, GusUnavailable, gus_reply
from isycode.providers import record_model_metadata, save_model_slot

REPO = Path(__file__).resolve().parents[1]
MARKERS = ("src/isycode/gus_role.py", "src/isycode/agents/gus.md")


def _checkout(root: Path) -> Path:
    for relative in PACK_FILES + MARKERS:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / relative, root / relative)
    shutil.copytree(REPO / "docs" / "decisions", root / "docs" / "decisions")
    return root.resolve()


def _target(root: Path) -> Path:
    store = GusSettingsStore()
    data = store.read()
    data["target"] = str(root)
    store.write(data)
    return root


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-real")
    monkeypatch.setattr("isycode.egress._ips", lambda _host, _port: ("93.184.216.34",))
    root = _target(_checkout(tmp_path / "isycode"))
    record_model_metadata("openai", "gus-fixture", {"context_length": 200_000})
    save_model_slot("gus", "openai", "gus-fixture")
    return root


def _model(seen):
    async def complete(provider, messages, **kwargs):
        seen.append((provider, messages, kwargs))
        return {"text": f"answer {len(seen)}", "tool_calls": []}
    return complete


def test_gus_does_not_answer_until_the_person_enables_it_here(repo):
    """GK4-00."""
    roots = GusRoots(repo)
    seen = []
    with pytest.raises(GusUnavailable, match="not enabled"):
        asyncio.run(gus_reply(roots, "hola", complete=_model(seen)))
    assert seen == []
    GusState(repo).enable()
    reply = asyncio.run(gus_reply(roots, "hola", complete=_model(seen)))
    assert reply.text == "answer 1" and reply.model == "gus-fixture" and reply.window_known


def test_enabling_one_workspace_does_not_enable_another(repo, tmp_path):
    GusState(repo).enable()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert GusState(repo).enabled()
    assert not GusState(elsewhere).enabled()
    GusState(repo).disable()
    assert not GusState(repo).enabled()


def test_gus_talks_in_a_workspace_that_is_not_a_checkout(repo, tmp_path):
    """ADR 0015: the conversation no longer requires an ISyCode checkout."""
    plain = tmp_path / "plain"
    plain.mkdir()
    roots = GusRoots(plain)
    assert roots.target == repo                       # edits still go to the target
    GusState(plain).enable()
    seen = []
    reply = asyncio.run(gus_reply(roots, "hola", complete=_model(seen)))
    assert reply.text == "answer 1"
    assert seen[-1][1][1]["content"].startswith("ISyCode project context for GUS")


def test_a_turn_sends_role_pack_and_transcript_through_the_receipted_owner(repo):
    state = GusState(repo)
    state.enable()
    roots = GusRoots(repo)
    seen = []
    asyncio.run(gus_reply(roots, "first", complete=_model(seen)))
    before = ActionAuditJournal(repo).verify().receipts
    reply = asyncio.run(gus_reply(roots, "second", complete=_model(seen)))
    provider, messages, kwargs = seen[-1]
    assert provider.name == "openai" and provider.model == "gus-fixture"
    assert kwargs["tools"] is None                     # no tools before MK5
    assert messages[0]["content"].startswith("You are GUS")
    assert messages[1]["content"].startswith("ISyCode project context for GUS")
    assert [m["content"] for m in messages[2:]] == ["first", "answer 1", "second"]
    assert reply.receipt_id.startswith("rcpt_")
    assert ActionAuditJournal(repo).verify().receipts > before
    assert [entry["text"] for entry in state.transcript()] == ["first", "answer 1", "second", "answer 2"]


def test_the_transcript_is_separate_and_bounded(repo):
    state = GusState(repo)
    for index in range(MAX_CONVERSATION_ENTRIES + 10):
        state.append("user", f"m{index}")
    entries = state.transcript()
    assert len(entries) == MAX_CONVERSATION_ENTRIES and entries[-1]["text"] == f"m{MAX_CONVERSATION_ENTRIES + 9}"
    state.clear()
    assert state.transcript() == []


def test_without_a_model_gus_says_so_instead_of_using_the_chat_model(repo):
    GusState(repo).enable()
    save_model_slot("gus", "openai", "tiny")
    record_model_metadata("openai", "tiny", {"context_length": 8_192})
    with pytest.raises(GusUnavailable, match="below 32k"):
        asyncio.run(gus_reply(GusRoots(repo), "hola", complete=_model([])))


def test_a_target_that_cannot_be_read_still_answers_with_the_roots_pack(repo, monkeypatch):
    GusState(repo).enable()
    seen = []

    def unreadable(self, roots_section=""):
        raise ContextPackError("the target cannot be read")

    monkeypatch.setattr(ContextPackReader, "build", unreadable)
    reply = asyncio.run(gus_reply(GusRoots(repo), "hola", complete=_model(seen)))
    assert reply.text == "answer 1"
    assert "GUS roots" in seen[-1][1][1]["content"]


def test_an_unknown_window_is_budgeted_as_32k(repo, monkeypatch):
    """GK4-03."""
    GusState(repo).enable()
    monkeypatch.setenv("OLLAMA_API_KEY", "")
    save_model_slot("gus", "ollama", "qwen3:32b")
    seen = []
    monkeypatch.setattr("isycode.egress._ips", lambda _host, _port: ("127.0.0.1",))
    state = GusState(repo)
    for index in range(60):                       # a long earlier conversation
        state.append("user", f"question {index} " + "q" * 3_000)
        state.append("assistant", f"answer {index} " + "a" * 3_000)
    roots = GusRoots(repo)
    reply = asyncio.run(gus_reply(roots, "next", complete=_model(seen)))
    assert not reply.window_known
    used = sum(len(str(m["content"])) for m in seen[-1][1])
    assert used <= 32_000 * 3 * 0.75
    with pytest.raises(GusUnavailable, match="too large"):
        asyncio.run(gus_reply(roots, "x" * 200_000, complete=_model(seen)))
    assert len(seen) == 1                          # the oversized message was never sent


def test_gus_in_the_tui_asks_once_then_talks_in_its_own_window(tmp_path, monkeypatch, capsys):
    """GK4-00/GK4-01 + ADR 0015: the button is everywhere; GUS talks outside a checkout."""
    from test_daily_tui import configure
    from isycode.tui import TUIApp
    from isycode.tui_screens_approval import ConfirmScreen
    from isycode.tui_screens_gus import GusScreen
    configure(tmp_path, monkeypatch)
    target = _target(_checkout(tmp_path / "gus-target"))
    record_model_metadata("openai", "gus-fixture", {"context_length": 200_000})
    save_model_slot("gus", "openai", "gus-fixture")
    seen = []
    monkeypatch.setattr("isycode.chat_transport.provider_complete", _model(seen))

    async def until(pilot, condition, what):
        # Startup work shares the event loop; a loaded full-suite run needs room.
        for _ in range(200):
            if condition():
                return
            await pilot.pause(0.05)
        raise AssertionError(f"timed out waiting for {what}")

    async def scenario():
        app = TUIApp()
        notes = []
        set_activity = app._set_activity
        app._set_activity = lambda text, *args, **kwargs: (notes.append(str(text)),
                                                           set_activity(text, *args, **kwargs))
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            assert app._workspace_root != target          # a plain workspace
            gus_button = app.query_one("#gus-button")
            assert gus_button.display                     # ADR 0015: never hidden by the root
            mode_button = app.query_one("#mode-button")
            assert gus_button.region.right <= mode_button.region.x  # just left of the mode chip

            declined = asyncio.ensure_future(app._open_gus("hola"))
            await until(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                        and app.screen.focused is not None, "the enable prompt")
            app.screen.dismiss(False)
            await declined
            await pilot.pause()
            assert not GusState(app._workspace_root).enabled()
            assert not isinstance(app.screen, GusScreen)

            task = asyncio.ensure_future(app._open_gus("hola GUS"))
            await until(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                        and app.screen.focused is not None, "the enable prompt")
            app.screen.dismiss(True)
            await until(pilot, lambda: isinstance(app.screen, GusScreen)
                        and len(app.screen.query(".gus-line")) >= 2, "GUS's answer")
            screen = app.screen
            assert isinstance(screen, GusScreen)
            assert screen.target == target
            assert screen.focused is screen.query_one("#gus-input")   # never the Clear button
            assert GusState(app._workspace_root).enabled()
            lines = [str(line.render()) for line in screen.query(".gus-line")]
            assert "hola GUS" in lines[0] and lines[1].startswith("GUS · answer 1")
            offered = {tool["function"]["name"] for tool in seen[-1][2]["tools"]}
            assert offered == {"memory_remember"}             # chat offers memory, no edits
            assert all(message.get("content") != "hola GUS" for message in app._history)
            screen.dismiss_action("gus-clear")
            await pilot.pause()
            assert GusState(app._workspace_root).transcript() == []
            screen.dismiss(None)
            await task

            await pilot.click("#gus-button")               # the bar button opens the same window
            await until(pilot, lambda: isinstance(app.screen, GusScreen), "GUS's window from the bar")
            app.screen.dismiss(None)
            await pilot.pause()

            await app._toggle_gus_here()                   # Settings switch turns it off
            assert not GusState(app._workspace_root).enabled()
            kinds = [entry["kind"] for entry in app._menu_entries]
            assert "gus_toggle" in kinds and "gus_settings" in kinds
            # Settings shows GUS's real state in its own group, never a bare "Review".
            rows = {entry["kind"]: entry for entry in app._menu_entries}
            gus_rows = ("gus_toggle", "gus_open", "gus_settings", "gus_slot_open")
            assert {rows[kind]["category_id"] for kind in gus_rows} == {"GUS"}
            assert rows["gus_toggle"]["display_value"] == "Off here"
            assert rows["gus_open"]["display_value"] == "Open"
            assert rows["gus_settings"]["display_value"] == target.name
            assert all(rows[kind]["display_value"] != "Review" for kind in gus_rows)
            assert "clear_role" not in rows                # only offered when a role is selected

    with capsys.disabled():
        asyncio.run(scenario())


def test_gus_window_and_settings_fit_80x24(tmp_path, monkeypatch, capsys):
    """ADR 0015: the GUS window and its settings form stay usable in a small terminal."""
    from test_daily_tui import configure
    from isycode.tui import TUIApp
    from isycode.tui_screens_gus import GusScreen
    from isycode.tui_screens_gus_settings import GusSettingsScreen
    configure(tmp_path, monkeypatch)
    target = _target(_checkout(tmp_path / "gus-target"))
    record_model_metadata("openai", "gus-fixture", {"context_length": 200_000})
    save_model_slot("gus", "openai", "gus-fixture")
    seen = []
    monkeypatch.setattr("isycode.chat_transport.provider_complete", _model(seen))

    async def until(pilot, condition, what):
        for _ in range(200):
            if condition():
                return
            await pilot.pause(0.05)
        raise AssertionError(f"timed out waiting for {what}")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            GusState(app._workspace_root).enable()
            task = asyncio.ensure_future(app._open_gus("hola"))
            await until(pilot, lambda: isinstance(app.screen, GusScreen)
                        and len(app.screen.query(".gus-line")) >= 2, "GUS's answer")
            screen = app.screen
            assert screen.size.width == 80 and screen.size.height == 24
            assert screen.query_one("#gus-input").region.width > 0
            note = str(screen.query_one(".isy-dialog-copy").render())
            # The note says what GUS can do now, with the target named in it.
            # Testing that no "80" appears was a proxy for the same idea, and a
            # false one: a folder name can contain 80, as macOS temp paths do.
            # The fixture target has no gus/* branch, so GUS only reads it.
            assert note == (f"Read only: {target} is not on a gus/* branch · "
                            "/gus branch <topic> lets GUS edit")
            screen.dismiss(None)
            await task
            await pilot.pause()

            settings_task = asyncio.ensure_future(app._open_gus_settings())
            # The screen is current before its first layout; wait for the action row.
            await until(pilot, lambda: isinstance(app.screen, GusSettingsScreen)
                        and app.screen.query_one("#gus-settings-save").region.width > 0,
                        "the settings form")
            form = app.screen
            assert form.query_one("#gus-target-input").value == str(target)
            assert form.query_one("#gus-settings-save").region.width > 0
            form.dismiss(None)
            await settings_task

    with capsys.disabled():
        asyncio.run(scenario())


def test_gus_uses_isymem_context_and_native_tool(repo, monkeypatch):
    import json
    roots = GusRoots(repo.parent)
    mem_dir = repo.parent / "isymem-gus"
    mem_dir.mkdir()
    (mem_dir / "MEMORY.md").write_text(
        "## Proyectos\n- [ISyCode](hub-isycode.md) — Shared session context & Flow\n",
        encoding="utf-8",
    )
    (mem_dir / "hub-isycode.md").write_text(
        "# ISyCode\n- @todo#b9c1 #isycode 2026-11-18: Verify top-right provider button in GusScreen\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ISYMEM_DIR", str(mem_dir))

    seen = []
    calls = {"n": 0}

    async def complete_with_isymem(provider, messages, **kwargs):
        calls["n"] += 1
        seen.append(([dict(m) for m in messages], kwargs.get("tools") or []))
        if calls["n"] == 1:
            return {
                "text": "",
                "tool_calls": [{
                    "id": "call_isymem_1",
                    "function": {
                        "name": "isymem",
                        "arguments": json.dumps({"action": "card", "target": "isycode"}),
                    },
                }],
            }
        return {"text": "Ya leí isymem para isycode.", "tool_calls": []}

    async def fake_remember(_args):
        return json.dumps({"ok": True})

    state = GusState(roots.visible)
    state.enable()
    reply = asyncio.run(gus_reply(
        roots, "puedes usar isymem para ver isycode?",
        complete=complete_with_isymem, state=state, remember=fake_remember,
    ))
    assert reply.text == "Ya leí isymem para isycode."
    assert "isymem" in reply.tools_used
    first_messages, first_tools = seen[0]
    tool_names = {t["function"]["name"] for t in first_tools}
    assert tool_names == {"memory_remember", "isymem"}
    combined_prompt = "\n".join(str(m.get("content", "")) for m in first_messages)
    assert "Shared Multi-Harness Memory (`isymem`" in combined_prompt
    assert "Verify top-right provider button in GusScreen" in combined_prompt


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_gus_transcript_scrolls_and_keeps_input_visible(tmp_path, monkeypatch, size):
    from textual.app import App
    from textual.containers import VerticalScroll
    from textual.widgets import Input

    from isycode.gus_roots import GusRoots
    from isycode.gus_session import GusState
    from isycode.tui_screens_gus import GusScreen

    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    roots = GusRoots(repo)
    state = GusState(repo)
    for idx in range(30):
        state.append("user", f"pregunta {idx}")
        state.append("assistant", f"respuesta larga {idx}\n" + ("linea de detalle\n" * 3))

    class Host(App):
        def on_mount(self) -> None:
            self.push_screen(GusScreen(roots, "test-model"))

    async def scenario():
        app = Host()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, GusScreen)
            transcript = screen.query_one("#gus-transcript", VerticalScroll)
            assert transcript.max_scroll_y > 0
            assert transcript.scroll_y == transcript.max_scroll_y
            assert screen.query_one("#gus-input", Input).region.height > 0
            before = transcript.scroll_y
            await pilot.press("pageup")
            await pilot.pause()
            assert transcript.scroll_y < before

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", ["es", "en", "zh"])
async def test_gus_settings_choices_are_drafts_until_save(tmp_path, monkeypatch, locale):
    from test_daily_tui import configure
    from isycode.localization import configure_locale
    from isycode.tui import TUIApp
    from isycode.tui_screens_gus_settings import GusSettingsScreen

    project = configure(tmp_path, monkeypatch)
    target = _checkout(tmp_path / "editable copy")
    (target / ".git").mkdir()
    store = GusSettingsStore()
    store.consent({**store.read(), "target": str(target)}, at="2026-12-12T00:00:00Z")
    initial = store.read()
    app = TUIApp()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready(timeout=30)
            configure_locale(locale)
            task = asyncio.create_task(app._open_gus_settings())
            # A slow runner may not have mounted and laid out the form after a fixed pause.
            for _ in range(50):
                await pilot.pause(0.1)
                form = app.screen
                if isinstance(form, GusSettingsScreen) and form.query_one("#gus-scope-machine").region.area:
                    break
            assert isinstance(form, GusSettingsScreen)
            assert form.query_one("#gus-scope-machine").has_class("chosen")
            assert not form.query_one("#gus-scope-input").display
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            assert "editable copy" in "\n".join(row.text for row in form._compositor.render_strips())
            await pilot.click("#gus-scope-folders")
            await pilot.pause()
            assert form.query_one("#gus-scope-input").has_focus
            for name in ("gus-settings-toggle", "gus-settings-model", "gus-settings-save", "gus-settings-close",
                         "gus-memory-automatic", "gus-settings-memories", "gus-settings-copy"):
                button = form.query_one("#" + name)
                assert app.get_widget_at(*map(int, button.region.center))[0] is button
            await pilot.click("#gus-memory-automatic")
            await pilot.click("#gus-settings-save")
            await pilot.pause()
            assert app.screen is form and store.read() == initial
            assert form.query_one(".isy-dialog-hint").has_class("gus-notice")
            await pilot.click("#gus-scope-machine")
            await pilot.pause(0.4)
            form.query_one("#gus-settings-save").focus()
            await pilot.press("enter")
            await pilot.pause()
            assert store.read()["memory_mode"] == "automatic"
            assert store.read()["read_scope"] == initial["read_scope"]
            await pilot.click("#gus-memory-explicit")
            await pilot.press("escape")
            await task
            assert store.read()["memory_mode"] == "automatic"
            assert not GusState(project).enabled()
    finally:
        configure_locale("en")


def _model_button_laid_out(form):
    """True once the settings form has mounted and laid out its model button.

    The screen becomes current before compose finishes, so on a slow runner the
    button may not exist yet; keep waiting instead of raising NoMatches.
    """
    from textual.css.query import NoMatches

    try:
        return bool(form.query_one("#gus-settings-model").region.area)
    except NoMatches:
        return False


@pytest.mark.asyncio
async def test_gus_settings_model_button_picks_gus_model_without_touching_chat(tmp_path, monkeypatch):
    from isycode.providers import resolved_chat_model, selected_provider_name
    from isycode.tui import TUIApp
    from isycode.tui_screens_gus_settings import GusSettingsScreen
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready(timeout=30)
        chat_before = (selected_provider_name(), resolved_chat_model())
        calls = []

        async def pick():
            calls.append(True)
            return "Fixture / fixture-model"

        monkeypatch.setattr(app, "_pick_gus_provider_in_screen", pick)
        task = asyncio.create_task(app._open_gus_settings())
        # A slow runner may not have laid the form out after a fixed pause.
        for _ in range(30):
            await pilot.pause(0.1)
            form = app.screen
            if isinstance(form, GusSettingsScreen) and _model_button_laid_out(form):
                break
        assert isinstance(form, GusSettingsScreen)
        button = form.query_one("#gus-settings-model")
        assert app.get_widget_at(*map(int, button.region.center))[0] is button
        await pilot.click("#gus-settings-model")
        await pilot.pause(0.3)
        assert calls and str(form.query_one("#gus-model-value").render()) == "Fixture / fixture-model"
        assert (selected_provider_name(), resolved_chat_model()) == chat_before
        await pilot.press("escape")
        await task


@pytest.mark.asyncio
async def test_gus_settings_model_button_runs_the_real_picker_flow(tmp_path, monkeypatch):
    from isycode import gus_slot
    from isycode.providers import record_model_metadata, resolved_chat_model, selected_provider_name
    from isycode.tui import TUIApp
    from isycode.tui_screens_gus import GusProviderPickerScreen
    from isycode.tui_screens_gus_settings import GusSettingsScreen
    from isycode.tui_screens_harness import ModelsScreen
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-chat-key")
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test-nvidia-key")
    monkeypatch.setenv("ISYCODE_PROVIDER", "openai")
    record_model_metadata("nvidia", "nvidia/custom-gus-model", {"context_length": 131_072})
    monkeypatch.setattr(TUIApp, "_maybe_refresh_provider_quota", lambda self, name=None: None)
    monkeypatch.setattr(TUIApp, "_load_account_models", lambda self, name=None: asyncio.sleep(0))
    app = TUIApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready(timeout=30)
        chat_before = (selected_provider_name(), resolved_chat_model())
        task = asyncio.create_task(app._open_gus_settings())
        # A slow runner may not have laid the form out after a fixed pause.
        for _ in range(30):
            await pilot.pause(0.1)
            form = app.screen
            if isinstance(form, GusSettingsScreen) and _model_button_laid_out(form):
                break
        assert isinstance(form, GusSettingsScreen)
        button = form.query_one("#gus-settings-model")
        assert app.get_widget_at(*map(int, button.region.center))[0] is button
        await pilot.click("#gus-settings-model")
        for _ in range(20):
            await pilot.pause(0.1)
            if isinstance(app.screen, GusProviderPickerScreen):
                break
        assert isinstance(app.screen, GusProviderPickerScreen)
        app.screen.dismiss("nvidia")
        for _ in range(20):
            await pilot.pause(0.1)
            if isinstance(app.screen, ModelsScreen):
                break
        assert isinstance(app.screen, ModelsScreen)
        assert app.screen.provider_scope == "nvidia" and app._models_target == "gus"
        app.screen.dismiss({"kind": "model", "value": "nvidia|nvidia/custom-gus-model"})
        for _ in range(20):
            await pilot.pause(0.1)
            if app.screen is form:
                break
        await pilot.pause(0.2)
        assert app.screen is form
        assert gus_slot.model_slot("gus") == {"provider": "nvidia", "model": "nvidia/custom-gus-model"}
        assert "nvidia/custom-gus-model" in str(form.query_one("#gus-model-value").render())
        assert (selected_provider_name(), resolved_chat_model()) == chat_before
        assert getattr(app, "_models_target", "chat") == "chat"
        await pilot.press("escape")
        await task
