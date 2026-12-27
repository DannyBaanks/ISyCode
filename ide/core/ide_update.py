"""Update this IDE with the terminal's own updater (src/isycode/updater.py).

``isycode update`` updates the checkout the *terminal* runs from. The IDE usually lives in
another one, so the same engine is pointed at the checkout this code was loaded from, and
the dependencies go to the environment that is running it.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

#: Where this IDE runs from: <checkout>/ide/core/ide_update.py
CHECKOUT = Path(__file__).resolve().parents[2]
_TERMINAL_ONLY = ("Tip:", "isycode", "source ", "Comando disponible", "Updating ISyCode")


def _engine(root: Path):
    """The updater module of the checkout itself: the IDE's environment has no isycode package."""
    path = root / "src/isycode/updater.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_isycode_updater", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _updater(root: Path, accept: bool, **options):
    engine = _engine(root)
    if engine is None or not (root / ".git").exists():
        return None

    class IdeUpdater(engine.SelfUpdater):
        def _env(self):
            # Git runs isolated from the person's configuration, and a union commit needs an author.
            return {"GIT_AUTHOR_NAME": "ISyCode IDE", "GIT_AUTHOR_EMAIL": "ide@isycode.invalid",
                    "GIT_COMMITTER_NAME": "ISyCode IDE", "GIT_COMMITTER_EMAIL": "ide@isycode.invalid", **super()._env()}

        def _sync_environment(self, checkout):
            try:
                done = self.command_runner(
                    [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-e", str(checkout / "ide")],
                    cwd=str(checkout), env=os.environ.copy(), text=True, capture_output=True, timeout=900, check=False)
            except (OSError, subprocess.TimeoutExpired):
                done = None
            if done is not None and done.returncode == 0:
                return None
            return engine.UpdateReport("error", ("El código quedó actualizado, pero faltó instalar sus dependencias.",
                                                 "Vuelve a pulsar el botón con conexión a internet."))

        def _launcher_lock(self, checkout, platform=None):
            return None

        def _manage_launcher(self, checkout, report):
            return report  # The IDE's launcher already points at this environment.

    return IdeUpdater(root, confirm=(lambda *_: True) if accept else None, **options)


def update_ide(*, check_only: bool, root: Path = CHECKOUT, **options) -> tuple[str, str]:
    """(status, words for the person). Blocking: call it off the window's thread."""
    updater = _updater(root, accept=not check_only, **options)
    if updater is None:
        if (root / ".git").exists() and not (root / "src/isycode/updater.py").is_file():
            return "blocked", ("Falta src/isycode/updater.py en la instalación del IDE. "
                               "Incluye ese archivo en la copia de Git para poder actualizar.")
        return "blocked", "Esta copia del IDE no viene de una carpeta con Git; se actualiza instalando la versión nueva."
    before = updater._git("rev-parse", "HEAD", check=False).stdout.strip()
    try:
        report = updater.run(check_only=check_only)
    except RuntimeError as exc:
        return "error", str(exc).replace("ejecutar isycode actualizar", "pulsar el botón")
    after = updater._git("rev-parse", "HEAD", check=False).stdout.strip()
    lines = [line for line in report.lines if not line.strip().startswith(_TERMINAL_ONLY)]
    status = "updated" if not check_only and before != after and report.status not in {"error", "blocked"} else report.status
    return status, "\n".join(lines).strip()


__all__ = ["CHECKOUT", "update_ide"]
