"""Mide qué hechos de la conversación sobreviven en una compactación. Solo imprime números.

Hechos (todos comprobables sin modelo):
  pedidos    cada mensaje de la persona: >=60% de sus palabras propias aparecen
  ultimo     lo último que pidió la persona
  archivos   archivos escritos/editados (ruta o nombre)
  errores    errores sin éxito posterior del mismo comando (su firma)
  commits    hashes de commit y PRs que salieron en resultados
  futuro     identificadores que YA existían antes y que el agente usó en los
             siguientes 60 mensajes después de compactar (lo que de verdad necesitó)
"""
import json, os, re
from pathlib import Path

L = Path(os.environ.get("ISYCOMPACT_LAB", Path.home() / "compactador-lab"))
BIN = os.environ.get("ISYCOMPACT_BIN") or str(Path(__file__).resolve().parents[1] / "zig-out/bin/isycompact")
N = L / "corpus/norm"
STOP = set("""para como esto esta este esas esos pero porque cuando donde todo toda todos todas algo nada solo también
tambien sobre entre desde hasta hacer hace haces tiene tienes tener puede puedes poder quiero quieres aqui ahora luego
that this with from have will would should could your about there their what when which into then than them they been
were does just also only some more most like need want please using make sure after before muy bien pues sino cada otro
otra otros otras estan están estas eres sean fueron siendo jajaja jajajaja""".split())
WORD = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9_./#-]{4,}")
PATH = re.compile(r"(?:~|\.{1,2})?/?[A-Za-z0-9_.@+-]+(?:/[A-Za-z0-9_.@+-]+)+|\b[A-Za-z0-9_-]+\.(?:py|zig|js|ts|tsx|jsx|swift|md|json|toml|yml|yaml|sh|html|css|sql|txt|c|h|cpp|rs|go|kt|lock|svg|png|gguf|gus)\b")
HASH = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")
SYM = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b|\b[a-z]+(?:[A-Z][a-z0-9]+)+\b|(?<!\w)--[a-z][a-z-]{2,}|#\d{1,6}\b|\b\d{4,6}\b")
PIDE = re.compile(r"Sigue trabajando:\s*(.*)", re.S)
SHW = re.compile(r"(?:>>?|\btee(?: -a)?|\bsed -i\S*(?: -e)? (?:'[^']*'|\"[^\"]*\"))\s*[\"']?([~$/A-Za-z0-9_.{}@+-]*[A-Za-z0-9_-]+\.[A-Za-z0-9]{1,6})\b")


def pedido(m):
    """Lo que de verdad escribió la persona, sin avisos del sistema."""
    t = m["content"] if isinstance(m["content"], str) else ""
    if t.startswith("[resumen anterior]") or t.startswith(("<task-notification", "<bash-", "[Request interrupted", "[agy-dash:handoff")):
        return ""
    if t.startswith("[claude-dash"):
        g = PIDE.search(t)
        return g.group(1) if g else ""
    return t


EXT = re.compile(r"\.(?:py|zig|js|mjs|ts|tsx|swift|md|json|jsonl|toml|ya?ml|sh|html|css|sql|txt|c|h|cpp|rs|go|kt|svg|png|log|zon|cfg|service|patch|mb|csv)$")
EDIT = {"write", "edit_file", "write_file", "edit", "multiedit", "notebookedit", "write_to_file", "replace_file_content", "multi_replace_file_content",
        "editar", "create_file", "apply_patch", "str_replace"}


def words(t):
    return {w.lower().strip("./#-_") for w in WORD.findall(t)} - STOP - {""}


def base(p):
    return p.rstrip("/").rsplit("/", 1)[-1]


def idents(t):
    s = set()
    for m in PATH.findall(t):
        b = base(m).strip(".")
        if len(b) >= 4 and re.search(r"[A-Za-z]", b):
            s.add(b)
    s |= {h[:7] for h in HASH.findall(t)}
    s |= set(SYM.findall(t))
    return {x for x in s if len(x) >= 3}


def args_of(m):
    for c in m.get("tool_calls") or []:
        a = c["function"]["arguments"]
        try:
            d = json.loads(a) if isinstance(a, str) else a
        except ValueError:
            d = {"raw": a}
        yield c["function"]["name"], d if isinstance(d, dict) else {"raw": d}, c.get("id")


def flat(v):
    if isinstance(v, dict):
        return "\n".join(flat(x) for x in v.values())
    if isinstance(v, list):
        return "\n".join(flat(x) for x in v)
    return str(v)


def path_arg(d):
    for k in ("file_path", "path", "TargetFile", "AbsolutePath", "Path", "notebook_path", "filePath"):
        if isinstance(d.get(k), str):
            return d[k]
    return ""


