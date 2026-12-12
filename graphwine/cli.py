"""gw: query the vine. Output is plain, short text by default; --json for tools."""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict, deque

from . import build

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


def load(args):
    root = find_root(args.C or ".")
    if root is None:
        fail("no graphwine index here. Run: gw index <service-dir>")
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
    loose = sum(1 for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] != "acc")
    return (f"{os.path.basename(g.root)}: {st['files']} files, {st['types']} types, {k['entry']} entries, "
            f"{k['fn']} fns ({loose} loose, {k['acc']} accessors hidden), {k['ext']} externals, {k['test']} tests, "
            f"{sum(len(v) for v in g.out.values())} edges")


def cmd_stats(args):
    g = load(args)
    st = json.loads(g.con.execute("select v from meta where k='stats'").fetchone()[0])
    emit(args, st, stats_line(g) + f"\nlibrary calls left out: {st['unresolved']} (getters, JDK, Spring APIs)")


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
    lines = [head, "  " + v["sig"]]
    if v["file"]:
        lines.append(f"  {g.path(v['file'], v['line'], v['end'])}" + (f"  in {c['kind']} {c['name']} ({c['pkg']})" if c else ""))
    if v["summary"]:
        lines.append("  does: " + v["summary"])
    ins = [e for e in g.inn[i]]
    outs = [e for e in g.out[i]]
    nt = g.con.execute("select count(*) from tests where fn=?", (i,)).fetchone()[0]
    ent = [g.n[e]["label"] for e in v["entries"] if e != i]
    lines.append(f"  reached from {len(v['entries'])} entr{'y' if len(v['entries']) == 1 else 'ies'}" +
                 (": " + ", ".join(ent[:4]) + (" …" if len(ent) > 4 else "") if ent else "") +
                 f" · callers {len({e['src'] for e in ins})} · calls {len({e['dst'] for e in outs})} · tests {nt}")
    lim = 30 if full else 6
    if ins:
        lines.append("  callers: " + ", ".join(fmt_edge(g, e, "src") for e in ins[:lim]) + (f", +{len(ins) - lim}" if len(ins) > lim else ""))
    if outs:
        lines.append("  calls: " + ", ".join(fmt_edge(g, e, "dst") for e in outs[:lim]) + (f", +{len(outs) - lim}" if len(outs) > lim else ""))
    if v["tags"].get("throws"):
        lines.append("  throws: " + ", ".join(v["tags"]["throws"]))
    if v["tags"].get("inherited"):
        lines.append("  inherited from: " + ", ".join(v["tags"]["inherited"]))
    return "\n".join(lines)


def fmt_edge(g, e, side):
    j = e[side]
    s = f"{g.n[j]['name']} {j}"
    if g.n[j]["kind"] == "ext":
        s += f" [{KTAG.get(g.n[j]['sub'], 'ext')}]"
    marks = ("?" if e["conf"] != "exact" else "") + (" (if)" if e["cond"] else "") + (" (impl)" if e["kind"] == "dispatch" else "")
    return s + marks + (f" :{e['line']}" if side == "src" and e["kind"] != "dispatch" else "")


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
    with open(os.path.join(g.root, v["file"]), encoding="utf8", errors="replace") as fh:
        lines = fh.read().splitlines()
    body = lines[v["line"] - 1:v["end"]]
    if args.json:
        emit(args, {"id": i, "file": v["file"], "line": v["line"], "src": "\n".join(body)}, "")
    else:
        print(f"// {g.path(v['file'], v['line'], v['end'])}")
        print("\n".join(body))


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
        lines = [f"package {cs[0]['pkg']}: {len(cs)} types"]
        for c in sorted(cs, key=lambda c: c["name"]):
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
    for c in sorted(cs, key=lambda c: c["line"]):
        an = " ".join("@" + a[0] for a in json.loads(c["annots"]))
        ext = json.loads(c["ext"]) + json.loads(c["impl"])
        out.append(f"{c['kind']} {c['fqn']} {c['id']}  {g.path(c['file'], c['line'], c['end'])}" + (f"  {an}" if an else "") +
                   (f"  : {', '.join(ext)}" if ext else ""))
        if args.fields:
            out.append("  fields: " + ", ".join(f"{t} {n}" for n, t in json.loads(c["fields"]).items()))
    for v in fns:
        s = f"  {v['id']} {v['sig']}" + (f"  <{v['label']}>" if v["kind"] == "entry" else "") + \
            (f" [{v['sub']}]" if v["kind"] == "ext" else "") + f"  :{v['line']}"
        fi, fo = len({e["src"] for e in g.inn[v["id"]]}), len({e["dst"] for e in g.out[v["id"]]})
        if fi or fo:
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
    seen = {i: (0, None)}
    q = deque([i])
    while q:
        x = q.popleft()
        d = seen[x][0]
        if depth and d >= depth:
            continue
        for e in (g.inn[x] if side == "src" else g.out[x]):
            y = e[side]
            if e["kind"] in kinds and y not in seen:
                seen[y] = (d + (0 if e["kind"] == "dispatch" else 1), e)
                q.append(y)
    return seen


