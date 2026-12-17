"""Command dispatcher for the ISyCode TUI and semantic CLI browser."""
from __future__ import annotations

import os
import re
import sys


USAGE = """ISyCode · terminal workspace agent

Usage:
  isycode                 Start the chat TUI in the current directory
                           (Windows profiles containing private state use ISyCode-Trabajo)
  isycode tui              Start the chat TUI
  isycode --mode MODE      Start in classic, flow, or security mode
  isycode --prompt "TEXT"  Start the chat TUI and submit an initial prompt (alias: -i)
  isycode cli              Browse actions by semantic category
  isycode setup [SECTION]  Guided setup wizard (provider, workspace, MCP, Gateway, Telegram)
  isycode setup --status   Show local integration status without making network calls
  isycode ishyp encender   Launch the model selector and run ISHYP PR workers in the background
  isycode ishyp apagar     Stop background ISHYP PR workers (aliases: off, stop; status)
  isycode telegram --help  Configure or run the opt-in personal Telegram frontend
  isycode doctor [--json]  Inspect local dependencies/configuration; no network calls
  isycode sessions ...      List/show/search/rename/delete local conversations; add --json
  isycode models [--json]   Show local provider/model metadata; no network calls
  isycode stats [--json]    Aggregate locally recorded session usage
  isycode dirs [--json]     Show config/state locations and precedence, never values
  isycode completion SHELL  Print bash, zsh or fish completion
  isycode update           Update this ISyCode installation (alias: actualizar)
  isycode update --check   Check for updates without installing or advancing
  isycode update --yes     Pre-approve the stash/merge confirmation
  isycode actualizar       Actualizar el checkout limpio o preparar una instalación
  isycode actualizar --check  Consultar actualizaciones sin instalar ni avanzar la rama
  isycode actualizar --yes    Aceptar de antemano el stash/merge que normalmente se pregunta
  isycode -p "PROMPT"      Answer once and exit (stdin if PROMPT is omitted or -);
                           stdin accepts up to 262144 characters, including newlines.
                           Add --json for machine-readable output, --provider/--model,
                           and --mode flow to allow full Flow edits/commands/isymem
                           without interactive prompts (classic/security stay read-only).
  isycode --help           Show this help
  isycode --version        Show the installed version

The CLI browser groups actions by purpose. It does not run arbitrary shell commands.
"""


def _ask(question: str, details: tuple[str, ...]) -> bool:
    for line in details:
        print(f"  {line}")
    return input(f"{question} [s/N] ").strip().casefold() in {"s", "si", "sí", "y", "yes"}


def _print_update_report(report) -> None:
    is_tty = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    for line in report.lines:
        if not is_tty or not line:
            print(line)
            continue

        styled = line
        if line.startswith("Updating ISyCode") or line.startswith("Comprobando actualizaciones"):
            styled = f"\033[1;36m{line}\033[0m"
        elif line.startswith("→ "):
            styled = f"\033[1;36m→\033[0m \033[1;37m{line[2:]}\033[0m"
        elif line.startswith("  ✓ "):
            styled = f"  \033[1;32m✓\033[0m {line[4:]}"
        elif line.startswith("✓ "):
            styled = f"\033[1;32m{line}\033[0m"
        elif line.startswith("⚠️"):
            styled = f"\033[1;33m{line}\033[0m"
        elif line.startswith("Conflicto:") or "falló" in line.casefold() or "error" in line.casefold():
            styled = f"\033[1;31m{line}\033[0m"
        elif line.endswith(":") and not line.startswith(" "):
            styled = f"\033[1;36m{line}\033[0m"
        elif line.startswith("Tip:"):
            body = line[4:].strip()
            if ":" in body:
                desc, cmd = body.split(":", 1)
                styled = f"\033[1;33mTip:\033[0m {desc.strip()}:\n  \033[1;37m{cmd.strip()}\033[0m"
            else:
                styled = f"\033[1;33mTip:\033[0m {body}"
        elif line.strip().startswith("• "):
            parts = line.split("• ", 1)
            tokens = parts[1].split(" ", 1)
            if len(tokens) == 2 and re.match(r"^[0-9a-f]{7,12}$", tokens[0]):
                styled = f"{parts[0]}\033[36m•\033[0m \033[1;33m{tokens[0]}\033[0m {tokens[1]}"
            else:
                styled = f"{parts[0]}\033[36m•\033[0m {parts[1]}"
        elif "|" in line and ("+" in line or "-" in line):
            parts = line.split("|", 1)
            file_part = parts[0]
            stat_part = parts[1]
            stat_colored = stat_part.replace("+", "\033[32m+\033[0m").replace("-", "\033[31m-\033[0m")
            styled = f"\033[2m{file_part}|\033[0m{stat_colored}"

        print(styled)


def _home_workspace():
    """Choose a separate root only when starting in a blocked Windows profile."""
    import stat
    from pathlib import Path

    from isycode.workspace_setup import state_root

    home = Path.home().resolve(strict=True)
    if Path.cwd().resolve(strict=True) != home:
        return None
    private = state_root().resolve()
    if not private.is_relative_to(home):
        return None

    project = home / "ISyCode-Trabajo"
    marker = project / ".isyroot"
    if project.is_relative_to(private) or private.is_relative_to(project):
        raise ValueError("The default project overlaps private storage.")
    try:
        project.mkdir()
    except FileExistsError:
        # Never add a marker to a pre-existing folder or follow a junction.
        info = project.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Expected a regular project directory.")
    else:
        marker.touch(exist_ok=False)

    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Expected a regular empty .isyroot.")
    return project


