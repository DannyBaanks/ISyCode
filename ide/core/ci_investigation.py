"""Bucle CI: historial de regresiones -> diagnóstico -> propuesta con aprobación.

Determinista sin modelo: primer paso que falla, desde cuándo viene la racha
roja y qué cambió. La corrección propuesta nunca se aplica sin aprobación
explícita de Danny; aprobación negada = nada se toca.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Diagnosis:
    repo: str
    failing: list = field(default_factory=list)      # nombres de checks rojos
    first_failing_step: str = ""
    red_streak: int = 0                              # corridas rojas seguidas
    last_green: str = ""                             # sha/fecha del último verde
    context: str = ""                                # recall de ISyMem, si hubo

    def summary(self) -> str:
        lines = [f"CI de {self.repo}: {', '.join(self.failing) or 'sin checks rojos'}"]
        if self.first_failing_step:
            lines.append(f"Primer paso que falla: {self.first_failing_step}")
        if self.red_streak:
            lines.append(f"Racha roja: {self.red_streak} corrida(s) seguidas")
        if self.last_green:
            lines.append(f"Último verde conocido: {self.last_green}")
        if self.context:
            lines.append(f"Contexto ISyMem: {self.context}")
        return "\n".join(lines)


def diagnose(repo: str, runs: list[dict], context: str = "") -> Diagnosis:
    """runs: más reciente primero; cada uno {conclusion, head_sha, jobs:[{name, conclusion, steps:[{name, conclusion}]}]}"""
    diag = Diagnosis(repo=repo, context=context)
    for run in runs:
        if run.get("conclusion") == "success":
            diag.last_green = str(run.get("head_sha") or run.get("created_at") or "")
            break
        if run.get("conclusion") in ("failure", "timed_out"):
            diag.red_streak += 1
    if runs:
        for job in runs[0].get("jobs", []):
            if job.get("conclusion") in ("failure", "timed_out"):
                diag.failing.append(job.get("name", "job"))
                if not diag.first_failing_step:
                    step = next((s for s in job.get("steps", [])
                                 if s.get("conclusion") in ("failure", "timed_out")), None)
                    if step:
                        diag.first_failing_step = f"{job.get('name','job')} / {step.get('name','paso')}"
    return diag


@dataclass
class Proposal:
    diagnosis: Diagnosis
    fix: str = ""            # descripción/diff propuesto, vacío sin modelo
    approved: bool = False

    def apply(self, applier) -> bool:
        """Solo aplica con aprobación explícita; si no, no toca nada."""
        if not self.approved or not self.fix:
            return False
        applier(self.fix)
        return True


def investigation_prompt(diag: Diagnosis, log: str = "") -> str:
    return (
        f"Investiga el CI rojo de {diag.repo} como sistema de primera clase.\n\n"
        f"{diag.summary()}\n\n"
        "1. Recupera el historial de regresiones con gh (corridas anteriores, primer paso que falla, desde cuándo).\n"
        "2. Consulta ISyMem (isymem recall) por contexto previo de este repo y este fallo.\n"
        "3. Busca código con zgrep, no con grep; si hay captura, mírala con FlowSight.\n"
        "4. Prepara la corrección en una copia aparte y preséntamela con el diagnóstico.\n"
        "5. Nada de push, PR ni merge sin mi aprobación explícita en la interfaz. "
        "Credenciales siempre negadas. No te saltes ni desactives pruebas."
        + (f"\n\nFinal del registro:\n{log[-8000:]}" if log else ""))
