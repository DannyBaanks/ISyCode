"""Lectura honesta de sistemas propios ISyCo para sus paneles de la IDE.

ishyp, cases/audit, hive/isymem y GUS viven fuera del paquete de la IDE
(la TUI en src/isycode y herramientas en ~/Development), asi que aquí solo
se LEEN sus estados reales: DB en modo ro, journal con cadena verificada,
CLI isymem con argumentos exactos y settings acotados. Nada se revive, nada
se crea: un sistema ausente/dormido/roto se muestra asi, y toda accion que
cambiaria algo queda como accion PREPARADA (comando exacto + recibo
hash-chain de la preparación aprobada), nunca ejecutada desde el panel.
Sin secretos: campos en lista blanca, texto saneado y truncado.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64
_MAX_FILE = 16 * 1024 * 1024
_MAX_RECORD = 16 * 1024
_BIDI = dict.fromkeys(map(ord, "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))
_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]\s*\S+")


def clean(value, limit=220) -> str:
    text = " ".join(str(value or "").translate(_BIDI).split())
    text = _SECRET.sub(r"\1=[redactado]", text)
    return text[:limit]


def age_text(epoch, now=None) -> str:
    try:
        seconds = max(0, int((now or time.time()) - float(epoch)))
    except (TypeError, ValueError):
        return "fecha desconocida"
    if seconds < 3600:
        return f"hace {max(1, seconds // 60)} min"
    if seconds < 86400:
        return f"hace {seconds // 3600} h"
    return f"hace {seconds // 86400} d"


def _mtime_text(path: Path, now=None) -> str:
    try:
        return age_text(path.stat().st_mtime, now)
    except OSError:
        return "sin fecha"


@dataclass(frozen=True)
class PreparedAction:
    """Accion acotada que el panel solo prepara: no se ejecuta aquí."""
    id: str
    label: str
    command: str
    why: str


@dataclass
class Snapshot:
    key: str
    title: str
    status: str  # disponible | presente | dormido | ausente | roto
    headline: str
    lines: tuple = ()
    rows: tuple = ()          # tuplas de celdas ya saneadas
    row_headers: tuple = ()
    actions: tuple = ()       # PreparedAction
    checked_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))


def state_root(env=None) -> Path:
    """Misma raiz que src/isycode/state_index.py (autoridad de rutas)."""
    env = os.environ if env is None else env
    if env.get("ISYCODE_STATE_HOME"):
        return Path(env["ISYCODE_STATE_HOME"]).expanduser()
    if os.name == "nt":
        return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ISyCode"
    base = Path(env.get("XDG_STATE_HOME") or Path.home() / ".local" / "state").expanduser()
    return base / "isycode"


def workspace_digest(workspace) -> str:
    resolved = str(Path(workspace).expanduser().resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:32]


def _bounded_json(path: Path, limit=256 * 1024):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError("archivo no regular o demasiado grande")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- ishyp
def _ishyp_state_dir(home: Path, env) -> Path:
    if env.get("ISHYP_STATE_DIR"):
        return Path(env["ISHYP_STATE_DIR"]).expanduser()
    base = Path(env.get("XDG_STATE_HOME") or home / ".local" / "state").expanduser()
    return base / "isyco" / "ishyp"


def _daemon_pid(state: Path):
    try:
        pid = int((state / "daemon.lock").read_text(encoding="utf-8").strip())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except (OSError, ValueError):
        return None
    return pid if "ishyp" in cmdline else None


def read_ishyp(home=None, env=None, now=None) -> Snapshot:
    home, env = Path(home or Path.home()), os.environ if env is None else env
    state = _ishyp_state_dir(home, env)
    db_path, link = state / "ishyp.db", home / ".local" / "bin" / "ishyp"
    lines, rows, actions = [], [], []
    target = None
    try:
        target = link.resolve(strict=True) if link.is_symlink() or link.exists() else None
    except OSError:
        target = None
    if target is None:
        lines.append("Binario: no encontrado en ~/.local/bin/ishyp.")
    elif os.access(target, os.X_OK):
        lines.append(f"Binario: {target} (ejecutable).")
    else:
        lines.append(f"Binario: {target} SIN permiso de ejecución (+x); hay que lanzarlo con python3.")
    if not db_path.is_file():
        status = "ausente" if target is None else "dormido"
        lines.append(f"DB: no existe {db_path}; ishyp nunca corrió aquí o su estado se movió.")
        return Snapshot("ishyp", "ishyp", status, "Sin estado de ishyp en esta máquina", tuple(lines))
    pid = _daemon_pid(state)
    lines.append(f"Monitor: {'corriendo (pid ' + str(pid) + ')' if pid else 'apagado'}.")
    try:
        con = sqlite3.connect(db_path.absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            open_prs = con.execute("SELECT count(*) FROM prs WHERE open=1").fetchone()[0]
            jobs = con.execute("SELECT id,status,repo,number,worker,created,reasons FROM jobs "
                               "WHERE status IN ('queued','assigned') ORDER BY id").fetchall()
            counts = {r[0]: r[1] for r in con.execute("SELECT status,count(*) FROM jobs GROUP BY status")}
            last_seen = con.execute("SELECT max(last_seen) FROM workers").fetchone()[0]
            recent = con.execute("SELECT id,status,repo,number,verdict,finished FROM jobs "
                                 "WHERE status='done' ORDER BY finished DESC LIMIT 5").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return Snapshot("ishyp", "ishyp", "roto", "La DB de ishyp no se pudo leer (solo lectura)",
                        tuple(lines + [f"Error: {clean(exc, 160)}"]))
    lines.append(f"PRs abiertos en DB: {open_prs} (foto de la última sincronización, no GitHub en vivo).")
    lines.append("Trabajos: " + (" · ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "ninguno"))
    if last_seen:
        lines.append(f"Último worker visto: {age_text(last_seen, now)}.")
    events = state / "events.jsonl"
    if events.is_file():
        lines.append(f"Último evento registrado: {_mtime_text(events, now)}.")
    for job in jobs:
        rows.append((f"#{job['id']}", clean(job["status"], 20),
                     clean(f"{job['repo']}#{job['number']}", 60),
                     clean(job["worker"] or "-", 30), age_text(job["created"], now),
                     clean(job["reasons"], 80)))
    for job in recent:
        rows.append((f"#{job['id']}", "done", clean(f"{job['repo']}#{job['number']}", 60),
                     clean(job["verdict"] or "-", 30), age_text(job["finished"], now), ""))
    script = str(target) if target else "~/Development/ISyCo/tools/ishyp/ishyp.py"
    if not pid:
        actions.append(PreparedAction(
            "ishyp-up", "Preparar arranque del monitor", f"python3 {script} up",
            "Revive el monitor permanente de ishyp (despacho de workers). "
            "No se ejecuta desde el panel: requiere tu aprobación separada."))
    else:
        actions.append(PreparedAction(
            "ishyp-stop", "Preparar parada del monitor", f"python3 {script} stop",
            "Detiene el monitor con SIGTERM. No se ejecuta desde el panel."))
    stale = [j for j in jobs if j["status"] == "queued"]
    if stale and not pid:
        ids = ", ".join(f"#{j['id']}" for j in stale)
        actions.append(PreparedAction(
            "ishyp-stale-queue", f"Preparar revisión de cola caduca ({ids})",
            f"python3 {script} status --recent 5",
            "Hay trabajos queued sin monitor que los despache. Revisar antes de "
            "arrancar: al revivir, ishyp puede despacharlos. El panel no cancela nada."))
    status = "disponible" if pid else "dormido"
    headline = ("Monitor corriendo" if pid else "Monitor apagado") + f" · {open_prs} PR abiertos en DB · {len(jobs)} trabajos activos"
    return Snapshot("ishyp", "ishyp", status, headline, tuple(lines), tuple(rows),
                    ("Trabajo", "Estado", "PR", "Worker/veredicto", "Edad", "Motivo"), tuple(actions))


# ----------------------------------------------------------- cases/audit
def _case_status(case: dict) -> str:
    verdicts = case.get("verdicts") or []
    if verdicts and isinstance(verdicts[-1], dict):
        return clean(verdicts[-1].get("outcome") or "con veredicto", 40)
    fixes = case.get("fixes") or []
    if any(isinstance(f, dict) and f.get("merge_sha") for f in fixes):
        return "merged (revisión en main pendiente si aplica)"
    if any(isinstance(f, dict) and f.get("pr_url") for f in fixes):
        return "pr_linked"
    return "fix_proposed" if fixes else "abierto"


def verify_audit_journal(path: Path, root_id: str, recent_limit=12) -> dict:
    """Verifica la cadena hash del journal de la TUI sin tocarlo.

    Mismo formato que src/isycode/action_audit.py: digest =
    sha256(previous + JSON canonico del cuerpo), segmentos sellados con
    ancla. No revalida el catalogo de acciones (vive en la TUI); si la
    cadena o la identidad del workspace no cuadran, JOURNAL_INVALID.
    """
    sealed = []
    if path.parent.is_dir():
        pattern = re.compile(rf"^{re.escape(path.stem)}\.(\d{{6}})\.jsonl$")
        found = sorted((int(m.group(1)), name) for name in os.listdir(path.parent)
                       if (m := pattern.fullmatch(name)))
        if [i for i, _ in found] != list(range(1, len(found) + 1)):
            return {"status": "JOURNAL_INVALID", "detail": "segmentos sellados faltantes o fuera de orden"}
        sealed = [path.parent / name for _, name in found]
    files = sealed + ([path] if path.exists() or path.is_symlink() else [])
    if not files:
        return {"status": "NOT_VERIFIABLE", "detail": "no hay journal durable para este workspace",
                "records": 0, "decisions": 0, "receipts": 0, "recent": ()}
    previous, decisions, receipts, recent = GENESIS, 0, 0, []
    decided, receipt_ids = {}, set()
    try:
        for index, file in enumerate(files):
            info = file.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_FILE
                    or (os.name == "posix" and info.st_mode & 0o077)):
                raise ValueError("journal no privado o demasiado grande")
            raw = file.read_bytes()
            if raw and not raw.endswith(b"\n"):
                raise ValueError("journal truncado")
            lines = raw[:-1].split(b"\n") if raw else []
            anchor = None
            if index and sealed:
                prev_raw = sealed[index - 1].read_bytes() if index <= len(sealed) else b""
                if prev_raw:
                    anchor = (index, hashlib.sha256(prev_raw).hexdigest(),
                              len(prev_raw[:-1].split(b"\n")) if prev_raw.endswith(b"\n") else -1)
            for number, chunk in enumerate(lines, 1):
                if len(chunk) > _MAX_RECORD:
                    raise ValueError("registro demasiado grande")
                record = json.loads(chunk.decode("utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("registro no es objeto")
                digest = record.get("digest")
                body = {k: v for k, v in record.items() if k != "digest"}
                canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                expected = hashlib.sha256((previous + canonical).encode("utf-8")).hexdigest()
                if (not isinstance(digest, str) or body.get("previous") != previous
                        or not hmac.compare_digest(digest, expected)):
                    raise ValueError(f"cadena rota en {file.name}:{number}")
                kind = body.get("kind")
                if kind == "segment":
                    if (anchor is None or body.get("sealed_index") != anchor[0]
                            or body.get("sealed_sha256") != anchor[1]
                            or body.get("sealed_records") != anchor[2]
                            or body.get("workspace") != root_id):
                        raise ValueError("ancla de segmento inválida")
                    previous = digest
                    continue
                if (kind not in {"decision", "receipt"} or body.get("workspace") != root_id
                        or not isinstance(body.get("action"), str) or len(body["action"]) > 120
                        or not isinstance(body.get("request_digest"), str)
                        or len(body["request_digest"]) != 64):
                    raise ValueError(f"identidad inválida en {file.name}:{number}")
                if kind == "decision":
                    if not isinstance(body.get("authority"), bool) or body.get("sentinel") not in {"ALLOW", "DENY"}:
                        raise ValueError("decisión mal formada")
                    decided.setdefault(body["request_digest"], set()).add(
                        (body["action"], body.get("owner"), body["authority"] and body["sentinel"] == "ALLOW"))
                    decisions += 1
                else:
                    rid = body.get("receipt_id")
                    if (not isinstance(rid, str) or not rid or rid in receipt_ids
                            or (body["action"], body.get("owner"), True)
                            not in decided.get(body["request_digest"], set())):
                        raise ValueError("recibo inválido, repetido o sin decisión")
                    receipt_ids.add(rid)
                    receipts += 1
                recent.append(body)
                previous = digest
    except (OSError, UnicodeError, ValueError) as exc:
        return {"status": "JOURNAL_INVALID", "detail": clean(exc, 180),
                "records": 0, "decisions": 0, "receipts": 0, "recent": ()}
    safe = tuple({k: item.get(k) for k in ("kind", "time", "action", "owner", "sentinel",
                                            "authority", "outcome", "approval")}
                 for item in recent[-recent_limit:])
    return {"status": "PASS", "detail": "cadena hash integra", "records": decisions + receipts,
            "decisions": decisions, "receipts": receipts, "recent": safe}


def read_cases_audit(workspace, root=None, env=None, now=None) -> Snapshot:
    root = Path(root) if root else state_root(env)
    digest = workspace_digest(workspace)
    store = root / "cases" / digest / "cases.sqlite3"
    journal = root / "action-audit" / f"actions-{digest}.jsonl"
    lines, rows, actions = [], [], []
    cases, store_state = [], "ausente"
    if store.is_file():
        try:
            con = sqlite3.connect(store.absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                ready = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cases'").fetchone()
                raw = con.execute("SELECT data FROM cases WHERE project=? ORDER BY rowid DESC LIMIT 100",
                                  (digest,)).fetchall() if ready else []
            finally:
                con.close()
            cases = [json.loads(r[0]) for r in raw]
            if not all(isinstance(c, dict) for c in cases):
                raise ValueError("caso no es objeto")
            store_state = "presente"
        except (sqlite3.Error, ValueError) as exc:
            store_state = "roto"
            lines.append(f"Store de casos: no se pudo leer ({clean(exc, 140)}).")
    if store_state == "ausente":
        lines.append("Store de casos: ausente para este workspace (el código existe en la TUI; "
                     "nunca se creó el store ni un caso aquí).")
        actions.append(PreparedAction(
            "cases-create-store", "Preparar creacion del store de casos",
            "isycode (TUI) -> /cases -> crear el primer caso",
            "Crear el store/casos requiere tu aprobación separada; el panel no crea nada."))
    elif store_state == "presente":
        lines.append(f"Store de casos: presente · {len(cases)} caso(s) en este workspace.")
    for case in cases[:30]:
        rows.append((clean(case.get("kind"), 20), clean(case.get("title"), 90),
                     clean(case.get("severity") or "-", 16), _case_status(case),
                     clean(case.get("source") or "-", 40)))
    audit = verify_audit_journal(journal, digest)
    if audit["status"] == "PASS":
        lines.append(f"Journal de auditoría: PASS · {audit['records']} registros "
                     f"({audit['decisions']} decisiones, {audit['receipts']} recibos), cadena integra.")
    elif audit["status"] == "NOT_VERIFIABLE":
        lines.append("Journal de auditoría: ausente para este workspace (NOT_VERIFIABLE, no es un fallo).")
    else:
        lines.append(f"Journal de auditoría: JOURNAL_INVALID · {audit['detail']}")
    for item in reversed(audit.get("recent") or ()):
        when = age_text(item.get("time"), now) if item.get("time") else "-"
        verdict = item.get("sentinel") or item.get("outcome") or "-"
        rows.append((clean(item.get("kind"), 20), clean(item.get("action"), 90),
                     clean(verdict, 16), when, clean(item.get("owner") or "-", 40)))
    if store_state == "roto" or audit["status"] == "JOURNAL_INVALID":
        status = "roto"
    elif store_state == "ausente" and audit["status"] == "NOT_VERIFIABLE":
        status = "ausente"
    elif cases or audit["status"] == "PASS":
        status = "disponible"
    else:
        status = "presente"
    headline = (f"{len(cases)} casos · auditoría {audit['status']}" if store_state != "ausente"
                else f"Sin store de casos · auditoría {audit['status']}")
    return Snapshot("cases", "Casos/Audit", status, headline, tuple(lines), tuple(rows),
                    ("Tipo", "Título/acción", "Severidad/veredicto", "Estado/edad", "Fuente/owner"),
                    tuple(actions))


# ------------------------------------------------------------ hive/isymem
def _run_isymem(program, args, env, timeout=15):
    """CLI con argumentos exactos, sin shell y sin heredar secretos."""
    child_env = {k: env[k] for k in ("HOME", "PATH", "ISYMEM_DIR", "ISYMEM_STATE_DIR",
                                     "ISYMEM_PROJECT_ROOT", "XDG_STATE_HOME", "XDG_CONFIG_HOME")
                 if k in env}
    done = subprocess.run([program, *args], capture_output=True, text=True,
                          timeout=timeout, env=child_env)
    return done.returncode, (done.stdout or "").strip(), (done.stderr or "").strip()


def read_hive(home=None, env=None, runner=None, which=shutil.which, now=None) -> Snapshot:
    home = Path(home or Path.home())
    raw_env = os.environ if env is None else env
    env = {k: raw_env[k] for k in ("HOME", "PATH", "ISYMEM_DIR", "ISYMEM_STATE_DIR",
                                   "ISYMEM_PROJECT_ROOT", "XDG_STATE_HOME", "XDG_CONFIG_HOME")
           if k in raw_env}  # el CLI nunca hereda secretos del entorno
    runner = runner or _run_isymem
    lines, rows, actions = [], [], []
    program = which("isymem")
    alive, verify_text, broken = [], "", False
    if not program:
        lines.append("isymem: no está en PATH para la IDE.")
        broken = True
    else:
        lines.append(f"isymem: {program}.")
        try:
            rc, out, err = runner(program, ["hive", "who", "--json"], env, 15)
            data = json.loads(out) if rc == 0 and out else None
            if not isinstance(data, list):
                raise ValueError(clean(err or out or "respuesta no valida", 140))
            alive = [row for row in data if isinstance(row, dict)][:64]
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            broken = True
            lines.append(f"hive who: no respondió ({clean(exc, 140)}).")
        try:
            rc, out, err = runner(program, ["hive", "verify"], env, 30)
            verify_text = clean(out or err, 160)
            lines.append(f"hive verify: {verify_text or 'sin salida'} (rc={rc}).")
            if rc != 0:
                broken = True
        except (OSError, subprocess.TimeoutExpired) as exc:
            broken = True
            lines.append(f"hive verify: no respondió ({clean(exc, 140)}).")
    for peer in alive:
        rows.append((clean(peer.get("nick") or peer.get("name"), 40),
                     clean(peer.get("liveness") or peer.get("state") or "alive", 20),
                     clean(peer.get("project") or "-", 40),
                     clean(peer.get("harness") or "-", 30)))
    holder_state = home / ".local" / "state" / "muse-hive"
    holder = home / ".local" / "bin" / "muse-hive-holder"
    holder_broken = False
    if holder.exists():
        log = holder_state / "holder.log"
        tail = ""
        try:
            with log.open("rb") as handle:
                handle.seek(max(0, log.stat().st_size - 8192))
                tail = handle.read().decode("utf-8", "replace")
        except OSError:
            pass
        if "isymem: orden no encontrada" in tail or "isymem: command not found" in tail:
            holder_broken = True
            lines.append("Holder de Muse: ROTO, su PATH no encuentra isymem "
                         "(heartbeat y join fallan en bucle; ver holder.log).")
        for name in ("inbox.json", "who.txt"):
            snap = holder_state / name
            if snap.is_file():
                lines.append(f"Snapshot {name}: {_mtime_text(snap, now)} (stale si el holder no actualiza).")
        if holder_broken:
            actions.append(PreparedAction(
                "hive-holder-fix", "Preparar reparacion del holder de Muse",
                "corregir PATH en muse-hive-holder (incluir ~/.local/bin) y luego: "
                "systemctl --user restart muse-hive-holder",
                "Revive la presencia de Muse en la hive. No se ejecuta desde el "
                "panel: requiere tu aprobación separada."))
    if alive:
        status, headline = "disponible", f"{len(alive)} agente(s) vivo(s) en la hive"
    elif broken or holder_broken:
        status, headline = "roto", "Nadie vivo en la hive" + (" · holder roto" if holder_broken else "")
    else:
        status, headline = "dormido", "Nadie vivo en la hive (store integro)"
    if verify_text:
        headline += f" · {verify_text}"
    return Snapshot("hive", "Hive/isymem", status, headline, tuple(lines), tuple(rows),
                    ("Agente", "Vida", "Proyecto", "Harness"), tuple(actions))


# ------------------------------------------------------------------ GUS
def _gus_branches(workspace: Path) -> tuple[list, str]:
    git = workspace / ".git"
    if git.is_file():  # worktree: gitdir propio, refs en el commondir
        try:
            text = git.read_text(encoding="utf-8").strip()
            gitdir = Path(text.removeprefix("gitdir:").strip())
            if not gitdir.is_absolute():
                gitdir = (workspace / gitdir).resolve()
            common = gitdir / "commondir"
            if common.is_file():
                target = Path(common.read_text(encoding="utf-8").strip())
                git = target if target.is_absolute() else (gitdir / target).resolve()
            else:
                git = gitdir
        except OSError:
            return [], "worktree con .git ilegible: ramas gus/* no leidas"
    if not git.is_dir():
        return [], "sin .git en este workspace"
    branches = []
    refs = git / "refs" / "heads" / "gus"
    if refs.is_dir():
        branches += [f"gus/{p.name}" for p in sorted(refs.iterdir()) if p.is_file()]
    packed = git / "packed-refs"
    if packed.is_file() and packed.stat().st_size <= _MAX_FILE:
        for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            if " refs/heads/gus/" in line:
                name = line.split(" refs/heads/", 1)[1].strip()
                if name not in branches:
                    branches.append(name)
    head = ""
    for candidate in (workspace / ".git", git):
        try:
            if candidate.is_file():
                gitdir = Path(candidate.read_text(encoding="utf-8").strip()
                              .removeprefix("gitdir:").strip())
                if not gitdir.is_absolute():
                    gitdir = (workspace / gitdir).resolve()
                head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
            else:
                head = (candidate / "HEAD").read_text(encoding="utf-8").strip()
            break
        except OSError:
            continue
    current = head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else "HEAD separado"
    return branches, f"rama actual: {clean(current, 80)}"


def read_gus(workspace, root=None, env=None, now=None) -> Snapshot:
    workspace = Path(workspace).expanduser()
    root = Path(root) if root else state_root(env)
    gus_dir = root / "gus"
    lines, rows, actions = [], [], []
    settings, settings_state = {}, "ausente"
    try:
        data = _bounded_json(gus_dir / "settings.json", 64 * 1024)
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("settings no coinciden con la versión esperada")
        settings, settings_state = data, "presente"
    except FileNotFoundError:
        lines.append("Settings de GUS: ausentes (nunca configurado aquí).")
    except (OSError, ValueError) as exc:
        settings_state = "roto"
        lines.append(f"Settings de GUS: no se pudieron leer ({clean(exc, 140)}).")
    target = settings.get("target")
    scope = settings.get("read_scope") if isinstance(settings.get("read_scope"), dict) else {}
    if settings_state == "presente":
        lines.append("Rol: mantenedor declarado (ADR 0011), nunca autoridad por si mismo.")
        lines.append(f"Destino (target): {clean(target, 160) if target else 'sin destino configurado'}.")
        lines.append(f"Alcance de lectura: {clean(scope.get('mode') or '-', 20)} · "
                     f"memoria: {clean(settings.get('memory_mode') or '-', 20)} · "
                     f"consentimiento: {'registrado' if settings.get('consent_digest') else 'sin registrar'}.")
    branches, branch_note = _gus_branches(workspace)
    lines.append(f"Ramas gus/* en este workspace: {', '.join(branches) if branches else 'ninguna'} · {branch_note}.")
    digest = workspace_digest(workspace)
    generations = []
    try:
        data = _bounded_json(gus_dir / digest / "generations.json")
        entries = data.get("entries") if isinstance(data, dict) else None
        generations = [e for e in entries if isinstance(e, dict)][-20:] if isinstance(entries, list) else []
    except FileNotFoundError:
        lines.append("Generaciones: ninguna registrada para este workspace.")
    except (OSError, ValueError) as exc:
        lines.append(f"Generaciones: no se pudieron leer ({clean(exc, 140)}).")
    sealed = [g for g in generations if g.get("state") == "SEALED" and g.get("seal")]
    if sealed:
        lines.append(f"Seal: {len(sealed)} generación(es) sellada(s); último seal "
                     f"{clean(str(sealed[-1]['seal'])[:12], 16)}...")
    else:
        lines.append("Seal: no disponible (sin generación sellada; sellar exige rama gus/* y gates en la TUI).")
    for gen in reversed(generations):
        gates = gen.get("gates") if isinstance(gen.get("gates"), list) else []
        gate_text = " ".join(f"{clean(g.get('name'), 8)}={clean(g.get('status'), 12)}"
                             for g in gates if isinstance(g, dict))
        rows.append((clean(gen.get("branch") or "-", 50), clean(gen.get("state") or "-", 20),
                     clean(gate_text or "-", 90),
                     age_text(gen.get("created_at"), now) if gen.get("created_at") else "-"))
    if not target:
        actions.append(PreparedAction(
            "gus-target", "Preparar configuración de destino GUS",
            "isycode (TUI) -> /gus -> Settings -> destino (checkout ISyCode dedicado)",
            "Crear/elegir destino requiere tu aprobación separada; el panel no escribe settings."))
    if not branches:
        actions.append(PreparedAction(
            "gus-branch", "Preparar rama gus/*",
            "isycode (TUI) -> /gus branch <topic>",
            "Crear la rama requiere tu aprobación separada; el panel no crea ramas."))
    if settings_state == "roto":
        status = "roto"
    elif settings_state == "ausente":
        status = "ausente"
    elif not target and not branches:
        status = "dormido"
    else:
        status = "presente" if not sealed else "disponible"
    headline = ("Mantenedor sin destino ni rama gus/*" if not target and not branches
                else f"Destino {'configurado' if target else 'sin configurar'} · "
                     f"{len(branches)} rama(s) gus/* · {len(generations)} generación(es)")
    return Snapshot("gus", "GUS", status, headline, tuple(lines), tuple(rows),
                    ("Rama", "Estado", "Gates (literal)", "Edad"), tuple(actions))


# ------------------------------------------- recibos de accion preparada
_LOCK = threading.Lock()
_RECEIPT_FIELDS = ("ts", "panel", "action", "result", "command_hash", "command_len")


def panel_receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "panel-actions-receipts.jsonl"


def _receipt_digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def append_prepared_receipt(workspace, *, panel, action_id, command) -> dict:
    """Recibo hash-chain de una preparación aprobada; NO prueba ejecucion."""
    path = panel_receipts_path(workspace)
    raw = str(command or "")
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "panel": clean(panel, 40), "action": clean(action_id, 60),
        "result": "prepared-not-executed",
        "command_hash": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "command_len": len(raw),
    }
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        prev = GENESIS
        if path.is_file():
            ok, _count, detail = verify_panel_receipts(path)
            if not ok:
                raise ValueError(f"cadena de recibos rota, no se anexa: {detail}")
            for line in reversed(path.read_text(encoding="utf-8").splitlines()):
                if line.strip():
                    prev = str(json.loads(line).get("hash") or GENESIS)
                    break
        record["prev_hash"] = prev
        record["hash"] = _receipt_digest(record)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify_panel_receipts(path) -> tuple[bool, int, str]:
    path = Path(path)
    if not path.exists():
        return True, 0, ""
    prev, count = GENESIS, 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return False, count, f"línea {number}: JSON inválido"
        if not isinstance(record, dict) or record.get("prev_hash") != prev:
            return False, count, f"línea {number}: prev_hash no encadena"
        body = {k: record[k] for k in _RECEIPT_FIELDS if k in record}
        body["prev_hash"] = record.get("prev_hash", "")
        if _receipt_digest(body) != record.get("hash"):
            return False, count, f"línea {number}: hash no coincide"
        prev, count = record["hash"], count + 1
    return True, count, ""
