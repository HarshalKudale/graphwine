"""file:line places (from grep, a stack trace or the graph) answered in code terms: the function they sit in and the entry points that reach it.
graphwine does no text search of its own: agents use their own grep for that."""
import os
import re
from collections import defaultdict

CODE_EXTS = (".java", ".kt", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".py", ".go", ".cs", ".php", ".rs", ".rb", ".rake")
CODE_GLOBS = ["*" + e for e in CODE_EXTS]  # git pathspecs for `gw changed`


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
        from .build import src_lines
        g._srcc[rel] = src_lines(os.path.join(g.root, rel))
    return g._srcc[rel]


_STR = re.compile(r"(['\"])(?:\\.|(?!\1).)*\1")


def _opener(txt, lo, ln):
    """Lines (innermost first) whose `{` opens a block that encloses line ln, scanning back to lo."""
    depth, out = 0, []
    for k in range(min(ln - 1, len(txt)), lo - 1, -1):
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


def py_headers(txt, lo, ln):
    """Python block headers (if, for, try ...) that line ln is inside, innermost first, scanning back to lo."""
    ind = lambda s: len(s) - len(s.lstrip())
    out, cur = [], ind(txt[ln - 1]) if 0 < ln <= len(txt) else 0
    for k in range(ln - 1, lo - 1, -1):
        s = txt[k - 1]
        if not s.strip() or s.lstrip().startswith("#") or ind(s) >= cur:
            continue
        if re.match(r"\s*(async\s+)?(if|elif|else|for|while|with|try|except|finally|match|case)\b", s):
            end = k  # a header can run over several lines: ln may still be part of it
            while end < ln and not re.search(r":\s*(#.*)?$", txt[end - 1]):
                end += 1
            if end < ln:
                out.append((k, " ".join(x.strip() for x in txt[k - 1:end])))
                cur = ind(s)
        elif re.match(r"\s*(async\s+)?(def|class)\b", s):
            break
    return out


def go_if(txt, lo, ln):
    """The innermost if around line ln of Go code: its condition, 'else', or ''."""
    for k in _opener(txt, lo, ln):
        t = re.sub(r"\s*//.*$", "", txt[k - 1].strip())
        m = re.match(r"(?:\}\s*else\s+)?if\s+(.*?)\s*\{$", t)
        if m:
            return m.group(1)[:120]
        if re.match(r"\}\s*else\b", t):
            return "else"
    return ""


def go_guards(txt, start, ln):
    """`if .. {` checks before line ln that return, panic or skip: each one was passed on the way."""
    out, k = [], start + 1
    while k < ln:
        m = re.match(r"(\s*)(?:\}\s*else\s+)?if\s+(.*?)\s*\{\s*$", txt[k - 1])
        if m:
            end = next((j for j in range(k + 1, ln) if re.match(re.escape(m.group(1)) + r"\}", txt[j - 1])), None)
            if end:
                ex = re.search(r"\b(return\b|panic\(|continue\b|break\b)", " ".join(txt[k:end - 1]))
                if ex:
                    out.append(f":{k} if {m.group(2)[:80]} " + {"return": "returns", "panic(": "panics"}.get(ex.group(1), ex.group(1)))
                    k = end
        k += 1
    return out


def py_if(txt, lo, ln):
    """The innermost condition line ln runs under: 'user is None', 'else', or ''."""
    for k, head in py_headers(txt, lo, ln):
        m = re.match(r"(?:if|elif)\s+(.*?):\s*(?:#.*)?$", head)
        if m:
            return re.sub(r"\s+", " ", m.group(1))[:120]
        if head.startswith("else"):
            col = len(txt[k - 1]) - len(txt[k - 1].lstrip())
            up = next((txt[j - 1].strip() for j in range(k - 1, lo - 1, -1) if txt[j - 1].strip() and len(txt[j - 1]) - len(txt[j - 1].lstrip()) == col
                       and re.match(r"\s*(async\s+)?(if|elif|for|while|try|except)\b", txt[j - 1])), "")
            if up.startswith(("if", "elif")):
                return "else"
    return ""


def py_guards(txt, start, ln):
    """`if ..:` checks before line ln whose block raises or returns: each one was passed on the way."""
    ind = lambda s: len(s) - len(s.lstrip())
    out = []
    for k in range(start, ln):
        m = re.match(r"\s*if\s+(.*?):\s*(?:#.*)?$", txt[k - 1])
        if not m:
            continue
        body = []
        for j in range(k + 1, len(txt) + 1):
            if txt[j - 1].strip() and ind(txt[j - 1]) <= ind(txt[k - 1]):
                break
            body.append(j)
        if not body or body[-1] >= ln:
            continue
        last = next((txt[j - 1].strip() for j in body if re.match(r"\s*(raise|return|continue|break)\b", txt[j - 1]) and ind(txt[j - 1]) == ind(txt[body[0] - 1])), "")
        if last.startswith(("raise", "return")):
            r = re.match(r"raise\s+([\w.]+)", last)
            out.append(f":{k} if {m.group(1)[:80]}: " + (f"raises {r.group(1)}" if r else "raises" if last.startswith("raise") else "returns"))
    return out


def py_fate(txt, lo, ln):
    """What happens to a message on line ln of a Python function: raised, logged or returned, and in which handler."""
    for k in range(ln, max(lo, ln - 5) - 1, -1):
        s = txt[k - 1].strip()
        m = re.match(r"raise\s+([\w.]+)", s)
        lg = re.search(r"\b(?:self\.)?(?:logger|logging|log|LOG|LOGGER|_logger)\.(\w+)\(", s)
        what = f"raised as {m.group(1)}" if m else f"logged ({lg.group(0)[:-1]}), not raised" if lg else "returned, not raised" if s.startswith("return") else ""
        if what:
            ex = next(((j, h) for j, h in py_headers(txt, lo, k) if h.startswith("except")), None)
            return "      → " + what + (f"; in the handler at :{ex[0]} {ex[1]}" if ex else "")
        if k < ln and re.search(r"[^,(\[{]\s*$", s):
            break
    return ""


LOGRX = r"\b(?:this\.)?(?:logger|log|LOG|console|Logger)\.(error|warn|info|debug|log|verbose)\("


def fate(g, i, ln):
    """What happens to a message built at line ln of function i: thrown, logged or returned,
    and, inside a catch, what the matching try throws to get there."""
    v = g.n[i]
    txt = _src(g, v["file"])
    lo, hi = v["line"], min(v["end"] or v["line"], len(txt))
    if not txt or not (lo <= ln <= hi):
        return ""
    if v["file"].endswith(".py"):
        return py_fate(txt, lo, ln)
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
        shared = g.c[c]["file"].replace("\\", "/").startswith("../")
        # in a shared module, only the methods this service reaches are kept: a line in a method it never calls lands here
        what = "fields/annotations, or a method this service never calls" if shared else "fields/annotations"
        lines.append(f"  class {g.c[c]['name']} ({what})  {g.path(g.c[c]['file'], short=True)}")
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