def _run_tui(app) -> int:
    """Run the Textual app with the opt-in isymem hive presence around it.

    Presence defaults to showing notifications and never injects a model turn.
    Disable this integration with ISYMEM_HIVE_AUTOJOIN=0.
    """
    presence = None
    try:
        from isycode.isymem_hive import attach as attach_hive

        workspace = getattr(app, "_workspace_root", None)
        presence = attach_hive(app, cwd=str(workspace) if workspace is not None else None)
        app._isymem_hive = presence
    except Exception:  # the hive is optional: never trade the TUI for it
        presence = None
    try:
        app.run()
    finally:
        if presence is not None:
            presence.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    # CLI text and JSON have the same UTF-8 wire format on every platform.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        configure = getattr(stream, 'reconfigure', None)
        if configure is not None:
            try:
                configure(encoding='utf-8')
            except (OSError, ValueError):
                pass  # Embedded/test streams may already have consumed input.
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "setup":
        from isycode.setup_wizard import main as setup_main

        return setup_main(arguments[1:])
    if arguments and arguments[0] == "ishyp":
        from isycode.ishyp_cli import main as ishyp_cli_main

        return ishyp_cli_main(arguments[1:])
    if arguments and arguments[0] == "telegram":
        from isycode.telegram.cli import main as telegram_main

        return telegram_main(arguments[1:])
    if arguments and arguments[0] in {"update", "actualizar"}:
        from isycode.updater import SelfUpdater

        if arguments[1:] not in ([], ["--check"], ["--yes"]):
            print("Uso: isycode update|actualizar [--check | --yes]", file=sys.stderr)
            return 2
        if arguments[1:] == ["--yes"]:
            confirm = lambda question, details: True  # noqa: E731
        elif sys.stdin.isatty():
            confirm = _ask
        else:
            confirm = None  # no one to ask: never stash or merge on their behalf
        report = SelfUpdater(confirm=confirm).run(check_only=arguments[1:] == ["--check"])
        _print_update_report(report)
        return 1 if report.status in {"blocked", "dirty", "error", "updated-conflicts"} else 0
    if not arguments or arguments == ["tui"]:
        from isycode.tui import TUIApp

        if not arguments and sys.platform == "win32":
            original = os.getcwd()
            try:
                project = _home_workspace()
                if project is not None:
                    os.chdir(project)
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Cannot open ISyCode-Trabajo ({exc}). "
                      "Start ISyCode from a separate project directory.", file=sys.stderr)
                return 1
            if project is not None:
                try:
                    print(f"ISyCode workspace: {project}", file=sys.stderr)
                    return _run_tui(TUIApp())
                finally:
                    os.chdir(original)
        return _run_tui(TUIApp())
    tui_args = arguments[1:] if arguments[:1] == ["tui"] else arguments
    if tui_args and not arguments[0].startswith("-") or tui_args != arguments or any(
            a in {"--prompt", "-i", "--mode"} or a.startswith(("--prompt=", "--mode="))
            for a in tui_args[:1]):
        parsed_prompt: str | None = None
        parsed_mode: str | None = None
        idx = 0
        valid_tui = bool(tui_args)
        while idx < len(tui_args) and valid_tui:
            arg = tui_args[idx]
            if arg in {"--prompt", "-i"}:
                if idx + 1 >= len(tui_args):
                    valid_tui = False
                    break
                parsed_prompt = tui_args[idx + 1]
                idx += 2
            elif arg.startswith("--prompt="):
                parsed_prompt = arg.split("=", 1)[1]
                idx += 1
            elif arg == "--mode":
                if idx + 1 >= len(tui_args):
                    valid_tui = False
                    break
                parsed_mode = tui_args[idx + 1].strip().casefold()
                idx += 2
            elif arg.startswith("--mode="):
                parsed_mode = arg.split("=", 1)[1].strip().casefold()
                idx += 1
            else:
                valid_tui = False
                break
        if valid_tui and (parsed_mode is None or parsed_mode in {"classic", "flow", "security"}):
            from isycode.tui import TUIApp

            kwargs: dict[str, object] = {
                "initial_prompt": parsed_prompt or "",
                "auto_submit_prompt": parsed_prompt is not None,
            }
            if parsed_mode is not None:
                kwargs["initial_mode"] = parsed_mode
            return _run_tui(TUIApp(**kwargs))
    if arguments == ["cli"]:
        from isycode.cli import main as cli_main

        cli_main(["cli"])
        return 0
    if arguments in (["doctor"], ["doctor", "--json"]):
        from pathlib import Path
        from isycode.diagnostics import collect_diagnostics, format_diagnostics
        from isycode.config import discover_workspace_identity

        root = discover_workspace_identity(Path.cwd()).workspace_root
        print(format_diagnostics(collect_diagnostics(root)))
        return 0
    if arguments and arguments[0] in {"sessions", "models", "stats", "dirs", "completion"}:
        from isycode.inspection_cli import main as inspection_main

        return inspection_main(arguments)
    if arguments and any(
        a in {"-p", "--print"}
        for i, a in enumerate(arguments)
        if i == 0 or arguments[i - 1] not in {"--prompt", "-i", "--mode", "--provider", "--model"}
    ):
        from isycode.headless import main as headless_main

        return headless_main(arguments)
    if arguments in (["--help"], ["-h"], ["help"]):
        print(USAGE, end="")
        return 0
    if arguments == ["--version"]:
        from importlib.metadata import PackageNotFoundError, version

        try:
            current = version("isycode")
        except PackageNotFoundError:
            current = "1.0.0rc1 (source checkout)"
        print(f"ISyCode {current}")
        return 0
    print(f"Unknown command: {' '.join(arguments)}\n\n{USAGE}", file=sys.stderr, end="")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
