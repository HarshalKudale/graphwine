"""PHP on top of the shared resolver: Eloquent and Doctrine typing, Laravel and Symfony routes, jobs, events, facades."""
import os
import re
from collections import defaultdict

from . import node, php
from .java import base_type, type_args
from .paths import relpath

MODELS = {"Model", "Authenticatable", "Pivot", "MorphPivot", "User"}
ONE = {"first", "firstOrFail", "firstOrCreate", "firstOrNew", "find", "findOrFail", "create", "updateOrCreate", "sole", "make", "forceCreate", "findOrNew", "firstWhere",
       "findOneBy", "createOrFirst", "createQuietly", "fresh", "refresh", "replicate"}
MANY = {"get", "all", "paginate", "simplePaginate", "cursorPaginate", "cursor", "findMany", "lazy", "findBy", "findAll", "lazyById"}
ENDS = ONE - {"make", "firstOrNew", "replicate", "findOneBy"} | MANY | {"count", "exists", "doesntExist", "sum", "max", "min", "avg", "pluck", "value", "insert", "insertGetId",
        "insertOrIgnore", "update", "delete", "upsert", "increment", "decrement", "forceDelete", "restore", "truncate", "destroy", "chunk", "chunkById", "each", "eachById", "touch", "save",
        "saveOrFail", "saveQuietly", "push", "updateQuietly", "deleteQuietly", "attach", "detach", "sync", "syncWithoutDetaching", "toggle", "saveMany", "createMany", "updateExistingPivot"}
INSTANCE = {"save", "saveOrFail", "saveQuietly", "update", "updateQuietly", "delete", "deleteQuietly", "forceDelete", "restore", "push", "refresh", "fresh", "touch", "increment", "decrement"}
LISTS = {"Collection", "EloquentCollection", "LazyCollection", "array", "LengthAwarePaginator", "Paginator", "CursorPaginator", "ArrayCollection", "iterable", "Enumerable", "List"}
SAME = {"values", "where", "whereIn", "whereNotIn", "whereNotNull", "unique", "sortBy", "sortByDesc", "keyBy", "merge", "reject", "load", "loadMissing", "filter", "take", "skip",
        "slice", "sort", "reverse", "push", "add", "concat", "collect", "toBase", "each", "tap", "shuffle", "diff", "intersect", "through", "forPage", "getCollection", "when", "random"}
REQS = {"get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE", "head": "HEAD", "getJson": "GET", "postJson": "POST", "putJson": "PUT",
        "patchJson": "PATCH", "deleteJson": "DELETE"}
SQL = {"select", "selectOne", "insert", "update", "delete", "statement", "unprepared", "affectingStatement", "query", "prepare", "exec", "executeQuery", "executeStatement",
       "fetchAllAssociative", "fetchAssociative", "fetchOne", "createNativeQuery"}


