"""isycompact contra la compactación que el IDE ya hacía dentro de un turno.

  comparar_ide.py [binario] [tokens,tokens]

Las dos reciben la misma conversación y el mismo presupuesto, como en un turno
largo. Mide si el resultado cabe, cuánto tarda y qué hechos siguen ahí.
"""
import json
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from medir import BIN, KEYS, cached_facts, flat, load, score

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "ide"))
from core.mincmd import compact_history, estimate_tokens  # noqa: E402


def texto(msgs):
    return "\n".join(flat(m.get("content") or "") + "\n" + "\n".join(
        c["function"]["name"] + " " + str(c["function"]["arguments"]).replace("\\n", "\n").replace('\\"', '"') for c in m.get("tool_calls") or [])
        for m in msgs)


def historial(msgs, tokens):
    resumen = min(12000, tokens * 4 // 5)
    r = subprocess.run([BIN, "historial", "--limite-chars", str(tokens * 4), "--reciente-chars", str(tokens * 3 - resumen),
                        "--max-chars", str(resumen), "--herramienta-chars", "6000", "--texto", "/tmp/c.txt"],
                       input=json.dumps(msgs, ensure_ascii=False).encode(), capture_output=True, check=True)
    return json.loads(r.stdout)


def actual(msgs, tokens):
    return compact_history(msgs, tokens)[0]


def despues(msgs, tokens):
    """Lo de hoy, y el motor solo si aún no cabe."""
    out = actual(msgs, tokens)
    return historial(out, tokens) if estimate_tokens(out) > tokens else out


def una(args):
    i, F, tokens = args
    msgs = load(i)[0]
    if estimate_tokens(msgs) <= tokens:
        return None
    fila = {}
    for nombre, f in (("IDE hoy", actual), ("isycompact", historial), ("IDE y luego isycompact", despues)):
        t = time.perf_counter()
        out = f(msgs, tokens)
        ms = 1000 * (time.perf_counter() - t)
        n = estimate_tokens(out)
        fila[nombre] = (n, n <= tokens, ms, {k: a / b for k, (a, b) in score(F, texto(out)).items()})
    return fila


if __name__ == "__main__":
    D = cached_facts()
    for tokens in map(int, (sys.argv[2] if len(sys.argv) > 2 else "16000,25000").split(",")):
        with ThreadPoolExecutor(2) as ex:
            filas = [x for x in ex.map(una, [(i, F, tokens) for i, F in D.items()]) if x]
        print(f"== presupuesto {tokens} tokens, {len(filas)} conversaciones que no caben enteras")
        for nombre in filas[0]:
            v = [f[nombre] for f in filas]
            hechos = " ".join(f"{k}={100 * statistics.mean([x[3][k] for x in v if k in x[3]]):5.1f}%" for k in KEYS)
            print(f"{nombre:24s} tok med={statistics.median(x[0] for x in v):7.0f} máx={max(x[0] for x in v):6d} "
                  f"caben={100 * sum(x[1] for x in v) / len(v):5.1f}% ms={statistics.median(x[2] for x in v):4.0f} | {hechos}", flush=True)
