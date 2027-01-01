"""Paneles propios ISyCo: ishyp, Casos/Audit, Hive/isymem, GUS.

Lectura honesta sin revivir nada: ausente/dormido/roto se muestran asi,
las acciones solo se preparan con aprobacion y recibo hash-chain.
"""
import hashlib
import json
import os
import sqlite3
import time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.isyco_panels import (GENESIS, PreparedAction, append_prepared_receipt,
                               read_cases_audit, read_gus, read_hive, read_ishyp,
                               verify_audit_journal, verify_panel_receipts,
                               workspace_digest)


def _ishyp_home(tmp_path, *, queued=True):
    state = tmp_path / ".local" / "state" / "isyco" / "ishyp"
    state.mkdir(parents=True)
    con = sqlite3.connect(state / "ishyp.db")
    con.executescript("""CREATE TABLE prs(key TEXT, repo TEXT, number INT, status TEXT, open INT);
        CREATE TABLE jobs(id INTEGER PRIMARY KEY, repo TEXT, number INT, reasons TEXT,
                          status TEXT, worker TEXT, created REAL, finished REAL, verdict TEXT);
        CREATE TABLE workers(name TEXT, state TEXT, last_seen REAL);""")
    con.execute("INSERT INTO prs VALUES('a','DannyBaanks/ISyCode',159,'closed',0)")
    if queued:
        con.execute("INSERT INTO jobs VALUES(94,'DannyBaanks/ISyCode',159,'audit','queued',NULL,?,NULL,NULL)",
                    (time.time() - 21 * 86400,))
    con.execute("INSERT INTO workers VALUES('w1','left',?)", (time.time() - 16 * 86400,))
    con.commit(); con.close()
    script = tmp_path / "ishyp.py"; script.write_text("# ishyp\n")  # sin +x a proposito
    link = tmp_path / ".local" / "bin" / "ishyp"; link.parent.mkdir(parents=True)
    link.symlink_to(script)
    return tmp_path


def test_ishyp_dormido_cola_caduca_y_sin_mas_x(tmp_path):
    snap = read_ishyp(home=_ishyp_home(tmp_path), env={})
    assert snap.status == "dormido"
    assert "0 PR abiertos" in snap.headline and "1 trabajos activos" in snap.headline
    assert any("SIN permiso de ejecución" in line for line in snap.lines)
    assert snap.rows[0][0] == "#94" and snap.rows[0][1] == "queued"
    assert {a.id for a in snap.actions} == {"ishyp-up", "ishyp-stale-queue"}
    assert all(a.command.startswith("python3 ") for a in snap.actions)


def test_ishyp_ausente_no_se_inventa(tmp_path):
    snap = read_ishyp(home=tmp_path, env={})
    assert snap.status == "ausente" and not snap.rows and not snap.actions


