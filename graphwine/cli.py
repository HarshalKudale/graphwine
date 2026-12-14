"""gw: query the vine. Output is plain, short text by default; --json for tools."""
import argparse
import json
import os
import re
import sqlite3
import shlex
import subprocess
import sys
from collections import defaultdict, deque

from . import build, look

KTAG = {"db": "db", "http": "http", "queue": "queue", "llm": "llm", "cache": "redis"}
FLOW = ("call", "dispatch", "async", "db", "http", "queue")


class G:
    """Read-only view over graph.db."""

    def __init__(self, root, con):
        self.root, self.con = root, con
        con.row_factory = sqlite3.Row
        self.n = {r["id"]: dict(r) for r in con.execute("select * from nodes")}
        for v in self.n.values():
            v["params"] = json.loads(v["params"])
            v["entries"] = json.loads(v["entries"])
            v["tags"] = json.loads(v["tags"])
        self.out, self.inn = defaultdict(list), defaultdict(list)
        for r in con.execute("select * from edges"):
            e = dict(r)
            e["req"] = frozenset(x for x in (e.get("req") or "").split(",") if x)
            e["off"] = frozenset(x for x in (e.get("off") or "").split(",") if x)
            e["lines"] = [int(x) for x in (e.get("lines") or "").split(",") if x] or ([e["line"]] if e["line"] else [])
            self.out[e["src"]].append(e)
            self.inn[e["dst"]].append(e)
        self.c = {r["id"]: dict(r) for r in con.execute("select * from containers")}
        self.ent = {r["id"]: dict(r) for r in con.execute("select * from entries")}

    # ---- naming ----
    def path(self, rel, line=None, end=None, short=False):
        if not rel:
            return ""
        if short:
            if not hasattr(self, "_base"):
                cnt = defaultdict(int)
                for f in {v["file"] for v in self.n.values() if v["file"]}:
                    cnt[os.path.basename(f)] += 1
                self._base = cnt
            b = os.path.basename(rel)
            if self._base.get(b) == 1:
                return b + (f":{line}" if line else "")
        p = os.path.relpath(os.path.join(self.root, rel))
        if len(p) > len(rel) + 3:
            p = rel
        return p + (f":{line}" if line else "") + (f"-{end}" if end and end != line else "")

    def tag(self, i):
        v = self.n[i]
        if v["kind"] == "ext":
            return " [" + KTAG.get(v["sub"], "ext") + "]"
        if v["kind"] == "entry":
            return " <" + v["label"] + ">"
        if v["kind"] == "test":
            return " [test]"
        return ""

    def nm(self, i):
        return f"{self.n[i]['name']} {i}{self.tag(i)}" + (" [reflection: callees hidden]" if self.n[i]["tags"].get("reflect") else "")

    # ---- lookup ----
    def resolve(self, ref, kinds=None, many=False):
        ref = ref.strip()
        if ref in self.n:
            return [ref]
        nodes = [v for v in self.n.values() if kinds is None or v["kind"] in kinds]
        tries = [
            lambda v: v["label"] == ref or v["label"].endswith(" " + ref),
            lambda v: v["name"] == ref,
            lambda v: v["name"].endswith("." + ref),
            lambda v: v["key"] == ref or v["key"].split("(")[0].replace("#", ".").endswith(ref),
            lambda v: v["short"] == ref,
            lambda v: ref.lower() in v["name"].lower(),
        ]
        for t in tries:
            hits = [v["id"] for v in nodes if t(v) and v["sub"] != "acc"] or [v["id"] for v in nodes if t(v)]
            if hits:
                return sorted(hits, key=lambda i: (self.n[i]["kind"] == "test", self.n[i]["name"]))
        return []

    def one(self, ref, kinds=None):
        hits = self.resolve(ref, kinds)
        if not hits:
            fail(f"no function matches '{ref}'. Try: gw find {ref}")
        if len(hits) > 1:
            # an interface method and its implementations are one function to the caller: pick the impl
            abst = [h for h in hits if self.n[h]["sub"] == "abstract"]
            if len(abst) == 1:
                impls = {e["dst"] for e in self.out[abst[0]] if e["kind"] == "dispatch"}
                rest = [h for h in hits if h != abst[0]]
                if rest and set(rest) <= impls and len(rest) == 1:
                    return rest[0]
        if len(hits) > 1:
            lines = [f"'{ref}' matches {len(hits)}; pass an id:"] + [f"  {self.nm(i)}  {self.path(self.n[i]['file'], self.n[i]['line'])}" for i in hits[:12]]
            if len(hits) > 12:
                lines.append(f"  +{len(hits) - 12} more")
            fail("\n".join(lines))
        return hits[0]

    def container(self, ref):
        ref = ref.strip().rstrip("/")
        cs = list(self.c.values())
        tries = [lambda c: c["id"] == ref, lambda c: c["fqn"] == ref, lambda c: c["name"] == ref,
                 lambda c: c["file"] == ref or c["file"].endswith("/" + ref) or os.path.basename(c["file"]) == ref,
                 lambda c: c["name"].split(".")[-1] == ref]
        for t in tries:
            hits = [c for c in cs if t(c)]
            if hits:
                if len({c["file"] for c in hits}) == 1 and any(t2(c) for c in hits for t2 in tries[3:4]):
                    return "file", hits
                if len(hits) == 1:
                    return "class", hits
                return "many", hits
        pk = [c for c in cs if c["pkg"] == ref or c["pkg"].endswith("." + ref)]
        if pk:
            return "pkg", pk
        d = ref.replace("\\", "/").strip("./")
        pk = [c for c in cs if c["file"].startswith(d + "/") or ("/" + d + "/") in c["file"]]
        if pk:
            return "pkg", pk
        return None, []

    def in_scope(self, scope):
        if not scope:
            return None
        kind, cs = self.container(scope)
        if not cs:
            fail(f"no class, file or package matches '{scope}'")
        ids = {c["id"] for c in cs}
        # nested classes count as inside their outer class
        changed = True
        while changed:
            changed = False
            for c in self.c.values():
                if c["parent"] in ids and c["id"] not in ids:
                    ids.add(c["id"])
                    changed = True
        return ids


def fail(msg):
    print(msg)
    sys.exit(2)


def find_root(start):
    d = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(d, ".graphwine", "graph.db")):
            return d
        p = os.path.dirname(d)
        if p == d:
            return None
        d = p


def find_below(start, depth=4):
    """Indexes in folders under start (a monorepo opened at its root). Skips dependency and build folders."""
    from .build import SKIP_DIRS
    top = os.path.abspath(start)
    found = []
    for base, subdirs, _ in os.walk(top):
        if os.path.exists(os.path.join(base, ".graphwine", "graph.db")):
            found.append(base)
            subdirs[:] = []
            continue
        if os.path.relpath(base, top).count(os.sep) >= depth - 1:
            subdirs[:] = []
        subdirs[:] = sorted(s for s in subdirs if s not in SKIP_DIRS and not s.startswith("."))
    return found


def pick_root(start):
    root = find_root(start)
    if root:
        return root
    below = find_below(start)
    if len(below) == 1:
        return below[0]
    if below:
        fail("several graphwine indexes below here; run gw inside one or pass -C:\n" +
             "\n".join(f"  gw -C {shlex.quote(os.path.relpath(b))} ..." for b in below))
    return None


def load(args):
    root = pick_root(args.C or ".")
    if root is None:
        fail("no graphwine index here. Run: gw setup (or gw index <service-dir>)")
    con, n = build.ensure(root)
    if n:
        print(f"(reindexed {n} changed file{'s' if n != 1 else ''})", file=sys.stderr)
    return G(root, con)


def emit(args, data, text):
    if args.json:
        print(json.dumps(data, indent=None, default=str))
    else:
        print(text.rstrip())


def cap(items, args, n=20):
    lim = None if getattr(args, "all", False) else (getattr(args, "n", None) or n)
    if lim is None or len(items) <= lim:
        return items, ""
    return items[:lim], f"  +{len(items) - lim} more (--all)"


# ---------------- commands ----------------

def cmd_index(args):
    root = os.path.abspath(args.dir)
    import time
    t = time.time()
    con, n = build.ensure(root, libs=args.lib, force=args.force)
    g = G(root, con)
    print(stats_line(g) + f" | indexed {n} files in {int((time.time() - t) * 1000)} ms")


def stats_line(g):
    st = json.loads(g.con.execute("select v from meta where k='stats'").fetchone()[0])
    k = defaultdict(int)
    for v in g.n.values():
        k["acc" if v["sub"] == "acc" else v["kind"]] += 1
    loose = sum(1 for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] != "acc" and not v["tags"].get("role"))
    conf = sum(1 for v in g.n.values() if v["tags"].get("role"))
    return (f"{os.path.basename(g.root)}: {st['files']} files, {st['types']} types, {k['entry']} entries, "
            f"{k['fn']} fns ({loose} loose, " + (f"{conf} Spring config, " if conf else "") + f"{k['acc']} accessors hidden), {k['ext']} externals, {k['test']} tests, "
            f"{sum(len(v) for v in g.out.values())} edges")


def cmd_stats(args):
    g = load(args)
    st = json.loads(g.con.execute("select v from meta where k='stats'").fetchone()[0])
    emit(args, st, stats_line(g) + f"\nlibrary calls left out: {st['unresolved']} (getters, standard library and framework calls)")


def cmd_find(args):
    g = load(args)
    scope = g.in_scope(args.inn)
    q = " ".join(args.q)
    hits = []
    toks = [t for t in re.findall(r"\w+", q) if t]
    if toks:
        fq = " ".join(f'"{t}"*' for t in toks)
        try:
            rows = g.con.execute("select id, bm25(fts, 0, 4, 2, 1, 1, 2) s from fts where fts match ? order by s limit 200", (fq,)).fetchall()
            hits = [r[0] for r in rows]
        except sqlite3.OperationalError:
            hits = []
    if not hits:
        ql = q.lower()
        hits = [i for i, v in g.n.items() if ql in (v["name"] + " " + v["sig"] + " " + v["summary"]).lower()]
    hits = [i for i in hits if i in g.n and (args.all or g.n[i]["sub"] != "acc")]
    if scope:
        hits = [i for i in hits if g.n[i]["owner"] in scope]
    if args.kind:
        hits = [i for i in hits if g.n[i]["kind"] == args.kind or g.n[i]["sub"] == args.kind]
    shown, more = cap(hits, args, 10)
    lines = [f"{g.nm(i)}  {g.path(g.n[i]['file'], g.n[i]['line'], short=True)}" + (f"  — {g.n[i]['summary'][:70]}" if g.n[i]["summary"] else "") for i in shown]
    emit(args, [g.n[i] for i in shown], "\n".join(lines) + ("\n" + more if more else "") if lines else f"nothing matches '{q}'")


