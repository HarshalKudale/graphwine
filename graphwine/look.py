"""Text-level questions answered in code terms: every hit is tied to the function (and entry points) it lives in."""
import json
import os
import re
import subprocess
from collections import defaultdict

CODE_EXTS = (".java", ".kt", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
CODE_GLOBS = ["*" + e for e in CODE_EXTS]
SRC_GLOBS = CODE_GLOBS + ["*.xml", "*.yml", "*.yaml", "*.properties", "*.sql", "*.json", "*.prisma", "*.graphql"]
# .env files are left out on purpose: they hold secrets, and gw output goes into the agent's context


def roots(g):
    return [r[0] for r in json.loads(g.con.execute("select v from meta where k='roots'").fetchone()[0])]


_warned = []


def warn_rg():
    """gw grep, gw uses and the callers cross-check run ripgrep; without it they would come back empty and look like 'no hits'."""
    if not _warned:
        _warned.append(1)
        import sys
        from .agent import RG_HINT
        print("graphwine: " + RG_HINT, file=sys.stderr)


def rg(g, pat, globs=None, fixed=False, icase=False, word=False):
    cmd = ["rg", "-n", "--no-heading", "--max-columns", "300", "-g", "!.graphwine", "-g", "!target", "-g", "!node_modules", "-g", "!dist",
           "-g", "!*.min.js", "-g", "!*.d.ts", "-g", "!package-lock.json", "-g", "!coverage", "--hidden", "-g", "!.git"]
    for gl in globs or SRC_GLOBS:
        cmd += ["-g", gl]
    cmd += ["-g", "!.env*"]  # never print secrets from .env files
    if fixed:
        cmd.append("-F")
    if icase:
        cmd.append("-i")
    if word:
        cmd.append("-w")
    cmd += ["-e", pat] + roots(g)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout
    except FileNotFoundError:
        warn_rg()
        return []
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


def _callers(g, i):
    rel = {i} | {e["dst"] for e in g.out[i] if e["kind"] == "dispatch"} | {e["src"] for e in g.inn[i] if e["kind"] == "dispatch"}
    return sorted({(e["src"], g.n[e["src"]]["short"], ln) for r in rel for e in g.inn[r] for ln in (e.get("lines") or [e["line"]])
                   if e["kind"] != "dispatch" and g.n[e["src"]]["kind"] != "test" and e["src"] != i}, key=lambda x: (x[2] or 0))


def call_sites(g, i, k=5):
    """Who calls i (through interface dispatch too), as 'Caller.fn :line'; when only one or two
    functions call it, their callers follow (← a :1 ← b :2, c :3)."""
    ss = _callers(g, i)
    if not ss:
        return ""
    out = "      ← called by " + ", ".join(f"{n} :{l}" for _, n, l in ss[:k]) + (f" +{len(ss) - k}" if len(ss) > k else "")
    seen = {i}
    while 0 < len({x[0] for x in ss}) <= 2 and len(seen) < 6:
        nxt = []
        for c in dict.fromkeys(x[0] for x in ss):
            if c not in seen and g.n[c]["kind"] != "entry" and not g.n[c]["entries"] == [c]:
                seen.add(c)
                nxt += [x for x in _callers(g, c) if x[0] not in seen]
        if not nxt:
            break
        nxt = sorted(set(nxt), key=lambda x: (x[1], x[2] or 0))
        out += " ← " + ", ".join(f"{n} :{l}" for _, n, l in nxt[:k]) + (f" +{len(nxt) - k}" if len(nxt) > k else "")
        ss = nxt
    return out


def _src(g, rel):
    if not hasattr(g, "_srcc"):
        g._srcc = {}
    if rel not in g._srcc:
        try:
            g._srcc[rel] = open(os.path.join(g.root, rel), encoding="utf8", errors="replace").read().splitlines()
        except OSError:
            g._srcc[rel] = []
    return g._srcc[rel]


_STR = re.compile(r"(['\"])(?:\\.|(?!\1).)*\1")


def _opener(txt, lo, ln):
    """Lines (innermost first) whose `{` opens a block that encloses line ln, scanning back to lo."""
    depth, out = 0, []
    for k in range(ln - 1, lo - 1, -1):
        for ch in reversed(_STR.sub("", txt[k - 1])):
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    out.append(k)
                else:
                    depth -= 1
    return out


def _block_end(txt, start, hi):
    """Line of the `}` closing the block whose `{` is the last one on line start."""
    depth = 1
    for k in range(start + 1, hi + 1):
        for ch in _STR.sub("", txt[k - 1]):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return k
    return hi


LOGRX = r"\b(?:this\.)?(?:logger|log|LOG|console|Logger)\.(error|warn|info|debug|log|verbose)\("


def fate(g, i, ln):
    """What happens to a message built at line ln of function i: thrown, logged or returned,
    and, inside a catch, what the matching try throws to get there."""
    v = g.n[i]
    txt = _src(g, v["file"])
    lo, hi = v["line"], min(v["end"] or v["line"], len(txt))
    if not txt or not (lo <= ln <= hi):
        return ""
    st = ln
    while st > lo and not re.search(r"[;{}]\s*$", txt[st - 2]) and ln - st < 4:
        st -= 1
    en = ln
    while en < hi and not re.search(r";\s*$", txt[en - 1]) and en - ln < 6:
        en += 1
    stmt = " ".join(x.strip() for x in txt[st - 1:en])
    what = []
    m = re.search(r"\bthrow\s+new\s+(\w+)", stmt)
    lm = re.search(LOGRX, stmt)
    if m:
        what.append(f"thrown as {m.group(1)}")
    elif lm:
        what.append(f"logged ({lm.group(0)[:-1]}), not thrown")
    elif re.match(r"return\b", stmt):
        what.append("returned, not thrown")
    else:
        am = re.match(r"(?:(?:let|const|var)\s+)?(\w+)\s*(?::[^=]+)?=[^=]", stmt)
        if am:
            var = am.group(1)
            ops = _opener(txt, lo, st)
            bend = _block_end(txt, ops[0], hi) if ops else hi
            for k in range(en + 1, bend + 1):
                t = txt[k - 1]
                if not re.search(r"\b" + re.escape(var) + r"\b", t):
                    continue
                tm = re.search(r"\bthrow\s+new\s+(\w+)", t)
                lm2 = re.search(LOGRX, t)
                if tm:
                    what.append(f"thrown as {tm.group(1)} :{k}")
                    break
                if lm2:
                    what.append(f"logged ({lm2.group(0)[:-1]} :{k}), not thrown")
                    break
                if re.search(r"\breturn\b", t):
                    what.append(f"returned :{k}")
                    break
    if not what:
        return ""
    for c in _opener(txt, lo, st):
        if re.search(r"\bcatch\b", txt[c - 1]):
            cend = _block_end(txt, c, hi)
            rethrow = any(re.search(r"\bthrow\b", txt[k - 1]) for k in range(c + 1, cend))
            tl = c if txt[c - 1].strip().startswith("}") else c - 1
            tries = [k for k in _opener(txt, lo, tl) if re.search(r"\btry\b", txt[k - 1])]
            msg = f"in the catch at :{c}" + (" (rethrows)" if rethrow else "")
            if tries:
                t0 = tries[0]
                thr = []
                for k in range(t0 + 1, tl + 1):
                    if re.search(r"\bthrow\b", txt[k - 1]):
                        cond = next((re.sub(r"\s*\{?\s*$", "", txt[j - 1].strip())[:70] for j in range(k - 1, max(t0, k - 4), -1)
                                     if re.match(r"\s*(?:\}\s*else\s+)?if\s*\(", txt[j - 1])), "")
                        thr.append(f":{k} " + (cond + " " if cond else "") + re.sub(r"\s+", " ", txt[k - 1].strip())[:70])
                msg += f" of the try at :{t0}" + (", which throws " + "; ".join(thr[:3]) if thr else " (anything it calls throwing lands here)")
            what.append(msg)
            break
    return "      → " + "; ".join(what)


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
        if len(fns) <= 3 and re.search(r"[\"'`]", fns[i][0][1]):
            fl = fate(g, i, fns[i][0][0])
            if fl:
                lines.append(fl)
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
