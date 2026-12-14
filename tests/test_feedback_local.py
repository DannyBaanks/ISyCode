import asyncio
import json
from types import SimpleNamespace
import sys

import pytest

from isycode import feedback as f
from isycode.tui import TUIApp
from isycode.tui_theme import RED
from test_daily_tui import configure
from isycode.workspace_authority import WorkspaceAuthority


@pytest.mark.parametrize(
    "text",
    [
        "sk-abc123abcdefghijk",
        "token=123",
        "a@b.com",
        "https://example.com",
        r"C:\Users\demo",
        "\u202eabc",
    ],
)
def test_privacy(text):
    assert not f.safe(text)


def test_no_raw_message():
    assert (
        f.incident("Workspace startup failed (AssertionError) SECRET", True)
        == "Inicio · AssertionError"
    )
    assert (
        f.tool_incident("workspace_write", {"error": "private", "decision": "DENY"})
        == "Herramienta workspace_write · denegada"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choices", [("local",), ("preview", None), ("draft", "local"), ("draft", "publish")]
)
async def test_consent(monkeypatch, tmp_path, choices):
    lane = object()
    saves, posts, drafts = [], [], []
    app = SimpleNamespace(
        _workspace_root=tmp_path,
        _active_lane=lambda: lane,
        _foreground_lane=lambda: lane,
        _workspace_mode=lambda: "flow",
        _feedback_event=(lane, f.now(), "Inicio · AssertionError"),
        _append=lambda *x: None,
    )
    decisions = iter(choices)

    async def screen(dialog):
        assert dialog.dialog_actions()[0].focused
        if "público" in dialog.heading:
            assert f.REPO in dialog.heading
            if "draft" in choices:
                assert "Texto revisado" in dialog.content
        return next(decisions)

    app._await_screen = screen

    async def ai(*args):
        drafts.append(args)
        return "Texto revisado"

    async def post(*args):
        posts.append(args)
        return "https://github.com/" + f.REPO + "/issues/100"

    monkeypatch.setattr(
        f, "WorkspaceAuthority", lambda root: SimpleNamespace(host_flow_enabled=lambda: True)
    )
    monkeypatch.setattr(f, "github_cli", lambda: "gh")
    monkeypatch.setattr(f, "save_memory", lambda *a: saves.append(a) or "ffff")
    monkeypatch.setattr(f, "draft", ai)
    monkeypatch.setattr(f, "publish", post)
    monkeypatch.setenv("ISYCODE_PROVIDER", "openai")
    await f.feedback(app, "")
    assert saves[0][0] == "fail"
    assert bool(drafts) == ("draft" in choices)
    assert bool(posts) == ("publish" in choices)
    if posts:
        await f.feedback(app, "")
        assert len(posts) == 1 and len(saves) == 2


@pytest.mark.asyncio
async def test_github_owner(monkeypatch, tmp_path):
    from isycode.command_runner import CommandRunOwner

    WorkspaceAuthority(tmp_path).set_mode("flow")
    monkeypatch.setattr(f, "github_cli", lambda: sys.executable)
    url = "https://github.com/" + f.REPO + "/issues/123"

    async def run(self, preview, approval):
        assert preview.host_execution
        assert preview.argv[1:7] == (
            "api",
            "--hostname",
            "github.com",
            "--method",
            "POST",
            "repos/" + f.REPO + "/issues",
        )
        assert "body=Texto revisado" in preview.argv
        return SimpleNamespace(
            receipt=object(),
            decision="ALLOW",
            text=json.dumps(
                dict(exit_code=0, timed_out=False, output_truncated=False, output=url + "\n")
            ),
        )

    monkeypatch.setattr(CommandRunOwner, "run", run)
    assert await f.publish(tmp_path, "Titulo", "Texto revisado") == url


def test_tui_feedback(tmp_path, monkeypatch, capsys):
    root = configure(tmp_path, monkeypatch)
    monkeypatch.setattr(f, "github_cli", lambda: sys.executable)
    saved = []

    def local_memory(kind, text):
        saved.append((kind, text))
        return "abcd"

    monkeypatch.setattr(f, "save_memory", local_memory)
    (root / ".isyroot").touch()
    WorkspaceAuthority(root).set_mode("flow")
    monkeypatch.setenv("ISYMEM_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("ISYMEM_STATE_DIR", str(tmp_path / "state-mem"))
    monkeypatch.setenv("ISYMEM_HIVE_AUTOJOIN", "0")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            app._append("Workspace startup failed (AssertionError).", RED, startup=True)
            cmd = app._plugins.route("/feedback")[1]
            task = asyncio.create_task(cmd.handler(app, ""))
            for _ in range(100):
                await pilot.pause(0.08)
                if isinstance(app.screen, f.Review) or task.done():
                    break
            await pilot.pause(0.5)
            assert isinstance(app.screen, f.Review)
            assert app.screen.focused.id == "local"
            assert app.screen.query_one("#preview").region.bottom <= 24
            assert "AssertionError" in saved[0][1]
            await pilot.press("enter")
            await asyncio.wait_for(task, 5)
            assert not isinstance(app.screen, f.Review)
            task = asyncio.create_task(cmd.handler(app, ""))
            await pilot.pause(0.4)
            await pilot.click("#preview")
            await pilot.pause(0.4)
            assert "público" in app.screen.heading
            assert app.screen.focused.id == "local"
            await pilot.press("escape")
            await asyncio.wait_for(task, 5)
            assert len(saved) == 1
            app._feedback_event = None
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "/feedback")
            await pilot.pause(0.6)
            assert isinstance(app.screen, f.Describe)
            assert app.screen.focused is app.screen.query_one("Input")
            app.screen.query_one("Input").value = "El selector se cierra al cambiar de modelo"
            await pilot.press("enter")
            for _ in range(100):
                await pilot.pause(0.08)
                if isinstance(app.screen, f.Review):
                    break
            await pilot.pause(0.4)
            assert isinstance(app.screen, f.Review)
            assert "El selector" in app.screen.content
            assert "Redactar con IA" in app.screen.content
            await pilot.press("escape")
            await pilot.pause(0.4)
            assert len(saved) == 2
            assert "/feedback" not in app._prompt_history

    with capsys.disabled():
        asyncio.run(scenario())


@pytest.mark.asyncio
async def test_denied_does_not_publish(tmp_path, monkeypatch):
    WorkspaceAuthority(tmp_path).set_mode("classic")
    monkeypatch.setattr(f, "github_cli", lambda: pytest.fail("unexpected external command"))
    assert await f.publish(tmp_path, "Titulo", "Texto") is None


@pytest.mark.asyncio
async def test_model_cannot_publish_or_inject_tools(tmp_path, monkeypatch):
    from isycode import chat_transport, providers
    from isycode.action_runtime import ProviderNetworkOwner

    async def answer(provider, messages, **kwargs):
        assert kwargs["tools"] == []
        assert messages == [
            {"role": "system", "content": f.ASK},
            {"role": "user", "content": "Fallo simulado"},
        ]
        return {"text": "Publicar", "tool_calls": [{"name": "publish"}]}

    async def execute(self, provider, material, send):
        return await send(), SimpleNamespace(decision="ALLOW")

    monkeypatch.setattr(ProviderNetworkOwner, "execute", execute)
    monkeypatch.setattr(providers, "load_provider_key", lambda name: "")
    monkeypatch.setattr(chat_transport, "provider_complete", answer)
    assert await f.draft(tmp_path, SimpleNamespace(name="adaption"), "Fallo simulado") is None
