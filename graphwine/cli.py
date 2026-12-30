"""gw: query the vine. Output is plain, short text by default; --json for tools."""
import gc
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
from .services import label_routes
from .paths import relpath

KTAG = {"db": "db", "http": "http", "queue": "queue", "llm": "llm", "cache": "redis"}
FLOW = ("call", "dispatch", "async", "db", "http", "queue")


class G:
    """Read-only view over graph.db."""

    def __init__(self, root, con):
        self.root, self.con = root, con
        con.row_factory = sqlite3.Row
        gc.disable()  # every row stays in memory: collecting while they load only costs time
        try:
            self._load(con)
        finally:
            gc.freeze()
            gc.enable()

    def _load(self, con):
        self.n = {r["id"]: dict(r) for r in con.execute("select * from nodes")}
        for v in self.n.values():
            for k in ("params", "entries", "tags"):
                v[k] = json.loads(v[k]) if v[k] != "[]" else []
        no = frozenset()
        self.out, self.inn = defaultdict(list), defaultdict(list)
        for r in con.execute("select * from edges"):
            e = dict(r)
            e["req"] = frozenset(x for x in e["req"].split(",") if x) if e.get("req") else no
            e["off"] = frozenset(x for x in e["off"].split(",") if x) if e.get("off") else no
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
        p = rel_cwd(self.root, rel)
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

    def declared(self, i):
        """' (config/routes.rb:12)': where the route or schedule of an entry point is written."""
        d = self.n[i]["tags"].get("decl")
        return " (" + ", ".join(self.path(f, ln) for f, ln in d) + ")" if d else ""

    def nm(self, i):
        return f"{self.n[i]['name']} {i}{self.tag(i)}" + (" [reflection: callees hidden]" if self.n[i]["tags"].get("reflect") else "")

    # ---- lookup ----
    def resolve(self, ref, kinds=None, many=False):
        ref = ref.strip()
        if ref in self.n:
            return [ref]
        nodes = [v for v in self.n.values() if kinds is None or v["kind"] in kinds]
        if re.match(r"[\w\\]+(::|#|->|\\)[^\s/]+$", ref):  # Api::OrdersController#pay, Store::new, App\\Models\\Order->total
            ref = re.sub(r"::|#|->|\\", ".", re.sub(r"\(.*", "", ref))
        rm = re.match(r"(?:([A-Za-z]+) +)?(/\S*)$", ref)

        def route(v):  # 'POST /login' for a handler labelled 'GET|POST /login, /signin', and /items for /items/
            if not rm or v["kind"] != "entry" or g_kind(self, v) not in ("http", "grpc"):
                return False
            paths = [p.rstrip("/") for verbs, p in label_routes(v["label"]) if p[:1] == "/" and (not rm.group(1) or verbs & {"ANY", rm.group(1).upper()})]
            return fits(rm.group(2).rstrip("/"), paths)

        def route_as(how):
            def t(v):
                nonlocal fits
                fits = how
                return route(v)
            return t
        fits = lambda want, paths: want in paths
        # /orders/:id, /orders/<int:id>, /orders/[id] and /orders/12 are all /orders/{order_id}
        shape = lambda p, num=False: "/".join("{}" + re.sub(r".*\}", "", s) * (s[:1] == "{") if re.match(r"[:{<\[$*]", s) or num and s.isdigit() else s for s in p.split("?")[0].split("/"))
        tries = [
            lambda v: v["label"] == ref or v["label"].endswith(" " + ref) or v["kind"] == "entry" and ", " in v["label"] and any(
                p == ref or p.endswith(" " + ref) for p in v["label"].split(", ")),
            route_as(lambda want, paths: want in paths),
            route_as(lambda want, paths: shape(want) in [shape(p) for p in paths]),
            route_as(lambda want, paths: shape(want, True) in [shape(p) for p in paths]),
            route_as(lambda want, paths: len(want) > 1 and any(shape(p).endswith(shape(want, True)) for p in paths)),  # without the /api it is mounted under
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
            near = self.similar(ref)
            words = [w for w in re.split(r"[^\w-]+", ref.partition("/")[2]) if len(w) > 2 and not w.isdigit()] if "/" in ref else []
            if words:
                hit = [(sum(w in v["label"] for w in words), v["label"]) for v in self.n.values() if v["kind"] == "entry" and "/" in v["label"]]
                near = [x for n, x in sorted(hit, key=lambda h: (-h[0], len(h[1]))) if n][:6] or near
                if near and "/" in near[0]:
                    fail(f"no route matches '{ref}'. Close routes: {', '.join(near)}")
            fail(f"no function matches '{ref}'. " + (f"Close names: {', '.join(near)}" if near else f"Try: gw find {ref}"))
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

    def similar(self, ref, k=5):
        """Names spelled almost like ref, for a typo or a half-remembered name."""
        import difflib
        low = ref.lower()
        names = {}
        for v in self.n.values():
            if v["kind"] in ("fn", "entry") and v["sub"] != "acc":
                names.setdefault((v["name"] if "." in ref else v["short"]).lower(), v["name"])
        for c in self.c.values():
            if c["kind"] not in ("module", "test"):
                names.setdefault(c["name"].lower(), c["name"])
        return [names[x] for x in difflib.get_close_matches(low, names, n=k, cutoff=0.7)]

    def many(self, ref, kinds=None):
        """Like one(), but a name that matches overloads of one method (same class, same name) gives all of them,
        so `gw callers RedisService.del` answers for every del instead of asking for an id."""
        hits = self.resolve(ref, kinds)
        if len(hits) > 1 and all(self.n[h]["kind"] in ("fn", "entry") for h in hits) \
                and len({(self.n[h]["owner"], self.n[h]["short"]) for h in hits}) == 1:
            return hits
        return [self.one(ref, kinds)]

    def class_of(self, ref):
        """The class a name means, when no function has that name: `gw callers Order` asks about the class."""
        kind, cs = self.container(ref)
        cs = [c for c in cs if c["kind"] not in ("module", "test") and ref in (c["id"], c["fqn"], c["name"], c["name"].split(".")[-1])]
        if len(cs) != 1 or any(ref in (v["name"], v["short"]) and v["kind"] != "ext" and not re.search(r"#<(init|view)>", v["key"]) for v in self.n.values()):
            return None
        return cs[0]

    def members(self, c):
        ids = {c["id"]} | {x["id"] for x in self.c.values() if x["parent"] == c["id"]}
        return [v["id"] for v in self.n.values() if v["owner"] in ids and v["kind"] != "ext"]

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


def rel_cwd(root, rel):
    """A file path as the caller can open it: relative to the current folder (where the agent runs gw), with / separators.
    Paths in the index are relative to the service folder, and a shared module's start with ../, so printing them as stored
    sends a reader at the repo root to the wrong place."""
    p = os.path.normpath(os.path.join(root, rel))
    r = relpath(p)
    if r.startswith("../../.."):
        r = p
    return r.replace("\\", "/")


JSON = [False]  # --json: errors are JSON too, so a caller that parses the answer can read why there is none


def fail(msg):
    print(json.dumps({"error": msg}) if JSON[0] else msg)
    sys.exit(2)


def g_kind(g, v):
    return g.ent.get(v["id"], {}).get("kind")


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
        if relpath(base, top).count("/") >= depth - 1:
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
             "\n".join(f"  gw -C {shlex.quote(relpath(b))} ..." for b in below))
    return None


def load(args):
    root = pick_root(args.C or ".")
    if root is None:
        fail("no graphwine index here. Run: gw setup (or gw index <service-dir>)")
    con, n = build.ensure(root)
    if n:
        print(f"(reindexed {n} changed file{'s' if n != 1 else ''})", file=sys.stderr)
    args._root = root
    return G(root, con)


def _with_paths(x, root):
    """JSON: next to every "file" (relative to the service folder, as stored) add "path", relative to the current folder."""
    if isinstance(x, dict):
        out = {k: _with_paths(v, root) for k, v in x.items()}
        if isinstance(x.get("file"), str) and x["file"] and "path" not in x:
            out["path"] = rel_cwd(root, x["file"])
        return out
    if isinstance(x, list):
        return [_with_paths(v, root) for v in x]
    return x


def emit(args, data, text):
    if args.json:
        root = getattr(args, "_root", None)
        print(json.dumps(_with_paths(data, root) if root else data, indent=None, default=str))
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
    if args.background:  # after an edit: get the index ready before the next question
        try:
            build.ensure(root, background=True)
        except build.Superseded:
            pass
        return
    con, n = build.ensure(root, libs=args.lib, force=args.force)
    g = G(root, con)
    print(stats_line(g) + f" | indexed {n} files in {int((time.time() - t) * 1000)} ms")


