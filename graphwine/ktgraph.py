"""Kotlin on top of the Java resolver: top-level and extension functions, inferred types, scope functions, Ktor routes, Exposed tables."""
import os
import re
from collections import defaultdict

from .java import base_type, type_args

SAME = {"let", "also", "takeIf", "takeUnless", "use", "apply", "run", "with"}
MAPS = ("Map", "Dictionary")
ITEMS = {"IEnumerable", "IQueryable", "ICollection", "IList", "IReadOnlyList", "IReadOnlyCollection", "ISet", "DbSet", "IOrderedEnumerable",
         "IOrderedQueryable", "IIncludableQueryable", "IAsyncEnumerable", "Queue", "Stack", "ConcurrentBag", "Mock",
         "List", "Set", "Collection", "Iterable", "Array", "ArrayList", "HashSet", "Sequence", "Flow", "Page", "Slice", "SizedIterable", "Flux", "Stream", "Optional", "Mono"}
WRAPS = {"Value", "Object", "CurrentValue", "Result", "Current", "Message"}   # Lazy<T>.Value, Mock<T>.Object, IOptions<T>.Value
PICK = {"First", "FirstOrDefault", "Single", "SingleOrDefault", "Last", "LastOrDefault", "Find", "ElementAt", "ElementAtOrDefault", "MaxBy", "MinBy", "Dequeue", "Pop", "Peek",
        "FirstAsync", "FirstOrDefaultAsync", "SingleAsync", "SingleOrDefaultAsync", "LastAsync", "LastOrDefaultAsync", "FindAsync", "ElementAtAsync",
        "first", "last", "single", "find", "firstOrNull", "lastOrNull", "singleOrNull", "get", "getOrNull", "elementAt", "random", "maxBy", "minBy",
        "maxByOrNull", "minByOrNull", "removeAt", "orElse", "orElseThrow", "orElseGet", "orNull", "awaitSingle", "awaitSingleOrNull", "awaitFirst", "block", "max", "min", "removeFirst"}
KEEP = {"Where", "OrderBy", "OrderByDescending", "ThenBy", "ThenByDescending", "Include", "ThenInclude", "AsNoTracking", "AsTracking", "AsQueryable", "AsEnumerable", "ToList",
        "ToListAsync", "ToArray", "ToArrayAsync", "ToHashSet", "Skip", "Take", "Distinct", "DistinctBy", "Concat", "Union", "Except", "Intersect", "Reverse", "AsSplitQuery",
        "IgnoreQueryFilters", "AsReadOnly", "Append", "Prepend", "SkipWhile", "TakeWhile", "ConfigureAwait", "AsAsyncEnumerable", "FindAll", "DefaultIfEmpty",
        "filter", "filterNot", "filterNotNull", "sortedBy", "sortedByDescending", "sorted", "sortedWith", "reversed", "take", "drop", "distinct", "distinctBy", "toList",
        "toSet", "toMutableList", "toMutableSet", "asSequence", "asFlow", "asIterable", "onEach", "takeWhile", "dropWhile", "plus", "minus", "shuffled", "ifEmpty", "orEmpty",
        "toTypedArray", "requireNoNulls", "collectList", "limit"}
TABLES = {"Table", "IntIdTable", "LongIdTable", "UUIDTable", "IdTable", "CompositeIdTable"}
ENTITIES = {"IntEntity", "LongEntity", "UUIDEntity", "Entity", "IntEntityClass", "LongEntityClass", "UUIDEntityClass", "EntityClass"}
TABLE_OPS = {"select", "selectAll", "insert", "insertAndGetId", "insertIgnore", "batchInsert", "update", "deleteWhere", "deleteAll", "deleteIgnoreWhere", "upsert", "replace",
             "slice", "innerJoin", "leftJoin", "join"}