def card(g, i, full=False):
    v = g.n[i]
    c = g.c.get(v["owner"])
    head = f"{v['name']}  {i}  {v['kind']}{'/' + v['sub'] if v['sub'] else ''}" + (f"  {v['label']}" if v["label"] and v["kind"] == "entry" else "")
    lines = [head, "  " + (full_sig(v) if v["kind"] in ("fn", "entry") else v["sig"])]
    if v["file"]:
        lines.append(f"  {g.path(v['file'], v['line'], v['end'])}" + (f"  in {c['kind']} {c['name']} ({c['pkg']})" if c else ""))
    if v["summary"]:
        lines.append("  does: " + v["summary"])
    rl = rec_line(g, i)
    if rl:
        lines.append("  " + rl)
    ins = [e for e in g.inn[i] if e["src"] != i]
    outs = [e for e in g.out[i] if e["dst"] != i]
    nt = g.con.execute("select count(*) from tests where fn=?", (i,)).fetchone()[0]
    ent = [g.n[e]["label"] for e in v["entries"] if e != i]
    lines.append(f"  reached from {len(v['entries'])} entr{'y' if len(v['entries']) == 1 else 'ies'}" +
                 (": " + ", ".join(ent[:4]) + (" …" if len(ent) > 4 else "") if ent else "") +
                 f" · callers {len({e['src'] for e in ins})} · calls {len({e['dst'] for e in outs})} · tests {nt}")
    lim = 30 if full else 8
    # externals first: they are what a function does to the world
    outs.sort(key=lambda e: (g.n[e["dst"]]["kind"] != "ext", e["line"] or 0))
    if ins:
        lines.append("  callers: " + ", ".join(fmt_edge(g, e, "src") for e in ins[:lim]) + (f", +{len(ins) - lim}" if len(ins) > lim else ""))
    if outs:
        lines.append("  calls: " + ", ".join(fmt_edge(g, e, "dst") for e in outs[:lim]) + (f", +{len(outs) - lim}" if len(outs) > lim else ""))
    eff = effects(g, i)
    if eff:
        lines.append("  effects, in order (direct, and through what it calls):")
        lines += ["    " + x for x in eff[: (None if full else 14)]]
        if not full and len(eff) > 14:
            lines.append(f"    +{len(eff) - 14} more (--all)")
    if v["tags"].get("throws"):
        lines.append("  throws: " + ", ".join(v["tags"]["throws"]))
    if v["tags"].get("inherited"):
        lines.append("  inherited from: " + ", ".join(v["tags"]["inherited"]))
    if v["tags"].get("role"):
        lines.append("  Spring " + ("@Bean factory" if v["tags"]["role"] == "bean" else "configuration") +
                     ": the container calls it once at startup (not an entry point)")
    return "\n".join(lines)


WRITE_OP = re.compile(r"(create|update|upsert|delete|insert|save|remove|set|del|mdel|clear|reset|add|push|publish|send|emit|put|post|patch|execute|\$transaction)", re.I)


def ext_effect(g, x):
    """'writes db Order.create' / 'reads db Tag.count' / 'queue BULL X' / 'http GET ...' for an ext node."""
    v = g.n[x]
    sub = {"cache": "redis"}.get(v["sub"], v["sub"] or "ext")
    if sub in ("db", "redis"):
        op = v["short"] if sub == "db" else v["label"].split(" ")[-1]
        rw = "writes" if WRITE_OP.match(op.split(".")[-1]) or WRITE_OP.search(op.split(".")[-1][:6]) else "reads"
        return f"{rw} {sub} {v['name'] if sub == 'db' else v['label']}"
    if sub == "http":
        return v["label"].replace("HTTP ", "http ", 1)
    return v["label"]


def enclosing_if(g, v, line):
    """The condition of the innermost `if (...)` block around line in v's source, or ''."""
    if not v.get("file") or not line:
        return ""
    txt = look._src(g, v["file"])
    lo = v["line"]
    for k in look._opener(txt, lo, line):
        t = txt[k - 1].strip()
        m = re.match(r"^(?:\}\s*)?(?:else\s+)?if\s*\((.*)", t)
        if not m:
            ms = [j for j in range(k - 1, max(lo, k - 5) - 1, -1) if re.match(r"^\s*(?:\}\s*)?(?:else\s+)?if\s*\(", txt[j - 1])]
            if ms and not re.search(r"[;{}]\s*$", txt[k - 2]) and ms[0] >= k - 4:
                m = re.match(r"^(?:\}\s*)?(?:else\s+)?if\s*\((.*)", " ".join(x.strip() for x in txt[ms[0] - 1:k]))
            if not m:
                if re.match(r"^(?:\}\s*)?else\b", t):
                    return "else"
                continue
        cond = m.group(1)
        j = k
        while cond.count("(") >= cond.count(")") + 1 and j < line and not re.search(r"\)\s*\{?\s*$", cond):
            j += 1
            cond += " " + txt[j - 1].strip()
        cond = re.sub(r"\)\s*\{?\s*$", "", cond).strip()
        return re.sub(r"\s+", " ", cond)[:120]
    return ""


def ternary_cond(g, v, line):
    """`x = cond\n ? call() : ...`: the condition picking the branch the call at line is in."""
    if not v.get("file") or not line:
        return ""
    txt = look._src(g, v["file"])
    t = txt[line - 1].strip() if line <= len(txt) else ""
    if t.startswith("? ") and line > 1:
        m = re.search(r"(?:=|return)\s*(.+?)\s*$", txt[line - 2].strip())
        if m:
            return m.group(1)[:80]
    m = re.search(r"(?:=|return|\()\s*([^=?:()]+(?:\([^()]*\))?)\s*\?\s*(?:await\s+)?[\w.]+\(", t)
    return m.group(1).strip()[:80] if m else ""


def effects(g, i, depth=3):
    """What a function does to the world, by call site: each db/cache/queue/http/event it reaches
    within a few calls, with the condition guarding the call."""
    v = g.n[i]
    if v["kind"] not in ("fn", "entry"):
        return []
    memo = {}

    def reach(j, d, seen):
        if j in memo:
            return memo[j]
        out = {}
        if d > 0:
            for e in g.out[j]:
                x = e["dst"]
                w = g.n.get(x)
                if not w or x in seen:
                    continue
                if w["kind"] == "ext":
                    out.setdefault(x, False)
                    out[x] = out[x] or bool(e["cond"])
                elif w["kind"] == "fn" and e["kind"] != "dispatch" or e["kind"] == "dispatch" and w["kind"] == "fn":
                    for y, c in reach(x, d - 1, seen | {x}).items():
                        out[y] = out.get(y, False) or c or bool(e["cond"])
        memo[j] = out
        return out

    rows = []
    r = rec_info(g, i) or {}
    cyc = set(r.get("cycle") or [i]) if r else set()
    for e, ln in sorted(((e, ln) for e in g.out[i] for ln in (e.get("lines") or [e["line"]])), key=lambda t: t[1] or 0):
        x = e["dst"]
        w = g.n.get(x)
        if not w or w["kind"] in ("test", "entry"):
            continue
        e = dict(e, line=ln)
        cond = enclosing_if(g, v, e["line"])
        tern = ternary_cond(g, v, e["line"])
        guard = (f"if ({cond}) " if cond and cond != "else" else "else " if cond == "else" else "")
        guard += f"if ({tern}) " if tern else ("(if) " if e["cond"] and not guard else "")
        if w["kind"] == "ext":
            rows.append(f":{e['line']} {guard}{ext_effect(g, x)}")
            continue
        if x in cyc:
            rows.append(f":{e['line']} {guard}↻ {'itself' if x == i else w['short']} again" + (" (the effects above repeat each level)" if rows else ""))
            continue
        got = reach(x, depth - 1, {i, x})
        if not got:
            continue
        items = sorted(got.items(), key=lambda t: (not ext_effect(g, t[0]).startswith("writes"), ext_effect(g, t[0])))
        eff = ", ".join(ext_effect(g, y) + (" (if)" if c else "") for y, c in items[:5]) + (f" +{len(items) - 5}" if len(items) > 5 else "")
        rows.append(f":{e['line']} {guard}{w['short']} → {eff}")
    # one row per line and callee
    return list(dict.fromkeys(rows))


def L(e):
    """':297' or ':297, :304' for every line an edge's calls are on."""
    ls = e.get("lines") or ([e["line"]] if e.get("line") else [])
    return ", ".join(f":{x}" for x in ls)


def rec_info(g, i):
    return (g.n[i]["tags"] or {}).get("rec") if isinstance(g.n[i]["tags"], dict) else None


def rec_line(g, i):
    """'recursive: tree walk on route.subRoutes; depth = ...; cost O(n) ...' for a recursive function, or ''."""
    r = rec_info(g, i)
    if not r:
        return ""
    s = f"recursive ({r['kind']}): " + "; ".join(x for x in (r.get("what"), r.get("bound"), "cost " + r["cost"] if r.get("cost") else "") if x)
    if r.get("sites"):
        s += "; calls itself at " + ", ".join(f":{x}" for x in r["sites"]) if not r.get("cycle") else ""
    if r.get("cycle"):
        s += "; cycle " + " → ".join(g.n[x]["name"] if x in g.n else x for x in r["cycle"]) + \
             ((" at " + ", ".join(f":{x}" for x in r["sites"])) if r.get("sites") else " (through an override)")
    for k in ("risk", "note"):
        if r.get(k):
            s += f"; {'RISK: ' if k == 'risk' else ''}{r[k]}"
    return s


def fmt_edge(g, e, side):
    j = e[side]
    s = f"{g.n[j]['name']} {j}"
    if g.n[j]["kind"] == "ext":
        s += f" [{KTAG.get(g.n[j]['sub'], 'ext')}]"
    marks = ("?" if e["conf"] != "exact" else "") + (" (if)" if e["cond"] else "") + (" (impl)" if e["kind"] == "dispatch" else "")
    if e.get("via") and e["via"] in g.n:
        marks += f" (via {g.n[e['via']]['short']})"
    return s + marks + (f" {L(e)}" if side == "src" and e["kind"] != "dispatch" else "")


def cmd_node(args):
    g = load(args)
    ids = [g.one(r) for r in args.ref]
    emit(args, [dict(g.n[i], callers=g.inn[i], calls=g.out[i]) for i in ids], "\n".join(card(g, i, args.all) for i in ids))


def cmd_src(args):
    g = load(args)
    i = g.one(args.ref)
    v = g.n[i]
    if not v["file"]:
        fail(f"{v['name']} is external; no source")
    lines = build.src_lines(os.path.join(g.root, v["file"]))
    body = lines[v["line"] - 1:v["end"]]
    if args.json:
        emit(args, {"id": i, "file": v["file"], "line": v["line"], "src": "\n".join(body)}, "")
    else:
        print(f"// {g.path(v['file'], v['line'], v['end'])}")
        print("\n".join(body))


