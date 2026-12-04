"""Before/after captures for Sello ISyCo phases B–E (run from the repo root).

    PYTHONPATH=src python3 docs/evidence/sello-isyco/phase-b-e/shots.py \
        docs/evidence/sello-isyco/phase-b-e tests/fixtures/sello

"antes" is today's generic card (no identity, raw output); "despues" is the
Sello card: compact, then structured (Space). Output comes from the real
fixtures; nothing is executed.
"""
import asyncio
import sys
from pathlib import Path

from textual.app import App
from textual.containers import VerticalScroll

import isycode.tool_presentation as tp
from isycode.localization import configure_locale
from isycode.tui_widgets import CommandOutputCard

out, fix = Path(sys.argv[1]), Path(sys.argv[2])

ARGV = [  # (name, argv, fixture, exit)
    ("isymem", ["isymem", "isycode"], "isymem/card.txt", 0),
    ("rtk", ["rtk", "gain"], "rtk/gain.txt", 0),
    ("ishyp", ["ishyp", "status"], "ishyp/status.txt", 0),
    ("evo", ["evo.exe", "CoEvoLang/examples/context.evo"], "evo/context.txt", 0),
]
CALLS = [  # (name, tool, arguments, fixture)
    ("mcp", "mcp__isymcp-hub__hub_execute", {"server": "rea", "tool": "re_scan"}, "mcp/local_ok.json"),
    ("hyp-access", "ishyp_request_access", {"kind": "run", "argv": ["git", "fetch", "origin"]}, "ishyp/access_allow.json"),
]


class Shot(App):
    CSS = "Screen { background: #000000; }"

    def compose(self):
        yield VerticalScroll(id="chat")


async def shoot(name, size, title, raw, identification, presentation, views):
    app = Shot()
    async with app.run_test(size=size) as pilot:
        card = CommandOutputCard(title, identification=identification)
        await app.query_one("#chat").mount(card)
        card.mark_started()
        card._duration = 0.04
        card.finish("Completed", output=raw, presentation=presentation)
        card.focus()
        for i, view in enumerate(views):
            if i:
                await pilot.press("space")
            await pilot.pause()
            target = out / f"{name}-{view}-{size[0]}x{size[1]}.svg"
            app.save_screenshot(filename=target.name, path=str(out))
            # Textual's SVG serializer emits whitespace-only lines; keep diffs clean.
            target.write_text("\n".join(line.rstrip() for line in target.read_text().splitlines()) + "\n", encoding="utf-8")


async def main():
    configure_locale("es")
    for size in ((80, 24), (120, 40)):
        for name, argv, fixture, code in ARGV:
            raw = (fix / fixture).read_text(encoding="utf-8")
            ident = tp.identify(argv, None)
            await shoot(f"{name}-antes", size, " ".join(argv), raw, None, None, ["compacta"])
            await shoot(f"{name}-despues", size, " ".join(argv), raw, ident,
                        tp.present(ident, raw, code), ["compacta", "estructurada"])
        for name, tool, arguments, fixture in CALLS:
            raw = (fix / fixture).read_text(encoding="utf-8")
            ident = tp.identify_call(tool, arguments)
            await shoot(f"{name}-antes", size, tool, raw, None, None, ["compacta"])
            await shoot(f"{name}-despues", size, ident.subject, raw, ident,
                        tp.present_call(ident, raw), ["compacta", "estructurada"])

asyncio.run(main())