ENTITY_OPS = {"new", "findById", "find", "all", "get", "count", "wrapRow", "wrapRows", "findByIdAndUpdate", "findSingleByAndUpdate", "delete", "reload"}
HTTP = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD", "request": "ANY", "submitForm": "POST", "preparePost": "POST", "prepareGet": "GET"}
COMMON = {"add", "get", "set", "put", "remove", "contains", "map", "filter", "forEach", "let", "also", "apply", "run", "with", "to", "size", "count", "first", "last", "any",
          "all", "none", "join", "close", "start", "stop", "load", "save", "delete", "find", "update", "create", "invoke", "build", "toString", "equals", "hashCode", "launch",
          "async", "await", "emit", "collect", "respond", "receive", "header", "info", "debug", "warn", "error", "trace", "append", "write", "read", "insert", "select", "replace"}


def dotted(r):
    return r[1] if r[0] == "name" else dotted(r[1]) + "." + r[2] if r[0] == "field" else "?"


class KtMixin:
    def prep_kt(self, files):
        self.ktfiles = {p: f for p, _, f in files if f.get("kt") and not f.get("cs") and not f.get("php") and not f.get("rs") and not f.get("rb")}
        self.kt_entries = {}
        self.kttop = defaultdict(list)    # (package, name) -> [file container fqn] of a top-level function or value
        self.ktext = defaultdict(list)    # name -> [(receiver type, container fqn, method)]
        taken = {}
        for p, f in self.ktfiles.items():
            for t in f["types"]:  # a repo of several builds: files of the same name without a package
                fq = f["package"] + "." + t["name"]
                if t["kind"] == "file" and taken.setdefault(fq, p) != p:
                    near = [x for x in os.path.relpath(p, self.root).replace(os.sep, "/").split("/")[:-1] if x not in ("src", "main", "kotlin", "..")]
                    t["name"] += "_" + re.sub(r"\W", "_", near[0] if near else "2")
                    if f["package"] + "." + t["name"] in taken:
                        t["name"] += str(len(taken))
                    taken[f["package"] + "." + t["name"]] = p
            pre = f["package"] + "." if f["package"] else ""
            f["tsctx"] = {"kt": True, "aliases": f["aliases"]}
            for t in f["types"]:
                fqn = pre + t["name"]
                for m in t["methods"]:
                    if m["ext"]:
                        self.ktext[m["name"]].append((m["ext"], fqn, m))
                    if t["kind"] == "file":
                        self.kttop[(f["package"], m["name"])].append(fqn)
                if t["kind"] == "file":
                    for x in t["fields"]:
                        self.kttop[(f["package"], x)].append(fqn)

    def kt_topfn(self, name, ctx):
        """The file containers a bare top-level name can mean here: imported, same package, or star-imported."""
        al = ctx.get("aliases", {}).get(name)
        if al is None and name not in self._topnames:
            return [], name
        named, stars = self.import_index(ctx)
        for imp in ([al] if al else []) + named.get(name, []):
            pk, _, nm = imp.rpartition(".")
            if (pk, nm) in self.kttop:
                return self.kttop[(pk, nm)], nm
        for pk in [ctx["pkg"]] + [p[:-1] for p in stars]:
            if (pk, name) in self.kttop:
                return self.kttop[(pk, name)], name
        return [], name

    def kt_near(self, cs, ctx):
        """Containers of the same name: the ones sharing the most folders with this file first."""
        return cs if len(cs) < 2 else sorted(cs, key=lambda c: -len(os.path.commonprefix([self.types[c]["file"], ctx["file"]])))

    def kt_elem(self, tt, c):
        if tt and tt.endswith(("[]", "...")):
            return re.sub(r"(\[\]|\.\.\.)$", "", tt), c
        b, a = base_type(tt or ""), type_args(tt or "")
        if b in ITEMS and a:
            return a[0], c
        if b.endswith(MAPS) and len(a) == 2:
            return None, None
        return None, None

    def kt_ret(self, m, key, depth):
        o = self.nodes.get(key, {}).get("t") or self.types.get(key.split("#")[0])
        if m["ret"]:
            return m["ret"], o
        if m.get("retx") and depth < 8:
            return self.kt_typeof(m["retx"], o, m, depth + 1)
        return None, None

    def kt_fn(self, r, name, argc, ctx, m, depth, imp=()):
        """[(method, key)] a call without a receiver means: a member, an extension of this, or a top-level function."""
        hits = []
        for x in reversed(imp):  # inside apply { }, run { }: the receiver's own members first
            tt, c = self.kt_typeof(x, ctx, m, depth + 1)
            hits = self.kt_on(tt, c, name, argc, ctx) if tt else []
            if hits:
                return hits
        if m.get("ext"):
            hits = self.kt_on(m["ext"], ctx, name, argc, ctx)
        enc = ctx["fqn"]
        for si in ctx["static_imports"] if ctx.get("cs") else ():
            hits = hits or self.lookup(self.resolve_type(si[:-2], ctx) or "", name, argc)
        while not hits:
            hits = self.lookup(enc, name, argc)
            if "." not in enc[len(ctx["pkg"]) + 1:]:
                break
            enc = enc.rpartition(".")[0]
        for imp in self.import_index(ctx)[0].get(name, ()) if not hits and not ctx.get("cs") else ():  # import app.Database.query, a member of an object
            if imp.rpartition(".")[0] in self.types:
                hits = self.lookup(imp.rpartition(".")[0], name, argc)
        if not hits:
            cs, nm = self.kt_topfn(name, ctx)
            for c in self.kt_near(cs, ctx):
                hits = self.lookup(c, nm, argc)
                if hits:
                    break
        if not hits:
            hits = [(e, self.mkey(self.types[c], e)) for t, c, e in self.ktext.get(name, ()) if self.resolve_type(t, self.types[c]) in [ctx["fqn"]] + self.supers(ctx["fqn"])]
        return hits

    def kt_on(self, tt, c, name, argc, ctx):
        """Methods and extension functions `name` on a value of type tt."""
        fq = self.resolve_type(tt, c)
        if fq:
            hits = self.lookup(fq, name, argc)
            if hits:
                return hits
        up = {fq, *self.supers(fq)} if fq else set()
        b = base_type(tt)
        out = [(e, self.mkey(self.types[o], e)) for t, o, e in self.ktext.get(name, ())
               if ((self.resolve_type(t, self.types[o]) in up if fq else base_type(t) == b) or base_type(t) in ("T", "Any"))
               and (argc <= len(e["params"]) or any(p[0].endswith("...") for p in e["params"]))]
        return out

    def kt_typeof(self, r, ctx, m, depth=0):
        if depth > 14 or not r or ctx is None:
            return None, None
        if ctx.get("rb"):
            return self.rb_typed(r, ctx, m)
        if ctx.get("rs"):
            return self.rs_typeof(r, ctx, m, depth)
        if ctx.get("php"):
            hit = self.php_typeof(r, ctx, m, depth)
            if hit is not None:
                return hit
        k = r[0]
        if k == "this":
            return (m["ext"], ctx) if m.get("ext") else (ctx["fqn"], None)
        if k == "super":
            s = self.sup.get(ctx["fqn"])
            return (s[0], None) if s else (None, None)
        if k in ("new", "cast"):
            return (r[1] or None), ctx
        if k == "lit":
            return r[1], None
        if k == "or":
            a = self.kt_typeof(r[1], ctx, m, depth + 1)
            return a if a[0] else self.kt_typeof(r[2], ctx, m, depth + 1)
        if k == "group":
            return "RouteGroupBuilder", None
        if k == "list":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            return (f"List<{tt}>", c) if tt else (None, None)
        if k == "each":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            if tt and base_type(tt).endswith(MAPS) and len(type_args(tt)) == 2:
                return "KeyValuePair<" + ", ".join(type_args(tt)) + ">", c
            return self.kt_elem(tt, c)
        if k == "elem":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            if tt and base_type(tt).endswith(MAPS) and len(type_args(tt)) == 2:
                return type_args(tt)[1], c
            return self.kt_elem(tt, c)
        if k == "comp":  # val (a, b) = pair
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            a = type_args(tt or "")
            if base_type(tt or "") in ("Pair", "Triple") and r[2] < len(a):
                return a[r[2]], c
            fq = self.resolve_type(tt, c) if tt else None
            f = list(self.types[fq]["fields"].values()) if fq else []
            return (f[r[2]], self.types[fq]) if r[2] < len(f) and f[r[2]] else (None, None)
        if k == "lam":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1) if r[1][0] != "none" else (None, None)
            if not tt:
                return None, None
            if r[2] in SAME:
                return tt, c
            if base_type(tt).endswith(MAPS) and len(type_args(tt)) == 2:
                return type_args(tt)[min(r[3], 1)], c
            return self.kt_elem(tt, c)
        if k == "name":
            x = r[1]
            loc = m["locals"].get(x)
            if loc is not None:
                return self.kt_typeof(loc, ctx, dict(m, locals={a: b for a, b in m["locals"].items() if a != x}), depth + 1) if isinstance(loc, list) else (loc or None, ctx)
            for p in m["params"]:
                if p[1] == x:
                    return p[0] or None, ctx
            if m.get("ext"):
                hit = self.kt_field(self.resolve_type(m["ext"], ctx), x, depth)
                if hit[0]:
                    return hit
            enc = ctx["fqn"]
            while True:
                hit = self.kt_field(enc, x, depth)
                if hit[0] or "." not in enc[len(ctx["pkg"]) + 1:]:
                    break
                enc = enc.rpartition(".")[0]
            if hit[0]:
                return hit
            cs, nm = self.kt_topfn(x, ctx)
            for c in cs:
                hit = self.kt_field(c, nm, depth)
                if hit[0]:
                    return hit
            fq = self.kt_class(x, ctx) if x[:1].isupper() else None
            return (fq, None) if fq else (x, None) if ctx.get("cs") and x == "HttpClient" else (None, None)
        if k == "field":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            fq = self.resolve_type(tt, c) if tt else None
            if tt and not fq and r[2] in ("Key", "Value") and base_type(tt) == "KeyValuePair":
                return type_args(tt)[r[2] == "Value"], c
            if tt and not fq and r[2] in WRAPS and len(type_args(tt)) == 1:
                return type_args(tt)[0], c
            if tt and not fq and r[2] == "Values" and base_type(tt).endswith(MAPS) and len(type_args(tt)) == 2:
                return f"List<{type_args(tt)[1]}>", c
            if not tt and r[1][0] in ("name", "field"):  # Outer.Inner, or a namespace-qualified type
                q = self.resolve_type(dotted(r), ctx) if ctx.get("cs") else None
                if q:
                    return q, None
            if fq:
                hit = self.kt_field(fq, r[2], depth)
                if hit[0]:
                    return hit
                if fq + "." + r[2] in self.types:
                    return fq + "." + r[2], None
                g = self.lookup(fq, "get" + r[2][:1].upper() + r[2][1:], 0) or self.lookup(fq, r[2], 0)
                if g:
                    return self.kt_ret(g[0][0], g[0][1], depth) if "retx" in g[0][0] else (g[0][0]["ret"], self.types[g[0][1].split("#")[0]])
            for t, o, e in self.ktext.get(r[2], ()):
                if e.get("ktget") and e["ret"]:
                    return e["ret"], self.types[o]
            return None, None
        if k == "call":
            if len(r) > 4 and r[4] and ctx.get("cs"):
                if r[2] == "Set":
                    return f"DbSet<{r[4]}>", ctx
                if r[2] in ("OfType", "Cast"):
                    return f"List<{r[4]}>", ctx
                if r[2] in ("GetSection", "Configure", "AddOptions"):
                    return None, None
                if r[2] in ("GetRequiredService", "GetService", "GetRequiredKeyedService", "Resolve", "Deserialize", "DeserializeObject", "ReadFromJsonAsync", "For", "Get",
                            "GetFromJsonAsync", "CreateInstance", "Create", "Of", "GetDependency", "DeserializeAsync", "QueryFirstOrDefaultAsync", "QuerySingleOrDefaultAsync", "QuerySingleAsync"):
                    return r[4], ctx
                if r[2] in ("QueryAsync", "Query", "GetServices"):
                    return f"List<{r[4]}>", ctx
            if len(r) > 4 and r[4] and not ctx.get("cs") and r[2] in ("get", "inject", "getBean", "body", "receive", "readValue", "instance", "bodyToMono", "awaitBody", "mockk", "mock", "getForObject", "create"):
                return r[4], ctx
            if r[1][0] == "none":
                hits = self.kt_fn(r, r[2], r[3], ctx, m, depth)
                if hits:
                    return self.kt_ret(hits[0][0], hits[0][1], depth) if "retx" in hits[0][0] else (hits[0][0]["ret"], self.types[hits[0][1].split("#")[0]])
                fq = self.kt_class(r[2], ctx) if r[2][:1].isupper() else None
                return (fq, None) if fq else (r[2], ctx) if r[2][:1].isupper() else (None, None)
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            if not tt:
                return None, None
            hits = self.kt_on(tt, c, r[2], r[3], ctx)
            if hits:
                hm, hk = hits[0]
                rt = self.kt_ret(hm, hk, depth) if "retx" in hm else (hm["ret"], self.types[hk.split("#")[0]])
                return (tt, c) if rt[0] in ("T", "S") else rt
            fq = self.resolve_type(tt, c)
            if fq and self.repo.get(fq):
                e = self.kt_entity(fq)
                if e:
                    return (e if r[2] in ("save", "getById", "getReferenceById", "findByIdOrNull", "getOne") else f"Optional<{e}>" if r[2] == "findById" else
                            f"List<{e}>" if r[2].startswith(("findAll", "saveAll")) else None), self.types[fq]
            if r[2] in ("also", "apply", "takeIf", "takeUnless", "copy"):
                return tt, c
            if r[2] in KEEP:
                return tt, c
            if r[2] in PICK:
                return self.kt_elem(tt, c)
            if base_type(tt).endswith(MAPS) and len(type_args(tt)) == 2 and r[2] in ("get", "getValue", "getOrPut", "remove", "getOrDefault"):
                return type_args(tt)[1], c
            return None, None
        return None, None

    def kt_entity(self, fq):
        for c in [fq] + self.supers(fq):
            for s in self.types[c]["extends"] + self.types[c]["implements"]:
                a = type_args(s)
                if a and base_type(s).endswith("Repository"):
                    return a[0]
        return None

    def kt_class(self, x, ctx):
        al = ctx.get("aliases", {}).get(x)
        return al if al in self.types else self.resolve_type(x, ctx)

    def kt_field(self, fqn, name, depth):
        for c in ([fqn] + self.supers(fqn)) if fqn else ():
            t = self.types.get(c)
            if t and name in t["fields"]:
                if t["fields"][name]:
                    return t["fields"][name], t
                if name in t.get("fvals", ()):
                    return self.kt_typeof(t["fvals"][name], t, {"locals": {}, "params": []}, depth + 1)
                return None, None
        return None, None

    # ---------- entries ----------
    def kt_find_entries(self):
        if not self.ktfiles:
            return
        mounts = defaultdict(list)   # function key -> [(caller key, path pieces)]
        routed = [(k, n["m"], n["t"]) for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("kt") and n["kind"] == "fn"]
        for k, m, t in routed:
            for c in m["calls"]:
                if c[1][0] in ("none", "name", "this") and len(c) > 8 and "route" in c[8] and c[8]["route"] is not None:
                    for hm, hk in self.kt_fn(c[1], c[0], c[2], t, m, 0) if c[1][0] == "none" else ():
                        if hm.get("ext") and re.search(r"Rout|Application", hm["ext"]):
                            mounts[hk].append((k, c[8]["route"]))

        def pre(key, depth=0, seen=()):
            ups = [x for x in mounts.get(key, ()) if x[0] not in seen]
            if not ups or depth > 6:
                return [[]]
            return [a + p for u, p in ups[:6] for a in pre(u, depth + 1, seen + (key,))]
        for k, m, t in routed:
            if m.get("ktroute"):
                verb, path, enc = m["ktroute"]
                own = next((kk for kk, mm, tt in routed if tt is t and mm["name"] == enc and mm is not m), None)
                paths = []
                for p in pre(own) if own else [[]]:
                    s = "/" + "/".join(x.strip("/") for x in p + path if x.strip("/"))
                    s = self.render_consts(s, t)
                    if s not in paths:
                        paths.append(s)
                kind = "ws" if verb in ("webSocket", "sse") else "http"
                self.kt_entries[k] = (kind, ("WS " if kind == "ws" else verb.upper() + " ") + ", ".join(paths))
            elif t["kind"] == "file" and re.search(r"\bApplication$", m.get("ext", "")) and m["name"] in ("module", "main"):
                self.kt_entries[k] = ("init", f"INIT {m['name']}")

    # ---------- calls ----------
    def kt_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, opts, names):
        """True or False when this settles the call; None leaves it to the Java rules (repositories, clients, queues)."""
        opts = opts or {}
        test = self.nodes[key]["kind"] == "test"
        if r[0] == "none":
            hits = self.kt_fn(r, name, argc, t, m, 0, opts.get("imp") or ())
            hits = [h for h in hits if h[1] in self.nodes] or hits
            if hits:
                return self.link(key, hits[:1] if len({h[1] for h in hits}) > 1 and hits[0][0].get("ext") is not None else hits, line, "exact" if not opts.get("ref") else "likely", cond)
            if name[:1].isupper():
                fq = self.kt_class(name, t)
                if fq:
                    self._tgt = fq
                    i = self.lookup(fq, "<init>", argc, up=False)
                    if i and i[0][1] in self.nodes:
                        self.add_edge(key, i[0][1], "call", line, "exact", cond)
                    return True
            for x in reversed(opts.get("imp") or ()):
                tt, _ = self.kt_typeof(x, t, m)
                if tt:
                    r = x
                    break
            else:
                return None if test and a0 and a0[0] == "str" and a0[1].startswith("/") else False
        tt, c = self.kt_typeof(r, t, m)
        if tt:
            fq = self.resolve_type(tt, c)
            ext = self.all_ext_supers(fq) if fq else set()
            nm = self.types[fq]["name"] if fq else ""
            if fq and not test and (ext & TABLES and name in TABLE_OPS or ext & ENTITIES and name in ENTITY_OPS):
                k = self.ext_node(f"db:{nm}#{name}", "db", f"DB {nm}.{name}", short=name)
                self.add_edge(key, k, "db", line, "exact", cond)
                return True
            hits = self.kt_on(tt, c, name, argc, t)
            if hits:
                return self.link(key, self.by_args(hits, args, t, m) if len(hits) > 1 else hits, line, "exact", cond)
            if base_type(tt) == "HttpClient" and name in HTTP and a0 and not test:
                u = self.arg_text(a0, t)
                k = self.ext_node(f"http:{HTTP[name]}:{u}", "http", f"HTTP {HTTP[name]} {u}")
                self.add_edge(key, k, "http", line, "exact", cond)
                return True
            if name in self.types.get(fq, {}).get("fields", ()):
                return True
            return None
        if test and a0 and a0[0] == "str" and a0[1].startswith("/") and name in HTTP:
            return None
        if name not in COMMON and name not in KEEP and name not in PICK and name not in SAME:
            hits = [(e, self.mkey(self.types[o], e)) for _, o, e in self.ktext.get(name, ())]
            if len(hits) == 1 and hits[0][1] in self.nodes:
                return self.link(key, hits, line, "likely", cond)
            return None
        return False

    def kt_extra_edges(self):
        for k, n in list(self.nodes.items()):
            m, t = n["m"], n["t"]
            if m is None or not t.get("kt"):
                continue
            for r, f, line, mode in m["facc"]:
                tt, c = self.kt_typeof(r, t, m)
                fq = self.resolve_type(tt, c) if tt else None
                for o in ([fq] + self.supers(fq)) if fq else ():
                    g = self.mbn.get((o, f))
                    if g and g[0][0].get("ktget") and g[0][1] in self.nodes and g[0][1] != k:
                        self.add_edge(k, g[0][1], "call", line, "exact", 0)
                    if f in self.types[o]["fields"]:
                        self.facc.add((k, o, f, mode, line))
                        break