def full_sig(v):
    """Untruncated TS signature (inline object types and defaults kept); other languages unchanged."""
    if not v.get("file") or v["file"].endswith((".java", ".kt")) or not v.get("params") and "(" not in v["sig"]:
        return v["sig"]
    from .build import ts_param
    head = v["sig"].split("(", 1)[0]
    ret = re.sub(r"\s+", " ", v.get("ret") or "")
    if not ret and isinstance(v.get("tags"), dict) and v["tags"].get("iret"):
        ret = v["tags"]["iret"] + " (inferred)"
    return f"{head}({', '.join(ts_param(p, True) for p in v['params'])})" + (f": {ret}" if ret else "")


def cmd_ls(args):
    g = load(args)
    kind, cs = g.container(args.target)
    if not cs:
        hits = g.resolve(args.target)
        if len(hits) == 1:
            cs = [g.c[g.n[hits[0]]["owner"]]]
            kind = "class"
        else:
            fail(f"no class, file or package matches '{args.target}'")
    if kind == "many" and not args.all and len(cs) > 1:
        fail(f"'{args.target}' matches {len(cs)} classes:\n" + "\n".join(f"  {c['fqn']}  {g.path(c['file'])}" for c in cs[:15]))
    if kind == "pkg":
        cs = [c for c in cs if not (c["kind"] == "module" and not c["nfn"])]
        same = len({c["pkg"] for c in cs}) == 1
        lines = [f"package {cs[0]['pkg']}: {len(cs)} types" if same else f"{args.target}: {len(cs)} types in {len({c['file'] for c in cs})} files"]
        for c in sorted(cs, key=lambda c: (c["file"], c["line"]) if not same else c["name"]):
            lines.append(f"  {c['kind']} {c['name']} {c['id']}  {g.path(c['file'], c['line'])}  {c['nfn']} fns")
        emit(args, cs, "\n".join(lines))
        return
    ids = {c["id"] for c in cs}
    for c in g.c.values():
        if c["parent"] in ids:
            ids.add(c["id"])
    fns = [v for v in g.n.values() if v["owner"] in ids and v["kind"] != "ext" or (v["owner"] in ids and v["file"])]
    if not args.all:
        fns = [v for v in fns if v["sub"] != "acc"]
    if args.public:
        fns = [v for v in fns if "private" not in v["sig"]]
    hidden = sum(1 for v in g.n.values() if v["owner"] in ids and v["sub"] == "acc") if not args.all else 0
    key = (lambda v: -len(g.inn[v["id"]])) if args.sort == "fanin" else (lambda v: (v["file"], v["line"]))
    fns.sort(key=key)
    out = []
    many = len(cs) > 1
    for c in sorted(cs, key=lambda c: c["line"]):
        an = " ".join("@" + a[0] for a in json.loads(c["annots"]))
        ext = json.loads(c["ext"]) + json.loads(c["impl"])
        out.append(f"{c['kind']} {c['name']}" + (f" : {', '.join(ext)}" if ext else "") + (f"  {an}" if an else "") +
                   f"  {g.path(c['file'], c['line'], c['end'])}")
        ts_ = not c["file"].endswith((".java", ".kt"))
        if args.fields or (ts_ and not c["nfn"] and c["kind"] in ("class", "interface")):
            fl = json.loads(c["fields"]).items()
            out.append("  fields: " + ", ".join((f"{n}{'?' if t.endswith('?') else ''}: {t.rstrip('?')}" if ts_ else f"{t} {n}") for n, t in fl))
    counts = args.sort == "fanin" or args.callers or args.calls
    for v in fns:
        ln = v["line"]
        txt = _filetext(g, v["file"]) if v["file"] else []
        for k in range(ln, min(ln + 6, len(txt) + 1)):  # skip annotations: point at the declaration
            if v["short"] + "(" in txt[k - 1]:
                ln = k
                break
        where = f"{g.path(v['file'], short=True)}:{ln}" if many else f":{ln}"
        s = f"  {where} {full_sig(v) if args.public else v['sig']}" + (f"  <{v['label']}>" if v["kind"] == "entry" else "") + \
            (f" [{v['sub']}]" if v["kind"] == "ext" else "")
        if counts:
            fi, fo = len({e["src"] for e in g.inn[v["id"]]}), len({e["dst"] for e in g.out[v["id"]]})
            s += f"  ←{fi} →{fo}"
        out.append(s)
        if args.callers and g.inn[v["id"]]:
            out.append("      ← " + ", ".join(fmt_edge(g, e, "src") for e in g.inn[v["id"]][:6]))
        if args.calls and g.out[v["id"]]:
            out.append("      → " + ", ".join(fmt_edge(g, e, "dst") for e in g.out[v["id"]][:6]))
    if hidden:
        out.append(f"  ({hidden} getters/setters hidden, --all to show)")
    emit(args, {"containers": cs, "fns": fns}, "\n".join(out))


def walk(g, i, side, depth, kinds=FLOW):
    """BFS up (side='src') or down (side='dst'); returns {id: (dist, via_edge)}."""
    # state = (node, the gate of the edge we came along): a caller that passes a flag as false doesn't reach a call
    # that only runs when the flag is set (up: edge.off vs the req of the edge below; down: edge.req vs off above)
    seen = {i: (0, None)}
    states = {(i, frozenset())}
    q = deque([(i, frozenset(), 0, None)])
    pruned = []
    while q:
        x, gate, d, below = q.popleft()
        if depth and d >= depth:
            continue
        for e in (g.inn[x] if side == "src" else g.out[x]):
            y = e[side]
            if e["kind"] not in kinds:
                continue
            if gate and (e.get("off", ()) if side == "src" else e.get("req", ())) & gate:
                pruned.append((e, sorted((e.get("off", ()) if side == "src" else e.get("req", ())) & gate), below))
                continue
            nd = d + (0 if e["kind"] == "dispatch" else 1)
            ng = e.get("req", frozenset()) if side == "src" else e.get("off", frozenset())
            if (y, ng) in states:
                continue
            states.add((y, ng))
            if y not in seen or seen[y][0] > nd:
                seen[y] = (nd, e)
            q.append((y, ng, nd, e))
    g.pruned = pruned
    return seen


def pruned_lines(g, side="src"):
    """Callers left out because they pass a flag as false or a list as empty that a call below needs."""
    out, done = [], set()
    for e, keys, below in getattr(g, "pruned", []):
        a = (e[side], e["line"])
        if a in done:
            continue
        done.add(a)
        a = e[side]
        where = f" at {g.nm(below['src'])} :{below['line']}" if below else ""
        out.append(f"  {g.nm(a)} :{e['line']} passes {', '.join(keys)} as false/empty; the call{where} only runs when it is set")
    return (["paths ruled out by arguments:"] + out) if out else []


def tree(g, i, side, depth, args):
    lines, seen = [], set()
    count = [0]
    lim = None if args.all else 60

    def rec(x, d, prefix, gate=frozenset()):
        es = sorted(g.inn[x] if side == "src" else g.out[x], key=lambda e: e["line"])
        if side == "src":  # callers of an impl include callers of the interface method it implements
            flat = []
            for e in es:
                if e["kind"] == "dispatch" and e["src"] not in seen:
                    seen.add(e["src"])
                    lines.append(f"{prefix}via interface {g.n[e['src']]['name']} {e['src']}")
                    flat += sorted(g.inn[e["src"]], key=lambda x: x["line"])
                else:
                    flat.append(e)
            es = flat
        for e in es:
            y = e[side]
            if lim and count[0] >= lim:
                return
            count[0] += 1
            blocked = gate & (e.get("off", frozenset()) if side == "src" else e.get("req", frozenset()))
            if blocked:  # this caller passes the flag the call below needs as false or empty
                lines.append(f"{prefix}{g.n[y]['name']} {y} {L(e)} ✗ passes {', '.join(sorted(blocked))} as false/empty, so not this way")
                continue
            marks = ("?" if e["conf"] != "exact" else "") + (" (if)" if e["cond"] else "")
            kind = " (impl)" if e["kind"] == "dispatch" else ""
            line = L(e) if e["kind"] != "dispatch" else ""
            if y == x:
                lines.append(f"{prefix}↻ calls itself {L(e)}" + (f" ({rec_info(g, x)['kind']})" if rec_info(g, x) else ""))
                continue
            if y in seen:
                lines.append(f"{prefix}{g.n[y]['name']} {y} ↺{marks}")
                continue
            seen.add(y)
            # interface method with one implementation: print both on one line, keep walking from the impl
            impls = [x for x in g.out[y] if x["kind"] == "dispatch"] if side == "dst" and g.n[y]["sub"] == "abstract" else []
            if len(impls) == 1 and impls[0]["dst"] not in seen:
                z = impls[0]["dst"]
                seen.add(z)
                lines.append(f"{prefix}{g.n[y]['name']} ⇒ {g.nm(z)}{marks} {line}".rstrip())
                y = z
            else:
                lines.append(f"{prefix}{g.nm(y)}{kind}{marks} {line}".rstrip())
            if d + 1 < depth:
                rec(y, d + 1, prefix + "  ", e.get("req", frozenset()) if side == "src" else e.get("off", frozenset()))
    seen.add(i)
    rec(i, 0, "  ")
    if lim and count[0] >= lim:
        lines.append(f"  … cut at {lim} lines (--all, or -d smaller)")
    return lines


