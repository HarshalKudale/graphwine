"""gw type / gw field: the data side of a service. Entities, DTOs, criteria and records with their fields, and every
place a field is read or written (through a getter, setter, record accessor or builder, written out or generated),
so adding or renaming a field is one command instead of a grep per accessor name."""
import json
import os
import re
from collections import defaultdict

from .java import base_type

SUFFIX = re.compile(r"(Dto|DTO|Vo|VO|Param|Params|Request|Req|Response|Resp|Result|Entity|Criteria|QueryCriteria|Query|"
                    r"Model|Do|DO|Po|PO|Bo|BO|Form|Command|Cmd|Detail|Details|Info|Summary|Item|View|Small|Simple|Base)+$")


def _flines(g, cid):
    if not hasattr(g, "_fl"):
        g._fl = {}
        try:
            for r in g.con.execute("select cid, lines, cols from flines"):
                g._fl[r[0]] = (json.loads(r[1]), json.loads(r[2]))
        except Exception:
            pass
    return g._fl.get(cid, ({}, {}))


def _acc(g):
    """{(owner cid, field): [(fn id, mode, line)]}"""
    if not hasattr(g, "_acc"):
        g._acc = defaultdict(list)
        try:
            for fn, owner, field, mode, line in g.con.execute("select fn, owner, field, mode, line from facc"):
                if fn in g.n:
                    g._acc[(owner, field)].append((fn, mode, line))
        except Exception:
            pass
    return g._acc


def _by_name(g):
    if not hasattr(g, "_cbn"):
        g._cbn = defaultdict(list)
        for c in g.c.values():
            g._cbn[c["name"].split(".")[-1]].append(c)
    return g._cbn


def supers(g, c):
    """c's supertypes that are in the index, nearest first."""
    out, seen, todo = [], {c["id"]}, [c]
    while todo:
        x = todo.pop(0)
        for s in json.loads(x["ext"]) + json.loads(x["impl"]):
            cands = _by_name(g).get(base_type(s), [])
            cands = sorted(cands, key=lambda y: (y["pkg"] != x["pkg"], y["fqn"]))
            for y in cands[:1]:
                if y["id"] not in seen:
                    seen.add(y["id"])
                    out.append(y)
                    todo.append(y)
    return out


def fields_of(g, c):
    """[(declaring container, name, type, line, column)] including inherited fields."""
    out, have = [], set()
    for x in [c] + supers(g, c):
        lines, cols = _flines(g, x["id"])
        for n, t in json.loads(x["fields"]).items():
            if n in have:
                continue
            have.add(n)
            out.append((x, n, t, lines.get(n), cols.get(n)))
    return out


def pick_type(g, ref, fail):
    kind, cs = g.container(ref)
    cs = [c for c in cs if c["kind"] not in ("module", "test")] or cs
    if not cs:
        hits = g.resolve(ref)
        if len(hits) == 1:
            return g.c[g.n[hits[0]]["owner"]]
        fail(f"no class matches '{ref}'. Try: gw find {ref}")
    if len(cs) > 1:
        exact = [c for c in cs if c["name"].split(".")[-1] == ref.split(".")[-1]]
        if len(exact) == 1:
            return exact[0]
        fail(f"'{ref}' matches {len(cs)} classes; pass the full name:\n" +
             "\n".join(f"  {c['fqn']}  {g.path(c['file'], c['line'])}" for c in cs[:12]))
    return cs[0]


def stem(name):
    s = SUFFIX.sub("", name.split(".")[-1])
    return s or name.split(".")[-1]


def related(g, c):
    """Types that mirror c: same name stem (Dept, DeptDto, DeptSmallDto, DeptQueryCriteria) or converted together by a
    mapper (BaseMapper<DeptDto, Dept>), sharing at least one field name. [(container, shared names, via)]"""
    mine = {n for _, n, _, _, _ in fields_of(g, c)}
    st = stem(c["name"])
    out = []
    mapped = set()
    for m in g.c.values():
        ext = " ".join(json.loads(m["ext"]) + json.loads(m["impl"]))
        if re.search(r"\b" + re.escape(c["name"].split(".")[-1]) + r"\b", ext) and re.search(r"(Mapper|Convert|Converter|Assembler)$", m["name"]):
            for arg in re.findall(r"\b([A-Z]\w*)\b", ext.split("<", 1)[1] if "<" in ext else ""):
                mapped.add((arg, m["name"]))
    for o in g.c.values():
        if o["id"] == c["id"] or o["kind"] in ("module", "test", "interface", "annotation") or o["fqn"] == c["fqn"]:
            continue
        nm = o["name"].split(".")[-1]
        via = next((mp for a, mp in mapped if a == nm), None)
        if not via and stem(nm) != st and not (nm.startswith(st) and len(st) >= 3):
            continue
        theirs = {n for _, n, _, _, _ in fields_of(g, o)}
        shared = sorted(mine & theirs)
        if shared:
            out.append((o, shared, via))
    out.sort(key=lambda x: (-len(x[1]), x[0]["name"]))
    return out


