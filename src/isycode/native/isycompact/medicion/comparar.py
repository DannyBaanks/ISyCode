"""Compara isycompact con CompactNVIDIA sobre las mismas conversaciones y el mismo tamaño.

  comparar.py [ajuste|prueba|agy|todo]
"""
import hashlib, resource, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from medir import BIN, N, cached_facts, tabla

D = cached_facts()


def grupo(i):
    """Sesiones enteras a un lado u otro, para no afinar y medir con lo mismo."""
    if i.startswith("agy"):
        return "agy"
    return "ajuste" if int(hashlib.sha256(i.rsplit("-", 1)[0].encode()).hexdigest(), 16) % 2 == 0 else "prueba"


def run(i, n, extra=()):
    r = subprocess.run([BIN, "resumen", "--max-chars", str(n), "--texto", "/tmp/c.txt", *extra], stdin=open(N / f"{i}.pre.json"), capture_output=True)
    assert r.returncode == 0, (i, r.stderr[-300:])
    return r.stdout.decode()


def modelo(i):
    return (N / f"{i}.sum.md").read_text()


def todos(f, ids_):
    with ThreadPoolExecutor(3) as ex:
        return dict(zip(ids_, ex.map(f, ids_)))


if __name__ == "__main__":
    que = sys.argv[1] if len(sys.argv) > 1 else "todo"
    for g in ("ajuste", "prueba", "agy"):
        if que not in ("todo", g):
            continue
        ids_ = [i for i in D if grupo(i) == g]
        print("==", g, len(ids_), flush=True)
        tabla("CompactNVIDIA", D, modelo, ids_)
        a = resource.getrusage(resource.RUSAGE_CHILDREN)
        m = todos(lambda i: run(i, max(2000, len(modelo(i)))), ids_)
        b = resource.getrusage(resource.RUSAGE_CHILDREN)
        tabla("isycompact mismo tamaño", D, m.get, ids_)
        m = todos(lambda i: run(i, max(2000, len(modelo(i)) // 2)), ids_)
        tabla("isycompact mitad", D, m.get, ids_)
        print("   CPU por conversación: %.0f ms" % (1000 * (b.ru_utime + b.ru_stime - a.ru_utime - a.ru_stime) / len(ids_)), flush=True)