def rg_check(g, i):
    """Text hits of the name that the graph did not account for: calls it could not type."""
    v = g.n[i]
    name = v["short"] if v["sub"] != "ctor" else v["name"].split(".")[-2]
    if not shutil_which("rg"):
        from .look import warn_rg
        warn_rg()
    if not shutil_which("rg") or not name.isidentifier():
        return None
    roots = [r[0] for r in json.loads(g.con.execute("select v from meta where k='roots'").fetchone()[0])]
    pat = rf"\bnew\s+{name}\s*[(<]" if v["sub"] == "ctor" else rf"(\.|^|[^\w.]){name}\s*\(|::{name}\b"
    try:
        from .look import CODE_GLOBS
        gl = [x for c in CODE_GLOBS for x in ("-g", c)] + ["-g", "!node_modules", "-g", "!dist", "-g", "!*.d.ts"]
        out = subprocess.run(["rg", "-n", "--no-heading"] + gl + ["-e", pat] + roots,
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    known = set()
    for x in g.n.values():
        if x["short"] == v["short"] and x["file"]:
            known.add((x["file"], x["line"]))
            for e in g.out[x["id"]]:
                pass
    same = {x["id"] for x in g.n.values() if x["short"] == v["short"]}
    for x in same:
        for e in g.inn[x]:
            s = g.n[e["src"]]
            known.add((s["file"], e["line"]))
    try:
        sites = {(r[0], r[1]) for r in g.con.execute("select file, line from sites where name=?", (name,))}
    except sqlite3.OperationalError:
        sites = set()
    decl = re.compile(rf"^\s*(@\w+(\([^)]*\))?\s+)*([\w.<>\[\],?]+\s+)+{name}\s*\([^)]*\)?\s*(throws\s+[\w., ]+)?\s*[;{{]?\s*$"
                      rf"|^\s*((export|default|public|private|protected|static|async|readonly|abstract|override|function|get|set)\s+)*\*?\s*{name}\s*(<[^>]*>)?\s*\(")
    extra = []
    for ln in out.splitlines():
        m = re.match(r"(.+?):(\d+):(.*)", ln)
        if not m:
            continue
        rel = os.path.relpath(m.group(1), g.root)
        no = int(m.group(2))
        if (rel, no) in sites or decl.match(m.group(3)):
            continue  # resolved to another function with this name, or a declaration
        if (rel, no) in known or any(rel == g.n[x]["file"] and g.n[x]["line"] <= no <= g.n[x]["line"] + 2 for x in same):
            continue
        if re.search(rf"\b(public|private|protected|static|void)\b[^=]*\b{name}\s*\(", m.group(3)):
            continue  # a declaration of an unrelated method with the same name
        extra.append((g.path(rel, no), m.group(3).strip()[:80]))
    return extra


def g_short(f):
    return os.path.basename(f)


def shutil_which(x):
    from shutil import which
    return which(x)


def rg_lines(extra, args):
    if extra is None:
        return []
    if not extra:
        return ["rg: no other text hits"]
    out = [f"rg: {len(extra)} text hit{'s' if len(extra) != 1 else ''} the graph could not tie to this fn (receiver type unknown or another class's {''}method):"]
    for p, t in extra[: (None if args.all else 5)]:
        f, _, ln = p.rpartition(":")
        out.append(f"  {g_short(f)}:{ln}  {t}")
    if len(extra) > 5 and not args.all:
        out.append(f"  +{len(extra) - 5} more (--all)")
    return out


def cmd_callers(args):
    g = load(args)
    i = g.one(args.ref)
    lines = [f"callers of {g.nm(i)}" + (f" (depth {args.d})" if args.d > 1 else "")]
    t = tree(g, i, "src", args.d, args)
    lines += t if t else ["  none in the graph"]
    extra = None if args.no_rg else rg_check(g, i)
    lines += rg_lines(extra, args)
    emit(args, {"id": i, "callers": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "src", args.d).items() if k != i],
                "rg_unmatched": extra}, "\n".join(lines))


def cmd_callees(args):
    g = load(args)
    i = g.one(args.ref)
    lines = [f"calls from {g.nm(i)}"] + (tree(g, i, "dst", args.d, args) or ["  none in the graph"])
    emit(args, {"id": i, "callees": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "dst", args.d).items() if k != i]}, "\n".join(lines))


def cmd_trace(args):
    g = load(args)
    i = g.one(args.ref)
    v = g.n[i]
    lines = [f"{g.nm(i)}  {g.path(v['file'], v['line'], short=True)}"] + tree(g, i, "dst", args.d, args)
    reach = walk(g, i, "dst", args.d)
    ext = defaultdict(set)
    for k in reach:
        x = g.n[k]
        if x["kind"] == "ext":
            ext[KTAG.get(x["sub"], "ext")].add(x["name"] if x["sub"] == "db" else x["label"].split(" ", 1)[-1])
        elif x["tags"].get("role") == "bean" and k != i:
            ext["beans"].add(x["name"])
    if ext:
        lines.append("reaches " + "; ".join(f"{t}: {', '.join(sorted(v))}" for t, v in sorted(ext.items())))
    emit(args, {"id": i, "reach": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "dst", args.d).items()]}, "\n".join(lines))


def cmd_path(args):
    g = load(args)
    a, b = g.one(args.a), g.one(args.b)
    for side, (x, y) in (("dst", (a, b)), ("dst", (b, a))):
        seen = walk(g, x, "dst", 0)
        if y in seen:
            chain = [y]
            while chain[-1] != x:
                chain.append(seen[chain[-1]][1]["src"])
            chain.reverse()
            lines = [f"{len(chain) - 1} hop{'s' if len(chain) != 2 else ''}:"]
            for k, n in enumerate(chain):
                e = seen[n][1]
                lines.append(f"  {g.nm(n)}" + (f"  (from :{e['line']})" if e is not None and e["kind"] != "dispatch" else (" (impl)" if e else "")))
            if (x, y) != (a, b):
                lines.insert(0, "no path from first to second; reverse path:")
            emit(args, {"path": chain}, "\n".join(lines))
            return
    # undirected: common caller
    up_a, up_b = walk(g, a, "src", 0), walk(g, b, "src", 0)
    common = sorted(set(up_a) & set(up_b), key=lambda k: up_a[k][0] + up_b[k][0])
    if common:
        c = common[0]
        emit(args, {"common_caller": c}, f"no call path either way. Nearest common caller: {g.nm(c)} ({up_a[c][0]} hops to {g.n[a]['name']}, {up_b[c][0]} to {g.n[b]['name']})")
    else:
        emit(args, {"path": None}, "no path, and no common caller")


REDIS_WRITE = re.compile(r"^(set|setIfAbsent|setIfPresent|getAndSet|delete|unlink|expire\w*|persist|rename\w*|increment|decrement|"
                         r"put\w*|add|remove|leftPush\w*|rightPush\w*|leftPop|rightPop|pop|trim|move|convertAndSend|"
                         r"del|mdel|clear|reset|mset|hset|hSet|hmset|hdel|hDel|incr\w*|decr\w*|setex|setEx|setnx|setNX|lpush|lPush|"
                         r"rpush|rPush|lpop|rpop|sadd|sAdd|srem|zadd|zAdd|zrem|flush\w*|publish|getdel|getDel|getex|pexpire|wrap|store)$")


def side_effects(g, i, depth=4):
    """Database and cache writes, queue jobs and events reachable from i: what calling it changed."""
    out, seen, todo = [], {i}, [(i, 0)]
    while todo:
        x, d = todo.pop(0)
        for e in g.out[x]:
            y = e["dst"]
            if y in seen:
                continue
            seen.add(y)
            v = g.n[y]
            if v["kind"] == "ext":
                if ext_verb(v) == "writes" and v["sub"] in ("db", "cache", "queue"):
                    out.append(v["name"] if v["sub"] == "db" else v["label"])
            elif d + 1 < depth and e["kind"] in ("call", "dispatch"):
                todo.append((y, d + 1))
    return out


def ext_verb(v):
    """reads / writes / calls for an external node."""
    op = v["short"].split(".")[-1]
    if v["sub"] == "cache":
        return "writes" if REDIS_WRITE.match(op) else "reads"
    if v["sub"] == "db":
        from .spring import db_verb
        return db_verb(op)
    if v["sub"] == "queue":
        return "writes"
    return "calls"


def cmd_touches(args):
    """Entry points that reach a table, mapper, cache or remote service, in one answer."""
    g = load(args)
    q = " ".join(args.q).lower()
    kinds = {"db": "db", "database": "db", "redis": "cache", "cache": "cache", "http": "http", "queue": "queue", "kafka": "queue"}
    if q in kinds:
        ext = [i for i, v in g.n.items() if v["kind"] == "ext" and v["sub"] == kinds[q]]
    else:
        ext = [i for i, v in g.n.items() if v["kind"] == "ext" and (q in v["label"].lower() or q in v["name"].lower())]
        exact = [i for i in ext if g.n[i]["sub"] == "db" and g.n[i]["name"].split(".")[0].lower() == q]
        if exact:  # a table named exactly so: not every table that starts with the name
            ext = exact
    if args.writes:
        ext = [i for i in ext if ext_verb(g.n[i]) == "writes"]
    if args.reads:
        ext = [i for i in ext if ext_verb(g.n[i]) == "reads"]
    if not ext:
        fail(f"no database, cache, HTTP or queue call matches '{' '.join(args.q)}'. Try: gw find {' '.join(args.q)} --kind ext")
    per = defaultdict(set)
    for i in ext:
        for e in g.n[i]["entries"]:
            per[e].add(i)
    def lab(i):
        v = g.n[i]
        return v["label"] if v["sub"] != "db" else v["name"]
    rows = sorted(per, key=lambda e: (g.ent.get(e, {}).get("kind", "") != "http", g.n[e]["label"]))
    what = "write to" if args.writes else "read from" if args.reads else "touch"
    lines = [f"{len(rows)} entry points {what} {' '.join(args.q)} ({len(ext)} operations)"]
    shown, more = cap(rows, args, 40)
    w = max((len(g.n[e]["label"]) for e in shown), default=0)
    for e in shown:
        ops = sorted({lab(i) for i in per[e]})
        lines.append(f"  {g.n[e]['label']:<{w}}  {g.n[e]['name']} {e}  -> " + ", ".join(ops[:6]) + (f" +{len(ops) - 6}" if len(ops) > 6 else ""))
    unreached = [i for i in ext if not g.n[i]["entries"]]
    if unreached:
        lines.append(f"{len(unreached)} more operations are not reached from any entry point")
    if more:
        lines.append(more)
    emit(args, [{"entry": g.n[e]["label"], "id": e, "ops": sorted(lab(i) for i in per[e])} for e in rows], "\n".join(lines))


def cmd_impact(args):
    g = load(args)
    ids = [g.one(r) for r in args.ref]
    up = {}
    for i in ids:
        for k, (d, e) in walk(g, i, "src", args.d).items():
            if k not in up or up[k][0] > d:
                up[k] = (d, e)
    fns = [k for k in up if k not in ids and g.n[k]["kind"] != "test"]
    ents = [k for k in up if g.n[k]["kind"] == "entry"]
    tests = g.con.execute(f"select distinct test from tests where fn in ({','.join('?' * len(ids))})", ids).fetchall()
    tests = [r[0] for r in tests]
    head = ", ".join(g.nm(i) for i in ids)
    lines = [f"impact of {head}: {len(fns)} fns above it, {len(ents)} entry points, {len(tests)} tests"]
    rel = set(ids)
    for i in ids:
        rel |= {e["dst"] for e in g.out[i] if e["kind"] == "dispatch"} | {e["src"] for e in g.inn[i] if e["kind"] == "dispatch"}
    sites = sorted({(g.n[e["src"]]["name"], ln)
                    for r in rel for e in g.inn[r] for ln in (e["lines"] or [e["line"] or 0])
                    if e["kind"] != "dispatch" and g.n[e["src"]]["kind"] != "test" and e["src"] not in ids}, key=lambda x: (f":{x[1]}", x[0]))
    sites = [(n, f":{ln}") for n, ln in sites]
    if sites:
        ss, more = cap(sites, args, 12)
        lines.append("called at: " + ", ".join(f"{n} {p}" for n, p in ss) + (f" {more.strip()}" if more else ""))
    if ents:
        lines.append("entry points:")
        es, more = cap(sorted(ents, key=lambda k: g.n[k]["label"]), args, 25)
        w = max(len(g.n[k]["label"]) for k in es)
        lines += [f"  {g.n[k]['label']:<{w}}  {g.n[k]['name']} {k}" for k in es] + ([more] if more else [])
    pl = []
    for i in ids:
        walk(g, i, "src", args.d)
        pl += [x for x in pruned_lines(g) if x not in pl]
    mids = sorted([k for k in fns if g.n[k]["kind"] != "entry"], key=lambda k: (up[k][0], g.n[k]["name"]))
    if mids:
        ms, more = cap(mids, args, 15)
        lines.append("via: " + ", ".join(f"{g.n[k]['name']}" for k in ms) + (f" {more.strip()}" if more else ""))
    lines += pl
    if tests:
        ts, more = cap(tests, args, 8)
        lines.append("tests: " + ", ".join(g.n[t]["name"] for t in ts) + (f" {more.strip()}" if more else ""))
    extra = None if args.no_rg or len(ids) > 1 else rg_check(g, ids[0])
    lines += rg_lines(extra, args)
    emit(args, {"targets": ids, "fns": fns, "entries": [{"id": k, "label": g.n[k]["label"]} for k in ents],
                "tests": tests, "rg_unmatched": extra}, "\n".join(lines))


