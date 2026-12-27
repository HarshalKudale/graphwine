"""gw config: Spring config keys the code reads (@Value fields, @ConfigurationProperties classes), the value each
config file and profile gives them, and the functions and entry points that read them."""
import json
import os
import re
from collections import defaultdict

from . import services


def norm(k):
    return re.sub(r"[-_]", "", k.lower())


def run(args, g, fail, emit, filetext):
    try:
        rows = g.con.execute("select key, dflt, cid, field, kind from config").fetchall()
    except Exception:
        rows = []
    files = services.config_files(g.root)
    vals = defaultdict(list)  # norm key -> [(file, line, value)]
    for f in files:
        for k, (v, ln) in services.flat_config_lines(f).items():
            vals[norm(k)].append((f, ln, v))
    short = {}
    for f in files:
        b = os.path.basename(f)
        short[f] = b if sum(1 for x in files if os.path.basename(x) == b) == 1 else g.path(os.path.relpath(f, g.root))
    from . import datatypes
    acc = datatypes._acc(g)
    q = " ".join(args.q or []).lower()
    out, data = [], []
    for key, dflt, cid, field, kind in sorted(set(tuple(r) for r in rows)):
        c = g.c.get(cid)
        if c is None:
            continue
        if kind == "props" and field.isupper():
            continue  # a constant in the properties class, not a property
        readers = set()
        if kind == "props":
            readers = {fn for fn, mode, _ in acc.get((cid, field), []) if mode == "r"}
        if True:  # the class's own methods that use the field directly
            rx = re.compile(r"\b" + re.escape(field) + r"\b")
            for v in g.n.values():
                if v["owner"] == cid and v["file"] and v["kind"] != "ext":
                    txt = filetext(g, v["file"])
                    if any(rx.search(t) for t in txt[v["line"]:v["end"]]):
                        readers.add(v["id"])
        rnames = sorted(g.n[r]["name"] for r in readers)
        eps = sorted({g.n[e]["label"] for r in readers for e in g.n[r]["entries"] if e in g.n})
        if q and q not in key.lower() and q not in field.lower() and q not in c["name"].lower() and not any(q in n.lower() for n in rnames):
            continue
        vs = vals.get(norm(key), [])
        where = "; ".join(f"{short[f]}:{ln} = {v}" for f, ln, v in vs[:4]) or "not set in config files"
        line = f"  {key}" + (f" (default {dflt})" if dflt else "") + f"  {where}"
        line += f"\n      ← {c['name']}.{field}" + (f"  read by {', '.join(rnames[:4])}" + (f" +{len(rnames) - 4}" if len(rnames) > 4 else "") if rnames else "  (no reader found)")
        if eps:
            line += f"  <{', '.join(eps[:4])}" + (f" +{len(eps) - 4}" if len(eps) > 4 else "") + ">"
        out.append(line)
        data.append({"key": key, "default": dflt, "values": [{"file": os.path.relpath(f, g.root), "line": ln, "value": v} for f, ln, v in vs],
                     "class": c["name"], "field": field, "readers": rnames, "entries": eps})
    for eid, e in g.ent.items():  # @Scheduled(cron = "${backup.cron}"), @KafkaListener(topics = "${app.topic}")
        for key in re.findall(r"\$\{([^}:]+)(?::[^}]*)?\}", e["label"]):
            if q and q not in key.lower() and q not in e["label"].lower():
                continue
            vs = vals.get(norm(key), [])
            where = "; ".join(f"{short[f]}:{ln} = {v}" for f, ln, v in vs[:4]) or "not set in config files"
            out.append(f"  {key}  {where}\n      ← <{e['label']}>  {g.n[eid]['name']}" if eid in g.n else f"  {key}  {where}")
            data.append({"key": key, "values": [{"file": os.path.relpath(f, g.root), "line": ln, "value": v} for f, ln, v in vs], "entries": [e["label"]]})
    if not out:
        fail(f"no config key, field or reader matches '{q}'")
    shown = out if args.all or q else out[:40]
    dirs = sorted({os.path.dirname(f) for f in files})
    head = f"{len(out)} config keys read by code" + (f" matching '{q}'" if q else "") + \
        (f" (config files in {', '.join(g.path(os.path.relpath(d, g.root)) for d in dirs)})" if dirs else " (no config files found)")
    emit(args, data, head + "\n" + "\n".join(shown) + (f"\n  +{len(out) - 40} more (--all)" if len(shown) < len(out) else ""))
