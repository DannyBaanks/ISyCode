"""Configuracion de pytest para IsyVM tests."""
from __future__ import annotations

import sys
from pathlib import Path

# Hacer importable el paquete bridge desde tests
_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

import pytest


@pytest.fixture(autouse=True)
def private_ide_state(tmp_path, monkeypatch):
    """No test may read or modify the user's IDE state or OS keyring."""
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "ide-state"))
    import keyring
    values = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: values.get((service, name)))
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: values.__setitem__((service, name), value))
    def remove(service, name):
        if (service, name) not in values:
            raise keyring.errors.PasswordDeleteError("absent fixture credential")
        values.pop((service, name))
    monkeypatch.setattr(keyring, "delete_password", remove)


@pytest.fixture(autouse=True, scope="module")
def no_windows_left_for_the_next_file():
    """Whole windows left open are restyled by every later test: 200 of them turned 7 minutes into 2 hours."""
    yield
    if "PySide6.QtWidgets" not in sys.modules or "ui.main_window" not in sys.modules:
        return
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    app = QApplication.instance()
    for window in [widget for widget in (app.topLevelWidgets() if app else []) if isinstance(widget, MainWindow)]:
        try:
            window.close()
            window.deleteLater()
        except RuntimeError:  # already destroyed on the C++ side
            continue
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def pytest_sessionfinish(session, exitstatus):
    """Tear Qt down while the QApplication is still alive.

    Tests leave top-level widgets behind. At interpreter exit
    PySide::destroyQCoreApplication walks every wrapper still registered and
    deletes it; one already freed by its C++ parent crashes the run (exit 139)
    after every test passed. Stop detached workers, close and delete the
    leftovers, and flush the deferred deletes before Python finalizes.
    """
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
    except ImportError:
        return
    app = QApplication.instance()
    if app is None:
        return
    try:
        from ui.panels.config import drain_inspections
        drain_inspections()
    except ImportError:
        pass
    for widget in list(QApplication.topLevelWidgets()):
        try:
            widget.close()
            widget.deleteLater()
        except RuntimeError:  # already destroyed on the C++ side
            continue
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    import gc
    gc.collect()
