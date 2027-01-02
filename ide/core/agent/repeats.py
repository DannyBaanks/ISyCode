"""Freno para un modelo que repite la misma acción en una página que no cambia.

Cada acción en el navegador o el iPhone le pide una tarjeta a la persona: un modelo atorado le
pediría la misma aprobación sin fin. Cuenta acciones iguales mientras la última lectura sea la
misma; en cuanto la página cambia, la cuenta vuelve a cero (pasar de página diez veces está bien).
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

WARN, REFUSE, END = 4, 8, 12
_READS = {"isycode_browser_read", "isycode_iphone_elements"}
_GENERATION = re.compile(r"@g\d+|generation: \d+")


class RepeatGuard:
    def __init__(self):
        self._page = ""
        self._seen: Counter = Counter()

    @staticmethod
    def _key(call) -> str:
        if not call.name.startswith(("isycode_browser_", "isycode_iphone_")):
            return ""
        return call.name + _GENERATION.sub("", json.dumps(call.arguments or {}, sort_keys=True, ensure_ascii=False, default=str))

    def before(self, call) -> int:
        """Cuántas veces va esta misma acción, contando la que viene. 0: no se vigila."""
        key = self._key(call)
        if not key:
            return 0
        self._seen[key] += 1
        return self._seen[key]

    def after(self, call, result) -> None:
        if call.name in _READS and result.success:
            page = hashlib.sha256(_GENERATION.sub("", result.stdout or "").encode()).hexdigest()
            if page != self._page:
                self._page = page
                self._seen.clear()


def warning(times: int) -> str:
    return (f"Van {times} veces la misma acción y la página sigue igual. Lee qué cambió y prueba otro camino, "
            "o dile a la persona qué te detiene.")


def refusal(times: int) -> str:
    return (f"Van {times} veces la misma acción sin que la página cambie; ya no se ejecuta ni se pide permiso. "
            "Prueba otro camino o explica a la persona qué te detiene.")