def mappers(g, c):
    nm = c["name"].split(".")[-1]
    out = []
    for m in g.c.values():
        if not re.search(r"(Mapper|Convert|Converter|Assembler|MapStruct)$", m["name"]) or m["id"] == c["id"]:
            continue
        ext = " ".join(json.loads(m["ext"]) + json.loads(m["impl"]))
        sigs = [v for v in g.n.values() if v["owner"] == m["id"]]
        if re.search(r"\b" + re.escape(nm) + r"\b", ext) or any(re.search(r"\b" + re.escape(nm) + r"\b", v["sig"]) for v in sigs):
            out.append(m)
    return out


def _entries(g, fn, k=2):
    eps = g.n[fn]["entries"]
    if g.n[fn]["kind"] == "test":
        return " [test]"
    if not eps:
        return ""
    labs = [g.n[e]["label"] for e in eps[:k] if e in g.n]
    return "  <" + ", ".join(labs) + (f" +{len(eps) - k}" if len(eps) > k else "") + ">"


def _code(g, rel, line, filetext):
    txt = filetext(g, rel)
    return txt[line - 1].strip()[:110] if 0 < line <= len(txt) else ""


def type_card(g, c, args, filetext, cmd_name="type"):
    nm = c["name"].split(".")[-1]
    an = [a[0] for a in json.loads(c["annots"])]
    table = next((a[1].get("name") or a[1].get("value") for a in json.loads(c["annots"])
                  if a[0] in ("Table", "TableName", "Document", "Entity", "__tablename__") and isinstance(a[1], dict) and (a[1].get("name") or a[1].get("value"))), None)
    ext = json.loads(c["ext"]) + json.loads(c["impl"])
    head = f"{c['kind']} {c['name']}  {g.path(c['file'], c['line'], c['end'])}"
    tags = [("@" + a) for a in an if a in ("Entity", "Table", "TableName", "Document", "Data", "Builder", "Getter", "Setter", "Value", "Embeddable", "MappedSuperclass")]
    if tags:
        head += "  " + " ".join(tags)
    if table:
        head += f"  table {table}"
    if ext:
        head += "  extends " + ", ".join(ext)
    lines = [head]
    acc = _acc(g)
    fl = fields_of(g, c)
    data = {"type": c, "fields": []}
    if fl:
        lines.append(f"  fields (line, type, reads r / writes w; gw field {nm}.NAME for each place):")
        cur = None
        for x, n, t, ln, col in fl:
            uses = acc.get((x["id"], n), [])
            r = sum(1 for u in uses if u[1] == "r")
            w = sum(1 for u in uses if u[1] == "w")
            if x["id"] != c["id"] and cur != x["id"]:
                lines.append(f"   from {x['name']} ({g.path(x['file'], short=True)}):")
            cur = x["id"]
            where = f":{ln}" if ln else ""
            lines.append(f"    {where} " + (f"{n}: {t}" if x["file"].endswith(".py") and t else f"{n} {t}" if x["file"].endswith(".go") else f"{t} {n}".strip()) + (f" [{col}]" if col else "") + (f"  r{r} w{w}" if r or w else ""))
            data["fields"].append({"name": n, "type": t, "line": ln, "file": x["file"], "column": col, "reads": r, "writes": w, "declared_in": x["name"]})
    else:
        lines.append("  no fields")
    rx = re.compile(rf"\b{re.escape(nm)}\b")
    repos = sorted({g.c[v["owner"]]["name"] for v in g.n.values() if v["kind"] == "ext" and v["sub"] == "db" and v["owner"] in g.c
                    and any(rx.search(s) for s in json.loads(g.c[v["owner"]]["ext"]) + json.loads(g.c[v["owner"]]["impl"]))})
    if repos:
        lines.append("  stored by: " + ", ".join(repos))
    mp = mappers(g, c)
    if mp:
        lines.append("  converted by: " + ", ".join(f"{m['name']} {g.path(m['file'], m['line'])}" for m in mp[:4]))
    rel = related(g, c)
    if rel:
        shown = rel if args.all else rel[:6]
        lines.append("  same fields in: " + "; ".join(f"{o['name']} {g.path(o['file'], o['line'])} ({len(sh)})" for o, sh, _ in shown) +
                     (f"; +{len(rel) - 6} more" if len(rel) > len(shown) else ""))
        data["related"] = [{"name": o["name"], "file": o["file"], "line": o["line"], "shared": sh} for o, sh, _ in rel]
    takes = [v for v in g.n.values() if v["sub"] != "acc" and v["kind"] != "test" and any(rx.search(p[0]) for p in v["params"])]
    rets = [v for v in g.n.values() if v["sub"] != "acc" and v["kind"] != "test" and v["ret"] and rx.search(v["ret"])]
    eps = sorted({g.n[e]["label"] for v in takes + rets for e in v["entries"] if e in g.n and g.n[e]["kind"] == "entry" and g.ent.get(e, {}).get("kind") == "http"})
    for what, vs in (("taken by", takes), ("returned by", rets)):
        if vs:
            vs.sort(key=lambda v: (v["kind"] != "entry", v["name"]))
            names = [v["name"] + (f" <{v['label']}>" if v["kind"] == "entry" else "") for v in vs]
            lines.append(f"  {what} {len(vs)}: " + ", ".join(names[:6]) + (f", +{len(vs) - 6}" if len(vs) > 6 else ""))
    if eps:
        lines.append(f"  HTTP APIs that take or return it: {len(eps)}: " + ", ".join(eps[:8]) + (f" +{len(eps) - 8}" if len(eps) > 8 else ""))
    data["taken_by"] = [v["id"] for v in takes]
    data["returned_by"] = [v["id"] for v in rets]
    return lines, data


