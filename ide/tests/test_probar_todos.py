"""Probar todos: dataflow acotado (8 workers, 2 por proveedor) y UI."""
import asyncio
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.provider_service import (PingResult, ProbeTarget,
                                   human_provider_error, probe_many,
                                   redact_error)


def test_human_error_connecttimeout_y_redaccion():
    text = human_provider_error("ConnectTimeout")
    assert "No se pudo conectar a tiempo" in text
    assert "ConnectTimeout" in text and "Reintenta" in text
    secret = "sk-" + "a" * 24
    assert secret not in redact_error(f"falló con {secret} en el header")
    assert "429" in human_provider_error("HTTP 429 rate limit")


def test_probe_many_concurrencia_max_8_y_progreso():
    active = peak = 0
    progress = []

    async def ping(provider, model):
        nonlocal active, peak
        active += 1; peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return PingResult(provider, model, True, 50, reply="pong")
    targets = [ProbeTarget(f"p{i}", "m", group=f"h{i}") for i in range(24)]
    outcomes = asyncio.run(probe_many(
        targets, ping,
        on_progress=lambda d, t, r, o: progress.append((d, t, r))))
    assert peak <= 8 and peak > 1, peak
    assert [o.provider for o in outcomes] == [t.provider for t in targets]
    assert all(o.ok for o in outcomes)
    assert progress[-1][0] == 24 and progress[-1][1] == 24


def test_probe_many_limite_por_proveedor():
    active = {}
    peak = {}

    async def ping(provider, model):
        group = "a" if provider.startswith("a") else "b"
        active[group] = active.get(group, 0) + 1
        peak[group] = max(peak.get(group, 0), active[group])
        await asyncio.sleep(0.04)
        active[group] -= 1
        return PingResult(provider, model, True, 40, reply="pong")
    targets = ([ProbeTarget(f"a{i}", "m", group="a") for i in range(10)]
               + [ProbeTarget(f"b{i}", "m", group="b") for i in range(10)])
    outcomes = asyncio.run(probe_many(targets, ping))
    assert all(o.ok for o in outcomes)
    assert peak["a"] <= 2 and peak["b"] <= 2, peak


def test_probe_many_cancelacion_detiene_encolados_y_en_vuelo():
    started = 0

    async def ping(provider, model):
        nonlocal started
        started += 1
        await asyncio.sleep(5)
        return PingResult(provider, model, True, 1, reply="pong")

    async def scenario():
        cancel = asyncio.Event()
        task = asyncio.create_task(probe_many(
            [ProbeTarget(f"p{i}", "m", group=f"h{i}") for i in range(20)],
            ping, cancel_event=cancel))
        await asyncio.sleep(0.15)
        cancel.set()
        return await asyncio.wait_for(task, 2)
    outcomes = asyncio.run(scenario())
    assert started <= 8, started
    assert all(o.state == "cancelled" for o in outcomes)


def test_probe_many_timeout_y_error_no_tumba_resto():
    async def ping(provider, model):
        if provider == "lento":
            await asyncio.sleep(1)
        if provider == "malo":
            raise RuntimeError("ConnectTimeout")
        return PingResult(provider, model, True, 10, reply="pong")
    targets = [ProbeTarget("lento", "m", group="a"),
               ProbeTarget("malo", "m", group="b"),
               ProbeTarget("bueno", "m", group="c")]
    outcomes = asyncio.run(probe_many(targets, ping, timeout=0.05))
    by = {o.provider: o for o in outcomes}
    assert by["lento"].state == "timeout" and "timeout" in by["lento"].error
    assert by["malo"].state == "error"
    assert "No se pudo conectar a tiempo" in by["malo"].error
    assert by["bueno"].ok


def test_probe_many_429_omite_resto_del_grupo_sin_tormenta():
    calls = []

    async def ping(provider, model):
        calls.append(provider)
        if provider.startswith("a"):
            return PingResult(provider, model, False, 10, error="HTTP 429")
        return PingResult(provider, model, True, 10, reply="pong")
    targets = ([ProbeTarget(f"a{i}", "m", group="a") for i in range(6)]
               + [ProbeTarget("b0", "m", group="b")])
    outcomes = asyncio.run(probe_many(targets, ping, per_provider=1))
    assert calls.count("a0") == 1
    assert not any(c.startswith("a") and c != "a0" for c in calls), calls
    assert [o.state for o in outcomes[:6]] == ["error"] + ["skipped_rate_limit"] * 5
    assert outcomes[-1].ok


def test_panel_proveedores_error_humano_y_probar_todos(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from PySide6.QtWidgets import QApplication, QLineEdit
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.panels.config import ConfigPanel
    from ui.theme import apply_theme
    apply_theme(app)
    controller = AppController(tmp_path)
    for name in ("Kiosapi", "otro", "local"):
        controller.provider_registry.add(
            name, "openai-compatible", "modelo-demo",
            endpoint=f"https://{name.lower()}.example/v1", auth="none")
    panel = ConfigPanel(controller)
    panel.resize(1180, 820); panel.show(); app.processEvents()
    assert panel.probe_all_button.text() == "Probar todos"
    assert panel.probe_models_button.text() == "Probar modelos"
    assert panel.key_input.echoMode() == QLineEdit.EchoMode.Password
    # Error tipo Danny: humano, con reintentar y sin perder selección/datos.
    panel.name_input.setText("Kiosapi")
    panel.model_input.setCurrentText("modelo-demo")
    panel._last_action = "ping"
    panel._show_probe_error("ConnectTimeout")
    assert "No se pudo conectar a tiempo" in panel.connection_status.text()
    assert panel.status_banner.property("state") == "error"
    assert panel.retry_button.isVisible()
    assert panel.name_input.text() == "Kiosapi"
    assert panel.model_input.currentText() == "modelo-demo"
    # Probar todos con ping falso: progreso y resultados sin bloquear UI.
    async def fake_ping(provider, model, store=None):
        await asyncio.sleep(0.02)
        if provider == "otro":
            return PingResult(provider, model, False, 30, error="ConnectTimeout")
        return PingResult(provider, model, True, 25, reply="pong")
    panel.service.ping_model = fake_ping
    panel.probe_all_connections()
    deadline = time.time() + 10
    while panel._probe_worker is not None and time.time() < deadline:
        app.processEvents(); time.sleep(0.01)
    app.processEvents()
    assert panel._probe_worker is None
    assert panel.probe_results.count() == 3
    assert panel.probe_progress.value() == 3
    texts = [panel.probe_results.item(i).text()
             for i in range(panel.probe_results.count())]
    assert any(t.startswith("✓ Kiosapi") for t in texts), texts
    assert any("No se pudo conectar a tiempo" in t for t in texts), texts
    assert panel.probe_all_button.isEnabled()
    panel.close(); app.processEvents()