def stats_line(g):
    st = json.loads(g.con.execute("select v from meta where k='stats'").fetchone()[0])
    k = defaultdict(int)
    for v in g.n.values():
        k["acc" if v["sub"] == "acc" else v["kind"]] += 1
    k["test"] -= sum(1 for v in g.n.values() if v["kind"] == "test" and v["sub"] == "helper")
    loose = sum(1 for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] != "acc" and not v["tags"].get("role") and not dunder(v))
    conf = sum(1 for v in g.n.values() if v["tags"].get("role"))
    return (f"{os.path.basename(g.root)}: {st['files']} files, {st['types']} types, {k['entry']} entries, "
            f"{k['fn']} fns ({loose} loose, " + (f"{conf} Spring config, " if conf else "") + f"{k['acc']} accessors hidden), {k['ext']} externals, {k['test']} tests, "
            f"{sum(len(v) for v in g.out.values())} edges")


def dunder(v):
    """__str__, __eq__ ...: Python itself calls these."""
    return v["short"].startswith("__") and v["short"].endswith("__") and v["file"].endswith(".py")


def cmd_stats(args):
    g = load(args)
    st = json.loads(g.con.execute("select v from meta where k='stats'").fetchone()[0])
    row = g.con.execute("select v from meta where k='skipped'").fetchone()
    bad = {rel_cwd(g.root, relpath(p, g.root)): why for p, why in (json.loads(row[0]) if row else {}).items()}
    emit(args, dict(st, skipped=bad), stats_line(g) + f"\nlibrary calls left out: {st['unresolved']} (getters, standard library and framework calls)" +
         (f"\nfiles not indexed ({len(bad)}): " + "; ".join(f"{p} ({why})" for p, why in list(bad.items())[:10]) if bad else ""))


