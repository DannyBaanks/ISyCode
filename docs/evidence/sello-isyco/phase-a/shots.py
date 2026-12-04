import asyncio, subprocess, sys
from pathlib import Path
from textual.app import App
from textual.containers import VerticalScroll
from isycode.tui_widgets import CommandOutputCard
from isycode.localization import configure_locale

out = Path(sys.argv[1]); fix = Path(sys.argv[2])
argv = ["ziggrep", "-n", "-C1", "foo", "a.txt", "sub", "hostile.txt"]
r = subprocess.run(argv, cwd=fix, capture_output=True, text=True)
raw = r.stdout + r.stderr

class Shot(App):
    CSS = "Screen { background: #000000; }"
    def compose(self):
        yield VerticalScroll(id="chat")

async def shoot(name, size, with_identity, views):
    app = Shot()
    async with app.run_test(size=size) as pilot:
        chat = app.query_one("#chat")
        kw = dict(argv=tuple(argv), program="/home/danny/.local/bin/ziggrep") if with_identity else {}
        card = CommandOutputCard(" ".join(argv), **kw)
        await chat.mount(card)
        card.mark_started()
        card.append_output(raw)
        pres = card.present(raw, r.returncode) if with_identity else None
        card._duration = 0.04
        card.finish(f"exit code {r.returncode}", output=raw, presentation=pres)
        card.focus()
        for i, view in enumerate(views):
            if i:
                await pilot.press("space")
            await pilot.pause()
            app.save_screenshot(filename=f"{name}-{view}-{size[0]}x{size[1]}.svg", path=str(out))

async def main():
    configure_locale("es")
    for size in ((80, 24), (120, 40)):
        await shoot("antes", size, False, ["compacta", "expandida"])
        await shoot("despues", size, True, ["compacta", "estructurada", "cruda"])
asyncio.run(main())
