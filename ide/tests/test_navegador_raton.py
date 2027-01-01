"""El mouse encima de una página no puede cerrar el IDE.

Un filtro de eventos de Python puesto en toda la aplicación también recibe los eventos de los
objetos internos de QtWebEngine. PySide truena al envolverlos y se lleva el proceso completo. La
prueba usa la ventana real y el motor real, en un proceso aparte para que un cierre no tape lo demás.
"""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWebEngineWidgets")

IDE = Path(__file__).resolve().parents[1]
SCRIPT = textwrap.dedent('''
    import sys
    from pathlib import Path
    from PySide6.QtCore import QEventLoop, QPoint, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget
    from ui.app import AppController
    from ui.main_window import MainWindow
    from ui.theme import apply_theme

    def pump(seconds):
        loop = QEventLoop(); QTimer.singleShot(int(seconds * 1000), loop.quit); loop.exec()

    app = QApplication([])
    apply_theme(app)
    window = MainWindow(AppController(Path(sys.argv[1])))
    window.resize(1200, 760)
    window.show()
    panel = window.navegador_panel
    window.panel_bar.show_title("Navegador")
    pump(.5)
    tab = next(iter(panel._tabs.values()))
    tab["view"].setHtml("<h1>hola</h1><a href='#x'>un enlace</a><button>uno</button>")
    pump(1.5)
    view = tab["view"]
    targets = [view, *view.findChildren(QWidget)]
    for step in range(25):
        for target in targets:
            QTest.mouseMove(target, QPoint(20 + step * 15, 20 + step * 8))
        pump(.03)
    print("VIVO", flush=True)
    import os; os._exit(0)
''')


def test_moving_the_mouse_over_a_page_keeps_the_ide_alive(tmp_path):
    folder = tmp_path / "proyecto"
    folder.mkdir()
    env = {**os.environ, "HOME": str(tmp_path), "ISYCODE_IDE_HOME": str(tmp_path / "ide"), "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": str(IDE), "QTWEBENGINE_DISABLE_SANDBOX": "1", "LIBGL_ALWAYS_SOFTWARE": "1",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
    run = subprocess.run([sys.executable, "-c", SCRIPT, str(folder)], env=env, cwd=IDE, capture_output=True,
                         text=True, timeout=90)
    assert "VIVO" in run.stdout, f"el IDE se cerró (código {run.returncode}): {run.stderr[-600:]}"


def test_no_python_filter_watches_the_whole_application(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from ui.app import AppController
    from ui.main_window import MainWindow
    from ui.theme import apply_theme
    seen = []
    monkeypatch.setattr(QApplication, "installEventFilter", lambda self, f: seen.append(type(f).__name__), raising=False)
    apply_theme(QApplication.instance())
    window = MainWindow(AppController(tmp_path))
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(30)
    assert seen == []