_BOUND = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[._/\\\s:#$-]+")


def _words_start(name, ql):
    """Lowercased positions where a word starts in name: after . _ / - : or at a camelCase hump."""
    starts = {0} | {m.end() for m in _BOUND.finditer(name)}
    low = name.lower()
    return any(low.startswith(ql, k) for k in starts)


def find_rank(names, q):
    """How well q names something: 0 exact, 1 exact ignoring case, 2 last part (Class.method -> method, route path),
    3 prefix, 4 starts at a word or camelCase boundary, 5 anywhere in the name, 6 every word of q in the name. None: no match."""
    ql = q.lower()
    toks = q.lower().split()
    best = None
    for nm in names:
        if not nm:
            continue
        low = nm.lower()
        label = re.match(r"^[A-Z][A-Z_]+ ", nm)  # an entry or external label: 'GET /owners', 'REDIS get'
        last = nm.split(" ", 1)[1] if label else re.split(r"[.#]", nm)[-1]
        if nm == q:
            r = 0
        elif low == ql:
            r = 1
        elif last.lower() == ql or low.endswith("." + ql) or (label and last.lower().endswith(ql) and ql.startswith("/")):
            r = 2
        elif low.startswith(ql) or last.lower().startswith(ql):
            r = 3
        elif _words_start(nm, ql):
            r = 4
        elif ql in low:
            r = 5
        elif len(toks) > 1 and all(t in low for t in toks):
            r = 6
        else:
            continue
        best = r if best is None else min(best, r)
    return best


KORDER = {"entry": 0, "class": 1, "fn": 2, "ext": 3, "test": 4}


def cmd_find(args):
    """Search the graph's own names: functions, classes, routes and external systems. Not file contents: that is grep."""
    g = load(args)
    scope = g.in_scope(args.inn)
    q = " ".join(args.q).strip()
    pathish = "/" in q.replace("\\", "/") and not re.match(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|ANY)\s", q, re.I)
    qp = q.replace("\\", "/").strip("/")
    want = args.kind
    found = []  # (is test, rank, kind order, name length, name, is_class, id)
    if want != "class":
        for i, v in g.n.items():
            if v["sub"] == "acc" and not args.all:
                continue
            if want and v["kind"] != want and v["sub"] != want:
                continue
            if scope and v["owner"] not in scope:
                continue
            # a dotted query names Class.method; a bare one names the method, so a class prefix doesn't list every method in it
            names = [v["name"]] if (re.search(r"[.#]", q) and not pathish) or " " in q else [v["short"]]
            if v["kind"] in ("entry", "ext"):
                names.append(v["label"])
            r = find_rank(names, q)
            if r is None and pathish and v["kind"] in ("entry", "ext") and qp and qp in v["label"]:
                r = 5  # a route or URL that holds the path fragment
            if r is not None:
                found.append((v["kind"] == "test", r, KORDER.get(v["kind"], 5), len(v["name"]), v["name"], False, i))
    if not want or want == "class":
        for cid, c in g.c.items():
            if scope and cid not in scope:
                continue
            r = find_rank([c["name"].split(".")[-1], c["name"], c["fqn"]], q)
            if r is None and pathish and qp and qp in c["file"].replace("\\", "/"):
                r = 5  # a class in a folder or file whose path holds the fragment
            if r is not None:
                found.append((c["kind"] == "test", r, KORDER["class"], len(c["name"]), c["name"], True, cid))
    if found:
        top = min(f[1] for f in found)
        # loose matches only when nothing matched well: a substring hit never buries an exact one
        found = [f for f in found if f[1] <= max(top, 4)] if top <= 3 else found
    found.sort()
    ntest = 0
    if want != "test" and not args.all and any(not f[0] for f in found):
        # tests last, and as a count when real code matched: they fill the list and rarely answer "where is X"
        ntest = sum(1 for f in found if f[0])
        found = [f for f in found if not f[0]]
    shown, more = cap(found, args, 10)
    if ntest:
        more = (more + "\n" if more else "") + f"  +{ntest} test{'s' if ntest != 1 else ''} (gw find {q} --kind test, or gw tests FN)"

    def line(f):
        if f[5]:
            c = g.c[f[6]]
            return f"{c['kind']} {c['name']}  {g.path(c['file'], c['line'], short=True)}  ({c['nfn']} fns)"
        i = f[6]
        v = g.n[i]
        return f"{g.nm(i)}  {g.path(v['file'], v['line'], short=True)}" + (f"  — {v['summary'][:70]}" if v["summary"] else "")
    data = [dict(g.c[f[6]], container=True) if f[5] else g.n[f[6]] for f in shown]
    if not found:
        near = g.similar(q)
        text = f"nothing in the graph is named like '{q}'" + (f". Close names: {', '.join(near)}" if near else
                                                                " (gw find matches function, class, route and external names; use grep for text in files)")
    else:
        text = "\n".join(line(f) for f in shown) + ("\n" + more if more else "")
    emit(args, data, text)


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
    if v["file"].endswith(".py"):
        return look.py_if(txt, lo, line)
    if v["file"].endswith(".go"):
        return look.go_if(txt, lo, line)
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
    if v["file"].endswith(".py"):
        m = re.search(r"\w\(.*\)\s+if\s+(.+?)\s+else\b", t)
        return m.group(1)[:80] if m else ""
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
    ids = [i for r in args.ref for i in g.many(r)]
    emit(args, [dict(g.n[i], callers=g.inn[i], calls=g.out[i]) for i in ids], "\n".join(card(g, i, args.all) for i in ids))


def cmd_src(args):
    """The source of one or more functions (several names in one call; overloads of a name all come back)."""
    g = load(args)
    ids = []
    for r in args.ref:
        for i in g.many(r):
            # an interface method has no body: show what runs, its implementations (a few)
            impl = [e["dst"] for e in g.out[i] if e["kind"] == "dispatch"] if g.n[i]["sub"] == "abstract" else []
            ids += [x for x in ([i] + impl[:3]) if x not in ids]
    out, docs = [], []
    for i in ids:
        v = g.n[i]
        if not v["file"]:
            out.append(f"// {v['name']} is external; no source")
            continue
        lines = build.src_lines(os.path.join(g.root, v["file"]))
        body = lines[v["line"] - 1:v["end"]]
        docs.append({"id": i, "file": v["file"], "line": v["line"], "src": "\n".join(body)})
        out.append(f"// {g.path(v['file'], v['line'], v['end'])}\n" + "\n".join(body))
    if args.json:
        emit(args, docs[0] if len(docs) == 1 and len(args.ref) == 1 else docs, "")
    else:
        print("\n\n".join(out))


def full_sig(v):
    """Untruncated TS signature (inline object types and defaults kept); other languages unchanged."""
    if not v.get("file") or v["file"].endswith((".java", ".kt", ".py", ".go", ".cs", ".php", ".rs", ".rb", ".rake")) or not v.get("params") and "(" not in v["sig"]:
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
    if kind == "file" and cs[0]["file"].endswith(".go"):  # Go: a type's methods may sit in other files of the package
        here = {c["file"] for c in cs}
        fns = [v for v in g.n.values() if v["file"] in here and (args.all or v["sub"] != "acc")]
        fns.sort(key=key)
        for c in g.c.values():
            if c["id"] not in ids and any(v["owner"] == c["id"] for v in fns):
                cs.append(c)
    many = len({c["file"] for c in cs} | {v["file"] for v in fns if v["file"].endswith(".go")}) > 1
    at, body = {}, defaultdict(list)  # class -> where its functions go: under its own heading
    for c in sorted(cs, key=lambda c: c["line"]):
        an = " ".join("@" + a[0] for a in json.loads(c["annots"]) if not a[0].startswith("__"))
        ext = json.loads(c["ext"]) + json.loads(c["impl"])
        out.append(f"{c['kind']} {c['name']}" + (f" : {', '.join(ext)}" if ext else "") + (f"  {an}" if an else "") +
                   f"  {g.path(c['file'], c['line'], c['end'])}")
        ts_ = not c["file"].endswith((".java", ".kt", ".cs"))
        if args.fields or (ts_ and not c["nfn"] and c["kind"] in ("class", "interface")):
            fl = json.loads(c["fields"]).items()
            if fl and not (c["file"].endswith(".py") and c["name"].endswith(".Meta") and not args.fields):
                out.append("  fields: " + ", ".join((f"{n}{'?' if t.endswith('?') else ''}: {t.rstrip('?')}" if ts_ and t else n if ts_ else f"{t} {n}") for n, t in fl))
        at[c["id"]] = len(out)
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
        dest = body[v["owner"]] if args.sort != "fanin" and v["owner"] in at else out
        dest.append(s)
        if args.callers and g.inn[v["id"]]:
            dest.append("      ← " + ", ".join(fmt_edge(g, e, "src") for e in g.inn[v["id"]][:6]))
        if args.calls and g.out[v["id"]]:
            dest.append("      → " + ", ".join(fmt_edge(g, e, "dst") for e in g.out[v["id"]][:6]))
    for cid in sorted(body, key=lambda k: -at[k]):
        out[at[cid]:at[cid]] = body[cid]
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


TREE_LINES = 60


def tree(g, i, side, depth, args):
    """The calls below (or above) a function, one per line. A tree too long to print is cut by depth, not in the
    middle: what the function does itself matters more than the inside of its first helper."""
    lim = None if args.all else TREE_LINES
    lines, more = _tree(g, i, side, depth, args)
    if lim is None or len(lines) <= lim:
        return lines
    d = 1
    best, more = _tree(g, i, side, 1, args)
    while d + 1 < depth:
        ls, m = _tree(g, i, side, d + 1, args)
        if len(ls) > lim:
            break
        d, best, more = d + 1, ls, m
    if len(best) > lim:
        return best[:lim] + [f"  … {len(best) - lim} more lines (--all)"]
    if more:
        best.append(f"  … cut at depth {d}; + marks {more} functions that call more (gw {'callers' if side == 'src' else 'trace'} one of them, or --all)")
    return best


def around(g, i):
    """What a framework runs around every request to this action because a parent class says so: the edges are on the
    line the action is defined on and lead to another file."""
    v = g.n[i]
    if v["kind"] != "entry":
        return []
    return [e["dst"] for e in g.out[i] if e["line"] == v["line"] and e["kind"] == "call" and g.n[e["dst"]]["file"] not in (None, "", v["file"])]


def _tree(g, i, side, depth, args):
    lines, seen, files = [], set(), set()
    more, hide = [0], set()

    def at(rel, ln):
        """The path in full the first time a file comes up, its name after that."""
        if not rel:
            return ""
        p = g.path(rel, ln, short=rel in files)
        files.add(rel)
        return p

    def where(y, e):
        if e["kind"] == "dispatch":
            return at(g.n[y]["file"], g.n[y]["line"])
        if side == "src":
            ls = e.get("lines") or ([e["line"]] if e.get("line") else [])
            return at(g.n[y]["file"], ls[0] if ls else g.n[y]["line"]) + "".join(f", :{x}" for x in ls[1:])
        d = at(g.n[y]["file"], g.n[y]["line"])
        return L(e) + (f" → {d}" if d else "")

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
            tests = [e for e in flat if g.n[e["src"]]["kind"] == "test"]
            flat = [e for e in flat if g.n[e["src"]]["kind"] != "test"]
            flat.sort(key=lambda e: (g.n[e["src"]]["file"] or "", e["line"]))
            es = flat + (tests if args.all or len(tests) <= 3 else [])
            hidden = [] if args.all or len(tests) <= 3 else tests
        else:
            hidden = []
        for e in es:
            y = e[side]
            if x == i and y in hide:
                continue
            blocked = gate & (e.get("off", frozenset()) if side == "src" else e.get("req", frozenset()))
            if blocked:  # this caller passes the flag the call below needs as false or empty
                lines.append(f"{prefix}{g.n[y]['name']} {y} {L(e)} ✗ passes {', '.join(sorted(blocked))} as false/empty, so not this way")
                continue
            marks = ("?" if e["conf"] != "exact" else "") + (" (if)" if e["cond"] else "")
            kind = " (impl)" if e["kind"] == "dispatch" else ""
            if y == x:
                lines.append(f"{prefix}↻ calls itself {L(e)}" + (f" ({rec_info(g, x)['kind']})" if rec_info(g, x) else ""))
                continue
            if y in seen:
                lines.append(f"{prefix}{g.n[y]['name']} {y} ↺{marks}" + (f" {where(y, e)}" if side == "src" else ""))
                continue
            seen.add(y)
            dec = g.declared(y) if side == "src" else ""
            # interface method with one implementation: print both on one line, keep walking from the impl
            impls = [x for x in g.out[y] if x["kind"] == "dispatch"] if side == "dst" and g.n[y]["sub"] == "abstract" else []
            if len(impls) == 1 and impls[0]["dst"] not in seen:
                z = impls[0]["dst"]
                seen.add(z)
                text = f"{prefix}{g.n[y]['name']} ⇒ {g.nm(z)}{marks} {where(z, e)}".rstrip()
                y = z
            else:
                text = f"{prefix}{g.nm(y)}{dec}{kind}{marks} {where(y, e)}".rstrip()
            if d + 1 < depth:
                lines.append(text)
                rec(y, d + 1, prefix + "  ", e.get("req", frozenset()) if side == "src" else e.get("off", frozenset()))
            else:
                deeper = any(z[side] not in seen for z in (g.inn[y] if side == "src" else g.out[y]))
                more[0] += deeper
                lines.append(text + (" +" if deeper and side == "dst" else ""))
        if hidden:
            nf = len({g.n[e["src"]]["file"] for e in hidden})
            lines.append(f"{prefix}{len(hidden)} tests in {nf} file{'s' if nf != 1 else ''} (gw tests {g.n[x]['name']}, or --all)")
    seen.add(i)
    shared = around(g, i) if side == "dst" and not args.all else []
    if len(shared) > 2:
        seen.update(shared)
        lines.append("  around every request: " + ", ".join(f"{g.n[x]['name']} {x}" for x in shared) + " (--all shows inside)")
        hide.update(shared)
    rec(i, 0, "  ")
    return lines, more[0]


CODE_LINES = 260
AROUND = 10     # lines kept before a call in a long caller; half as many after it
UP_LINES = 16   # `gw callers` without -d goes up to the entry points as long as the answer stays this short


def up_depth(g, i, args, lim=UP_LINES):
    """How far up to go when nobody said: as many levels as fit, at least one."""
    if args.d is not None:
        return args.d
    best = 1
    for d in range(2, 9):
        ls, more = _tree(g, i, "src", d, args)
        if len(ls) > lim:
            break
        best = d
        if not more:
            break
    return best


def path_code(g, i, side, depth, args):
    """--code: the source of the functions in the tree, nearest first, so they need no separate reads. Long ones are
    cut, and what a request does before its action (filters, middleware) and tests are left out."""
    out, left, names = [], CODE_LINES, []
    shared = set(around(g, i)) if side == "dst" else set()
    shared = shared if len(shared) > 2 else set()
    dist, q, live, at = {i: 0}, deque([i]), set(), defaultdict(set)
    reach = walk(g, i, side, depth)
    while q:
        x = q.popleft()
        for e in g.out[x] if side == "dst" else g.inn[x]:
            y = e[side]
            if side == "src" and y in reach:
                at[y] |= set(e.get("lines") or [e["line"]])
            if y in reach and y not in dist and y not in shared:
                dist[y] = dist[x] + 1
                q.append(y)
    if side == "dst":  # what writes or triggers something comes before helpers that only read or format
        q = deque(x for x in dist if g.n[x]["kind"] == "ext" and ext_verb(g.n[x]) != "reads" or x != i and g.n[x]["kind"] == "entry")
        while q:
            x = q.popleft()
            if x not in live:
                live.add(x)
                q += [e["src"] for e in g.inn[x] if e["src"] in dist]
    for d, k in sorted((d + (0 if side == "src" or k in live or not d else 100), k) for k, d in dist.items()):
        v = g.n[k]
        if not v["file"] or v["kind"] == "test" or v["sub"] == "abstract":
            continue
        t = _filetext(g, v["file"])[v["line"] - 1:v["end"]]
        if len(t) <= (3 if d > 1 else 1) and d:  # the tree says all there is to a one-line helper
            continue
        if left <= 0:
            names.append(v["name"])
            continue
        near = [ln - v["line"] for ln in at[k] if ln and 0 <= ln - v["line"] < len(t)] if d else []
        if near and len(t) > AROUND * 4:  # a long caller: its first line and what is around the calls
            keep = sorted({0} | {x for ln in near for x in range(max(0, ln - AROUND), min(len(t), ln + AROUND // 2 + 1))})[:max(30, min(80, left))]
            out.append(f"// {v['name']}  {g.path(v['file'], v['line'], v['end'])}, around the call")
            for a, x in zip([-1] + keep, keep):
                out += ["…"] * (x > a + 1) + [f"{v['line'] + x} {t[x].rstrip()}"]
            left -= len(keep) + 1
            continue
        cap = max(30, min(80, left))
        out.append(f"// {v['name']}  {g.path(v['file'], v['line'], v['end'])}")
        out += [f"{v['line'] + k} {x.rstrip()}" for k, x in enumerate(t[:cap])]
        if len(t) > cap:
            out.append(f"… {len(t) - cap} more lines")
        left -= min(len(t), cap) + 1
    if names:
        out.append(f"// not shown: {', '.join(names[:12])}" + (f", +{len(names) - 12}" if len(names) > 12 else "") + " (gw src NAME ...)")
    return [""] + out if out else []


def unresolved_calls(g, i):
    """Calls the parser saw with this function's name and argument count that the graph could not tie to a type
    (receiver type unknown, raw types, reflection-ish code). From the index, not a text search: use grep for text."""
    v = g.n[i]
    if v["sub"] == "ctor" or not v["short"].isidentifier():
        return None
    try:
        rows = g.con.execute("select file, line, argc from sites where name=? and tgt='?'", (v["short"],)).fetchall()
    except sqlite3.OperationalError:
        return None
    n = len(v["params"])
    ts = v["file"].endswith(look.CODE_EXTS[2:])
    same = {(x["file"], x["line"]) for x in g.n.values() if x["short"] == v["short"]}
    out = []
    for rel, no, argc in sorted(tuple(r) for r in rows):
        if argc is not None and argc >= 0 and (argc > n if ts else argc != n):
            continue  # another function with this name: the argument count does not fit
        if (rel, no) in same:
            continue
        t = _filetext(g, rel)
        out.append((g.path(rel, no), (t[no - 1] if 0 < no <= len(t) else v["short"]).strip()[:80]))
    return out


def g_short(f):
    return os.path.basename(f)


def text_lines(extra, args):
    if extra is None:
        return []
    if not extra:
        return []
    out = [f"also {len(extra)} call{'s' if len(extra) != 1 else ''} with this name the graph could not tie to a type (receiver type unknown):"]
    for p, t in extra[: (None if args.all else 5)]:
        f, _, ln = p.rpartition(":")
        out.append(f"  {g_short(f)}:{ln}  {t}")
    if len(extra) > 5 and not args.all:
        out.append(f"  +{len(extra) - 5} more (--all)")
    return out


def import_lines(g, src, dst, names):
    """Lines of file src that import from dst."""
    words = [w for w in names.split(",") if w not in ("*", "default")]
    stem = os.path.splitext(os.path.basename(dst))[0]
    stem = os.path.basename(os.path.dirname(dst)) if stem in ("__init__", "index") else stem
    rx = re.compile(r"\b(import|from|require|export)\b")
    hits = []
    txt = _filetext(g, src)
    for k, s in enumerate(txt, 1):
        if rx.search(s) and (re.search(r"\b" + re.escape(stem) + r"\b", s) or any(re.search(r"\b" + re.escape(w.split(".")[-1]) + r"\b", s) for w in words)):
            hits.append(k)
    return hits


def cmd_importers(args):
    """Files that import a file, module or class."""
    g = load(args)
    ref = args.target.strip().rstrip("/")
    files = {r[0] for r in g.con.execute("select distinct dst from imports")} | {r[0] for r in g.con.execute("select distinct src from imports")} | \
        {c["file"] for c in g.c.values()}
    want = {f for f in files if f == ref or g.path(f) == ref} or {f for f in files if f.endswith("/" + ref)}
    c = None
    if not want and re.match(r"^[\w.]+$", ref):  # app.models, or a class
        p = ref.replace(".", "/")
        want = {f for f in files if re.search(r"(^|/)" + re.escape(p) + r"(/__init__\.py|/index\.\w+|\.\w+)$", f)}
        if not want:
            c = g.class_of(ref)
            want = {c["file"]} if c else set()
    if not want:
        fail(f"no file, module or class matches '{args.target}'")
    if len(want) > 1:
        fail(f"'{args.target}' matches {len(want)} files:\n" + "\n".join("  " + g.path(f) for f in sorted(want)[:12]))
    f = want.pop()
    rows = [tuple(r) for r in g.con.execute("select src, names from imports where dst=? order by src", (f,))]
    if c:
        rows = [(s, n) for s, n in rows if c["name"].split(".")[0] in n.split(",") or "*" in n.split(",")]
    lines = [f"{len(rows)} files import {c['name'] + ' from ' if c else ''}{g.path(f)}"]
    shown, more = cap(rows, args, 60)
    data = []
    for s, names in shown:
        ln = import_lines(g, s, f, names)
        lines.append(f"  {g.path(s)}" + (f":{ln[0]}" if ln else "") + f"  {names.replace(',', ', ')[:120]}")
    data = [{"file": s, "names": n.split(",")} for s, n in rows]
    if more:
        lines.append(more)
    if f.endswith(".java"):
        lines.append("(classes of the same package use it without an import: gw callers CLASS)")
    emit(args, data, "\n".join(lines))


def _above(g, k, args, lim):
    """Who calls a function that uses the class, up to the entry points, when that is short."""
    if g.n[k]["kind"] == "entry":
        return []
    d = args.d if args.d is not None else 8
    while d > 1:
        ls, _ = _tree(g, k, "src", d - 1, args)
        if args.d is not None or len(ls) <= lim:
            return ["  " + x for x in ls if not re.match(r"\s*\d+ tests? in ", x) and "[test]" not in x]
        d -= 1
    return []


def class_uses(g, args, c):
    """Who uses a class: functions that call its methods, query it or make one, what extends it, files that only import it."""
    own = set(g.members(c))
    short = c["name"].split(".")[-1]
    # a Django model is used through its manager: Order.objects.open() is a use of Order
    mgr = {}
    for t in json.loads(c["fields"]).values() if c["file"].endswith(".py") else ():
        for w in re.findall(r"\b([A-Z]\w*(?:Manager|QuerySet))\b", t):
            for x in g.c.values():
                if x["name"] == w and x["file"].endswith(".py"):
                    mgr.update({i: "objects." for i in g.members(x)})
    own |= set(mgr)
    tgt = own | {v["id"] for v in g.n.values() if v["kind"] == "ext" and v["name"].startswith(c["name"] + ".")}
    uses = defaultdict(dict)
    for i in tgt:
        for e in g.inn[i]:
            if e["src"] not in own and e["kind"] != "dispatch":
                nm = "." + mgr.get(i, "") + g.n[i]["short"] if g.n[i]["short"] != "<init>" else "new"
                uses[e["src"]].setdefault(nm + (" [db]" if g.n[i]["kind"] == "ext" else ""), []).extend(e["lines"])
    files = {r[0]: r[1] for r in g.con.execute("select src, names from imports where dst=?", (c["file"],)) if {c["name"].split(".")[0], "*"} & set(r[1].split(","))}
    here = os.path.dirname(c["file"])
    byfile = defaultdict(list)
    for v in g.n.values():
        if v["file"] and v["kind"] != "ext":
            byfile[v["file"]].append(v)
    for r in g.con.execute("select distinct file, line from sites where name=?", (short,)):
        if r[0] in files or r[0] == c["file"] or (r[0].endswith(".java") and os.path.dirname(r[0]) == here):
            v = min((v for v in byfile[r[0]] if v["line"] <= r[1] <= v["end"]), key=lambda v: v["end"] - v["line"], default=None)
            if v and v["id"] not in own and short[:1].isupper() and r[1] not in uses[v["id"]].get("new", []):
                uses[v["id"]].setdefault("new", []).append(r[1])
    uses = {k: v for k, v in uses.items() if v}
    app = sorted((k for k in uses if g.n[k]["kind"] != "test"), key=lambda k: (g.n[k]["file"], g.n[k]["line"]))
    tst = sorted((k for k in uses if g.n[k]["kind"] == "test"), key=lambda k: (g.n[k]["file"], g.n[k]["line"]))
    lines = [f"uses of class {c['name']}  {g.path(c['file'], c['line'], c['end'])}: {len(app)} functions, {len(tst)} tests"]
    shown, more = cap(app, args, 40)
    for k in shown:
        lines.append(f"  {g.nm(k)}{g.declared(k)}  {g.path(g.n[k]['file'], short=True)}  " +
                     ", ".join(f"{m} " + ",".join(f":{x}" for x in sorted(set(ls))[:4]) for m, ls in sorted(uses[k].items(), key=lambda x: min(x[1] or [0]))[:8]))
        if args.d is not None or len(shown) <= 12:
            lines += _above(g, k, args, 6)
    if more:
        lines.append(more)
    subs = [x["name"] for x in g.c.values() if short in [re.sub(r"[<\[].*", "", b).split(".")[-1] for b in json.loads(x["ext"]) + json.loads(x["impl"])]]
    if subs:
        lines.append("extended by: " + ", ".join(subs[:20]) + (f" +{len(subs) - 20}" if len(subs) > 20 else ""))
    seen = {g.n[k]["file"] for k in uses}
    rest = sorted(f for f in files if f not in seen)
    if rest:
        lines.append("imported but not called in: " + ", ".join(g.path(f) for f in rest[:15]) + (f" +{len(rest) - 15}" if len(rest) > 15 else ""))
    if tst:
        lines.append("tests: " + ", ".join(g.n[k]["name"] for k in tst[:8]) + (f" +{len(tst) - 8} more (gw tests {c['name']})" if len(tst) > 8 else ""))
    emit(args, {"class": c["fqn"], "uses": [{"id": k, "name": g.n[k]["name"], "of": uses[k]} for k in app + tst], "extended_by": subs, "imported_by": sorted(files)}, "\n".join(lines))


def cmd_callers(args):
    g = load(args)
    c = g.class_of(args.ref)
    if c:
        return class_uses(g, args, c)
    ids = g.many(args.ref)
    lines, docs = [], []
    asked = args.d
    for i in ids:
        args.d = asked
        args.d = up_depth(g, i, args)
        lines.append(f"callers of {g.nm(i)}" + (f" {g.n[i]['sig'][:90]}" if len(ids) > 1 else "") + (f" (depth {args.d})" if args.d > 1 else ""))
        t = tree(g, i, "src", args.d, args)
        lines += t if t else ["  none in the graph"]
        docs.append({"id": i, "callers": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "src", args.d).items() if k != i]})
    extra = None
    if not args.no_rg:
        for i in ids:
            x = unresolved_calls(g, i)
            if x is not None:
                extra = (extra or []) + [y for y in x if y not in (extra or [])]
    lines += text_lines(extra, args)
    docs[0]["unresolved_calls"] = extra
    rl, rr = remote_callers(g, args, ids)
    lines += rl
    if rr:
        docs[0]["remote_callers"] = rr
    if args.code:
        for i in ids[:3]:
            lines += path_code(g, i, "src", asked or 1, args)  # the way up is in the tree; its source only when asked for
    emit(args, docs[0] if len(docs) == 1 else docs, "\n".join(lines))


def cmd_sites(args):
    """Everything to edit when a function's signature or behaviour changes: its declarations (interface method,
    implementations, overrides) and every call site with the code on that line, tests listed apart."""
    g = load(args)
    ids = [i for r in args.ref for i in g.many(r)]
    decl = []
    todo = list(ids)
    while todo:  # the interface method, its implementations and overrides change together
        x = todo.pop()
        if x in decl:
            continue
        decl.append(x)
        todo += [e["dst"] for e in g.out[x] if e["kind"] == "dispatch"] + [e["src"] for e in g.inn[x] if e["kind"] == "dispatch"]
    decl.sort(key=lambda k: (g.n[k]["sub"] != "abstract", g.n[k]["file"], g.n[k]["line"]))
    lines = [f"edit sites for {', '.join(g.n[i]['name'] for i in ids)}"]
    lines.append(f"declarations ({len(decl)}):")
    for k in decl:
        v = g.n[k]
        what = "interface" if v["sub"] == "abstract" else ("implementation" if k not in ids else "")
        lines.append(f"  {g.path(v['file'], v['line'])}  {v['name']}  {v['sig']}" + (f"  [{what}]" if what else ""))
    calls, tcalls = [], []
    for k in decl:
        for e in g.inn[k]:
            if e["kind"] == "dispatch" or e["src"] in decl:
                continue
            s2 = g.n[e["src"]]
            # an interface method and its implementations are one overload: group by the method the caller names
            head = next((d for d in ids if d == k or k in {x["dst"] for x in g.out[d] if x["kind"] == "dispatch"}
                         or d in {x["dst"] for x in g.out[k] if x["kind"] == "dispatch"}), k)
            for ln in e["lines"] or [e["line"] or s2["line"]]:
                (tcalls if s2["kind"] == "test" else calls).append((s2["file"], ln, e["src"], e["conf"], head))
    calls = sorted(set(calls))
    tcalls = sorted(set(tcalls))
    data = {"declarations": [{"id": k, "name": g.n[k]["name"], "file": g.n[k]["file"], "line": g.n[k]["line"]} for k in decl],
            "calls": [], "test_calls": []}
    heads = sorted({c[4] for c in calls + tcalls}, key=lambda k: (g.n[k]["line"]))
    per = len(heads) > 1  # overloads: say which one each call is
    def code_of(f, ln, n=110):
        t = _filetext(g, f)
        return t[ln - 1].strip()[:n] if 0 < ln <= len(t) else ""
    if not calls:
        lines.append("call sites: none in the graph")
    for h in (heads if per else [None]):
        cs = [c for c in calls if h is None or c[4] == h]
        tc = [c for c in tcalls if h is None or c[4] == h]
        what = f" of {g.n[h]['short']}({', '.join(base_type_short(p[0]) for p in g.n[h]['params'])})" if per else ""
        if cs:
            nfiles = len({c[0] for c in cs})
            lines.append(f"call sites{what} ({len(cs)} in {nfiles} file{'s' if nfiles != 1 else ''}):")
            shown, more = cap(cs, args, 40)
            for f, ln, src, conf, _ in shown:
                eps = [g.n[e]["label"] for e in g.n[src]["entries"][:2] if e in g.n]
                lines.append(f"  {g.path(f, ln)}  {g.n[src]['name']}{'?' if conf != 'exact' else ''}  {code_of(f, ln)}" + (f"  <{', '.join(eps)}>" if eps else ""))
            if more:
                lines.append(more)
        if tc:
            lines.append(f"{'  ' if cs else ''}in tests{what if not cs else ''} ({len(tc)} in {len({c[0] for c in tc})} file{'s' if len({c[0] for c in tc}) != 1 else ''}):")
            ts_, more = cap(tc, args, 15)
            for f, ln, src, conf, _ in ts_:
                lines.append(f"{'  ' if cs else ''}  {g.path(f, ln)}  {code_of(f, ln, 100)}")
            if more:
                lines.append(more)
    for f, ln, src, conf, h in calls:
        data["calls"].append({"file": f, "line": ln, "fn": g.n[src]["name"], "target": h})
    data["test_calls"] = [{"file": f, "line": ln, "target": h} for f, ln, _, _, h in tcalls]
    extra = None if args.no_rg else []
    if extra is not None:
        for k in ids:
            for x in unresolved_calls(g, k) or []:
                if x not in extra:
                    extra.append(x)
    lines += text_lines(extra, args)
    data["unresolved_calls"] = extra
    rl, rr = remote_callers(g, args, decl)
    lines += rl
    data["remote_callers"] = rr
    emit(args, data, "\n".join(lines))


def base_type_short(t):
    from .java import base_type
    return base_type(t) or t


def cmd_callees(args):
    g = load(args)
    i = g.one(args.ref)
    lines = [f"calls from {g.nm(i)}"] + (tree(g, i, "dst", args.d, args) or ["  none in the graph"])
    emit(args, {"id": i, "callees": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "dst", args.d).items() if k != i]}, "\n".join(lines))


def cmd_trace(args):
    g = load(args)
    i = g.one(args.ref)
    v = g.n[i]
    lines = [f"{g.nm(i)}{g.declared(i)}  {g.path(v['file'], v['line'], short=True)}"] + tree(g, i, "dst", args.d, args)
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
    remote = []
    if not getattr(args, "local", False):
        lines += remote_trace(g, args, [k for k in reach if g.n[k]["kind"] == "ext" and g.n[k]["sub"] == "http"], remote, {(args._root, i)})
    if args.code:
        lines += path_code(g, i, "dst", args.d, args)
    emit(args, {"id": i, "reach": [{"id": k, "depth": d} for k, (d, _) in walk(g, i, "dst", args.d).items()],
                "remote": remote}, "\n".join(lines))


def siblings(args):
    """The repo's other service indexes, for following HTTP calls between services."""
    if not hasattr(args, "_sib"):
        from .services import Siblings
        def opener(r):
            con, _ = build.ensure(r)
            return G(r, con)
        args._sib = Siblings(args._root, opener)
    return args._sib


def remote_trace(g, args, http_ids, out, seen, level=0, indent=""):
    """Follow outgoing HTTP calls into the sibling services that serve them, and trace on from their handlers."""
    if not http_ids or level > 2:
        return []
    sib = siblings(args)
    if not sib.roots:
        return []
    lines = []
    for x in sorted(http_ids, key=lambda k: g.n[k]["label"]):
        hits = sib.serve(g.n[x]["label"])
        if not hits:
            continue
        if not lines and level == 0:
            lines.append("over HTTP into other services in this repo:")
        frm = ", ".join(sorted({g.n[e["src"]]["name"] for e in g.inn[x] if g.n[e["src"]]["kind"] != "test"}))
        for r, g2, eid in hits[:3]:
            v2 = g2.n[eid]
            svc = sib.name(r)
            lines.append(f"{indent}  {g.n[x]['label'][5:]}" + (f" (by {frm})" if frm else "") +
                         f" → [{svc}] {v2['label']}  {v2['name']} {eid}  {g2.path(v2['file'], v2['line'])}")
            out.append({"call": g.n[x]["label"], "service": svc, "entry": v2["label"], "handler": v2["name"], "file": v2["file"], "line": v2["line"]})
            if (r, eid) in seen:
                lines.append(f"{indent}    (already shown above)")
                continue
            seen.add((r, eid))
            sub = tree(g2, eid, "dst", min(args.d, 6), args)
            lines += [indent + "  " + t for t in sub]
            reach2 = walk(g2, eid, "dst", min(args.d, 6))
            ext2 = defaultdict(set)
            for k in reach2:
                y = g2.n[k]
                if y["kind"] == "ext":
                    ext2[KTAG.get(y["sub"], "ext")].add(y["name"] if y["sub"] == "db" else y["label"].split(" ", 1)[-1])
            if ext2:
                lines.append(f"{indent}    [{svc}] reaches " + "; ".join(f"{t}: {', '.join(sorted(vv))}" for t, vv in sorted(ext2.items())))
            if level < 2:
                sib2 = siblings_for(args, r)
                lines += remote_trace(g2, _with_sib(args, sib2), [k for k in reach2 if g2.n[k]["kind"] == "ext" and g2.n[k]["sub"] == "http"],
                                      out, seen, level + 1, indent + "  ")
    return lines


def remote_callers(g, args, ids):
    """Lines and records for HTTP calls from sibling services that land on any of these entry points."""
    lines, recs = [], []
    if getattr(args, "local", False):
        return lines, recs
    eids = [i for i in ids if g.ent.get(i, {}).get("kind") == "http"]
    if not eids:
        return lines, recs
    sib = siblings(args)
    if not sib.roots:
        return lines, recs
    for i in eids:
        for r, g2, x in sib.callers_of_route(g, i):
            svc = sib.name(r)
            for e in g2.inn[x]:
                s2 = g2.n[e["src"]]
                if s2["kind"] == "test":
                    continue
                eps = [g2.n[k]["label"] for k in s2["entries"] if k in g2.n][:4]
                lines.append(f"  [{svc}] {s2['name']} {e['src']}  {g2.path(s2['file'], e['line'])}  {g2.n[x]['label'][5:]}" +
                             (f"  <{', '.join(eps)}>" if eps else ""))
                recs.append({"service": svc, "caller": s2["name"], "file": s2["file"], "line": e["line"], "call": g2.n[x]["label"], "entries": eps})
    if lines:
        lines.insert(0, f"called over HTTP from other services ({len(lines)}):")
    return lines, recs


def siblings_for(args, root):
    from .services import Siblings
    cache = getattr(args, "_sibs", None)
    if cache is None:
        cache = args._sibs = {}
    if root not in cache:
        base = siblings(args)
        s = Siblings(root, base.opener)
        s._g = base._g  # share opened indexes
        s._info = base._info
        cache[root] = s
    return cache[root]


def _with_sib(args, sib):
    import copy
    a = copy.copy(args)
    a._sib = sib
    return a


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
    whole = {r: g.class_of(r) for r in args.ref}  # a class: a change to any of its methods
    ids = [i for r in args.ref for i in (g.members(whole[r]) if whole[r] else g.many(r))]
    if not ids:
        fail(f"class {args.ref[0]} has no functions of its own; gw callers {args.ref[0]} shows who uses it")
    up = {}
    for i in ids:
        for k, (d, e) in walk(g, i, "src", args.d).items():
            if k not in up or up[k][0] > d:
                up[k] = (d, e)
    fns = [k for k in up if k not in ids and g.n[k]["kind"] != "test"]
    ents = [k for k in up if g.n[k]["kind"] == "entry"]
    tests = g.con.execute(f"select distinct test from tests where fn in ({','.join('?' * len(ids))})", ids).fetchall()
    tests = [r[0] for r in tests]
    head = ", ".join(f"class {whole[r]['name']} ({len(g.members(whole[r]))} fns)" if whole[r] else ", ".join(g.nm(i) for i in g.many(r)) for r in args.ref)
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
        lines += run_lines(g, tests)
    extra = None if args.no_rg or len(ids) > 1 else unresolved_calls(g, ids[0])
    lines += text_lines(extra, args)
    rl, rr = remote_callers(g, args, sorted(set(ids) | set(ents)))
    lines += rl
    emit(args, {"targets": ids, "fns": fns, "entries": [{"id": k, "label": g.n[k]["label"]} for k in ents],
                "tests": tests, "unresolved_calls": extra, "remote_callers": rr}, "\n".join(lines))


def cmd_tests(args):
    g = load(args)
    c = g.class_of(args.ref)
    ids = g.members(c) if c else []
    i = ids[0] if ids else g.one(args.ref)
    ids = ids or [i]
    rows = g.con.execute(f"select test, min(depth) d from tests where fn in ({','.join('?' * len(ids))}) group by test order by d", ids).fetchall()
    lines = [f"tests reaching {'class ' + c['name'] if c else g.nm(i)}: {len(rows)}"]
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
    run = run_lines(g, [t for t, _ in rows])
    lines += run
    emit(args, {"tests": [{"test": t, "name": g.n[t]["name"], "depth": d} for t, d in rows], "run": [x[7:] for x in run]} if args.json and run
         else [{"test": t, "depth": d} for t, d in rows], "\n".join(lines))


def run_lines(g, test_ids):
    """'run: <command>' lines for these tests (from the folder gw runs in)."""
    if not test_ids:
        return []
    from . import testcmd
    try:
        cmds = testcmd.commands(g, test_ids)
    except Exception:  # a build file we can't read must not break the answer
        return []
    return [f"  run: {c}" for c in cmds]


def cmd_changed(args):
    g = load(args)
    rng = args.range or "HEAD"
    if rng.startswith("-"):
        fail(f"not a git range: {rng}")

    def git(*a):
        try:
            r = subprocess.run(["git", "-C", g.root, "-c", "core.quotePath=false", *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            fail("git not found")
        if r.returncode:  # a wrong ref or no repository: never let that read as "nothing changed"
            fail(f"git {a[0]} failed: " + (r.stderr.strip().splitlines() or ["unknown error"])[0])
        return r.stdout
    # git names the real folder; the index may have been opened through a link, or a short name on Windows
    top, base = os.path.realpath(git("rev-parse", "--show-toplevel").strip()), os.path.realpath(g.root)
    diff = git("diff", "--no-ext-diff", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "-U0", rng, "--", *look.CODE_GLOBS)
    hunks = defaultdict(list)
    if ".." not in rng:  # compared with the working tree: files git doesn't track yet are new code too
        for p in git("ls-files", "--others", "--exclude-standard", "--full-name", "-z", "--", *look.CODE_GLOBS).split("\0"):
            if p:
                hunks[relpath(os.path.join(top, p), base)].append((1, 1 << 30))
    cur = None
    for ln in diff.splitlines():
        if ln.startswith("+++ "):
            p = ln[4:].strip().strip('"')
            cur = relpath(os.path.join(top, p[2:]), base) if p != "/dev/null" else None
        elif ln.startswith("@@") and cur:
            m = re.search(r"\+(\d+)(?:,(\d+))?", ln)
            s, c = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            # lines only removed (c = 0) sat between s and s + 1: a function changed when it holds both
            hunks[cur].append((s, s + c - 1) if c else (s + 1, s))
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
    if not args.json:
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


def cmd_type(args):
    from . import datatypes
    g = load(args)
    datatypes.run(args, g, fail, emit, _filetext)


def cmd_config(args):
    from . import config
    g = load(args)
    config.run(args, g, fail, emit, _filetext)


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
    ls = [v for v in g.n.values() if v["kind"] == "fn" and not v["entries"] and v["sub"] not in ("acc",) and not v["tags"].get("role") and not dunder(v)
          and not (v["sub"] == "ctor" and v["file"].endswith(look_ts_exts()))]  # TS constructors: DI or `new` the graph sees
    ls.sort(key=lambda v: (v["file"], v["line"]))
    shown, more = cap(ls, args, 30)
    emit(args, shown, f"{len(ls)} fns no entry point reaches (dead, framework-called, or called through a library):\n" +
         "\n".join(f"  {v['id']} {v['name']}  {g.path(v['file'], v['line'], short=True)}" + (f"  ←{len(g.inn[v['id']])}" if g.inn[v["id"]] else "") +
                   (f"  @{v['tags']['tags'][0]}" if v["file"].endswith(".py") and v["tags"].get("tags") else "") for v in shown) + ("\n" + more if more else ""))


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


# ---------------- grep companions: places grep found, answered in graph terms ----------------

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


HITLINE = re.compile(r"^(.+?):(\d+)(?::\d+)?(?::(.*))?$")


def cmd_at(args):
    """file:line places (grep -n or rg -n output, or arguments) answered as the functions they sit in and the entry points that reach them."""
    g = load(args)
    raw = args.places
    if not raw:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace").splitlines()
    files = {}
    for v in g.n.values():
        if v["file"]:
            files[v["file"].replace("\\", "/")] = v["file"]
    for c in g.c.values():
        if c["file"]:
            files[c["file"].replace("\\", "/")] = c["file"]

    def known(p):
        p = p.replace("\\", "/")
        rel = relpath(os.path.abspath(p), g.root).replace("\\", "/") if p else ""
        if rel in files:
            return files[rel]
        if p in files:
            return files[p]
        best, bl = None, 0
        for f in files:
            if p.endswith("/" + f) or f.endswith("/" + p.lstrip("./")):
                k = len(f)
                if k > bl:
                    best, bl = files[f], k
        return best or rel
    hits, bad = [], 0
    for s_ in raw:
        m = HITLINE.match(s_.strip())
        if not m:
            bad += s_.strip() != ""
            continue
        rel, ln = known(m.group(1)), int(m.group(2))
        t = m.group(3)
        if t is None:
            tx = _filetext(g, rel) if not rel.startswith("..") or os.path.exists(os.path.join(g.root, rel)) else []
            t = tx[ln - 1] if 0 < ln <= len(tx) else ""
        hits.append((rel, ln, t))
    if not hits:
        fail("no file:line places to look up. Pipe grep -n or rg -n output in, or pass places like Foo.java:120")
    _say(args, g, f"{len(hits)} place{'s' if len(hits) != 1 else ''}" + (f" ({bad} line{'s' if bad != 1 else ''} without file:line skipped)" if bad else ""), hits)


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
        if v["file"].endswith((".java", ".kt", ".cs")):
            ps = ", ".join(p[0] for p in v["params"] if not set(p[2] if len(p) > 2 else []) & {"RequestHeader"})
        elif v["file"].endswith(".go"):
            ps = ", ".join(f"{p[1]} {p[0]}" for p in v["params"] if not re.search(r"\b(ResponseWriter|http\.Request|\w*Ctx|Context)$", p[0]))
        elif v["file"].endswith(".py"):  # what the client sends: not injected dependencies, the session or the request object
            ps = ", ".join(p[1] + (f": {p[0]}" if p[0] else "") for p in v["params"]
                           if "Depends" not in p[2] and p[1] not in ("request", "response", "background_tasks") and not re.search(r"\b(Request|Response|BackgroundTasks|\w*Session)$", p[0]))
        elif v["file"].endswith((".rb", ".rake")):
            ps = ", ".join(p[1] for p in v["params"])
        elif v["file"].endswith(".rs"):
            ps = ", ".join(f"{p[1]}: {p[0]}" for p in v["params"])
        elif v["file"].endswith(".php"):
            ps = ", ".join((p[0].split(".")[-1] + " " if p[0] else "") + "$" + p[1] for p in v["params"])
        else:  # Nest: the request parts only; Express handlers take (req, res)
            nest = [p for p in v["params"] if set(p[2] if len(p) > 2 else []) & {"Body", "Param", "Query", "UploadedFile", "UploadedFiles"}]
            ps = ", ".join(f"@{[d for d in p[2] if d in ('Body', 'Param', 'Query', 'UploadedFile', 'UploadedFiles')][0]} "
                           + (f"{p[1]}: " if p[2][0] == "Param" or p[0] in ("string", "number", "boolean", "") else "") + (p[0] or "any") for p in nest)
        rows.append(f"{e['label']:<{w}}  {v['name']}({ps})" + (f" -> {v['ret'] or 'void'}" if v["ret"] or not v["file"].endswith((".py", ".go")) else "") + f"  {e['id']}")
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


def py_trace(text):
    """A Python traceback rewritten the way Java and Node print one: the error first, then frames from where it was
    raised outward; the exception that caused it after that."""
    if not re.search(r'File "[^"]+", line \d+, in ', text):
        return text
    blocks, cur = [], None
    for ln in text.splitlines():
        s = ln.strip()
        s = re.sub(r"^\|\s*", "", s)  # exception groups
        m = re.match(r'File "([^"]+)", line (\d+)(?:, in (.+))?', s)
        if s.startswith("Traceback (most recent call last)"):
            cur = None
        elif m:
            if cur is None or cur[1]:
                cur = [[], ""]
                blocks.append(cur)
            cur[0].append((m.group(3) or "<module>", m.group(1), m.group(2)))
        elif cur is not None and not cur[1] and re.match(r"^[A-Za-z_][\w.]*(:\s|$)", s) and not ln.startswith("    ") and (
                re.search(r"(Error|Exception|Exit|Interrupt|Warning|Iteration|NotFound|Denied|Timeout\w*)(:|$)|^[\w.]+\.[A-Z]\w*(:|$)|^[A-Z]\w*: ", s)):
            cur[1] = s
        m = re.match(r"\[Previous line repeated (\d+) more times?\]", s)
        if m and cur and cur[0]:
            cur[0] += [cur[0][-1]] * int(m.group(1))
    out = []
    for i, (frames, exc) in enumerate(reversed(blocks)):
        out.append(("caused by: " if i else "") + (exc or "error"))
        out += [f"    at {fn.replace(' ', '')} ({p.replace(' ', '%20')}:{no})" for fn, p, no in reversed(frames)]
    return "\n".join(out)


def go_trace(text):
    """A Go panic or goroutine dump, two lines per frame, rewritten one frame a line; repeated goroutines are kept."""
    if not re.search(r"^\s+\S+\.go:\d+", text, re.M):
        return text
    out, fn = [], None
    for ln in text.splitlines():
        m = re.match(r"\s+(\S.*?\.go):(\d+)(?:\s\+0x[0-9a-f]+)?\s*$", ln)
        if m and fn is not None:
            out.append(f"    at {re.sub(r'[ ()]', '', fn)} ({m.group(1).replace(' ', '%20')}:{m.group(2)})")
            fn = None
        else:
            if fn is not None:
                out.append(fn)
            fn = re.sub(r"\([^()]*\)$", "", re.sub(r"^created by (.*?)(?: in goroutine \d+)?$", r"\1", ln.strip()))
            if not re.match(r"[\w./\-]+[.(]", fn) or " " in fn or fn != ln.strip() and ln.startswith("panic("):
                out.append(ln)
                fn = None if not ln.startswith("panic(") else "panic"
                if fn:
                    out.pop()
    return "\n".join(out + ([fn] if fn else []))


def cmd_stack(args):
    """Map a pasted Java, Node, Python or Go stack trace to graph functions and the entry points behind them."""
    g = load(args)
    if args.file and args.file != "-" and os.path.exists(args.file):
        text = open(args.file, encoding="utf-8", errors="replace").read()
    elif args.file and args.file != "-":
        text = args.file  # the trace itself, passed as one quoted argument
    else:
        text = sys.stdin.read()
    text = go_trace(py_trace(text))
    # Java 9+ may put a module or class loader before the class: at java.base/java.lang.Thread.run(..), at app//com.x.Y.m(..)
    fr = re.compile(r"at\s+(?:[\w.$-]*(?:@[\w.-]+)?/{1,2})?([\w.$]+)\.([\w$<>]+)\(([^):]*):?(\d+)?\)")
    nfr = re.compile(r"at\s+(?:async\s+)?(?:(?:new\s+)?([^\s(]+(?:\s\[as \w+\])?)\s+\()?(?:file://)?([^\s()]+?\.(?:[mc]?[tj]sx?|py|go|cs|php|rs|rb)):(\d+)(?::\d+)?\)?")
    allfiles = {v["file"] for v in g.n.values() if v["file"]}

    def node_file(p):
        p = p.replace("\\", "/").replace("%20", " ")
        best, bl = None, 0
        if re.search(r"/(site-packages|dist-packages|node_modules)/|/lib/python\d", p):
            return None
        whole = [f for f in allfiles if p == f or p.endswith("/" + f)]
        if whole:  # the longest path that fits: app/api/main.py, not main.py
            return max(whole, key=len)
        for f in allfiles:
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
    text = re.sub(r"\bat ([^\n]*?)\)? in ((?:[A-Za-z]:)?[^\n:]+\.cs):line (\d+)", lambda x: "at %s (%s:%s:1)" % (re.split(r"[(<\\[]", x.group(1))[0].strip() or "f", x.group(2), x.group(3)), text)  # .NET
    text = re.sub(r"(?m)^\s*#\d+ (/?[^\n(]+?\.php)[(:](\d+)\)?:?[^\n]*", r"    at f (\1:\2:1)", text)  # PHP: #0 /app/X.php(12): App\X->run()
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
                chk = (look.py_guards if v["file"].endswith(".py") else look.go_guards if v["file"].endswith(".go") else guards_before)(txt, v["line"], ln)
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
        if "$$" in cls or "$Proxy" in cls or m.group(3) == "<generated>":
            skipped += 1  # a Spring CGLIB or JDK proxy around a project class: generated code, no line to show
            continue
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
                if v["file"].endswith(".py"):
                    ind = len(txt[k - 1]) - len(txt[k - 1].lstrip())
                    mp = re.match(r"\s*except\b\s*\*?\s*(.*?)(?:\s+as\s+\w+)?\s*:", txt[k - 1])
                    if mp and k > ln and ind < len(txt[ln - 1]) - len(txt[ln - 1].lstrip()):
                        caught.append(f"{v['name']} catches {mp.group(1) or 'everything'} at :{k}: " + " ".join(t.strip() for t in txt[k:k + 3])[:140])
                        break
                    continue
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
        if not tv["file"].endswith((".java", ".kt", ".cs")):  # skip the rest of the failing statement
            depth = 0
            for k in range(tl - 1, min(tv["end"], len(txt))):
                depth += txt[k].count("(") + txt[k].count("{") + txt[k].count("[") - txt[k].count(")") - txt[k].count("}") - txt[k].count("]")
                if depth <= 0:
                    tl = k + 1
                    break
        while tl < tv["end"] and tl < len(txt) and re.fullmatch(r"\s*[)\]}]+,?\s*", txt[tl]) and tv["file"].endswith(".py"):
            tl += 1
        after = [t.strip() for t in txt[tl:min(tl + 4, tv["end"])] if t.strip()][:3]
        if tv["file"].endswith(".py") and tl >= tv["end"]:
            after = ["nothing more (the failing call is its last statement)"]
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


def utf8_io():
    """Always speak UTF-8: a Windows console or pipe defaults to a code page (cp1252 and the like) that cannot print
    the arrows gw uses or non-English names and comments, and Python then stops with UnicodeEncodeError."""
    for name in ("stdout", "stderr", "stdin"):
        st = getattr(sys, name, None)
        if st is not None and hasattr(st, "reconfigure"):
            try:
                st.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv=None):
    utf8_io()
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
    norg = lambda p: p.add_argument("--no-unresolved", "--no-text", "--no-rg", dest="no_rg", action="store_true", help="skip the calls the graph could not type")
    p = add("index", cmd_index, "build or refresh the index for a service directory")
    p.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("--lib", action="append", help="extra source dir (shared module); only what the service reaches is kept")
    p.add_argument("--force", action="store_true")
    add("stats", cmd_stats, "size of the graph")
    p = add("find", cmd_find, "functions, classes, routes and externals by name (not file contents: use grep)", lambda p: p.add_argument("q", nargs="+"),
            lambda p: p.add_argument("--in", dest="inn", help="class, file or package"),
            lambda p: p.add_argument("--kind", help="entry|fn|class|ext|test|db|http|queue"),
            lambda p: p.add_argument("-n", type=int))
    p = add("node", cmd_node, "one card per function: signature, what it does, callers, calls", lambda p: p.add_argument("ref", nargs="+"))
    add("src", cmd_src, "print just these functions' source (one or more)", lambda p: p.add_argument("ref", nargs="+"))
    add("ls", cmd_ls, "functions in a class, file or package", lambda p: p.add_argument("target"),
        lambda p: p.add_argument("--callers", action="store_true"), lambda p: p.add_argument("--calls", action="store_true"),
        lambda p: p.add_argument("--public", action="store_true"), lambda p: p.add_argument("--fields", action="store_true"),
        lambda p: p.add_argument("--sort", choices=["line", "fanin"], default="line"))
    add("callers", cmd_callers, "who calls this, plus same-name calls the graph could not type; for a class, who uses it", ref, depth(None), norg, lambda p: (p.add_argument("--local", action="store_true", help="leave out other services"), p.add_argument("--code", action="store_true", help="also print the source of the functions in the tree")))
    add("importers", cmd_importers, "files that import a file, module or class", lambda p: p.add_argument("target"))
    add("sites", cmd_sites, "every place to edit when a function changes: declarations, overrides, call sites with their code, tests",
        lambda p: p.add_argument("ref", nargs="+"), norg, lambda p: p.add_argument("--local", action="store_true", help="leave out other services"))
    add("callees", cmd_callees, "what this calls", ref, depth(1))
    add("trace", cmd_trace, "call tree down from an entry point or function, on into other services it calls over HTTP", ref, depth(8),
        lambda p: p.add_argument("--local", action="store_true", help="stay in this service"),
        lambda p: p.add_argument("--code", action="store_true", help="also print the source of the functions in the tree"))
    add("path", cmd_path, "shortest call path between two functions", lambda p: p.add_argument("a"), lambda p: p.add_argument("b"))
    add("touches", cmd_touches, "entry points that reach a table, mapper, cache or remote service (db|redis|http|queue or a name)",
        lambda p: p.add_argument("q", nargs="+"), lambda p: p.add_argument("--writes", action="store_true"),
        lambda p: p.add_argument("--reads", action="store_true"))
    add("impact", cmd_impact, "what is affected if this changes: fns, entry points, tests", lambda p: p.add_argument("ref", nargs="+"), depth(0), norg, lambda p: p.add_argument("--local", action="store_true", help="leave out other services"))
    add("tests", cmd_tests, "tests that reach this function", ref)
    add("changed", cmd_changed, "impact of functions changed in a git diff", lambda p: p.add_argument("range", nargs="?"), depth(0), norg)
    add("takes", lambda a: cmd_types(a, "takes"), "functions with a parameter of this type", lambda p: p.add_argument("type"))
    add("returns", lambda a: cmd_types(a, "returns"), "functions that return this type", lambda p: p.add_argument("type"))
    add("type", cmd_type, "a class or record with its fields, tables, mappers, look-alike DTOs and the functions and APIs that take or return it",
        lambda p: p.add_argument("ref", help="Class, or Class.field (same as gw field)"))
    add("field", cmd_type, "every read and write of one field (getters, setters, records, builders), with code and entry points",
        lambda p: p.add_argument("ref", help="Class.field"))
    add("config", cmd_config, "settings the code reads (env vars, Spring, Django, Laravel, .NET): what sets them, reading functions, entry points",
        lambda p: p.add_argument("q", nargs="*", help="part of a key, field, class or function"))
    add("entries", cmd_entries, "entry points: HTTP, queues, schedules, events, tools, main",
        lambda p: p.add_argument("--kind"))
    add("loose", cmd_loose, "functions no entry point reaches")
    add("recursion", cmd_recursion, "functions that call themselves: what stops them, rough cost, risks",
        lambda p: p.add_argument("text", nargs="?"))
    add("at", cmd_at, "map grep -n / rg -n output (piped in) or FILE:LINE places to their functions and entry points",
        lambda p: p.add_argument("places", nargs="*"))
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
    JSON[0] = args.json
    if args.cmd in FANOUT and not args.C and find_root(".") is None:
        below = find_below(".")
        if len(below) > 1:
            return fan_out(args, below)
    args.fn(args)


# Commands that read one index. Run at a monorepo root above several indexes, they run in each and keep the answers.
FANOUT = {"type", "field", "sites", "config", "stats", "find", "node", "src", "ls", "callers", "callees", "trace", "path", "touches", "impact", "tests", "changed",
          "takes", "returns", "entries", "loose", "recursion", "at", "apis", "ext", "stack"}
EMPTY = re.compile(r"^(0 |nothing in the graph|no |none\b)|^\S+.*\n  none in the graph$|no project frames", re.I)


def fan_out(args, roots):
    """Several indexes below the current folder and no -C: ask each one. A name that only one service has is answered
    from that service alone, so an agent at the repo root needs no -C; a list (apis, ext, find) comes back per service."""
    import contextlib
    import copy
    import io
    piped = None
    if args.cmd in ("at", "stack") and not getattr(args, "places", None) and not getattr(args, "file", None):
        piped = sys.stdin.buffer.read()
    res = []
    for r in roots:
        a = copy.copy(args)
        a.C = r
        buf = io.StringIO()
        code = 0
        if piped is not None:
            sys.stdin = io.TextIOWrapper(io.BytesIO(piped), encoding="utf-8", errors="replace")
        try:
            with contextlib.redirect_stdout(buf):
                a.fn(a)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
        res.append((relpath(r).replace("\\", "/"), code, buf.getvalue().strip()))
    def empty(out):
        if args.json:
            return out in ("[]", "{}")
        if args.cmd == "at":  # places outside this service come back with no function: not an answer
            return not re.search(r"^  \S+ \w{4}  ", out, re.M)
        return bool(EMPTY.search(out))
    ok = [x for x in res if (x[1] == 0 or "; pass an id:" in x[2]) and x[2] and not empty(x[2])]
    if not ok:
        ok = [x for x in res if x[1] == 0 and x[2]]
        if not ok:  # not found anywhere: say so once, with the first index's hint
            msg = res[0][2] if res else ""
            fail(f"not in any of the {len(res)} indexes below here ({', '.join(x[0] for x in res)}).\n" + msg)
        if len({x[2] for x in ok}) == 1:  # the same empty answer everywhere
            ok = ok[:1]
    if args.json:
        if len(ok) == 1:
            print(ok[0][2])
        else:
            docs = []
            for name, _, out in ok:
                try:
                    docs.append({"index": name, "result": json.loads(out)})
                except ValueError:
                    docs.append({"index": name, "text": out})
            print(json.dumps({"indexes": docs}, default=str))
        return
    groups = {}
    for name, _, out in ok:  # a shared module answers the same in every service that uses it: print it once
        groups.setdefault(out, []).append(name)
    for n, (out, names) in enumerate(groups.items()):
        print(("\n" if n else "") + f"[{', '.join(names)}]")
        print(out)


if __name__ == "__main__":
    main()
