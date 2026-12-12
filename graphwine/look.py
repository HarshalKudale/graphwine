"""Text-level questions answered in code terms: every hit is tied to the function (and entry points) it lives in."""
import json
import os
import re
import subprocess
from collections import defaultdict

CODE_EXTS = (".java", ".kt", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
CODE_GLOBS = ["*" + e for e in CODE_EXTS]
SRC_GLOBS = CODE_GLOBS + ["*.xml", "*.yml", "*.yaml", "*.properties", "*.sql", "*.json", "*.prisma", "*.graphql", ".env*"]


def roots(g):
    return [r[0] for r in json.loads(g.con.execute("select v from meta where k='roots'").fetchone()[0])]


def rg(g, pat, globs=None, fixed=False, icase=False, word=False):
    cmd = ["rg", "-n", "--no-heading", "--max-columns", "300", "-g", "!.graphwine", "-g", "!target", "-g", "!node_modules", "-g", "!dist",
           "-g", "!*.min.js", "-g", "!*.d.ts", "-g", "!package-lock.json", "-g", "!coverage", "--hidden", "-g", "!.git"]
    for gl in globs or SRC_GLOBS:
        cmd += ["-g", gl]
    if fixed:
        cmd.append("-F")
    if icase:
        cmd.append("-i")
    if word:
        cmd.append("-w")
    cmd += ["-e", pat] + roots(g)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout
    except Exception:
        return []
    hits = []
    for ln in out.splitlines():
        m = re.match(r"(.+?):(\d+):(.*)", ln)
        if m:
            hits.append((os.path.relpath(m.group(1), g.root), int(m.group(2)), m.group(3)))
    return hits


class Locator:
    """file:line -> innermost function, else class."""

    def __init__(self, g):
        self.g = g
        self.fn = defaultdict(list)
        for i, v in g.n.items():
            if v["file"] and v["kind"] != "ext" and v["line"]:
                self.fn[v["file"]].append((v["line"], v["end"] or v["line"], i))
        self.cls = defaultdict(list)
        for i, c in g.c.items():
            if c["file"]:
                self.cls[c["file"]].append((c["line"], c["end"], i))

    def at(self, rel, line):
        best = None
        for a, b, i in self.fn.get(rel, ()):
            if a <= line <= b and (best is None or b - a < best[1] - best[0]):
                best = (a, b, i)
        if best:
            return "fn", best[2]
        cb = None
        for a, b, i in self.cls.get(rel, ()):
            if a <= line <= b and (cb is None or b - a < cb[1] - cb[0]):
                cb = (a, b, i)
        return ("cls", cb[2]) if cb else (None, None)


def call_sites(g, i, k=5):
    """Who calls i (through interface dispatch too), as 'Caller.fn :line'."""
    rel = {i} | {e["dst"] for e in g.out[i] if e["kind"] == "dispatch"} | {e["src"] for e in g.inn[i] if e["kind"] == "dispatch"}
    ss = sorted({(g.n[e["src"]]["short"], e["line"]) for r in rel for e in g.inn[r]
                 if e["kind"] != "dispatch" and g.n[e["src"]]["kind"] != "test"}, key=lambda x: (x[1] or 0))
    if not ss:
        return ""
    return "      ← called by " + ", ".join(f"{n} :{l}" for n, l in ss[:k]) + (f" +{len(ss) - k}" if len(ss) > k else "")


def ent_labels(g, i, k=6):
    es = sorted(g.n[i]["entries"], key=lambda e: (g.ent.get(e, {}).get("kind", "") != "http", g.n[e]["label"]))
    labs = [g.n[e]["label"] for e in es if e != i]
    if not labs:
        return ""
    return "  <- " + ", ".join(labs[:k]) + (f" +{len(labs) - k}" if len(labs) > k else "")


def group(g, hits, all_=False, per=2, max_fns=20, skip=None):
    """Hits grouped by enclosing function, then class, then plain files. Returns lines and counts."""
    loc = Locator(g)
    fns, cls, files = defaultdict(list), defaultdict(list), defaultdict(list)
    for rel, ln, txt in hits:
        if skip and skip(rel, ln, txt):
            continue
        kind, i = loc.at(rel, ln) if rel.endswith(CODE_EXTS) else (None, None)
        (fns if kind == "fn" else cls if kind == "cls" else files)[i if kind else rel].append((ln, txt.strip()))
    lines = []
    order = sorted(fns, key=lambda i: (g.n[i]["kind"] == "test", g.n[i]["file"], g.n[i]["line"]))
    lim = None if all_ else max_fns
    for i in order[:lim]:
        v = g.n[i]
        lines.append(f"  {v['name']} {i}{g.tag(i)}  {g.path(v['file'], v['line'], short=True)}{ent_labels(g, i)}")
        for ln, t in fns[i][: (None if all_ else per)]:
            lines.append(f"      :{ln}  {t[:110]}")
        cs = call_sites(g, i)
        if cs and v["kind"] != "entry":
            lines.append(cs)
        if not all_ and len(fns[i]) > per:
            lines.append(f"      +{len(fns[i]) - per} more lines")
    if lim and len(order) > lim:
        lines.append(f"  +{len(order) - lim} more functions (--all)")
    for c, hs in sorted(cls.items(), key=lambda x: g.c[x[0]]["name"]):
        lines.append(f"  class {g.c[c]['name']} (fields/annotations)  {g.path(g.c[c]['file'], short=True)}")
        for ln, t in hs[: (None if all_ else per)]:
            lines.append(f"      :{ln}  {t[:110]}")
    for f, hs in sorted(files.items()):
        lines.append(f"  {g.path(f, short=True)}")
        for ln, t in hs[: (None if all_ else 3)]:
            lines.append(f"      :{ln}  {t[:110]}")
        if not all_ and len(hs) > 3:
            lines.append(f"      +{len(hs) - 3} more lines")
    eps = set()
    for i in fns:
        eps |= set(g.n[i]["entries"])
    return lines, len(fns), len(cls) + len(files), eps


# ---------------- config ----------------

def yaml_keys(path):
    """Flatten a simple YAML file to dotted keys with line numbers (no dependency)."""
    out, stack = [], []
    try:
        lines = open(path, encoding="utf8", errors="replace").read().splitlines()
    except OSError:
        return out
    for n, raw in enumerate(lines, 1):
        s = raw.split(" #")[0].rstrip()
        if not s.strip() or s.lstrip().startswith(("#", "- ", "---")):
            continue
        m = re.match(r"^(\s*)([\w.\-\[\]]+)\s*:\s*(.*)$", s)
        if not m:
            continue
        ind = len(m.group(1))
        while stack and stack[-1][0] >= ind:
            stack.pop()
        stack.append((ind, m.group(2)))
        out.append((".".join(k for _, k in stack), n, m.group(3).strip()))
    return out


def config_defs(g, key):
    defs = []
    for r in roots(g):
        for dp, dn, fn in os.walk(r):
            dn[:] = [d for d in dn if d not in ("target", ".graphwine", ".git", "node_modules", "build")]
            for f in fn:
                p = os.path.join(dp, f)
                if f.endswith((".yml", ".yaml")):
                    for k, ln, val in yaml_keys(p):
                        if k == key or k.startswith(key + "."):
                            defs.append((os.path.relpath(p, g.root), ln, k, val))
                elif f.endswith(".properties"):
                    for ln, s in enumerate(open(p, encoding="utf8", errors="replace"), 1):
                        m = re.match(r"\s*([\w.\-\[\]]+)\s*[=:]\s*(.*)", s)
                        if m and (m.group(1) == key or m.group(1).startswith(key + ".")):
                            defs.append((os.path.relpath(p, g.root), ln, m.group(1), m.group(2).strip()))
    return defs