def cmd_tests(args):
    g = load(args)
    i = g.one(args.ref)
    rows = g.con.execute("select test, min(depth) d from tests where fn=? group by test order by d", (i,)).fetchall()
    lines = [f"tests reaching {g.nm(i)}: {len(rows)}"]
    for t, d in rows:
        v = g.n[t]
        lines.append(f"  {v['name']} {t}  {g.path(v['file'], v['line'], short=True)}  {'direct' if d == 1 else f'{d} hops'}")
    if not rows:
        lines.append("  none within 3 hops. Nearest tested callers:")
        up = walk(g, i, "src", 4)
        near = []
        for k, (d, _) in sorted(up.items(), key=lambda x: x[1][0]):
            n = g.con.execute("select count(distinct test) from tests where fn=?", (k,)).fetchone()[0]
            if n and k != i:
                near.append(f"  {g.n[k]['name']} {k} ({d} up, {n} tests)")
        lines += near[:5] or ["  none"]
    emit(args, [{"test": t, "depth": d} for t, d in rows], "\n".join(lines))


def cmd_changed(args):
    g = load(args)
    rng = args.range or "HEAD"
    try:
        diff = subprocess.run(["git", "-C", g.root, "diff", "-U0", rng, "--"] + __import__("graphwine.look", fromlist=["x"]).CODE_GLOBS, capture_output=True, text=True).stdout
        top = subprocess.run(["git", "-C", g.root, "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        fail("git not found")
    hunks = defaultdict(list)
    cur = None
    for ln in diff.splitlines():
        if ln.startswith("+++ "):
            p = ln[4:].strip()
            cur = os.path.relpath(os.path.join(top, p[2:]), g.root) if p != "/dev/null" else None
        elif ln.startswith("@@") and cur:
            m = re.search(r"\+(\d+)(?:,(\d+))?", ln)
            s, c = int(m.group(1)), int(m.group(2) or 1)
            hunks[cur].append((s, s + max(c, 1) - 1))
    hit = []
    for v in g.n.values():
        for s, e in hunks.get(v["file"], []):
            if v["line"] <= e and s <= v["end"]:
                hit.append(v["id"])
                break
    if not hit:
        emit(args, [], f"no indexed functions changed in {rng}")
        return
    args.ref, args.d = hit, 0
    print(f"{len(hit)} changed fns: " + ", ".join(g.nm(i) for i in hit[:10]))
    cmd_impact(args)


def cmd_types(args, which):
    g = load(args)
    t = args.type
    rx = re.compile(rf"\b{re.escape(t)}\b")
    if which == "returns":
        hits = [v for v in g.n.values() if v["ret"] and rx.search(v["ret"]) and v["sub"] != "acc"]
    else:
        hits = [v for v in g.n.values() if any(rx.search(p[0]) for p in v["params"]) and v["sub"] != "acc"]
    hits.sort(key=lambda v: (v["file"], v["line"]))
    shown, more = cap(hits, args, 25)
    emit(args, shown, f"{len(hits)} fns {which} {t}:\n" + "\n".join(f"  {v['id']} {v['name']}  {v['sig']}" for v in shown) + ("\n" + more if more else ""))


def cmd_entries(args):
    g = load(args)
    es = sorted(g.ent.values(), key=lambda e: (e["kind"], e["label"]))
    if args.kind:
        es = [e for e in es if e["kind"] == args.kind]
    w = max([len(e["label"]) for e in es] or [0])
    emit(args, es, "\n".join(f"{e['label']:<{w}}  {g.n[e['id']]['name']} {e['id']}  reaches {e['reach'] - 1}" for e in es) or "no entry points")


def look_ts_exts():
    from .look import CODE_EXTS
    return CODE_EXTS[2:]


def cmd_loose(args):
    g = load(args)
    ls = [v for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] not in ("acc",) and not v["tags"].get("role")
          and not (v["sub"] == "ctor" and v["file"].endswith(look_ts_exts()))]  # TS constructors: DI or `new` the graph sees
    ls.sort(key=lambda v: (v["file"], v["line"]))
    shown, more = cap(ls, args, 30)
    emit(args, shown, f"{len(ls)} fns no entry point reaches (dead, framework-called, or called through a library):\n" +
         "\n".join(f"  {v['id']} {v['name']}  {g.path(v['file'], v['line'], short=True)}" + (f"  ←{len(g.inn[v['id']])}" if g.inn[v["id"]] else "") for v in shown) + ("\n" + more if more else ""))


def cmd_recursion(args):
    """Functions that call themselves, directly or through a cycle, with what stops them and their rough cost."""
    g = load(args)
    q = (args.text or "").lower()
    rs = [v for v in g.n.values() if rec_info(g, v["id"]) and (not q or q in v["name"].lower() or q in v["file"].lower())]
    rs.sort(key=lambda v: (not rec_info(g, v["id"]).get("risk"), v["file"], v["line"]))
    shown, more = cap(rs, args, 30)
    out = [f"{len(rs)} recursive function{'s' if len(rs) != 1 else ''}" + (" (risky first)" if any(rec_info(g, v["id"]).get("risk") for v in rs) else "") + ":"]
    for v in shown:
        out.append(f"  {v['name']} {v['id']}  {g.path(v['file'], v['line'], short=True)}  ← {len(v['entries'])} entry points")
        out.append("      " + rec_line(g, v["id"]))
    emit(args, [dict(v, rec=rec_info(g, v["id"])) for v in shown], "\n".join(out) + ("\n" + more if more else ""))


def cmd_serve(args):
    from . import serve
    root = pick_root(args.C or ".")
    if root is None:
        fail("no graphwine index here. Run: gw index <service-dir>")
    serve.serve(root, args.port)


def cmd_export(args):
    from . import serve
    roots = [pick_root(r) or fail(f"no index in {r}") for r in (args.dirs or [args.C or "."])]
    serve.export(roots, args.out, args.title)
    print(f"wrote {args.out}")


def cmd_hook(args):
    from . import hook
    print(hook.run(args.action, args.scope))


def cmd_setup(args):
    from . import agent
    if args.remove:
        print(agent.unsetup(args.dirs[0] if args.dirs else "."))
    else:
        print(agent.setup(args.dirs, args))


def cmd_skill(args):
    from . import agent
    print(agent.skill(args.action, args.scope))


def cmd_instructions(args):
    from . import agent
    dirs = [os.path.abspath(d) for d in args.dirs] or [pick_root(".") or os.path.abspath(".")]
    print(agent.instructions(dirs, agent.git_top(dirs[0]) or dirs[0]).rstrip())


# ---------------- grep-chain replacements ----------------

def _filetext(g, rel, cache={}):
    if rel not in cache:
        cache[rel] = build.src_lines(os.path.join(g.root, rel))
    return cache[rel]


def _say(args, g, head, hits, data_extra=None, skip=None):
    from . import look
    lines, nf, no, eps = look.group(g, hits, args.all, skip=skip)
    http = sorted(g.n[e]["label"] for e in eps if g.ent.get(e, {}).get("kind") == "http")
    tail = []
    if eps:
        tail.append(f"reached from {len(eps)} entry points" + (f" ({len(http)} HTTP)" if http else ""))
    emit(args, {"head": head, "hits": [{"file": f, "line": l, "text": t} for f, l, t in hits], "entries": sorted(g.n[e]["label"] for e in eps),
                **(data_extra or {})},
         "\n".join([head] + lines + tail) if hits else head)


def cmd_grep(args):
    """Search code text, answered as the functions (and entry points) the hits are in."""
    from . import look
    g = load(args)
    pat = " ".join(args.pattern)
    globs = look.CODE_GLOBS if args.code else None
    hits = look.rg(g, pat, globs, fixed=args.F, icase=args.i, word=args.w)
    if args.inn:
        sc = g.in_scope(args.inn)
        files = {g.c[c]["file"] for c in sc}
        hits = [h for h in hits if h[0] in files]
    if not hits and not args.F and len(pat.split()) >= 4:
        th = template_hits(g, pat, globs)
        if th:
            frs, best = th
            return _say(args, g, f"no exact hits for '{pat}'; it looks like a message built from a template. "
                        f"Best match ({len(best)} of {len(frs)} fixed parts found together):", best)
    _say(args, g, f"{len(hits)} hits for '{pat}'" if hits else f"no hits for '{pat}'", hits)


def _variable(tok):
    t = tok.strip(".,;:!?()[]{}'\"`")
    return (not t or any(ch.isdigit() for ch in t) or re.search(r"[/\\@#=<>$%]", t) is not None
            or (len(t) >= 3 and t.isupper()) or re.fullmatch(r"[0-9a-f-]{8,}", t) is not None)


def template_hits(g, pat, globs):
    """A log line or error text that grep can't find verbatim: search its fixed parts and
    return the place where most of them sit together (template literals, String.format, +)."""
    from . import look
    frs, run = [], []
    for tok in pat.split() + [""]:
        if tok and not _variable(tok):
            run.append(tok)
            continue
        f = " ".join(run).strip(" .,;:!?'\"`")
        if len(run) >= 2 or len(f) >= 10:
            frs.append(f)
        run = []
    if len(frs) < 1:
        return None
    by_file = defaultdict(list)
    for fr in frs:
        for f, l, t in look.rg(g, fr, globs, fixed=True):
            by_file[f].append((l, fr, t))
    best, best_n = [], 0
    for f, hs in by_file.items():
        hs.sort()
        for i, (l, _, _) in enumerate(hs):
            win = [h for h in hs if l <= h[0] <= l + 8]
            n = len({h[1] for h in win})
            if n > best_n or (n == best_n and best and len(win) < len(best)):
                best_n, best = n, [(f, h[0], h[2]) for h in win]
    if best_n < max(1, min(2, len(frs))):
        return None
    seen, out = set(), []
    for h in best:
        if (h[0], h[1]) not in seen:
            seen.add((h[0], h[1])); out.append(h)
    return frs, out


CONST = re.compile(r"^[A-Z][A-Z0-9_]+$")


def cmd_uses(args):
    """Where a type, field, constant or config key is used, grouped by function with entry points."""
    from . import look
    g = load(args)
    x = args.what.strip()
    if re.match(r"^[a-z][\w\-]*(\.[\w\-\[\]]+)+$", x):
        return uses_config(args, g, x)
    if "." in x and x.split(".")[0][:1].isupper():
        cls, mem = x.rsplit(".", 1)
        return uses_member(args, g, cls.split(".")[-1], mem)
    if CONST.match(x):
        hits = look.rg(g, rf"\b{x}\b", look.CODE_GLOBS + ["*.yml", "*.yaml", "*.json"])
        return _say(args, g, f"{x}: {len(hits)} uses", hits, skip=lambda f, l, t: t.lstrip().startswith("import "))
    if x[:1].isupper():
        hits = look.rg(g, rf"\b{re.escape(x)}\b", look.CODE_GLOBS + ["*.xml"])
        own = {c["file"] for c in g.c.values() if c["name"] == x}
        hits = [h for h in hits if not h[2].lstrip().startswith(("import ", "package ")) and h[0] not in own]
        ps = sum(1 for v in g.n.values() if any(re.search(rf"\b{x}\b", p[0]) for p in v["params"]) and v["sub"] != "acc")
        rs = sum(1 for v in g.n.values() if v["ret"] and re.search(rf"\b{x}\b", v["ret"]) and v["sub"] != "acc")
        return _say(args, g, f"type {x}: {len(hits)} references, as a parameter of {ps} fns, returned by {rs}", hits)
    # a field or name that belongs to no class we can tell: fields of that name, then text
    owners = [c for c in g.c.values() if x in json.loads(c["fields"] or "{}")]
    if len(owners) == 1:
        return uses_member(args, g, owners[0]["name"], x)
    hits = look.rg(g, rf"\b{re.escape(x)}\b", look.CODE_GLOBS + ["*.xml"])
    _say(args, g, f"{x}: {len(hits)} text uses" + (f" (a field in {len(owners)} classes: pass Class.{x})" if owners else ""), hits)


def uses_member(args, g, cls, mem):
    from . import look
    cs = [c for c in g.c.values() if c["name"] == cls or c["name"].endswith("." + cls)]
    files = {c["file"] for c in cs}
    hits = []
    seen = set()
    word = re.compile(rf"\b{re.escape(mem)}\b")
    decl = re.compile(rf"^\s*(@[\w.]+(\([^)]*\))?\s*)*((public|private|protected|static|final|volatile|transient)\s+)*[\w.<>\[\], ?]+\s+{re.escape(mem)}\s*(=|;)"
                      rf"|^\s*(@[\w.]+(\([^)]*\))?\s*)*((public|private|protected|static|readonly|declare|override|abstract)\s+)*{re.escape(mem)}[?!]?\s*[:;]")
    for f in files:
        for n, t in enumerate(_filetext(g, f), 1):
            if word.search(t) and not decl.match(t) and not t.lstrip().startswith(("*", "//", "/*")):
                hits.append((f, n, t))
                seen.add((f, n))
    # other classes: Cls.MEM, and accessor calls the graph resolved to this class
    if CONST.match(mem):
        for h in look.rg(g, rf"\b{re.escape(cls)}\.{re.escape(mem)}\b", look.CODE_GLOBS):
            if (h[0], h[1]) not in seen:
                hits.append(h)
                seen.add((h[0], h[1]))
    from .look import CODE_EXTS
    if any(f.endswith(CODE_EXTS[2:]) for f in files):  # TS/JS: obj.mem in files that name the class
        names = {cls}
        for f, ln, t in look.rg(g, rf"\.{re.escape(mem)}\b", look.CODE_GLOBS):
            if (f, ln) in seen or f in files:
                continue
            if any(re.search(rf"\b{re.escape(n)}\b", "\n".join(_filetext(g, f))) for n in names):
                hits.append((f, ln, t))
                seen.add((f, ln))
    cap_ = mem[:1].upper() + mem[1:]
    acc = {f"get{cap_}", f"set{cap_}", f"is{cap_}"}
    crit = re.compile(rf"^and{re.escape(cap_)}(IsNull|IsNotNull|EqualTo|NotEqualTo|GreaterThan|GreaterThanOrEqualTo|LessThan|LessThanOrEqualTo|Like|NotLike|In|NotIn|Between|NotBetween)$")
    rows = g.con.execute("select file, line, name, tgt from sites").fetchall()
    for f, ln, nm, tgt in rows:
        tk = g.n[tgt]["key"] if tgt in g.n else (tgt or "")
        tcls = tk.split("#")[0].split(".")[-1]
        if (nm in acc and tcls == cls) or (crit.match(nm) and tcls.startswith(cls + "Example")):
            if (f, ln) not in seen:
                t = _filetext(g, f)
                hits.append((f, ln, t[ln - 1] if ln <= len(t) else nm))
                seen.add((f, ln))
    hits.sort()
    via = " (incl. getter/setter calls" + (" and MyBatis criteria" if any(crit.match(h[2].split("(")[0].split(".")[-1].strip()) for h in hits) else "") + ")"
    _say(args, g, f"{cls}.{mem}: {len(hits)} uses{via if hits else ''}", hits)


def uses_config(args, g, key):
    from . import look
    defs = look.config_defs(g, key)
    hits = look.rg(g, "${" + key, ["*.java", "*.kt", "*.xml", "*.yml", "*.yaml", "*.properties"], fixed=True)
    head = [f"config {key}"]
    for f, ln, k, val in defs[:8]:
        head.append(f"  defined {g.path(f, ln, short=True)}  {k}: {val[:60]}")
    if len(defs) > 8:
        head.append(f"  +{len(defs) - 8} more keys under it")
    if not defs:
        head.append("  not defined in any yml/properties file in the index roots")
    # @Value("${key}") -> the field it fills -> where that field is used
    fields = []
    for f, ln, t in hits:
        if "@Value" in t and f.endswith(".java"):
            tx = _filetext(g, f)
            for s in tx[ln - 1: ln + 2]:
                m = re.search(r"(\w+)\s*(=[^;]*)?;\s*$", s)
                if m and "@Value" not in s.split(m.group(1))[0][-8:]:
                    fields.append((f, m.group(1)))
                    break
    # @ConfigurationProperties(prefix = "...") binding a prefix of the key
    parts = key.split(".")
    for i in range(len(parts) - 1, 0, -1):
        pre = ".".join(parts[:i])
        for f, ln, t in look.rg(g, rf'prefix\s*=\s*"{re.escape(pre)}"|ConfigurationProperties\(\s*"{re.escape(pre)}"', ["*.java"]):
            hits.append((f, ln, t))
            fields.append((f, re.sub(r"[-_](\w)", lambda m: m.group(1).upper(), parts[i])))
    out = list(hits)
    seen = {(f, l) for f, l, _ in hits}
    for f, fld in fields:
        cls = os.path.basename(f).rsplit(".", 1)[0]
        head.append(f"  bound to field {cls}.{fld}")
        w = re.compile(rf"\b{re.escape(fld)}\b")
        for n, t in enumerate(_filetext(g, f), 1):
            if w.search(t) and (f, n) not in seen and not t.lstrip().startswith(("*", "//", "/*")) and not re.search(rf"[\w>\]]\s+{re.escape(fld)}\s*(=[^;]*)?;\s*$", t):
                out.append((f, n, t))
                seen.add((f, n))
    out.sort()
    _say(args, g, "\n".join(head) + ("\nused in:" if out else "\nno code reads it"), out)


def cmd_apis(args):
    """Every HTTP API: route, handler, request types, response type."""
    g = load(args)
    q = " ".join(args.q or []).lower()
    es = [e for e in g.ent.values() if e["kind"] == "http"]
    if q:
        es = [e for e in es if q in e["label"].lower() or q in g.n[e["id"]]["name"].lower()]
    es.sort(key=lambda e: (e["label"].split(" ", 1)[-1], e["label"]))
    w = max([len(e["label"]) for e in es] or [0])
    rows = []
    for e in es:
        v = g.n[e["id"]]
        if v["file"].endswith((".java", ".kt")):
            ps = ", ".join(p[0] for p in v["params"] if not set(p[2] if len(p) > 2 else []) & {"RequestHeader"})
        else:  # Nest: the request parts only; Express handlers take (req, res)
            nest = [p for p in v["params"] if set(p[2] if len(p) > 2 else []) & {"Body", "Param", "Query", "UploadedFile", "UploadedFiles"}]
            ps = ", ".join(f"@{[d for d in p[2] if d in ('Body', 'Param', 'Query', 'UploadedFile', 'UploadedFiles')][0]} "
                           + (f"{p[1]}: " if p[2][0] == "Param" or p[0] in ("string", "number", "boolean", "") else "") + (p[0] or "any") for p in nest)
        rows.append(f"{e['label']:<{w}}  {v['name']}({ps}) -> {v['ret'] or 'void'}  {e['id']}")
    other = len(g.ent) - len([e for e in g.ent.values() if e["kind"] == "http"])
    shown, more = cap(rows, args, 300)
    tail = [more] if more else []
    if other and not q:
        tail.append(f"+{other} non-HTTP entry points (gw entries)")
    emit(args, [{"route": e["label"], "id": e["id"], "handler": g.n[e["id"]]["name"], "params": g.n[e["id"]]["params"],
                 "returns": g.n[e["id"]]["ret"]} for e in es],
         "\n".join([f"{len(es)} HTTP APIs" + (f" matching '{q}'" if q else "")] + shown + tail))


def cmd_ext(args):
    """Every external system the app calls: tables/mappers, caches, remote HTTP, queues, LLMs."""
    g = load(args)
    q = " ".join(args.q or []).lower()
    by = defaultdict(lambda: defaultdict(set))
    ents = defaultdict(set)
    who = defaultdict(set)          # (sub, grp) -> calling classes
    alts = defaultdict(set)         # (sub, grp) -> other base URLs the same calls can go to
    site = defaultdict(list)        # (sub, grp, op) -> [(caller, file:line)]
    for i, v in g.n.items():
        if v["kind"] != "ext":
            continue
        if q and q not in v["label"].lower() and q not in v["name"].lower() and q != (v["sub"] or "").lower():
            continue
        sub = {"cache": "redis"}.get(v["sub"], v["sub"] or "other")
        grp = v["name"].split(".")[0] if v["sub"] == "db" else v["label"].split(" ", 2)[0] + (" " + v["label"].split(" ")[2] if v["sub"] == "http" and len(v["label"].split(" ")) > 2 else "")
        op = v["short"] if v["sub"] == "db" else (v["label"].split(" ", 1)[1] if " " in v["label"] else v["label"])
        if v["sub"] == "http":
            url = v["label"].split(" ", 2)[-1] if v["label"].count(" ") >= 2 else ""
            hm = re.match(r"(https?://[^/{?]+|\{(?:[^{}]|\{[^{}]*\})*\}|[^/]*\{[^}]*\})", url)
            grp, op = (hm.group(1) if hm else "HTTP"), v["label"][5:]
            for a in v["tags"].get("alts", []):
                am = re.match(r"https?://[^/{?]+", a)
                if am and am.group(0) != grp:
                    alts[(sub, grp)].add(am.group(0))
            for e in g.inn[i]:
                s = g.n.get(e["src"])
                if not s or s["kind"] == "ext":
                    continue
                nm = s["name"]
                who[(sub, grp)].add(nm.rsplit(".", 1)[0] if "." in nm else nm)
                for ln in e["lines"] or [e["line"]]:
                    site[(sub, grp, op)].append((nm, g.path(s["file"], ln, short=True)))
        by[sub][grp].add(op)
        ents[(sub, grp)] |= set(v["entries"])

    def short_op(grp, op):
        o = op.replace(grp, "", 1) if grp.startswith("http") else op
        return re.sub(r"\{(\w+)\.toString\(\)\}", r"{\1}", o)

    nall = sum(len(o) for grps in by.values() for o in grps.values())
    detail = q and nall <= 60
    lines = []
    for sub in sorted(by):
        grps = by[sub]
        nops = sum(len(o) for o in grps.values())
        lines.append(f"{sub}: {len(grps)} {'tables/mappers' if sub == 'db' else 'targets'}, {nops} operations")
        rows = sorted(grps, key=lambda k: -len(ents[(sub, k)]))
        shown, more = cap(rows, args, 40)
        for k in shown:
            ops = sorted(grps[k])
            by_cls = (f" (or {', '.join(sorted(alts[(sub, k)]))})" if alts[(sub, k)] else "") + \
                (f"  by {', '.join(sorted(who[(sub, k)]))}" if who[(sub, k)] else "")
            if detail and sub == "http":
                lines.append(f"  {k}{by_cls}  <- {len(ents[(sub, k)])} entry points")
                for o in ops:
                    calls = "; ".join(f"{n} {p}" for n, p in sorted(set(site[(sub, k, o)]))) or "?"
                    lines.append(f"      {short_op(k, o)}  <- {calls}")
                continue
            so = [short_op(k, o) for o in ops]
            lines.append(f"  {k}{by_cls}  {', '.join(so[:6])}{f' +{len(so) - 6}' if len(so) > 6 else ''}  <- {len(ents[(sub, k)])} entry points")
        if more:
            lines.append(more)
    if not q and "http" in by:
        lines.append("(gw ext http: each HTTP call with its calling method and file:line)")
    emit(args, {s: {k: sorted(o) for k, o in grps.items()} for s, grps in by.items()},
         "\n".join(lines) or "no external calls found" + (f" matching '{q}'" if q else ""))


def guards_before(txt, start, ln):
    """`if (...)` statements between a function's start and line ln whose block throws or returns:
    each one passed (did not exit) on the way to ln."""
    out = []
    k = start
    while k < ln - 1:
        t = txt[k - 1].strip()
        m = re.match(r"^(?:\}\s*else\s+)?if\s*\((.*)", t)
        if m:
            cond, j = m.group(1), k
            while cond.count("(") >= cond.count(")") and j < ln - 1 and not re.search(r"\)\s*\{?\s*$", cond):
                j += 1
                cond += " " + txt[j - 1].strip()
            cond = re.sub(r"\)\s*\{?\s*$", "", cond).strip()
            body = " ".join(x.strip() for x in txt[j:min(j + 8, ln - 1)])
            depth, end = 0, ""
            for ch_i, ch in enumerate(body):
                end += ch
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    if depth == 0:
                        break
                    depth -= 1
            ex = re.search(r"\bthrow new (\w+)\(\s*([^,)]{0,60})|\breturn\b", end)
            if ex:
                sc = re.search(r"StatusCodes\.(\w+)|HttpStatus\.(\w+)", end)
                what = f"throws {ex.group(1)}" + (f"({sc.group(1) or sc.group(2)})" if sc else "") \
                    if ex.group(0).startswith("throw") else "returns"
                out.append(f":{k} if ({cond[:80]}) {what}")
            k = j + 1
            continue
        k += 1
    return out


def cmd_stack(args):
    """Map a pasted Java or Node stack trace to graph functions and the entry points behind them."""
    g = load(args)
    if args.file and args.file != "-" and os.path.exists(args.file):
        text = open(args.file).read()
    elif args.file and args.file != "-":
        text = args.file  # the trace itself, passed as one quoted argument
    else:
        text = sys.stdin.read()
    fr = re.compile(r"at\s+([\w.$]+)\.([\w$<>]+)\(([^):]*):?(\d+)?\)")
    nfr = re.compile(r"at\s+(?:async\s+)?(?:(?:new\s+)?([^\s(]+(?:\s\[as \w+\])?)\s+\()?(?:file://)?([^\s()]+?\.(?:[mc]?[tj]sx?)):(\d+)(?::\d+)?\)?")
    allfiles = {v["file"] for v in g.n.values() if v["file"]}

    def node_file(p):
        p = p.replace("\\", "/")
        best, bl = None, 0
        for f in allfiles:
            if p == f or p.endswith("/" + f):
                return f
            a, b = p.split("/"), f.split("/")
            k = 0
            while k < min(len(a), len(b)) and a[-1 - k] == b[-1 - k]:
                k += 1
            if k >= 2 and k > bl:
                best, bl = f, k
        return best
    byfqn = defaultdict(list)
    for i, c in g.c.items():
        byfqn[c["fqn"]].append(c)
    from . import look
    loc = look.Locator(g)
    lines, frames, skipped = [], [], 0
    rep = [0]

    def flush():  # a frame repeated back to back is recursion: say how many times instead of repeating it
        if rep[0]:
            lines.append(f"        ↻ the frame above repeats {rep[0]} more time{'s' if rep[0] > 1 else ''} (recursion)")
            rep[0] = 0
    for raw in text.splitlines():
        s = raw.strip()
        m = fr.search(s)
        nm = None if m and m.group(3).endswith((".java", ".kt")) else nfr.search(s)
        if nm:
            m = None
        if not m and nm:
            f = node_file(nm.group(2))
            ln = int(nm.group(3))
            kind, i = loc.at(f, ln) if f else (None, None)
            node = i if kind == "fn" else None
            if node is None:
                skipped += 1
                continue
            if frames and frames[-1] == (node, ln):
                rep[0] += 1
                skipped = 0
                continue
            flush()
            if skipped:
                lines.append(f"    ... {skipped} library frames")
                skipped = 0
            v = g.n[node]
            txt = _filetext(g, v["file"])
            code = txt[ln - 1].strip() if 0 < ln <= len(txt) else ""
            noise = re.compile(r"^(\}+\)*;?|\)+;?|[\w$.]+,?|[\w$]+: [\w$.'\"]+,?|\.\.\.[\w$.]+,?|\]\)?;?|\}\)(: [^{]+)? \{|[\w$]+\??: [^=(]+;)$")
            if not frames:
                lo = max(v["line"], ln - 14)
                ctx = [t.strip() for t in txt[lo - 1:ln - 1] if t.strip() and not t.strip().startswith(("//", "*", "/*", "@"))
                       and not noise.match(t.strip())]
                lines.append(f"    {v['name']}  {g.path(v['file'], ln, short=True)}")
                for t in ctx[-5:]:
                    lines.append(f"        | {t[:150]}")
                lines.append(f"        > {code[:170]}")
                seen = set()
                for e in sorted((dict(e, line=x) for e in g.out[node] for x in (e["lines"] or [e["line"]])), key=lambda e: e["line"] or 0):
                    d = g.n[e["dst"]]
                    if lo <= (e["line"] or 0) <= ln and e["kind"] != "dispatch" and d["id"] not in seen and d["short"] != "<init>":
                        seen.add(d["id"])
                        lines.append(f"        {d['short']} :{e['line']} = {d['sig'][:150]}" + (f"; {d['summary']}" if d.get("summary") else ""))
            else:
                call = code
                j = ln
                while call.count("(") > call.count(")") and j < min(ln + 10, len(txt)):
                    call += " " + txt[j].strip()
                    j += 1
                call = re.sub(r"\s+", " ", re.sub(r"\(\{ ", "({", re.sub(r",\s*\}", " }", call)))
                lines.append(f"    {v['name']}  {g.path(v['file'], short=True)}  :{ln} {call[:220]}")
                done = []  # what this frame already did before the failing call
                for e in sorted((dict(e, line=x) for e in g.out[node] for x in (e["lines"] or [e["line"]])), key=lambda e: e["line"] or 0):
                    d = g.n[e["dst"]]
                    if v["line"] <= (e["line"] or 0) < ln and e["kind"] != "dispatch" and d["short"] != "<init>" and d["kind"] != "ext":
                        w = side_effects(g, d["id"])
                        done.append(f"{d['short']} :{e['line']}" + (f" (writes {', '.join(w[:4])})" if w else ""))
                    elif v["line"] <= (e["line"] or 0) < ln and d["kind"] == "ext" and ext_verb(d) == "writes":
                        done.append(f"{d['label']} :{e['line']}")
                if done:
                    lines.append("        before it, already ran: " + "; ".join(done[:6]))
                chk = guards_before(txt, v["line"], ln)
                if chk:
                    lines.append("        checks it passed first: " + "; ".join(chk[:5]))
            frames.append((node, ln))
            continue
        if not m and re.match(r"at\s.*\((?:<anonymous>|native|node:[^)]*)\)$|at\s+(?:async\s+)?node:", s):
            skipped += 1  # a runtime frame such as Array.flatMap
            continue
        if not m:
            if s and not s.startswith("..."):
                flush()
                if skipped:
                    lines.append(f"    ... {skipped} library frames")
                    skipped = 0
                lines.append(s[:160])
            continue
        cls, meth, _, ln = m.group(1), m.group(2), m.group(3), int(m.group(4) or 0)
        cs = byfqn.get(cls.replace("$", ".")) or byfqn.get(cls.split("$")[0])
        node = None
        if cs:
            kind, i = loc.at(cs[0]["file"], ln) if ln else (None, None)
            if kind == "fn":
                node = i
            else:
                cand = [k for k, v in g.n.items() if v["owner"] in {c["id"] for c in cs} and v["short"] == meth]
                node = cand[0] if len(cand) == 1 else None
        if node is None:
            skipped += 1
            continue
        if frames and frames[-1] == (node, ln):
            rep[0] += 1
            skipped = 0
            continue
        flush()
        if skipped:
            lines.append(f"    ... {skipped} library frames")
            skipped = 0
        v = g.n[node]
        txt = _filetext(g, v["file"])
        code = txt[ln - 1].strip() if ln and 0 < ln <= len(txt) else ""
        if not frames and ln:  # innermost project frame: show the lines leading to the throw
            lo = max(v["line"], ln - 6)
            ctx = [t.strip() for t in txt[lo - 1:ln - 1] if t.strip() and not t.strip().startswith(("//", "*", "/*", "@"))]
            lines.append(f"    {v['name']}  {g.path(v['file'], ln, short=True)}")
            for t in ctx[-5:]:
                lines.append(f"        | {t[:150]}")
            lines.append(f"        > {code[:170]}")
            seen = set()
            for e in (dict(e, line=x) for e in g.out[node] for x in (e["lines"] or [e["line"]])):  # what the guarding calls do, so the condition reads without opening them
                d = g.n[e["dst"]]
                if lo <= (e["line"] or 0) <= ln and d["file"] and d["id"] not in seen and e["kind"] != "dispatch" \
                        and d["short"] != d["name"].split(".")[0]:
                    seen.add(d["id"])
                    impl = [x["dst"] for x in g.out[d["id"]] if x["kind"] == "dispatch"]
                    d2 = g.n[impl[0]] if len(impl) == 1 else d
                    lines.append(f"        {d2['short']} :{e['line']} = {d2['sig']}" + (f"; {d2['summary']}" if d2.get("summary") else ""))
        else:
            inner = g.n[frames[-1][0]]["short"] + "(" if frames else ""
            isdecl = lambda t: bool(re.match(r"\s*(public|private|protected|static|final|\w+(<[^>]*>)?\s+\w+\s*\()", t)) and t.rstrip().endswith("{")
            if inner and (inner not in code or isdecl(code)) and ln:  # the trace's line can drift from the source: find the call
                for k in (ln + 1, ln - 1, ln + 2, ln - 2, ln + 3):
                    if 0 < k <= len(txt) and inner in txt[k - 1] and not isdecl(txt[k - 1]):
                        code = f"{txt[k - 1].strip()}  (trace :{ln}, source :{k})"
                        ln = k
                        break
            lines.append(f"    {v['name']}  {g.path(v['file'], short=True)}  :{ln} {code[:170]}")
        frames.append((node, ln))
    flush()
    if skipped:
        lines.append(f"    ... {skipped} library frames")
    if frames:
        exc = ""
        m0 = re.search(r"([\w.$]+(?:Exception|Error))\b", text)
        if m0:
            exc = m0.group(1).rsplit(".", 1)[-1]
        caught = []
        for node, ln in frames[1:]:
            v = g.n[node]
            txt = _filetext(g, v["file"])
            for k in range(max(ln, v["line"]), min(v["end"], len(txt)) + 1):
                mc = re.search(r"catch\s*\(\s*([\w.| ]+?)\s+\w+\s*\)|\bcatch\s*(\(\s*\w+(?:\s*:\s*\w+)?\s*\))?\s*\{|\.catch\((\s*)", txt[k - 1])
                if mc:
                    body = " ".join(t.strip() for t in txt[k:k + 3])
                    caught.append(f"{v['name']} catches {mc.group(1) or 'errors'} at :{k}: {body[:140]}")
                    break
        if caught:
            lines.append("on the way out (" + (exc or "exception") + " may be one of these): ")
            lines += ["    " + c for c in caught]
        top, tl = frames[-1]
        tv = g.n[top]
        txt = _filetext(g, tv["file"])
        if not tv["file"].endswith((".java", ".kt")):  # skip the rest of the failing statement
            depth = 0
            for k in range(tl - 1, min(tv["end"], len(txt))):
                depth += txt[k].count("(") + txt[k].count("{") + txt[k].count("[") - txt[k].count(")") - txt[k].count("}") - txt[k].count("]")
                if depth <= 0:
                    tl = k + 1
                    break
        after = [t.strip() for t in txt[tl:min(tl + 4, tv["end"])] if t.strip()][:3]
        if after and all(re.fullmatch(r"[})\];]+", a) for a in after):
            after = ["nothing more (the failing call is its last statement)"]
        if after:
            lines.append(f"after the call, {tv['short']} does: " + " ".join(after)[:200])
        eps = tv["entries"]
        lines.append("entry points that reach the outermost project frame: " +
                     (", ".join(g.n[e]["label"] for e in eps[:8]) + (f" +{len(eps) - 8}" if len(eps) > 8 else "") if eps else "none (framework-called)"))
    else:
        lines.append("no frame matches a function in this index")
    emit(args, {"frames": [f for f, _ in frames]}, "\n".join(lines))


def main(argv=None):
    import signal
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # `gw ... | head` ends quietly
    ap = argparse.ArgumentParser(prog="gw", description="graphwine: a 2D function map of a service, for agents")
    from . import __version__
    ap.add_argument("--version", action="version", version=f"graphwine {__version__}")
    ap.add_argument("-C", help="run as if started in this directory")
    ap.add_argument("--json", action="store_true", help="machine output")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, *opts):
        p = sub.add_parser(name, help=help)
        p.set_defaults(fn=fn)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        p.add_argument("--all", action="store_true", help="no caps")
        for o in opts:
            o(p)
        return p

    ref = lambda p: p.add_argument("ref", help="id, Class.method, method, or entry label like 'GET /owners'")
    depth = lambda d: (lambda p: p.add_argument("-d", type=int, default=d, help="depth"))
    norg = lambda p: p.add_argument("--no-rg", action="store_true", help="skip the ripgrep cross-check")
    p = add("index", cmd_index, "build or refresh the index for a service directory")
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("--lib", action="append", help="extra source dir (shared module); only what the service reaches is kept")
    p.add_argument("--force", action="store_true")
    add("stats", cmd_stats, "size of the graph")
    p = add("find", cmd_find, "search functions by name, signature or summary", lambda p: p.add_argument("q", nargs="+"),
            lambda p: p.add_argument("--in", dest="inn", help="class, file or package"),
            lambda p: p.add_argument("--kind", help="entry|fn|ext|test|db|http|queue"),
            lambda p: p.add_argument("-n", type=int))
    p = add("node", cmd_node, "one card per function: signature, what it does, callers, calls", lambda p: p.add_argument("ref", nargs="+"))
    add("src", cmd_src, "print just this function's source", ref)
    add("ls", cmd_ls, "functions in a class, file or package", lambda p: p.add_argument("target"),
        lambda p: p.add_argument("--callers", action="store_true"), lambda p: p.add_argument("--calls", action="store_true"),
        lambda p: p.add_argument("--public", action="store_true"), lambda p: p.add_argument("--fields", action="store_true"),
        lambda p: p.add_argument("--sort", choices=["line", "fanin"], default="line"))
    add("callers", cmd_callers, "who calls this (with a ripgrep cross-check)", ref, depth(1), norg)
    add("callees", cmd_callees, "what this calls", ref, depth(1))
    add("trace", cmd_trace, "call tree down from an entry point or function", ref, depth(8))
    add("path", cmd_path, "shortest call path between two functions", lambda p: p.add_argument("a"), lambda p: p.add_argument("b"))
    add("touches", cmd_touches, "entry points that reach a table, mapper, cache or remote service (db|redis|http|queue or a name)",
        lambda p: p.add_argument("q", nargs="+"), lambda p: p.add_argument("--writes", action="store_true"),
        lambda p: p.add_argument("--reads", action="store_true"))
    add("impact", cmd_impact, "what is affected if this changes: fns, entry points, tests", lambda p: p.add_argument("ref", nargs="+"), depth(0), norg)
    add("tests", cmd_tests, "tests that reach this function", ref)
    add("changed", cmd_changed, "impact of functions changed in a git diff", lambda p: p.add_argument("range", nargs="?"), depth(0), norg)
    add("takes", lambda a: cmd_types(a, "takes"), "functions with a parameter of this type", lambda p: p.add_argument("type"))
    add("returns", lambda a: cmd_types(a, "returns"), "functions that return this type", lambda p: p.add_argument("type"))
    add("entries", cmd_entries, "entry points: HTTP, queues, schedules, events, tools, main",
        lambda p: p.add_argument("--kind"))
    add("loose", cmd_loose, "functions no entry point reaches")
    add("recursion", cmd_recursion, "functions that call themselves: what stops them, rough cost, risks",
        lambda p: p.add_argument("text", nargs="?"))
    p = add("grep", cmd_grep, "search code text; hits come back as the functions and entry points they are in",
            lambda p: p.add_argument("pattern", nargs="+"), lambda p: p.add_argument("-F", action="store_true", help="fixed string"),
            lambda p: p.add_argument("-i", action="store_true"), lambda p: p.add_argument("-w", action="store_true"),
            lambda p: p.add_argument("--code", action="store_true", help="java only, skip xml/yml"),
            lambda p: p.add_argument("--in", dest="inn", help="class, file or package"))
    add("uses", cmd_uses, "where a type, Class.field, CONSTANT or config.key is used, by function and entry point",
        lambda p: p.add_argument("what"))
    add("apis", cmd_apis, "every HTTP API: route, handler, request and response types", lambda p: p.add_argument("q", nargs="*"))
    add("ext", cmd_ext, "every external system called: tables, caches, remote HTTP, queues", lambda p: p.add_argument("q", nargs="*"))
    add("stack", cmd_stack, "map a pasted stack trace (stdin or file) to functions and entry points",
        lambda p: p.add_argument("file", nargs="?"))
    p = add("serve", cmd_serve, "open the 2D map in a browser", lambda p: p.add_argument("--port", type=int, default=7878))
    p = add("export", cmd_export, "write the map as one static HTML file", lambda p: p.add_argument("out"),
            lambda p: p.add_argument("dirs", nargs="*"), lambda p: p.add_argument("--title", default="graphwine"))
    p = add("hook-run", lambda a: __import__("graphwine.hook", fromlist=["x"]).hook_run(a.kind), "(used by the hooks)",
            lambda p: p.add_argument("kind"))
    p = add("setup", cmd_setup, "one step: index the repo's services, CLAUDE.md block, Claude Code hooks, git hooks",
            lambda p: p.add_argument("dirs", nargs="*", help="service folders (default: detect them)"),
            lambda p: p.add_argument("--dry-run", action="store_true", help="show what it would do"),
            lambda p: p.add_argument("--remove", action="store_true", help="take out the CLAUDE.md block and all hooks"),
            lambda p: p.add_argument("--force", action="store_true", help="re-parse every file"),
            lambda p: p.add_argument("--no-claude-md", action="store_true"),
            lambda p: p.add_argument("--no-hook", action="store_true"),
            lambda p: p.add_argument("--no-git-hooks", action="store_true"))
    p = add("skill", cmd_skill, "install the /graphwine skill for Claude Code (runs gw setup for you)",
            lambda p: p.add_argument("action", choices=["install", "remove", "show"]),
            lambda p: p.add_argument("--scope", choices=["user", "project"], default="user"))
    add("instructions", cmd_instructions, "print the agent instruction block (for AGENTS.md or another agent)",
        lambda p: p.add_argument("dirs", nargs="*"))
    p = add("hook", cmd_hook, "install or remove the optional Claude Code hint hook",
            lambda p: p.add_argument("action", choices=["install", "remove", "show"]),
            lambda p: p.add_argument("--scope", choices=["project", "user"], default="project"))
    args = ap.parse_args(argv)
    if not hasattr(args, "json"):
        args.json = False
    args.fn(args)


if __name__ == "__main__":
    main()
