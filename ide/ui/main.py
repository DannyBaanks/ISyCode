"""ISyCode desktop entry point.

Usage:
    python -m ui.main [workspace_dir]
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication



def resolve_initial_workspace(explicit: str | Path | None = None) -> Path:
    """Prefer explicit path, then last saved project, then first linked repo, never defaulting to $HOME."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    home = Path.home().resolve()
    blocked = {home, Path("/")}
    try:
        from core.ui_preferences import UiPreferences
        last = UiPreferences().load().get("last_workspace", "").strip()
        if last:
            candidate = Path(last).expanduser().resolve()
            if candidate.is_dir() and candidate not in blocked:
                return candidate
    except Exception:
        pass
    try:
        from core.github_service import RepoLinkStore
        for link in RepoLinkStore().list():
            folder = str(link.get("folder", "")).strip()
            if folder:
                candidate = Path(folder).expanduser().resolve()
                if candidate.is_dir() and candidate not in blocked:
                    return candidate
    except Exception:
        pass
    cwd = Path.cwd().resolve()
    return cwd


def single_instance_name(workspace: Path) -> str:
    """One IDE window per workspace; different projects may coexist."""
    digest = hashlib.sha256(str(workspace).encode()).hexdigest()[:16]
    return f"isycode-ide-{digest}"


def _raise_existing(name: str) -> bool:
    """If an IDE for this workspace already runs, ask it to raise and return True.

    Under heavy load a slow first window invites extra clicks; each extra
    instance then competes for disk and makes every window slower."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(300):
        return False
    socket.write(b"raise")
    socket.flush()
    if socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
        socket.waitForBytesWritten(300)
    socket.disconnectFromServer()
    return True


def use_spanish(app):
    """Qt's own dialogs (Yes, Cancel, Open…) speak the language of the IDE."""
    from PySide6.QtCore import QLibraryInfo, QTranslator
    translator = QTranslator(app)
    if translator.load("qtbase_es", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    return translator


def main(workspace: str | Path | None = None) -> int:
    app = QApplication(sys.argv)
    from isycode_ide import __version__
    app.setApplicationName("ISyCode IDE")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("isycode-ide")
    app.setOrganizationName("ISyCo")
    
    icon_path = Path(__file__).parent / "assets" / "isycode.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    from ui.theme import apply_theme

    apply_theme(app)
    use_spanish(app)

    explicit = workspace or (sys.argv[1] if len(sys.argv) > 1 else None)
    working_dir = resolve_initial_workspace(explicit)
    name = single_instance_name(working_dir)
    if _raise_existing(name):
        return 0
    QLocalServer.removeServer(name)
    server = QLocalServer(app)
    server.listen(name)
    from ui.app import AppController
    from ui.main_window import MainWindow

    window = MainWindow(controller=AppController(working_dir))

    def _on_second_launch() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.close()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    server.newConnection.connect(_on_second_launch)
    window.show()
    code = app.exec()
    if app.property("restart"):
        server.close()
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