def tree(g, i, side, depth, args):
    lines, seen = [], set()
    count = [0]
    lim = None if args.all else 60

    def rec(x, d, prefix):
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
            marks = ("?" if e["conf"] != "exact" else "") + (" (if)" if e["cond"] else "")
            kind = " (impl)" if e["kind"] == "dispatch" else ""
            line = f":{e['line']}" if e["kind"] != "dispatch" else ""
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
                rec(y, d + 1, prefix + "  ")
    seen.add(i)
    rec(i, 0, "  ")
    if lim and count[0] >= lim:
        lines.append(f"  … cut at {lim} lines (--all, or -d smaller)")
    return lines


def rg_check(g, i):
    """Text hits of the name that the graph did not account for: calls it could not type."""
    v = g.n[i]
    name = v["short"] if v["sub"] != "ctor" else v["name"].split(".")[-2]
    if not shutil_which("rg") or not name.isidentifier():
        return None
    roots = [r[0] for r in json.loads(g.con.execute("select v from meta where k='roots'").fetchone()[0])]
    pat = rf"\bnew\s+{name}\s*[(<]" if v["sub"] == "ctor" else rf"(\.|^|[^\w.]){name}\s*\(|::{name}\b"
    try:
        out = subprocess.run(["rg", "-n", "--no-heading", "-g", "*.java", "-e", pat] + roots,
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
    extra = []
    for ln in out.splitlines():
        m = re.match(r"(.+?):(\d+):(.*)", ln)
        if not m:
            continue
        rel = os.path.relpath(m.group(1), g.root)
        no = int(m.group(2))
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
    if ents:
        lines.append("entry points:")
        es, more = cap(sorted(ents, key=lambda k: g.n[k]["label"]), args, 25)
        w = max(len(g.n[k]["label"]) for k in es)
        lines += [f"  {g.n[k]['label']:<{w}}  {g.n[k]['name']} {k}" for k in es] + ([more] if more else [])
    mids = sorted([k for k in fns if g.n[k]["kind"] != "entry"], key=lambda k: (up[k][0], g.n[k]["name"]))
    if mids:
        ms, more = cap(mids, args, 15)
        lines.append("via: " + ", ".join(f"{g.n[k]['name']}" for k in ms) + (f" {more.strip()}" if more else ""))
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
        diff = subprocess.run(["git", "-C", g.root, "diff", "-U0", rng, "--", "*.java"], capture_output=True, text=True).stdout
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


def cmd_loose(args):
    g = load(args)
    ls = [v for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] not in ("acc",)]
    ls.sort(key=lambda v: (v["file"], v["line"]))
    shown, more = cap(ls, args, 30)
    emit(args, shown, f"{len(ls)} fns no entry point reaches (dead, framework-called, or called through a library):\n" +
         "\n".join(f"  {v['id']} {v['name']}  {g.path(v['file'], v['line'], short=True)}" + (f"  ←{len(g.inn[v['id']])}" if g.inn[v["id"]] else "") for v in shown) + ("\n" + more if more else ""))


def cmd_serve(args):
    from . import serve
    root = find_root(args.C or ".")
    if root is None:
        fail("no graphwine index here. Run: gw index <service-dir>")
    serve.serve(root, args.port)


def cmd_export(args):
    from . import serve
    roots = [find_root(r) or fail(f"no index in {r}") for r in (args.dirs or [args.C or "."])]
    serve.export(roots, args.out, args.title)
    print(f"wrote {args.out}")


def cmd_hook(args):
    from . import hook
    print(hook.run(args.action, args.scope))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gw", description="graphwine: a 2D function map of a service, for agents")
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
    add("impact", cmd_impact, "what is affected if this changes: fns, entry points, tests", lambda p: p.add_argument("ref", nargs="+"), depth(0), norg)
    add("tests", cmd_tests, "tests that reach this function", ref)
    add("changed", cmd_changed, "impact of functions changed in a git diff", lambda p: p.add_argument("range", nargs="?"), depth(0), norg)
    add("takes", lambda a: cmd_types(a, "takes"), "functions with a parameter of this type", lambda p: p.add_argument("type"))
    add("returns", lambda a: cmd_types(a, "returns"), "functions that return this type", lambda p: p.add_argument("type"))
    add("entries", cmd_entries, "entry points: HTTP, queues, schedules, events, tools, main",
        lambda p: p.add_argument("--kind"))
    add("loose", cmd_loose, "functions no entry point reaches")
    p = add("serve", cmd_serve, "open the 2D map in a browser", lambda p: p.add_argument("--port", type=int, default=7878))
    p = add("export", cmd_export, "write the map as one static HTML file", lambda p: p.add_argument("out"),
            lambda p: p.add_argument("dirs", nargs="*"), lambda p: p.add_argument("--title", default="graphwine"))
    p = add("hook-run", lambda a: __import__("graphwine.hook", fromlist=["x"]).hook_run(a.kind), "(used by the hooks)",
            lambda p: p.add_argument("kind"))
    p = add("hook", cmd_hook, "install or remove the optional Claude Code hint hook",
            lambda p: p.add_argument("action", choices=["install", "remove", "show"]),
            lambda p: p.add_argument("--scope", choices=["project", "user"], default="project"))
    args = ap.parse_args(argv)
    if not hasattr(args, "json"):
        args.json = False
    args.fn(args)


if __name__ == "__main__":
    main()