def field_card(g, c, fname, args, filetext):
    fl = {n: (x, t, ln, col) for x, n, t, ln, col in fields_of(g, c)}
    if fname not in fl:
        low = {n.lower(): n for n in fl}
        if fname.lower() in low:
            fname = low[fname.lower()]
        else:
            return [f"{c['name']} has no field '{fname}'. Fields: " + ", ".join(fl)], None
    x, t, ln, col = fl[fname]
    acc = _acc(g).get((x["id"], fname), [])
    lines = [f"{x['name']}.{fname}  {t}  {g.path(x['file'], ln)}" + (f"  column {col}" if col else "") +
             (f"  (declared in {x['name']}, used through {c['name']})" if x["id"] != c["id"] else "")]
    data = {"field": fname, "type": t, "file": x["file"], "line": ln, "column": col, "writes": [], "reads": []}
    for mode, word in (("w", "writes"), ("r", "reads")):
        us = sorted({(fn, line) for fn, m, line in acc if m == mode}, key=lambda u: (g.n[u[0]]["kind"] == "test", g.n[u[0]]["file"], u[1]))
        if not us:
            why = "" if mode == "r" else " (an attribute of an object whose type gw can't tell is not counted)" if x["file"].endswith((".py", ".go")) else \
                " (gw sees getters, setters, record accessors and builders; direct field access is not tracked)"
            lines.append(f"{word}: none found{why}")
            continue
        tests = [u for u in us if g.n[u[0]]["kind"] == "test"]
        main = [u for u in us if g.n[u[0]]["kind"] != "test"]
        lines.append(f"{word} {len(main)}" + (f" (+{len(tests)} in tests)" if tests else "") + ":")
        shown = main if args.all else main[:25]
        for fn, line in shown:
            v = g.n[fn]
            lines.append(f"  {g.path(v['file'], line)}  {v['name']}  {_code(g, v['file'], line, filetext)}{_entries(g, fn)}")
            data[word].append({"fn": fn, "name": v["name"], "file": v["file"], "line": line})
        if len(main) > len(shown):
            lines.append(f"  +{len(main) - len(shown)} more (--all)")
        if tests:
            lines.append("  tests: " + ", ".join(sorted({g.n[fn]["name"] for fn, _ in tests}))[:300])
    rel = [(o, sh) for o, sh, _ in related(g, c) if fname in sh]
    if rel:
        parts = []
        for o, _ in rel[:8]:
            ox = next((y for y, n, _, _, _ in fields_of(g, o) if n == fname), o)
            us = _acc(g).get((ox["id"], fname), [])
            lns, _ = _flines(g, ox["id"])
            parts.append(f"{o['name']}.{fname} {g.path(ox['file'], lns.get(fname))} (r{sum(1 for u in us if u[1] == 'r')} w{sum(1 for u in us if u[1] == 'w')})")
        lines.append("same field in: " + "; ".join(parts))
    mp = mappers(g, c)
    if mp:
        lines.append("converted by: " + ", ".join(m["name"] for m in mp[:4]) + " (copies fields by name)")
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", fname).lower()
    words = sorted({fname, snake} | ({col} if col else set()))
    lines.append("not tracked here: the name in strings, SQL and config. For those: grep -rnw -e " + " -e ".join(words) + " .")
    return lines, data


def run(args, g, fail, emit, filetext):
    ref = args.ref
    fname = getattr(args, "field", None)
    if fname is None and "." in ref:
        kind, cs = g.container(ref)
        if not cs:
            ref, _, fname = ref.rpartition(".")
    c = pick_type(g, ref, fail)
    if fname:
        lines, data = field_card(g, c, fname, args, filetext)
        if data is None:
            fail(lines[0])
    else:
        lines, data = type_card(g, c, args, filetext)
    emit(args, data, "\n".join(lines))