def facts(pre, post):
    F = {"pedidos": [], "archivos": {}, "errores": [], "commits": set()}
    calls = {}
    last_err = {}
    for i, m in enumerate(pre):
        if m["role"] == "user":
            t = pedido(m)
            w = words(t)
            if len(w) >= 3 and len(t) < 20000:
                F["pedidos"].append(w)
        elif m["role"] == "assistant":
            for n, d, cid in args_of(m):
                p = path_arg(d)
                key = (n, " ".join(str(d.get("command") or d.get("CommandLine") or p or "").split()[:3]))
                calls[cid] = key
                if n.lower() in EDIT and p:
                    F["archivos"][base(p)] = i
                for x in SHW.findall(str(d.get("command") or d.get("CommandLine") or "")):
                    if not x.startswith("/dev") and EXT.search(x):
                        F["archivos"][base(x)] = i
        elif m["role"] == "tool":
            t = m.get("content") or ""
            k = calls.get(m.get("tool_call_id"))
            if m.get("is_error"):
                last_err[k] = t
            else:
                last_err.pop(k, None)
            F["commits"] |= {x[:7] for x in re.findall(r"^\[[^\]\n]* ([0-9a-f]{7,12})\] ", t, re.M)}
            for x in re.findall(r"/pull/(\d+)", t):
                F["commits"].add("#" + x)
    for k, t in last_err.items():
        sig = words(t[:600])
        if len(sig) >= 3:
            F["errores"].append(sig)
    allpre = "\n".join((m.get("content") or "") + "\n" + "\n".join(flat(d) for _, d, _ in args_of(m)) for m in pre
                       if not (m["role"] == "user" and str(m.get("content")).startswith("[resumen anterior]")))
    ip = idents(allpre)
    need = set()
    for m in post[:60]:
        if m["role"] == "assistant":
            for _, d, _ in args_of(m):
                need |= idents(flat(d)[:4000])
    F["futuro"] = need & ip
    return F


def score(F, comp):
    low = comp.lower()
    wc = words(comp)
    has = lambda x: x.lower() in low
    kept = lambda w, th=.6: len(w & wc) >= th * len(w)
    r = {}
    def put(k, a, b):
        if b:
            r[k] = (a, b)
    put("pedidos", sum(kept(w) for w in F["pedidos"]), len(F["pedidos"]))
    put("ultimo", int(kept(F["pedidos"][-1])) if F["pedidos"] else 0, 1 if F["pedidos"] else 0)
    put("archivos", sum(has(a) for a in F["archivos"]), len(F["archivos"]))
    put("errores", sum(kept(w, .4) for w in F["errores"]), len(F["errores"]))
    put("commits", sum(has(c) or (c[0] == "#" and re.search(r"(?:#|pull/|PR )" + c[1:] + r"\b", comp) is not None) for c in F["commits"]), len(F["commits"]))
    put("futuro", sum(has(a) for a in F["futuro"]), len(F["futuro"]))
    return r


KEYS = ("pedidos", "ultimo", "archivos", "errores", "commits", "futuro")


def ids():
    return sorted(p.name[:-9] for p in N.glob("*.pre.json"))


def load(i):
    return (json.load(open(N / f"{i}.pre.json")), json.load(open(N / f"{i}.post.json")), (N / f"{i}.sum.md").read_text())


_fc = L / "facts.json"


def cached_facts():
    """Los hechos se sacan una vez; los conjuntos van a disco privado."""
    if _fc.is_file():
        raw = json.load(open(_fc))
        return {i: {"pedidos": [set(w) for w in f["pedidos"]], "archivos": f["archivos"], "errores": [set(w) for w in f["errores"]],
                    "commits": set(f["commits"]), "futuro": set(f["futuro"])} for i, f in raw.items()}
    D = {}
    for i in ids():
        pre, post, _ = load(i)
        D[i] = facts(pre, post)
    # Un símbolo que sale en 3+ sesiones distintas es del lenguaje (forEach, --help), no del proyecto.
    ses = {}
    for i, f in D.items():
        for x in f["futuro"]:
            ses.setdefault(x, set()).add(i[:15])
    for f in D.values():
        f["futuro"] = {x for x in f["futuro"] if "." in x or HASH.fullmatch(x) or (len(ses[x]) <= 2 and not x.isdigit() and not x.startswith("--"))}
    json.dump({i: {"pedidos": [sorted(w) for w in f["pedidos"]], "archivos": f["archivos"], "errores": [sorted(w) for w in f["errores"]],
                   "commits": sorted(f["commits"]), "futuro": sorted(f["futuro"])} for i, f in D.items()}, open(_fc, "w"))
    return D


def tabla(nombre, D, get, sel):
    """Promedio por conversación (cada una pesa igual)."""
    acc = {k: [] for k in KEYS}
    toks = []
    for i in sel:
        c = get(i)
        toks.append(len(c) / 4)
        for k, (a, b) in score(D[i], c).items():
            acc[k].append(a / b)
    toks.sort()
    print(f"{nombre:26s} n={len(toks):3d} tok med={int(toks[len(toks)//2]):6d} | " +
          " ".join(f"{k}={100*sum(v)/max(1,len(v)):5.1f}%" for k, v in acc.items()))


if __name__ == "__main__":
    D = cached_facts()
    c = [i for i in D if i.startswith("claude")]
    a = [i for i in D if i.startswith("agy")]
    tot = {k: sum(len(f[k]) for f in D.values()) for k in ("pedidos", "archivos", "errores", "commits", "futuro")}
    print("hechos totales", tot)
    g = lambda i: (N / f"{i}.sum.md").read_text()
    tabla("CompactNVIDIA (Claude)", D, g, c)
    tabla("CompactNVIDIA (AGY)", D, g, a)
