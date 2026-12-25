"""Regenerate ISyCode IDE v1.0.0 README screenshots offscreen: real Qt widgets,
fictitious project/account, no network, no keys, no personal data.
Usage: QT_QPA_PLATFORM=offscreen python docs/screenshots/2026-12-24-ide-v1/capture_ide_v1.py
"""
import os, subprocess, sys, tempfile
from pathlib import Path
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "ide"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
DIFF = "diff --git a/src/carrito.py b/src/carrito.py\n--- a/src/carrito.py\n+++ b/src/carrito.py\n@@ -1,5 +1,7 @@\n def total(items):\n     return sum(item.precio for item in items)\n \n def aplicar_descuento(total, porcentaje):\n+    if not 0 <= porcentaje <= 100:\n+        raise ValueError('porcentaje fuera de rango')\n     return total - total * porcentaje / 100\n"

def main():
    with tempfile.TemporaryDirectory(prefix="isycode-ide-v1-") as tmp:
        home = Path(tmp) / "home"; home.mkdir()
        os.environ["HOME"] = str(home)
        os.environ["ISYCODE_IDE_HOME"] = str(Path(tmp) / "state")
        project = Path(tmp) / "tienda-demo"
        (project / "src").mkdir(parents=True); (project / "tests").mkdir()
        (project / "src" / "carrito.py").write_text("def total(items):\n    return sum(item.precio for item in items)\n\ndef aplicar_descuento(total, porcentaje):\n    return total - total * porcentaje / 100\n")
        (project / "tests" / "test_carrito.py").write_text("from src.carrito import total\n\n\ndef test_vacio():\n    assert total([]) == 0\n")
        (project / "README.md").write_text("# Tienda demo\n\nProyecto de ejemplo para las capturas.\n")
        git = ["git", "-C", str(project), "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid"]
        subprocess.run(git[:3] + ["init", "-q", "-b", "feat/descuento-seguro"], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "tienda demo"], check=True)
        (project / "src" / "carrito.py").write_text("def total(items):\n    return sum(item.precio for item in items)\n\ndef aplicar_descuento(total, porcentaje):\n    if not 0 <= porcentaje <= 100:\n        raise ValueError('porcentaje fuera de rango')\n    return total - total * porcentaje / 100\n")
        (project / "tests" / "test_descuento.py").write_text("import pytest\nfrom src.carrito import aplicar_descuento\n\n\ndef test_porcentaje_fuera_de_rango():\n    with pytest.raises(ValueError):\n        aplicar_descuento(100, 150)\n")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QLabel, QScrollArea
        from PySide6.QtTest import QTest
        from ui.app import AppController
        from ui.main_window import MainWindow
        from ui.theme import apply_theme
        from ui.gh_commit import CommitDialog
        from tests.github_fixture import FakeGh
        app = QApplication([]); apply_theme(app)
        controller = AppController(project)
        controller.add_provider("anthropic", "ollama", "claude-sonnet-4-5", auth="none")
        controller.add_provider("openai", "ollama", "gpt-5.2", auth="none")
        controller.add_provider("deepseek", "ollama", "deepseek-v4.1", auth="none")
        session = controller.conversations.create("Descuento seguro del carrito")
        turn = controller.conversations.begin(session, "¿Hay algún bug en el cálculo del descuento?", "anthropic", "claude-sonnet-4-5", "ollama")
        controller.conversations.append_response(session, turn, "Sí: `aplicar_descuento` aceptaba porcentajes negativos o mayores a 100 y podía dar un total negativo. Ya preparé el límite entre 0 y 100 y su prueba; revisa el diff antes de aprobarlo. Cuando quieras, lo guardamos desde la ventana de commit de Git.")
        controller.conversations.finish(turn, "completed")
        window = MainWindow(controller); window.resize(1672, 941); window.show()
        window._open_file(str(project / "src" / "carrito.py"))
        window.statusBar().addPermanentWidget(QLabel("Vista real · datos de ejemplo"))
        def settle(ms=350):
            QTest.qWait(ms); app.processEvents()
        def save(widget, name):
            settle(); assert widget.grab().save(str(OUT / name)), name; print(name, flush=True)
        window._set_mode("coder")
        window.chat.add_approval_card("visual-files", "Cambios listos para revisar", {"path": "src/carrito.py", "approval_kind": "files"}, DIFF)
        window.panel_bar.set_view("code"); settle(600)
        save(window, "01-ide-v1.png")
        github = window.github_panel
        github.service._run = FakeGh()
        github.service.links.add("Fixture/faro", str(project))
        window.panel_bar.show_title("GitHub"); github.load_catalog()
        for _ in range(250):
            QTest.qWait(20)
            if not github._readers: break
        github.open_repo("Fixture/faro")
        for _ in range(250):
            QTest.qWait(20)
            if not github._readers: break
        save(window, "02-ide-git.png")
        dialog = CommitDialog("Fixture/faro", "~/proyectos/tienda-demo", who="Fixture", waiting=1, model="claude-sonnet-4-5", parent=window)
        dialog.resize(1180, 720); dialog.show()
        dialog.show_changes({"src/carrito.py": " M", "tests/test_descuento.py": "??", "notas.txt": "??"}, {"notas.txt": "sin seguimiento, fuera del commit"}, ["src/carrito.py", "tests/test_descuento.py"])
        dialog.show_review(SimpleNamespace(paths=["src/carrito.py", "tests/test_descuento.py"], diff=DIFF, folder="~/proyectos/tienda-demo", branch="feat/descuento-seguro"), "fix: limita el porcentaje de descuento entre 0 y 100")
        save(dialog, "03-ide-commit.png"); dialog.close()
        window.panel_bar.show_title("Config")
        config = window.config_panel
        for row in range(config.catalog_list.count()):
            item = config.catalog_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == "compatible":
                config.catalog_list.setCurrentItem(item); break
        config.name_input.setText("mi-servidor")
        config.endpoint_input.setText("https://ejemplo.invalid/v1")
        config.model_input.setCurrentText("modelo-ejemplo")
        config._populate_model_browser(["claude-sonnet-4-5", "gpt-5.2", "deepseek-v4.1", "gemini-3-pro"])
        save(window, "04-ide-proveedores.png")
        window.panel_bar.show_title("Ajustes")
        settings = window.settings_panel
        settings.workspace_info.setText("Carpeta activa: ~/proyectos/tienda-demo")
        settings.update_status.setText("ISyCode IDE v1.0.0 · primero comprueba, instala solo si aceptas.")
        settle()
        scroll = settings.findChild(QScrollArea)
        if scroll: scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        save(window, "05-ide-ajustes.png")
        window.close()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