def _journal(path, root_id, *, tamper=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    previous, lines = GENESIS, []
    bodies = [
        {"kind": "decision", "time": time.time(), "workspace": root_id, "action": "git.commit",
         "owner": "gus", "request_digest": "a" * 64, "authority": True, "sentinel": "ALLOW",
         "failed_checks": [], "checks": []},
        {"kind": "receipt", "time": time.time(), "workspace": root_id, "action": "git.commit",
         "owner": "gus", "request_digest": "a" * 64, "receipt_id": "r1",
         "result_digest": "b" * 64, "outcome": "SUCCESS"},
    ]
    for body in bodies:
        body = {**body, "previous": previous}
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256((previous + canonical).encode()).hexdigest()
        lines.append(json.dumps({**body, "digest": digest}, ensure_ascii=False))
        previous = digest
    if tamper:
        lines[0] = lines[0].replace("git.commit", "git.push")
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def test_cases_ausente_y_audit_pass_y_roto(tmp_path):
    workspace = tmp_path / "ws"; workspace.mkdir()
    root = tmp_path / "state"
    snap = read_cases_audit(workspace, root=root)
    assert snap.status == "ausente" and "Sin store de casos" in snap.headline
    assert [a.id for a in snap.actions] == ["cases-create-store"]
    assert not (root / "cases").exists()  # leer no crea el store
    digest = workspace_digest(workspace)
    journal = root / "action-audit" / f"actions-{digest}.jsonl"
    _journal(journal, digest)
    snap = read_cases_audit(workspace, root=root)
    assert snap.status == "disponible" and "auditoría PASS" in snap.headline
    assert any("2 registros" in line for line in snap.lines)
    _journal(journal, digest, tamper=True)
    snap = read_cases_audit(workspace, root=root)
    assert snap.status == "roto" and "JOURNAL_INVALID" in snap.headline
    assert verify_audit_journal(journal, digest)["status"] == "JOURNAL_INVALID"


def test_cases_presente_lee_sin_escribir(tmp_path):
    workspace = tmp_path / "ws"; workspace.mkdir()
    root = tmp_path / "state"; digest = workspace_digest(workspace)
    store = root / "cases" / digest / "cases.sqlite3"; store.parent.mkdir(parents=True)
    con = sqlite3.connect(store)
    con.execute("CREATE TABLE cases(id TEXT, project TEXT, kind TEXT, source TEXT, source_id TEXT, data TEXT)")
    case = {"id": "c1", "kind": "security", "title": "Fuga token=abc123", "severity": "high",
            "source": "audit", "source_id": "1", "evidence": [], "fixes": [], "verdicts": []}
    con.execute("INSERT INTO cases VALUES('c1',?,'security','audit','1',?)", (digest, json.dumps(case)))
    con.commit(); con.close()
    before = store.read_bytes()
    snap = read_cases_audit(workspace, root=root)
    assert snap.status == "disponible" and snap.rows[0][0] == "security"
    assert "abc123" not in snap.rows[0][1]  # sin secretos en pantalla
    assert store.read_bytes() == before


def test_hive_nadie_vivo_holder_roto_verify_ok(tmp_path):
    holder = tmp_path / ".local" / "bin" / "muse-hive-holder"
    holder.parent.mkdir(parents=True); holder.write_text("#!/bin/bash\n")
    state = tmp_path / ".local" / "state" / "muse-hive"; state.mkdir(parents=True)
    (state / "holder.log").write_text("muse-hive-holder: isymem: orden no encontrada\n")
    (state / "inbox.json").write_text("[]")
    def runner(program, args, env, timeout):
        assert "SECRET" not in env  # sin secretos al CLI
        return (0, "[]", "") if args[1] == "who" else (0, "HIVE VERIFY receipts=32 problems=0", "")
    snap = read_hive(home=tmp_path, env={"HOME": str(tmp_path), "SECRET": "x"},
                     runner=runner, which=lambda _c: "/bin/isymem")
    assert snap.status == "roto" and "Nadie vivo" in snap.headline
    assert any("Holder de Muse: ROTO" in line for line in snap.lines)
    assert any("receipts=32 problems=0" in line for line in snap.lines)
    assert [a.id for a in snap.actions] == ["hive-holder-fix"]


def test_hive_vivo_y_dormido_sin_holder(tmp_path):
    def alive(program, args, env, timeout):
        if args[1] == "who":
            return 0, json.dumps([{"nick": "codex-1", "liveness": "alive",
                                   "project": "isyco", "harness": "codex", "token": "no"}]), ""
        return 0, "HIVE VERIFY receipts=1 problems=0", ""
    snap = read_hive(home=tmp_path, env={}, runner=alive, which=lambda _c: "/bin/isymem")
    assert snap.status == "disponible" and snap.rows[0][0] == "codex-1"
    assert "no" not in snap.rows[0]  # campos en lista blanca
    def empty(program, args, env, timeout):
        return (0, "[]", "") if args[1] == "who" else (0, "HIVE VERIFY receipts=0 problems=0", "")
    snap = read_hive(home=tmp_path, env={}, runner=empty, which=lambda _c: "/bin/isymem")
    assert snap.status == "dormido"


def test_gus_sin_destino_sin_rama_sin_seal(tmp_path):
    workspace = tmp_path / "ws"; (workspace / ".git" / "refs" / "heads").mkdir(parents=True)
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/feat/x\n")
    root = tmp_path / "state"; (root / "gus").mkdir(parents=True)
    (root / "gus" / "settings.json").write_text(json.dumps({
        "version": 1, "target": None, "memory_mode": "explicit",
        "read_scope": {"mode": "machine", "folders": []},
        "consent_digest": "d" * 64, "consent_at": "2026-11-27"}))
    snap = read_gus(workspace, root=root)
    assert snap.status == "dormido"
    assert "sin destino ni rama gus/*" in snap.headline
    assert any("Seal: no disponible" in line for line in snap.lines)
    assert {a.id for a in snap.actions} == {"gus-target", "gus-branch"}
    assert "d" * 64 not in " ".join(snap.lines)  # consentimiento sin exponer digest


def test_gus_generacion_sellada_veredicto_literal(tmp_path):
    workspace = tmp_path / "ws"; refs = workspace / ".git" / "refs" / "heads" / "gus"
    refs.mkdir(parents=True); (refs / "fix").write_text("a" * 40)
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/gus/fix\n")
    root = tmp_path / "state"; (root / "gus").mkdir(parents=True)
    (root / "gus" / "settings.json").write_text(json.dumps({
        "version": 1, "target": str(workspace), "memory_mode": "explicit",
        "read_scope": {"mode": "home", "folders": []}, "consent_digest": "x", "consent_at": "t"}))
    gen_dir = root / "gus" / workspace_digest(workspace); gen_dir.mkdir(parents=True)
    (gen_dir / "generations.json").write_text(json.dumps({"entries": [{
        "branch": "gus/fix", "state": "SEALED", "seal": "f" * 64, "created_at": time.time(),
        "gates": [{"name": "T", "status": "PASS"}, {"name": "A", "status": "NOT_RUN"}]}]}))
    snap = read_gus(workspace, root=root)
    assert snap.status == "disponible" and snap.rows[0][1] == "SEALED"
    assert "T=PASS" in snap.rows[0][2] and "A=NOT_RUN" in snap.rows[0][2]


def test_recibo_preparado_hash_chain_y_roto_no_anexa(tmp_path):
    first = append_prepared_receipt(tmp_path, panel="ishyp", action_id="ishyp-up",
                                    command="python3 ishyp.py up")
    second = append_prepared_receipt(tmp_path, panel="gus", action_id="gus-branch",
                                     command="/gus branch x")
    assert first["result"] == "prepared-not-executed" and second["prev_hash"] == first["hash"]
    path = tmp_path / ".isycode-ide" / "panel-actions-receipts.jsonl"
    assert "ishyp.py up" not in path.read_text()  # comando como hash, no en claro
    assert verify_panel_receipts(path) == (True, 2, "")
    path.write_text(path.read_text().replace("ishyp", "hacked"))
    assert verify_panel_receipts(path)[0] is False
    try:
        append_prepared_receipt(tmp_path, panel="ishyp", action_id="x", command="y")
        raise AssertionError("anexo sobre cadena rota")
    except ValueError:
        pass


def test_paneles_gui_offscreen_y_slash(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    from ui.app import AppController
    from ui.main_window import MainWindow
    from ui.shell import SECTION_TITLES, NAVIGATION
    for title in ("ishyp", "Casos/Audit", "Hive/isymem"):
        assert title in SECTION_TITLES
    from ui.shell import PRIMARY_TITLES
    assert PRIMARY_TITLES[0] == "GUS"  # arriba de Conversaciones, no en secciones
    for title in ("ishyp", "Casos/Audit", "Hive/isymem", "GUS"):
        assert title in {row[0] for row in NAVIGATION}
    controller = AppController(tmp_path / "ws")
    win = MainWindow(controller)
    titles = [p.title() for p in win.panel_bar.panels()]
    for title in ("ishyp", "Casos/Audit", "Hive/isymem", "GUS"):
        assert title in titles
    registry = win._refresh_command_registry()
    expected = {"ishyp": "ishyp", "cases": "Casos/Audit", "audit": "Casos/Audit",
                "hive": "Hive/isymem", "isymem": "Hive/isymem", "gus": "Conversaciones"}  # /gus: chat persistente + Tareas
    for slash, title in expected.items():
        spec = registry.get(slash)
        assert spec is not None, slash
        win._dispatch_command(spec, "")
        app.processEvents()
        assert win.panel_bar.current_panel().title() == title, slash
    # Accion preparada: aprobacion explicita deja recibo y no ejecuta nada.
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    panel = win.ishyp_panel
    record = panel.prepare_action(PreparedAction("ishyp-up", "Preparar", "python3 ishyp.py up", "porque"))
    assert record and record["result"] == "prepared-not-executed"
    assert "no ejecutado" in panel.receipt_label.text()
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))
    assert panel.prepare_action(PreparedAction("x", "X", "y", "z")) is None
    win.show(); app.processEvents(); win.close()
