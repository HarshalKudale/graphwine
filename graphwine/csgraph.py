"""C# on top of the shared resolver: partial classes, ASP.NET routes, mediator and bus handlers, EF Core, Dapper, HttpClient."""
import os
import re
from collections import defaultdict

from . import csharp, node
from .java import base_type, type_args

HANDLERS = {"IRequestHandler": 0, "ICommandHandler": 0, "IQueryHandler": 0, "IStreamRequestHandler": 0, "INotificationHandler": 1, "IConsumer": 1,
            "IHandleMessages": 1, "IEventHandler": 1, "IDomainEventHandler": 1, "IIntegrationEventHandler": 1, "IAsyncNotificationHandler": 1, "IHandler": 0}
SENDS = {"Send", "SendAsync", "Publish", "PublishAsync", "Enqueue", "EnqueueAsync", "Dispatch", "DispatchAsync", "Raise", "RaiseAsync", "InvokeAsync",
         "Invoke", "Execute", "ExecuteAsync", "Query", "QueryAsync", "CreateStream", "PublishEvent", "RequestAsync", "GetResponse"}
BUILDS = {"Where", "Include", "ThenInclude", "AsNoTracking", "AsQueryable", "OrderBy", "OrderByDescending", "Select", "Skip", "Take", "AsSplitQuery",
          "IgnoreQueryFilters", "AsTracking", "Distinct", "GroupBy", "Join", "SelectMany", "AsAsyncEnumerable", "TagWith", "ProjectTo", "Set"}
HTTP = {"Get": "GET", "GetString": "GET", "GetStream": "GET", "GetByteArray": "GET", "GetFromJson": "GET", "Post": "POST", "PostAsJson": "POST",
        "Put": "PUT", "PutAsJson": "PUT", "Delete": "DELETE", "DeleteFromJson": "DELETE", "Patch": "PATCH", "PatchAsJson": "PATCH"}
VERBS = {"HttpGet": "GET", "HttpPost": "POST", "HttpPut": "PUT", "HttpDelete": "DELETE", "HttpPatch": "PATCH", "HttpHead": "HEAD", "HttpOptions": "OPTIONS"}
BUILDER = re.compile(r"^(IEndpointRouteBuilder|RouteGroupBuilder|WebApplication|IApplicationBuilder)$")
REPO = re.compile(r"^I?(Read)?(\w*Repository(Base)?|ReadRepositoryBase)$")
SEARCH = re.compile(r"^(Query|Execute|ExecuteScalar|QueryFirst|QueryFirstOrDefault|QuerySingle|QuerySingleOrDefault|QueryMultiple|ExecuteReader|FromSqlRaw|FromSql|"
                    r"FromSqlInterpolated|ExecuteSqlRaw|ExecuteSqlInterpolated|ExecuteSql|SqlQuery|SqlQueryRaw)$")