class PhpMixin:
    def prep_php(self, files):
        self.phpfiles = {p: f for p, _, f in files if f.get("php")}
        self.php_entries, self.php_named, self.php_on = {}, {}, defaultdict(list)
        seen = set()
        for p, f in self.phpfiles.items():
            rel = relpath(p, self.root)
            f["tsctx"] = {"kt": True, "php": True, "aliases": f["aliases"]}
            pre = f["package"] + "." if f["package"] else ""
            for t in f["types"]:
                for k in ("extends", "implements"):  # use FormRequest as BaseRequest
                    t[k] = [f["aliases"].get(s.split("<")[0], s.split("<")[0]) + s[len(s.split("<")[0]):] for s in t[k]]
                if t["kind"] == "file" and pre + t["name"] in seen or pre + t["name"] in seen:  # index.php in two folders
                    t["name"] = re.sub(r"\W", "_", "_".join(rel[:-4].split("/")[-2:]))
                    while pre + t["name"] in seen:
                        t["name"] += "_"
                seen.add(pre + t["name"])
                if php.is_test_path(rel):
                    for m in t["methods"]:
                        if not any(a[0] == "Test" for a in m["annots"]):
                            m["annots"].append(["TestHelper", {}])
                if t["kind"] == "file":
                    for m in t["methods"]:
                        self.kttop[(f["package"], m["name"])].append(pre + t["name"])

    # ---------- types ----------
    def php_model(self, fq):
        return fq is not None and bool({base_type(s) for s in self.all_ext_supers(fq)} & MODELS)

    def php_typeof(self, r, ctx, m, depth):
        """(type, context), or None to leave it to the shared rules."""
        k = r[0]
        if k == "var":
            x = r[1]
            loc = m["locals"].get(x)
            if loc is not None and loc != "":
                if not isinstance(loc, list):
                    return loc, ctx
                got = self.kt_typeof(loc, ctx, dict(m, locals={a: b for a, b in m["locals"].items() if a != x}), depth + 1)
                if got[0]:
                    return got
            for p in m["params"]:
                if p[1] == x:
                    return p[0] or None, ctx
            return None, None
        if k in ("cls", "cconst"):
            fq = self.php_class(r[1], ctx)
            return (fq, None) if fq else (r[1], ctx)
        if k == "arr":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            return (f"array<{tt}>", c) if tt else (None, None)
        if k in ("new", "cast"):
            if r[1] in ("self", "static", "$this"):
                return ctx["fqn"], None
            return (self.php_class(r[1], ctx) or r[1] or None) if "<" not in r[1] else r[1], ctx
        if k == "lam":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1) if r[1][0] != "none" else (None, None)
            if tt and base_type(tt) == "Builder" and r[2] not in ("each", "chunk", "eachById"):
                return tt, c
            if tt and (type_args(tt) or tt.endswith("[]")) and r[2] in ("chunk", "chunkById"):
                return f"Collection<{type_args(tt)[0]}>", c
            return self.php_item(tt, c) if tt else (None, None)
        if k in ("each", "elem"):
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            return self.php_item(tt, c)
        if k == "field":
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            fq = self.resolve_type(tt, c) if tt else None
            if not fq:
                return None, None
            if r[1][0] == "this" or fq:
                hit = self.kt_field(fq, r[2], depth)
                if hit[0]:
                    return hit
            for hm, hk in self.lookup(fq, r[2], 0):  # $order->lines: a relation read like a property
                if hm.get("rel"):
                    o = self.types[hk.split("#")[0]]
                    f2 = self.php_class(hm["rel"][1], o)
                    if f2:
                        return (f"Collection<{f2}>" if hm["rel"][0] == "many" else f2), None
            return None, None
        if k == "call":
            if len(r) > 4 and r[4]:
                fq = self.php_class(r[4], ctx)
                if r[2] == "getRepository":
                    return f"EntityRepository<{fq or r[4]}>", None
                return (fq or r[4]), None
            if r[1][0] == "none":
                if r[2] == "collect":
                    return None, None
                hits = self.php_fn(r[2], ctx)
                return self.php_ret(hits[0], None, depth) if hits else (None, None)
            tt, c = self.kt_typeof(r[1], ctx, m, depth + 1)
            if not tt:
                return None, None
            fq, n = self.resolve_type(tt, c), r[2]
            if fq:
                hits = self.lookup(fq, n, r[3])
                if hits and hits[0][0].get("rel"):
                    f2 = self.php_class(hits[0][0]["rel"][1], self.types[hits[0][1].split("#")[0]])
                    return (f"Builder<{f2}>", None) if f2 else (None, None)
                if hits:
                    return self.php_ret(hits[0], (tt, c), depth)
                for s in [fq] + self.supers(fq):
                    if n in self.types[s].get("pmeth", ()):
                        g = self.types[s]["pmeth"][n]
                        return (tt, c) if g in ("static", "self", "$this") else (g, self.types[s])
                if self.php_model(fq):
                    return (fq if n in ONE else f"Collection<{fq}>" if n in MANY else f"Builder<{fq}>" if n not in ENDS and n not in ("toArray", "toJson", "getKey") else None), None
                ent = self.php_entity(fq)
                if ent:
                    return (ent[0] if n in ("find", "findOneBy") else f"Collection<{ent[0]}>" if n in ("findBy", "findAll") else None), ent[1]
                return None, None
            b, a = base_type(tt), type_args(tt)
            if b in ("Builder", "EntityRepository") and a:
                sc = self.lookup(self.resolve_type(a[0], c) or "", "scope" + n[:1].upper() + n[1:], -1)
                return (a[0] if n in ONE else f"Collection<{a[0]}>" if n in MANY else tt if sc or n not in ENDS else None), c
            if b in LISTS and a:
                return (tt if n in SAME else a[0] if n in ("first", "last", "pop", "shift", "sole", "firstOrFail", "find", "get", "pull", "firstWhere", "random", "current") else None), c
            return None, None
        return None

    def php_ret(self, hit, recv, depth):
        hm, hk = hit
        o = self.types[hk.split("#")[0]]
        if hm["ret"] in ("static", "self", "$this", ".this"):
            return recv or (o["fqn"], None)
        if hm["ret"]:
            return hm["ret"], o
        return self.kt_typeof(hm["retx"], o, hm, depth + 1) if hm.get("retx") and depth < 8 else (None, None)

    def php_item(self, tt, c):
        if not tt:
            return None, None
        if tt.endswith(("[]", "...")):
            return re.sub(r"(\[\]|\.\.\.)$", "", tt), c
        return (type_args(tt)[-1], c) if type_args(tt) and base_type(tt) != "EntityRepository" else (None, None)

    def php_class(self, x, ctx):
        if not x:
            return None
        head, _, rest = x.partition(".")
        al = ctx.get("aliases", {}).get(head)
        if al:
            x = al + ("." + rest if rest else "")
            return x if x in self.types else None
        if rest:
            for i in self.import_index(ctx)[0].get(head, ()):
                if i + "." + rest in self.types:
                    return i + "." + rest
            if ctx["pkg"] + "." + x in self.types:
                return ctx["pkg"] + "." + x
        return self.resolve_type(x, ctx)

    def php_entity(self, fq):
        """The entity of a Doctrine repository class: (type, context)."""
        for s in [fq] + self.supers(fq):
            for x in self.types[s]["extends"]:
                if re.search(r"Repository$", base_type(x)):
                    if type_args(x):
                        return type_args(x)[0], self.types[s]
                    n = re.sub(r"Repository$", "", self.types[s]["name"])
                    e = next((f for f in self.simple.get(n, ()) if not self.types[f]["test"]), None)
                    return (e or n), None
        return None

    def php_fn(self, name, ctx):
        """[(method, key)] of a plain function."""
        if name not in self._topnames:
            return []
        for i in self.import_index(ctx)[0].get(name, ()):
            if (i.rpartition(".")[0], name) in self.kttop:
                return [h for c in self.kttop[(i.rpartition(".")[0], name)] for h in self.lookup(c, name, -1)][:1]
        for pk in (ctx["pkg"], ""):
            hs = [h for c in self.kt_near(self.kttop.get((pk, name), ()), ctx) for h in self.lookup(c, name, -1) if self.types[c].get("php")]
            if hs:
                return hs[:1]
        return []

    # ---------- entries ----------
    def php_find_entries(self):
        if not self.phpfiles:
            return
        fns = [(k, n["m"], n["t"]) for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("php") and n["kind"] == "fn"]
        mounts = defaultdict(list)
        for k, m, t in fns:
            for x in m.get("phproutes", ()):
                if x[0] == "file":
                    mounts[x[2].split("/")[-1]].append(("/".join(p.strip("/") for p in x[1] if p.strip("/")), x[5]))
        labels = defaultdict(list)
        for k, m, t in fns:
            for x in m.get("phproutes", ()):
                if x[0] == "file":
                    continue
                verb, path, h, ns, line, name = x
                hk = self.php_target(h, ns, t)
                base = os.path.basename(t["file"])
                for pre, npre in (mounts.get(base) or [("api" if base == "api.php" and "/routes/" in t["file"].replace("\\", "/") else "", "")]):
                    p = "/" + "/".join(s.strip("/") for s in [pre] + path if s and s.strip("/"))
                    p = re.sub(r"\{(\w+)[:?][^{}]*\}", r"{\1}", p)
                    if hk in self.nodes:
                        labels[hk].append((verb, p))
                        self.decl.setdefault(hk, []).append((t["file"], line))
                        if name:
                            self.php_named.setdefault(npre + name, hk)
        for k, m, t in fns:
            ext = {base_type(s) for s in self.all_ext_supers(t["fqn"])}
            an = {a[0]: a[1] for a in m["annots"]}
            cl = {a[0]: a[1] for a in t["annots"]}
            p0 = base_type(m["params"][0][0]) if m["params"] else ""
            pub, last, e = not {"private", "protected"} & set(m["mods"]), t["name"], None
            rel = "/" + relpath(t["file"], self.root)
            if k in labels:
                e = ("http", self.cs_label(labels[k]))
            elif "Route" in an or m["name"] == "__invoke" and "Route" in cl or any(v in an for v in ("Get", "Post", "Put", "Delete", "Patch")):
                pre = next((a.get("value") or a.get("path") or "" for n2, a in t["annots"] if n2 == "Route"), "")
                rs = []
                for n2, a in m["annots"] if "Route" in an else [["Route", cl.get("Route", {})]] if "Route" in cl else m["annots"]:
                    if n2 in ("Route", "Get", "Post", "Put", "Delete", "Patch"):
                        own = a.get("value") or a.get("path") or ""
                        ms = a.get("methods") or ([n2.upper()] if n2 != "Route" else ["ANY"])
                        p = "/" + "/".join(s.strip("/") for s in ((pre, own) if "Route" in an else (own,)) if isinstance(s, str) and s.strip("/"))
                        rs.append(("|".join(x.split("::")[-1].replace("METHOD_", "") for x in (ms if isinstance(ms, list) else [ms])), re.sub(r"\{!?(\w+)[^{}]*\}", r"{\1}", p)))
                        if a.get("name"):
                            self.php_named.setdefault((cl.get("Route", {}).get("name") or "") + a["name"], k)
                e = ("http", self.cs_label(rs))
            elif m["name"] in ("handle", "execute", "__invoke") and ("Command" in ext or "AsCommand" in cl):
                nm = (t["consts"].get("signature") or t["consts"].get("name") or t["consts"].get("defaultName") or cl.get("AsCommand", {}).get("name") or cl.get("AsCommand", {}).get("value") or last)
                e = ("cli", f"CLI {re.split(r'[ {]', str(nm).strip())[0].strip()}")
            elif m["name"] == "handle" and len(m["params"]) > 1 and (m["params"][1][0].endswith("Closure") or m["params"][1][1] == "next") or \
                    m["name"] == "process" and "MiddlewareInterface" in ext:
                e = ("callback", f"MIDDLEWARE {last}")
            elif m["name"] in ("handle", "__invoke") and (re.search(r"/Jobs?/", rel) or "ShouldQueue" in ext and not re.search(r"/Listeners?/", rel)) and pub:
                e = ("queue", f"JOB {last}")
            elif m["params"] and pub and p0[:1].isupper() and (re.search(r"/(Listeners?|EventListener|EventSubscriber|Subscribers?|MessageHandler|Observers?)/", rel)
                                                               and (m["name"].startswith(("handle", "on", "__invoke")) or "Observer" in rel)
                                                               or {"AsEventListener", "AsMessageHandler", "MessageHandlerInterface"} & (set(cl) | set(an) | ext)):
                e = ("event", f"EVENT {p0}" + (f".{m['name']}" if "Observer" in rel else ""))
                fq = self.php_class(m["params"][0][0], t)
                if "Observer" not in rel:
                    self.php_on[fq or m["params"][0][0]].append(k)
            elif m.get("phpmain") and (rel.count("/") == 1 or re.match(r"/(public|bin|web|scripts?)/", rel)) and not m.get("phproutes"):
                e = ("main", f"MAIN {rel[1:]}")
            elif m["name"] in ("boot", "register") and "ServiceProvider" in ext:
                e = ("init", f"INIT {last}.{m['name']}")
            elif pub and ("override" in {a.lower() for a in an} or m["name"] in ("toArray", "toMail", "build", "envelope", "content", "via", "broadcastOn", "rules", "authorize",
                    "configureFields", "buildForm", "configureOptions", "getSubscribedEvents", "vote", "voteOnAttribute", "supports")) and ext and not self.lookup_super_in_project(t, m) and "/database/" not in rel \
                    and not ext & {"FormRequest"}:
                e = ("callback", f"CALLBACK {last}.{m['name']} ({sorted(ext)[0]})")
            if e:
                self.php_entries[k] = e
        for t in self.types.values():
            for ev, ls in t.get("listen", ()):
                evq = self.php_class(ev, t) if ev else None
                for l in ls:
                    lq = self.php_class(l, t) if l else None
                    for hm, hk in (self.lookup(lq, "handle", -1) or self.lookup(lq, "__invoke", -1)) if lq else ():
                        if hk in self.nodes and hk not in self.php_on[evq or ev]:
                            self.php_on[evq or ev].append(hk)
                            self.php_entries.setdefault(hk, ("event", f"EVENT {base_type(ev)}"))

    def php_target(self, h, ns, t):
        if h[0] == "fn":
            return next((x[1] for x in self.methods[t["fqn"]] if x[0]["name"] == h[1]), None)
        c = str(h[1]).lstrip(".")
        fq = self.php_class(c, t)
        for g in ("App.Http.Controllers." + ns + c, ns + c, c):
            fq = fq or (g if g in self.types else None)
        fq = fq or next(iter(self.simple.get(c.split(".")[-1], [])), None)
        hits = self.lookup(fq, h[2], -1) if fq else []
        return hits[0][1] if hits else None

    # ---------- calls ----------
    def php_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        test = self.nodes[key]["kind"] == "test"

        def ext(k, sub, label, kind, short=None):
            self.add_edge(key, self.ext_node(k, sub, label, short=short), kind, line, "exact", cond)
            return True

        def fire(what, c):
            """An event, job or message handed over: the methods that take it run."""
            fq = self.php_class(what, c) if c else self.resolve_type(what, t) if what else None
            ks = list(self.php_on.get(fq or what, ()))
            for hm, hk in (self.lookup(fq, "handle", -1) or self.lookup(fq, "__invoke", -1)) if fq else ():
                ks.append(hk)
            for k in ks:
                if k in self.nodes and k != key:
                    self.add_edge(key, k, "async", line, "exact", cond)
            return bool(ks)
        if test and (name in REQS or name in ("request", "call", "json")) and r[0] != "none":
            hit = None
            if opts.get("route"):
                hit = self.php_named.get(opts["route"])
            else:
                url = raw if name in REQS else opts.get("a1")
                if url and (r == ["this"] or url.startswith("/")) and not url.startswith("http"):
                    hit = self.match_route(REQS.get(name) or (raw or "").upper(), "/" + url.lstrip("/"))
            if hit:
                self.add_edge(key, hit, "call", line, "likely", cond)
                own = [h for h in self.lookup(t["fqn"], name, argc) if h[1] in self.nodes] if r == ["this"] else []
                return self.link(key, own[:1], line, "exact", cond) if own else True
        if name == "<init>":
            fq = self.php_class(r[1], t) if r[0] == "new" else t["fqn"]
            if fq:
                self._tgt = fq
                hits = self.lookup(fq, "<init>", argc)
                return bool(hits) and self.link(key, hits[:1], line, "exact", cond)
            return False
        if r[0] == "none":
            if name in ("event", "dispatch", "dispatch_sync", "broadcast") and args:
                tt, c = self.kt_typeof(args[0], t, m)
                if tt and fire(tt, c):
                    return True
            hits = self.php_fn(name, t)
            if hits:
                return self.link(key, hits, line, "exact", cond)
            if name in ("file_get_contents", "curl_init") and raw and raw.startswith("http"):
                return ext(f"http:GET:{raw}", "http", f"HTTP GET {raw}", "http")
            if name == "mail":
                return ext("mail:send", "http", "MAIL send", "http")
            return False
        root, x = r, 0
        while root[0] in ("call", "field") and x < 60:
            root, x = root[1], x + 1
        fac = root[1].split(".")[-1] if root[0] == "cls" else ""
        if fac and self.php_class(root[1], t):
            fac = ""
        url = raw if raw is not None else self.arg_text(a0, t) if a0 else "?"
        if not test and fac:
            if fac == "Http" and (name in REQS or name == "send" and opts.get("a1")):
                v, u = (REQS[name], url) if name in REQS else (raw or "ANY", opts["a1"])
                return ext(f"http:{v}:{u}", "http", f"HTTP {v} {u}", "http")
            if fac == "DB" and r == root and name in SQL and raw:
                tb, v = node.sql_op(raw) if raw.strip() else ("sql", name)
                return ext(f"db:{tb}#{v}", "db", f"DB {tb}.{v}", "db", v)
            if fac == "DB" and name == "table" and raw:
                return ext(f"db:{raw}#query", "db", f"DB {raw}.query", "db", "query")
            if fac in ("Cache", "Redis") and name not in ("driver", "store", "connection", "tags", "lock"):
                return ext(f"cache:{fac}:{name}", "cache", f"{'REDIS' if fac == 'Redis' else 'CACHE'} {name}", "db", name)
            if fac == "Storage" and name in ("put", "get", "delete", "putFile", "putFileAs", "download", "exists", "url", "copy", "move"):
                return ext(f"http:storage:{name}", "http", f"HTTP STORAGE {name}", "http")
        if fac in ("Mail", "Notification") and name in ("send", "queue", "later", "sendNow", "notify") and args:
            tt = next((x for x in (self.kt_typeof(a, t, m)[0] for a in args) if x and x[:1].isupper() and base_type(x) not in LISTS), None)
            return test or ext(f"mail:{tt}", "http", f"MAIL {base_type(tt or 'send')}", "http")
        if fac in ("Event", "Bus", "Queue") and name in ("dispatch", "dispatchSync", "push", "later", "dispatchNow", "until") and args:
            tt, c = self.kt_typeof(args[0], t, m)
            return bool(tt) and fire(tt, c)
        tt, c = self.kt_typeof(r, t, m)
        if not tt:
            return False
        fq, b = self.resolve_type(tt, c), base_type(tt)
        if fq:
            if name in ("dispatch", "dispatchSync", "dispatchIf", "dispatchUnless", "dispatchAfterResponse") and r[0] == "cls" and fire(fq, None):
                return True
            hits = self.lookup(fq, name, argc) or self.lookup(fq, "scope" + name[:1].upper() + name[1:], -1)
            if hits:
                return self.link(key, hits[:1], line, "exact" if not opts.get("ref") else "likely", cond)
            if self.php_model(fq):
                nm = self.types[fq]["name"]
                if name in ENDS and (r[0] == "cls" or name in INSTANCE or name in MANY | ONE) and not test:
                    return ext(f"db:{nm}#{name}", "db", f"DB {nm}.{name}", "db", name)
                return False
            ent = self.php_entity(fq)
            if ent and not test and re.match(r"(find|count|createQueryBuilder|matching|add$|save$|remove$)", name):
                e = base_type(ent[0])
                op = "query" if name == "createQueryBuilder" else name
                return ext(f"db:{e}#{op}", "db", f"DB {e}.{op}", "db", op)
            return False
        a = type_args(tt)
        if b == "Builder" and a:
            sc = self.lookup(self.resolve_type(a[0], c) or "", "scope" + name[:1].upper() + name[1:], -1)
            if sc:
                return self.link(key, sc[:1], line, "exact", cond)
            if name in ENDS and not test:
                return ext(f"db:{base_type(a[0])}#{name}", "db", f"DB {base_type(a[0])}.{name}", "db", name)
            return False
        if test:
            return False
        if b in ("EntityManagerInterface", "EntityManager", "ObjectManager", "DocumentManager") and name in ("persist", "remove", "flush", "find", "refresh", "createQuery", "merge"):
            at = self.kt_typeof(args[0], t, m)[0] if args else None
            e = base_type(at or "") if name != "flush" else ""
            e = e if e[:1].isupper() else "EntityManager"
            return ext(f"db:{e}#{name}", "db", f"DB {e}.{name}", "db", name)
        if b == "EntityRepository" and a and re.match(r"find|count|createQueryBuilder", name):
            return ext(f"db:{base_type(a[0])}#{name}", "db", f"DB {base_type(a[0])}.{name}", "db", name)
        if name in SQL and raw and b in ("PDO", "Connection", "mysqli", "ConnectionInterface", "EntityManagerInterface") and raw.strip():
            tb, v = node.sql_op(raw)
            return ext(f"db:{tb}#{v}", "db", f"DB {tb}.{v}", "db", v)
        if b in ("Client", "ClientInterface", "HttpClientInterface", "GuzzleClient") and (name in REQS or name in ("request", "requestAsync")):
            v, u = (REQS[name], url) if name in REQS else ((raw or "ANY").upper(), opts.get("a1") or "?")
            return ext(f"http:{v}:{u}", "http", f"HTTP {v} {u}", "http")
        if b in ("MessageBusInterface", "EventDispatcherInterface", "Dispatcher") and name == "dispatch" and args:
            at, c2 = self.kt_typeof(args[0], t, m)
            return bool(at) and fire(at, c2)
        if b in ("MailerInterface", "Mailer") and name == "send":
            return ext("mail:send", "http", "MAIL send", "http")
        if b == "CacheInterface" or b == "CacheItemPoolInterface":
            return ext(f"cache:CACHE:{name}", "cache", f"CACHE {name}", "db", name)
        return False

    def php_extra_edges(self):
        """A FormRequest parameter: Laravel runs its checks before the action."""
        for k, e in self.php_entries.items():
            if e[0] != "http":
                continue
            m, t = self.nodes[k]["m"], self.nodes[k]["t"]
            for p in m["params"]:
                fq = self.php_class(p[0], t) if p[0] else None
                if fq and "FormRequest" in {base_type(s) for s in self.all_ext_supers(fq)}:
                    for nm in ("authorize", "rules", "prepareForValidation", "withValidator", "passedValidation"):
                        for hm, hk in self.lookup(fq, nm, -1)[:1]:
                            if hk in self.nodes:
                                self.add_edge(k, hk, "call", m["line"], "likely", 0)
