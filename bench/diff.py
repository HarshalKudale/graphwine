"""Call edges only one of the two tools has, with their source lines, for languages without an independent referee.

usage: python diff.py ROOT_WITH_GW_INDEX ROOT_WITH_GRAPHIFY_OUT [-n SAMPLES] [--app] [--all]
Both roots are copies of the same commit. Functions are matched by file and line; an edge is caller -> callee.
"""
import collections
import json
import os
import random
import sqlite3
import sys

A, B = (os.path.abspath(x) for x in sys.argv[1:3])
n = int(sys.argv[sys.argv.index("-n") + 1]) if "-n" in sys.argv else 15
db = sqlite3.connect(os.path.join(A, ".graphwine", "graph.db"))
nodes, byfile = {}, collections.defaultdict(list)
for i, f, a, b, nm, k in db.execute("select id, file, line, end, name, kind from nodes where file != '' and line > 0"):
    nodes[i] = (f, a, nm, k)
    byfile[f].append((a, b, i))
g = json.load(open(os.path.join(B, "graphify-out", "graph.json"), encoding="utf8"))
short = lambda s: s.strip("().").split("(")[0].split(".")[-1].split("::")[-1]
gid, lost = {}, 0
for x in g["nodes"]:
    f, loc = x.get("source_file") or "", str(x.get("source_location") or "")
    f = os.path.relpath(f, B) if os.path.isabs(f) else f
    ln = int(loc.strip("L").split("-")[0]) if loc.strip("L").split("-")[0].isdigit() else 0
    c = [(b - a, i) for a, b, i in byfile.get(f, ()) if a <= ln <= a + 12 and ln <= b and short(nodes[i][2]) == short(x.get("label", ""))]
    if c:
        gid[x["id"]] = min(c)[1]
gf = {}
for e in g.get("links") or g["edges"]:
    if e.get("relation") in ("calls", "indirect_call"):
        a, b = gid.get(e["source"]), gid.get(e["target"])
        if a and b and a != b:
            gf[(a, b)] = (e.get("confidence", ""), str(e.get("source_location") or "").strip("L"))
        elif not (a and b):
            lost += 1
gw = {(a, b): (c, str(l)) for a, b, c, l in db.execute("select src, dst, conf, line from edges where kind in ('call', 'async', 'db', 'http')") if a in nodes and b in nodes and a != b}
known = set(gid.values())
if "--app" in sys.argv:
    gf = {k: v for k, v in gf.items() if nodes[k[0]][3] != "test"}
    gw = {k: v for k, v in gw.items() if nodes[k[0]][3] != "test"}
# through an interface: gw links the interface method and dispatches from there
disp = collections.defaultdict(set)
for a, b in db.execute("select src, dst from edges where kind = 'dispatch'"):
    disp[b].add(a)
via = {(a, b) for a, b in gf if (a, b) not in gw and any((a, i) in gw for i in disp[b])}
both = set(gf) & set(gw)
only_gf, only_gw = set(gf) - set(gw) - via, set(gw) - set(gf)
print(f"{os.path.basename(A)}: graphwine {len(gw)} call edges, Graphify {len(gf)}; both {len(both)}, through an interface {len(via)}; "
      f"only Graphify {len(only_gf)}, only graphwine {len(only_gw)} ({lost} Graphify edges end at something gw has no function for)")
cache = {}


def show(k, v):
    f = nodes[k[0]][0]
    if f not in cache:
        cache[f] = open(os.path.join(A, f), encoding="utf8", errors="replace").read().split("\n")
    ln = int(v[1].split(",")[0]) if v[1].split(",")[0].isdigit() else 0
    code = cache[f][ln - 1].strip()[:130] if 0 < ln <= len(cache[f]) else ""
    print(f"  {v[0]:9} {nodes[k[0]][2]} -> {nodes[k[1]][2]} ({nodes[k[1]][0]}:{nodes[k[1]][1]})  | {os.path.basename(f)}:{ln} {code}")


random.seed(5)
for title, ks, src in (("only Graphify", only_gf, gf), ("only graphwine", only_gw, gw)):
    ks = sorted(ks)
    print(title)
    for k in ks if "--all" in sys.argv else sorted(random.sample(ks, min(n, len(ks)))):
        show(k, src[k])