class CsMixin:
    def prep_cs(self, files):
        self.csfiles = {p: f for p, _, f in files if f.get("cs")}
        self.cs_entries = {}
        if not self.csfiles:
            return
        glob = sorted({g for f in self.csfiles.values() for g in f["globals"]})
        first = {}
        for p, f in self.csfiles.items():
            rel = os.path.relpath(p, self.root).replace(os.sep, "/")
            test = csharp.is_test_path(rel)
            ns = f["package"].split(".")
            f["imports"] = list(dict.fromkeys(f["imports"] + [".".join(ns[:i]) + ".*" for i in range(len(ns) - 1, 0, -1)] + glob))
            f["tsctx"] = {"kt": True, "cs": True, "aliases": f["aliases"]}
            keep = []
            for t in f["types"]:
                fq = (f["package"] + "." if f["package"] else "") + t["name"]
                if test:
                    for m in t["methods"]:
                        if not any(a[0] in ("Test", "TestHelper") for a in m["annots"]):
                            m["annots"].append(["TestHelper", {}])
                old = first.get(fq)
                if old and "partial" in t["mods"] and not t.get("top") and not old[0].get("top"):  # the rest of a class from another file
                    o, of = old
                    for m in t["methods"]:
                        m["gofile"] = p
                        while any(x["sk"] == m["sk"] for x in o["methods"]):
                            m["sk"] += "~"
                        o["methods"].append(m)
                    for k in ("fields", "consts", "fcols", "fvals"):
                        for a, b in t[k].items():
                            o[k].setdefault(a, b)
                    for k in ("extends", "implements", "annots"):
                        o[k] += [x for x in t[k] if x not in o[k]]
                    of["imports"] = list(dict.fromkeys(of["imports"] + f["imports"]))
                    of["aliases"].update(f["aliases"])
                    continue
                if old:  # Program in each project, or the same class name in two of them
                    parts = [x for x in rel.split("/")[:-1] if x not in ("src", "test", "tests")]
                    t["name"] += "_" + re.sub(r"\W", "_", parts[0] if parts else "2")
                    fq = (f["package"] + "." if f["package"] else "") + t["name"]
                    if fq in first:
                        t["name"] += str(len(first))
                        fq = (f["package"] + "." if f["package"] else "") + t["name"]
                first[fq] = (t, f)
                for m in t["methods"]:
                    if m["ext"]:
                        self.ktext[m["name"]].append((m["ext"], fq, m))
                keep.append(t)
            f["types"] = keep

    def cs_index(self):
        """Which methods handle which message type."""
        self.cs_handlers = defaultdict(list)   # message fqn -> [(key, is event)]
        for fq, t in self.types.items():
            if not t.get("cs") or t["test"]:
                continue
            for s in t["implements"] + t["extends"]:
                b, a = base_type(s), type_args(s)
                if b in HANDLERS and a:
                    msg = self.resolve_type(a[0], t)
                    for m, k in self.methods.get(fq, ()):
                        if msg and k in self.nodes and m["name"] in ("Handle", "HandleAsync", "Consume", "ConsumeAsync", "Execute", "ExecuteAsync") and m["params"] \
                                and (self.resolve_type(m["params"][0][0], t) == msg or base_type(m["params"][0][0]) == "ConsumeContext"):
                            self.cs_handlers[msg].append((k, HANDLERS[b]))

    # ---------- entries ----------
    def cs_attr_routes(self, t, m):
        """[(verb, path)] of a controller action, from its attributes and its class's, or the {controller}/{action} convention."""
        chain = [t] + [self.types[s] for s in self.supers(t["fqn"])]
        name = t["name"].split(".")[-1]
        ctl = re.sub(r"Controller$", "", name)
        action = re.sub(r"Async$", "", m["name"])
        pre = next((v for c in chain for v in [[a[1].get("value") for a in c["annots"] if a[0] == "Route" and a[1].get("value")]] if v), [])
        an = [(a[0], a[1].get("value") or a[1].get("template")) for a in m["annots"]]
        own = [v for a, v in an if a == "Route" and v]
        verbs = [(VERBS[a], v) for a, v in an if a in VERBS]
        if not verbs:
            verbs = [("ANY", None)]
        out = []
        for verb, tpl in verbs:
            for o in ([tpl] if tpl is not None else own or [None]):
                if o is None and not pre:
                    ps = [f"/{ctl}/{action}"]
                elif o is not None and (o.startswith(("/", "~/")) or not pre):
                    ps = ["/" + o.lstrip("~/")]
                else:
                    ps = ["/" + "/".join(x.strip("/") for x in (p, o) if x and x.strip("/")) for p in pre]
                for p in ps:
                    p = self.cs_path(p, t).replace("[controller]", ctl).replace("[action]", action)
                    area = next((a[1].get("value") for c in chain for a in c["annots"] if a[0] == "Area"), "")
                    out.append((verb, p.replace("[area]", area or "")))
        return out

    def cs_path(self, p, t):
        p = re.sub(r"\{\**(\w+)[:?=][^{}]*\}", r"{\1}", p)
        return self.render_consts(p, t) if re.search(r"\{\w+\.\w+\}|\{[A-Z]\w*\}", p) else p

    def cs_prefix(self, r, key, m, t, depth=0, seen=()):
        """The path prefixes a route builder expression carries: its MapGroup calls, and those of whoever passed it in."""
        if not r or depth > 12:
            return [""]
        if r[0] == "group":
            return [p + "/" + r[2].strip("/") if r[2].strip("/") else p for p in self.cs_prefix(r[1], key, m, t, depth + 1, seen)]
        if r[0] == "call":
            return self.cs_prefix(r[1], key, m, t, depth + 1, seen)
        if r[0] == "name":
            loc = m["locals"].get(r[1])
            if isinstance(loc, list):
                return self.cs_prefix(loc, key, dict(m, locals={k: v for k, v in m["locals"].items() if k != r[1]}), t, depth + 1, seen)
            enc = m.get("csenc") and next((x for x in self.methods[t["fqn"]] if x[0]["name"] == m["csenc"]), None)
            if enc:
                return self.cs_prefix(r, enc[1], enc[0], t, depth + 1, seen)
            ups = [u for u in self.cs_mounts.get(key, ()) if u[0] not in seen]
            if ups:
                return list(dict.fromkeys(p for uk, um, ut, ur in ups[:6] for p in self.cs_prefix(ur, uk, um, ut, depth + 1, seen + (key,))))
            if any(base_type(s) in ("IEndpointGroup", "EndpointGroupBase") for s in t["implements"] + t["extends"]):
                return ["/api/" + t["name"]]
        return [""]

    def cs_find_entries(self):
        if not self.csfiles:
            return
        self.cs_index()
        fns = [(k, n["m"], n["t"]) for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("cs") and n["kind"] == "fn"]
        self.cs_mounts = defaultdict(list)
        takes = defaultdict(list)
        for k, m, t in fns:
            if BUILDER.match(m["ext"]) or any(BUILDER.match(p[0]) for p in m["params"]):
                takes[m["name"]].append((k, m))
        hubs = {}
        for k, m, t in fns:
            for c in m["calls"]:
                if c[0] == "MapHub" and c[8].get("targ") and c[7]:
                    hubs[self.resolve_type(c[8]["targ"], t)] = c[7]
                if c[0] not in takes:
                    continue
                hits = [x for x in takes[c[0]] if x[1]["ext"] or c[1][0] != "none" or x[0].startswith(t["fqn"] + "#")]
                for hk, hm in hits[:3]:
                    i = next((i for i, p in enumerate(hm["params"]) if BUILDER.match(p[0])), None)
                    r = c[1] if hm["ext"] and BUILDER.match(hm["ext"]) else c[6][i] if i is not None and i < len(c[6]) else None
                    if r:
                        self.cs_mounts[hk].append((k, m, t, r))
        labels = defaultdict(list)
        for k, m, t in fns:
            for verb, path, r, h, line in m.get("csroutes", ()):
                if h[0] == "fn":
                    hk = next((x[1] for x in self.methods[t["fqn"]] if x[0]["name"] == h[1]), None)
                else:
                    hits = self.kt_fn(h[1], h[2], -1, t, m, 0) if h[1][0] == "none" else []
                    if h[1][0] != "none":
                        tt, c = self.kt_typeof(h[1], t, m)
                        hits = self.kt_on(tt, c, h[2], -1, t) if tt else []
                    hk = hits[0][1] if hits else None
                if hk in self.nodes:
                    for p in self.cs_prefix(r, k, m, t):
                        path2 = self.cs_path("/" + "/".join(x for x in (p.strip("/"), path.strip("/")) if x), t)
                        labels[hk].append((verb, path2))
        for k, m, t in fns:
            ext = {base_type(s) for s in self.all_ext_supers(t["fqn"])}
            pub = "public" in m["mods"] and "static" not in m["mods"] and m["name"] != "<init>" and not m.get("ktget")
            an = {a[0]: a[1] for a in m["annots"]}
            cl = {a[0] for a in t["annots"]}
            last = t["name"].split(".")[-1]
            e = None
            if k in labels:
                e = ("http", self.cs_label(labels[k]))
            elif set(an) & set(VERBS) and (pub or "Route" in an) or pub and "abstract" not in t["mods"] and "NonAction" not in an and "override" not in m["mods"] and \
                    (last.endswith("Controller") and ext & {"Controller", "ControllerBase", "ODataController"} or "ApiController" in cl):
                e = ("http", self.cs_label(self.cs_attr_routes(t, m)))
            elif re.match(r"On(Get|Post|Put|Delete)", m["name"]) and (ext & {"PageModel"} or last.endswith("Model") and t["file"].endswith(".cshtml.cs")):
                rel = t["file"].replace("\\", "/")
                area = re.search(r"/Areas/([^/]+)/Pages/", rel)
                rel = (area.group(1) + "/" if area else "") + rel.split("/Pages/")[-1].replace(".cshtml.cs", "")
                h = re.sub(r"^On(Get|Post|Put|Delete)|Async$", "", m["name"])
                e = ("http", re.match(r"On(Get|Post|Put|Delete)", m["name"]).group(1).upper() + " /" + re.sub(r"(^|/)Index$", "", rel) + (f"?handler={h}" if h else ""))
            elif "Function" in an or "FunctionName" in an:
                trig = [a for p in m["params"] for a in p[2] if a.endswith("Trigger")]
                nm = (an.get("Function") or an.get("FunctionName")).get("value")
                e = ("sched" if "TimerTrigger" in trig else "http" if "HttpTrigger" in trig or not trig else "queue", f"FUNCTION {nm}")
            elif m["name"] == "Main" and "static" in m["mods"]:
                e = ("main", "MAIN")
            elif pub and ext & {"Hub"} and "override" not in m["mods"]:
                e = ("http", f"WS {hubs.get(t['fqn'], '/' + last)} {m['name']}")
            elif m["name"] == "ExecuteAsync" and "BackgroundService" in ext or m["name"] == "StartAsync" and "IHostedService" in ext:
                e = ("init", f"SERVICE {last}")
            elif m["name"] == "Execute" and ext & {"IJob", "IInvocable"} or m["name"] == "Invoke" and "IInvocable" in ext:
                e = ("sched", f"JOB {last}")
            elif m["name"] in ("Consume", "Handle", "HandleAsync") and ext & {x for x, ev in HANDLERS.items() if ev} and m["params"]:
                e = ("event", f"EVENT {(type_args(m['params'][0][0]) or [base_type(m['params'][0][0])])[0]}")
            elif m["name"] in ("Invoke", "InvokeAsync") and m["params"] and m["params"][0][0] == "HttpContext":
                e = ("callback", f"MIDDLEWARE {last} (every request)")
            elif re.search(r"\w+\.\w+Base$", " ".join(t["extends"])) and "override" in m["mods"] and any("ServerCallContext" in p[0] for p in m["params"]):
                e = ("grpc", f"GRPC {re.sub(r'Base$', '', t['extends'][0].split('.')[-1])}/{m['name']}")
            elif "override" in m["mods"] and ext and not ext & {"Migration", "ModelSnapshot"} and not self.lookup_super_in_project(t, m) and m["name"] not in ("ToString", "Equals", "GetHashCode", "Dispose") \
                    or m["name"] in ("OnActionExecuting", "OnActionExecuted", "OnActionExecutionAsync", "OnException", "OnExceptionAsync", "OnAuthorization", "OnAuthorizationAsync"):
                e = ("callback", f"CALLBACK {last}.{m['name']} ({sorted(ext)[0] if ext else 'filter'})")
            if e:
                self.cs_entries[k] = e

    @staticmethod
    def cs_label(routes):
        by = defaultdict(list)
        for v, p in routes:
            if p not in by[v]:
                by[v].append(p)
        return ", ".join(f"{v} {', '.join(ps)}" for v, ps in by.items())

    # ---------- calls ----------
    def cs_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        """True when a library rule settles the call; None goes on to the shared typing."""
        test = self.nodes[key]["kind"] == "test"
        if name in SENDS and args:
            tt, c = self.kt_typeof(args[0], t, m)
            msg = self.resolve_type(tt, c) if tt else None
            hs = self.cs_handlers.get(msg) if msg else None
            if hs:
                for k, ev in hs:
                    if k != key:
                        self.add_edge(key, k, "async" if ev else "call", line, "exact", cond)
                if r[0] == "none":  # the project's own Send(..) around the mediator: both run
                    return None
                own = self.kt_typeof(r, t, m)
                return not (own[0] and self.kt_on(*own, name, argc, t)) or None
        if name == "<init>":
            fq = self.resolve_type(r[1], t) if r[0] == "new" else None
            if fq:
                self._tgt = fq
            return None
        short = re.sub(r"Async$", "", name)
        url = raw if raw is not None else a0 and a0[0] == "name" and self.arg_text(a0, t)
        if test:
            if raw is not None and short in HTTP and "<" not in raw:
                hit = self.match_route(HTTP[short], "/" + raw.split("?")[0].lstrip("/"))
                if hit:
                    self.add_edge(key, hit, "call", line, "likely", cond)
                    return True
            return None
        if opts.get("ref"):
            return None
        tt, c = self.kt_typeof(r, t, m) if r[0] != "none" else (None, None)
        b = base_type(tt or "")
        if b == "HttpClient" and (short in HTTP or opts.get("req")):
            verb, u = opts["req"] if opts.get("req") else (HTTP[short], url)
            u = self.render_consts(u, t) if u else "?"
            self.add_edge(key, self.ext_node(f"http:{verb}:{u}", "http", f"HTTP {verb} {u}"), "http", line, "exact", cond)
            return True
        if b == "DbSet" and type_args(tt):
            ent = type_args(tt)[0].split(".")[-1]
            if self.kt_on(tt, c, name, argc, t):
                return None
            op = "Query" if short in BUILDS else short
            self.add_edge(key, self.ext_node(f"db:{ent}#{op}", "db", f"DB {ent}.{op}", short=op), "db", line, "exact", cond)
            return True
        fq = self.resolve_type(tt, c) if tt else (t["fqn"] if r[0] == "none" else None)
        if short == "SaveChanges":
            ctxn = (b or "DbContext") if r[0] != "none" else t["name"]
            self.add_edge(key, self.ext_node(f"db:{ctxn}#SaveChanges", "db", f"DB {ctxn}.SaveChanges", short="SaveChanges"), "db", line, "exact", cond)
            return not (fq and self.lookup(fq, name, argc)) or None
        if SEARCH.match(short) and raw and re.match(r"\s*(select|insert|update|delete|with|exec|merge)\b", raw, re.I):
            tb, v = node.sql_op(raw)
            self.add_edge(key, self.ext_node(f"db:{tb}#{v}", "db", f"DB {tb}.{v}", short=v), "db", line, "exact", cond)
            return True
        if SEARCH.match(short) and argc and re.search(r"(Connection|Database|DatabaseFacade|IDbTransaction)$", b):
            what = self.arg_text(a0, t) if a0 else "sql"
            self.add_edge(key, self.ext_node(f"db:{what}#{short}", "db", f"DB {what}", short=short), "db", line, "exact", cond)
            return True
        if tt and r[0] != "none" and (fq is None and REPO.match(b) or fq and any(REPO.match(base_type(s)) for s in self.all_ext_supers(fq))) and \
                not self.kt_on(tt, c, name, argc, t):
            ent = type_args(tt)[0] if type_args(tt) else b
            self.add_edge(key, self.ext_node(f"db:{ent}#{short}", "db", f"DB {ent}.{short}", short=short), "db", line, "exact", cond)
            return True
        q = {"IMessageSession": "BUS", "IPublishEndpoint": "BUS", "IBus": "BUS", "ISendEndpoint": "BUS", "ServiceBusSender": "SERVICEBUS", "IProducer": "KAFKA",
             "IDatabase": "REDIS", "IDistributedCache": "CACHE"}.get(b)
        if q in ("REDIS", "CACHE") and fq is None:
            self.add_edge(key, self.ext_node(f"cache:{q}:{short}", "cache", f"{q} {short}", short=short), "db", line, "exact", cond)
            return True
        if q and name in SENDS | {"SendMessageAsync", "SendMessagesAsync", "Produce", "ProduceAsync"} and args:
            at = self.kt_typeof(args[0], t, m)[0]
            what = self.arg_text(a0, t) if a0 and a0[0] == "str" else base_type(at or "") or "message"
            self.add_edge(key, self.ext_node(f"queue:{q}:{what}", "queue", f"{q} {what}"), "queue", line, "exact", cond)
            return True
        return None

    def cs_file_imports(self, path, f):
        """The files whose types this one names: C# imports namespaces, not files."""
        ctxs = [t for t in f["types"][:1]]
        if not ctxs:
            return
        pk = f["package"]
        ctx = self.types.get((pk + "." if pk else "") + ctxs[0]["name"])
        for x in f["refs"]:
            if x in self.simple and ctx is not None:
                fq = self.resolve_type(x, ctx)
                if fq and self.types[fq]["file"] != path:
                    yield path, self.types[fq]["file"], x
