"""Shared display rules for project commands and test runs."""

from __future__ import annotations

import json
import re

from core.ide_state import project_state


def verdict(code, output, *, error="", success=True):
    if error:
        if "TIMEOUT" in error:
            return "Tiempo agotado"
        return {"USER_REJECTED": "Rechazado", "CANCELLED": "Cancelado"}.get(error, f"Error · {error}")
    if code in (0, 5) and re.search(
        r"(?im)^\s*(?:=+\s*)?(?:Ran 0 tests?\b|no tests? (?:ran|found)\b|NO TESTS RAN\b|collected 0 items\b)", output
    ):
        return "Sin casos"
    if code != 0 or not success:
        return "Falló"
    if re.search(r"(?m)^(?:FAILED\b|(?:=+ )?\d+ (?:failed|errors?)\b)", output):
        return "Falló"
    # Only claim the pass count of an explicit summary, never infer it from exit 0.
    summary = re.search(r"(?m)^(?:=+ )?([1-9]\d*) passed(?:, [0-9]+ \w+)* in [\d.]+s", output)
    if summary:
        return f"{summary[1]} aprobada" + ("s" if summary[1] != "1" else "")
    if re.search(r"(?m)^Ran [1-9]\d* tests? in [^\n]+\s+OK\s*\Z", output):
        return "Pruebas aprobadas"
    return "Comando terminado · pruebas sin verificar"


def command_receipts(root):
    """Read recent local receipts only. Never follow project-supplied links."""
    try:
        folder = project_state(root) / "commands"
        if folder.is_symlink() or not folder.is_dir():
            return
        files = []
        for path in folder.glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{32}", path.stem):
                continue
            try:
                stat = path.lstat()
                if not path.is_symlink() and path.is_file() and stat.st_size <= 8_000_000:
                    files.append((stat.st_mtime_ns, path))
            except OSError:
                continue
    except (OSError, ValueError):
        return
    for _, path in sorted(files, reverse=True)[:100]:
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict) or data.get("request") != path.stem:
            continue
        status = data.get("status")
        code = data.get("returncode")
        if status == "finished" and type(code) is int:
            output = f"{data.get('stdout', '')}\n{data.get('stderr', '')}"
            status = verdict(code, output, success=not data.get("unsupported"))
        elif isinstance(status, str):
            status = {"running": "Iniciado", "interrupted": "Interrumpido",
                      "invalid_receipt": "Recibo inválido"}.get(status, "Sin verificar")
        else:
            continue
        # Retain a bounded preview in Qt. The complete streams stay in the receipt.
        for field in ("stdout", "stderr"):
            if isinstance(data.get(field), str) and len(data[field]) > 8192:
                data[field] = data[field][:8192] + "… [vista parcial]"
        yield {"time": str(data.get("finished") or data.get("created") or ""),
               "source": "Comando", "status": status, "target": path.stem, "payload": data}
