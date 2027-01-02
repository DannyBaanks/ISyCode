"""Los ms de la prueba de modelo viven en Conexiones, no en el header."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
from core.provider_service import ModelPingStore, PingResult
from ui.app import AppController
from ui.main_window import MainWindow

def test_ms_no_en_header_si_en_conexiones(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    app = QApplication.instance() or QApplication([])
    ModelPingStore().record(PingResult("nvidia", "model-a", True, 1702, reply="pong"))
    win = MainWindow(controller=AppController(str(tmp_path)))
    win.resize(1366, 768)
    win.show()
    app.processEvents()
    win.provider_combo.blockSignals(True)
    win.provider_combo.clear(); win.provider_combo.addItem("nvidia", "nvidia"); win.provider_combo.setCurrentIndex(0)
    win.provider_combo.blockSignals(False)
    win._on_models_discovered("nvidia", ["model-a"])
    win.model_combo.setCurrentText("model-a")
    win._refresh_ping_badge()
    win.resize(1400, 800); app.processEvents()
    assert win.model_ping_badge_action.isVisible() is False
    assert win.model_ping_badge.isVisible() is False
    # Conexiones: el navegador de modelos muestra los ms guardados
    panel = win.config_panel
    panel.name_input.setText("nvidia")
    panel._populate_model_browser(["model-a"])
    labels = [panel.model_browser.item(i).text() for i in range(panel.model_browser.count())]
    assert any("1702 ms" in label for label in labels), labels
    win.close()
