"""Go in the graph: packages, types, interface satisfaction, routes and what leaves the service.

A type descriptor is one of: ("inst",fqn,args) ("ext","path.Name") ("extpkg",path) ("pkg",dir) ("list",d) ("map",d,k) ("func",[d..])
("fn",key,method) ("extfn","path.F") ("type",d) ("multi",[d..]) ("lit",name)
"""
import os
import re
from collections import defaultdict

from . import golang, node

VERBS = {"GET": "GET", "POST": "POST", "PUT": "PUT", "DELETE": "DELETE", "PATCH": "PATCH", "HEAD": "HEAD", "OPTIONS": "OPTIONS",
         "Get": "GET", "Post": "POST", "Put": "PUT", "Delete": "DELETE", "Patch": "PATCH", "Head": "HEAD", "Options": "OPTIONS",
         "Any": "ANY", "All": "ANY", "HandleFunc": "ANY", "Handle": "ANY", "HandlerFunc": "ANY", "Handler": "ANY", "Method": "ANY",
         "MethodFunc": "ANY", "Add": "ANY", "Match": "ANY"}
ROUTERS = re.compile(r"^(net/http|github\.com/(gin-gonic/gin|labstack/echo|gofiber/fiber|go-chi/chi|gorilla/mux|julienschmidt/httprouter|"
                     r"uptrace/bunrouter|valyala/fasthttp|fasthttp/router|kataras/iris|beego/beego|gobuffalo/buffalo|danielgtaylor/huma)|goji\.io)")
ROUTER_TYPES = re.compile(r"\b(Engine|RouterGroup|IRouter|IRoutes|Echo|Group|App|Router|Mux|ServeMux|Route|Subrouter)\b")
GROUPS = {"Group", "Route", "PathPrefix", "Mount"}
PASS = {"With", "Use", "Subrouter", "Host", "Schemes", "NewRoute", "Name", "Methods", "StrictSlash", "Queries", "Headers", "Path"}
SQL_CALLS = re.compile(r"^(Query|QueryRow|Exec|Prepare|Get|Select|NamedExec|NamedQuery|PrepareNamed|MustExec|QueryRowx|Queryx|Raw|SendBatch|Queue|"
                       r"QueryFunc|QuerySQL|ExecSQL)(Context|Ctx|X)?$")
GORM = {"First", "Last", "Take", "Find", "Create", "Save", "Delete", "Update", "Updates", "UpdateColumn", "UpdateColumns", "Count", "Pluck",
        "Scan", "FirstOrCreate", "FirstOrInit", "CreateInBatches", "FindInBatches", "Rows", "Row", "Upsert", "Insert", "Exist", "Exists"}
GORM_LIBS = re.compile(r"^(gorm\.io/gorm|github\.com/(jinzhu/gorm|uptrace/bun|go-pg/pg|go-gorm/)|xorm\.io/xorm)")
MONGO = {"Find", "FindOne", "InsertOne", "InsertMany", "UpdateOne", "UpdateMany", "UpdateByID", "ReplaceOne", "DeleteOne", "DeleteMany",
         "Aggregate", "CountDocuments", "EstimatedDocumentCount", "Distinct", "FindOneAndUpdate", "FindOneAndDelete", "FindOneAndReplace", "BulkWrite"}
HTTP_FUNCS = {"Get": "GET", "Post": "POST", "PostForm": "POST", "Head": "HEAD", "Put": "PUT", "Patch": "PATCH", "Delete": "DELETE",
              "NewRequest": None, "NewRequestWithContext": None, "Execute": None}
REDIS = re.compile(r"github\.com/(redis/go-redis|go-redis/redis|gomodule/redigo|redis/rueidis|bradfitz/gomemcache|go-redsync)")
REDIS_SKIP = {"Close", "Err", "Result", "Val", "Options", "String", "Int", "Int64", "Bool", "Bytes", "Unlink", "NewClient", "Pipeline", "TxPipeline", "Exec",
              "Text", "Scan", "Context", "WithContext", "PoolStats", "NewScript", "Slice", "Uint64", "Float64", "StringMap", "Time", "Duration"}
QUEUES = (("kafka", re.compile(r"segmentio/kafka-go|IBM/sarama|Shopify/sarama|confluent-kafka-go|twmb/franz-go"), re.compile(r"^(WriteMessages|SendMessages?|Produce|ProduceSync)$")),
          ("rabbit", re.compile(r"amqp|rabbitmq"), re.compile(r"^Publish(WithContext|WithDeferredConfirm\w*)?$")),
          ("nats", re.compile(r"nats-io|nats\.go"), re.compile(r"^(Publish(Msg|Async|Request)?|Request)$")),
          ("pubsub", re.compile(r"cloud\.google\.com/go/pubsub"), re.compile(r"^Publish$")),
          ("asynq", re.compile(r"hibiken/asynq"), re.compile(r"^Enqueue(Context)?$")),
          ("mqtt", re.compile(r"paho\.mqtt"), re.compile(r"^Publish$")))
LLM = re.compile(r"(go-openai|openai-go|anthropic-sdk-go|generative-ai-go|google\.golang\.org/genai|langchaingo|ollama/ollama/api)")
AWS = re.compile(r"aws/aws-sdk-go(?:-v2)?/service/(\w+)")
GRPC_CLIENT = re.compile(r"\.(?:New)?([A-Z]\w*)Client(?:\(\))?\.([A-Z]\w*)$")
BASIC = {"string", "int", "int8", "int16", "int32", "int64", "uint", "uint8", "uint16", "uint32", "uint64", "uintptr", "byte", "rune", "bool",
         "float32", "float64", "complex64", "complex128", "error", "any", "comparable"}
COMMON = {"Close", "String", "Error", "Read", "Write", "Get", "Set", "Add", "Len", "Name", "ID", "Run", "Start", "Stop", "Do", "Next", "Scan", "Err",
          "Value", "Values", "Lock", "Unlock", "Wait", "Done", "Context", "WithContext", "Reset", "Bytes", "Send", "Update", "Delete", "Create", "List",
          "Find", "Has", "Is", "Equal", "Print", "Printf", "Println", "Info", "Infof", "Debug", "Warn", "Errorf", "Fatal", "Fatalf", "Log", "Logf",
          "Helper", "Unwrap", "Int", "Bool", "Now", "Type", "Path", "Header", "Count", "Open", "Exec", "Query", "Flush", "New", "Init", "Handle",
          "Marshal", "Unmarshal", "Format", "Parse", "Sort", "Less", "Swap", "Push", "Pop", "Load", "Store", "Join", "Split", "Copy", "Size", "Keys"}


def join_path(*ps):
    s = "/".join(p.strip("/") for p in ps if p and p.strip("/"))
    return "/" + s + ("/" if ps[-1].endswith("/") and s else "")


def clean_route(p):
    p = re.sub(r"\{(\w+):[^{}]*(?:\{[^}]*\}[^{}]*)*\}", r"{\1}", p)
    return p.replace("{$}", "").replace("...}", "}")


class GoMixin:
    def prep_go(self, files, roots):
        self.gofiles = {p: f for p, _, f in files if f.get("lang") == "go"}
        self.go_entries, self.go_guards, self._gomemo, self._gowired = {}, [], {}, set()
        if not self.gofiles:
            return
        self.gopk, self.goimp, self.gomods = {}, {}, {}
        base = os.path.dirname(os.path.abspath(self.root))
        for p, f in self.gofiles.items():
            d = os.path.dirname(p)
            pk = d + ("_test" if f["gopkg"].endswith("_test") and golang.is_test_path(p) else "")
            f["pkgdir"] = pk
            self.gopk.setdefault(pk, {"types": {}, "fns": {}, "vals": {}, "name": f["gopkg"], "main": f["gopkg"] == "main"})
            rel = os.path.relpath(p[:-3], self.root if p.startswith(self.root + os.sep) else base).replace(os.sep, "/")
            f["package"] = rel
            f["modfqn"] = rel + "." + f["types"][0]["name"]
            f["tsctx"] = {"lang": "go", "srcfile": p, "modfqn": f["modfqn"]}
            if pk == d and d not in self.goimp.values():
                ip = self.go_import_path(d)
                if ip:
                    self.goimp[ip] = d
        for p, f in self.gofiles.items():
            for t in f["types"][1:]:
                self.gopk[f["pkgdir"]]["types"].setdefault(t["name"], (f["package"] + "." + t["name"], p, t))
            for nm, shape in f["vals"].items():
                self.gopk[f["pkgdir"]]["vals"].setdefault(nm, (shape, p))
        for p, f in self.gofiles.items():  # a method is written in any file of the package: it moves to its type, and remembers its file
            mod = f["types"][0]
            for owner, m in f["methods"]:
                hit = self.gopk[f["pkgdir"]]["types"].get(owner)
                m["gofile"] = p
                (hit[2] if hit else mod)["methods"].append(m if hit or not owner else dict(m, name=f"{owner}.{m['name']}", sk=f"{owner}.{m['sk']}"))
            for m in mod["methods"]:
                m["gofile"] = p
                if "." not in m["name"]:
                    self.gopk[f["pkgdir"]]["fns"].setdefault(m["name"], (f["modfqn"], m))
        for p, f in self.gofiles.items():
            for t in f["types"]:
                for m in t["methods"]:
                    m.setdefault("gofile", p)

    def go_import_path(self, d):
        """The import path of a folder, from the go.mod above it (which may sit above the service)."""
        up, rest = d, []
        while True:
            if up not in self.gomods:
                mod = None
                try:
                    with open(os.path.join(up, "go.mod"), encoding="utf8", errors="replace") as fh:
                        mm = re.search(r"^module\s+\"?([^\s\"]+)", fh.read(), re.M)
                        mod = mm.group(1) if mm else None
                except OSError:
                    pass
                self.gomods[up] = mod
            if self.gomods[up]:
                return "/".join([self.gomods[up]] + rest[::-1])
            if os.path.dirname(up) == up or os.path.exists(os.path.join(up, ".git")):
                return None
            rest.append(os.path.basename(up))
            up = os.path.dirname(up)

    # ---------- types ----------
    def go_import(self, path, name):
        """What `name` before a dot means in a file when it is an import."""
        f = self.gofiles[path]
        ip = f["imp"].get(name)
        if ip is None:
            for q in f["imp"].values():  # the package's own name differs from its folder
                d = self.goimp.get(q)
                if d and self.gopk[d]["name"] == name:
                    return ("pkg", d)
            return None
        d = self.goimp.get(ip)
        return ("pkg", d) if d else ("extpkg", ip)

    def go_named(self, pk, name, args=()):
        hit = self.gopk[pk]["types"].get(name)
        if hit is None:
            return None
        fqn, p, t = hit
        if t.get("alias"):
            return self.go_tx(t["under"], p)
        return ("inst", fqn, tuple(args))

    def go_tx(self, x, path, sub=None, depth=0):
        if not x or depth > 8:
            return None
        k = x[0]
        if k == "n":
            _, pkg, name, args = x
            if not pkg:
                if sub and name in sub:
                    return sub[name]
                a = [self.go_tx(y, path, sub, depth + 1) for y in args]
                hit = self.go_named(self.gofiles[path]["pkgdir"], name, a)
                if hit:
                    return hit
                if name in BASIC:
                    return ("lit", name)
                for ip in self.gofiles[path]["dots"]:
                    if ip in self.goimp:
                        hit = self.go_named(self.goimp[ip], name, a)
                        if hit:
                            return hit
                return None
            im = self.go_import(path, pkg)
            if im and im[0] == "pkg":
                return self.go_named(im[1], name, [self.go_tx(y, path, sub, depth + 1) for y in args])
            return ("ext", im[1] + "." + name) if im else None
        if k == "l":
            return ("list", self.go_tx(x[1], path, sub, depth + 1))
        if k == "m":
            return ("map", self.go_tx(x[1], path, sub, depth + 1), self.go_tx(x[2], path, sub, depth + 1) if len(x) > 2 else None)
        if k == "f":
            return ("func", [self.go_tx(y, path, sub, depth + 1) for y in x[1]])
        return None

    def go_type(self, name, ctx):
        """A type name as written in ctx's file -> fqn."""
        w = re.sub(r"^[*\[\]&.]+", "", re.sub(r"\[[^\]]+\]$", "", name))
        pkg, _, nm = w.rpartition(".")
        d = self.go_tx(["n", pkg, nm, []], ctx["srcfile"]) if re.fullmatch(r"[\w.]+", w) else None
        return d[1] if d and d[0] == "inst" else None

    def go_under(self, d, depth=0):
        """The list, map or func a named type stands for."""
        while d and d[0] == "inst" and depth < 5:
            t = self.types.get(d[1])
            if not t or not t.get("under"):
                break
            d, depth = self.go_tx(t["under"], t["srcfile"]), depth + 1
        return d

    def go_sub(self, d):
        t = self.types.get(d[1]) or {}
        return dict(zip(t.get("tps") or (), d[2])) if len(d) > 2 and d[2] else None

    def go_member(self, d, name):
        """Field or method `name` of a value: a descriptor, or None."""
        if not d:
            return None
        if d[0] == "ext":
            return ("extfn", d[1] + "." + name)
        if d[0] == "extfn":
            return ("extfn", d[1] + "." + name)
        if d[0] != "inst":
            return None
        ext = []
        for c in [d[1]] + self.supers(d[1]):
            t = self.types.get(c)
            if not t:
                continue
            hit = self.mbn.get((c, name))
            if hit:
                return ("fn", hit[0][1], hit[0][0], self.go_sub(d) if c == d[1] else None)
            if name in t.get("ftx", ()):
                return self.go_tx(t["ftx"][name], t["srcfile"], self.go_sub(d) if c == d[1] else None)
            for x in t.get("etx", ()):
                e = self.go_tx(x, t["srcfile"])
                if e and e[0] == "ext":
                    ext.append(e[1])
        u = self.go_under(d)
        if u and u != d and u[0] == "ext":
            ext.append(u[1])
        return ("extfn", ext[0] + "." + name) if ext else None

    def go_ret(self, d):
        """What calling d gives."""
        if not d:
            return None
        if d[0] == "fn":
            m = d[2]
            rs = [self.go_tx(x, m["gofile"], d[3] if len(d) > 3 else None) for x in m["rtx"]]
            return rs[0] if len(rs) == 1 else ("multi", rs) if rs else None
        if d[0] == "extfn":
            return ("ext", d[1] + "()")
        if d[0] == "type":
            return d[1]
        d = self.go_under(d)
        if d and d[0] == "func":
            return d[1][0] if len(d[1]) == 1 else ("multi", d[1]) if d[1] else None
        return ("ext", d[1] + "()") if d and d[0] == "ext" else None

    @staticmethod
    def go_binding(name, m, pos):
        best = None
        for b in m["env"].get(name, ()):
            if b[0] <= pos <= b[1] and (best is None or b[0] >= best[0]):
                best = b
        return best

    def go_eval(self, r, m, path, depth=0):
        if not r or depth > 24:
            return None
        k = r[0]
        if k == "name":
            b = self.go_binding(r[1], m, r[2])
            if b:
                ck = (path, r[1], b[0])
                if ck not in self._gomemo:
                    self._gomemo[ck] = None  # a := f(a)
                    self._gomemo[ck] = self.go_eval(b[2], m, path, depth + 1)
                return self._gomemo[ck]
            return self.go_package_name(r[1], path, depth)
        if k == "field":
            b = self.go_eval(r[1], m, path, depth + 1)
            if b and b[0] == "pkg":
                return self.go_pkg_member(b[1], r[2], depth)
            if b and b[0] == "extpkg":
                return ("extfn", b[1] + "." + r[2])
            if b and b[0] == "type":  # T.Method, a method expression
                b = b[1]
            return self.go_member(b, r[2])
        if k == "call":
            f = self.go_eval(r[1], m, path, depth + 1)
            if f and f[0] == "fn" and f[2]["tps"] and not (len(f) > 3 and f[3]):  # func Map[T any](xs []T) T: from what it is given
                sub = {}
                for x, a in zip(f[2]["ptx"], r[2]):
                    self.go_infer(x, self.go_eval(a, m, path, depth + 1), f[2]["tps"], sub)
                f = f[:3] + (sub,)
            if f is None and r[1][0] == "name" and r[1][1] in BASIC:
                return ("lit", r[1][1])
            return self.go_ret(f)
        if k == "new" or k == "as":
            if r[1] is None:
                return self.go_eval(r[2], m, path, depth + 1) if len(r) > 2 and k == "as" and r[2] else None
            sub = {n: None for n in m.get("tps", ())}
            return self.go_tx(r[1], path, sub or None)
        if k in ("param", "cbp"):
            return self.go_tx(r[2], path)
        if k == "res":
            d = self.go_eval(r[1], m, path, depth + 1)
            if d and d[0] == "multi":
                return d[1][r[2]] if r[2] < len(d[1]) else None
            return d if r[2] == 0 else None
        if k in ("elem", "key"):
            d = self.go_under(self.go_eval(r[1], m, path, depth + 1))
            if d and d[0] in ("list", "map"):
                return d[1] if k == "elem" else d[2] if d[0] == "map" else ("lit", "int")
            return ("ext", d[1] + "[]") if d and d[0] == "ext" else None
        if k == "func":
            return ("func", [self.go_tx(x, path) for x in r[1]])
        if k in ("str", "cat"):
            return ("lit", "string")
        return None

    def go_infer(self, x, d, tps, sub, depth=0):
        if not x or not d or depth > 4:
            return
        if x[0] == "n" and not x[1] and x[2] in tps:
            sub.setdefault(x[2], d)
        elif x[0] in ("l", "m"):
            d = self.go_under(d)
            if d and d[0] in ("list", "map"):
                self.go_infer(x[1], d[1], tps, sub, depth + 1)
        elif x[0] == "f" and d[0] in ("func", "fn"):
            rs = d[1] if d[0] == "func" else [self.go_tx(y, d[2]["gofile"]) for y in d[2]["rtx"]]
            for a, b in zip(x[1], rs):
                self.go_infer(a, b, tps, sub, depth + 1)
        elif x[0] == "n" and x[3] and d[0] == "inst" and len(d) > 2:
            for a, b in zip(x[3], d[2]):
                self.go_infer(a, b, tps, sub, depth + 1)

    def go_pkg_member(self, pk, name, depth=0):
        g = self.gopk[pk]
        if name in g["fns"]:
            fqn, m = g["fns"][name]
            return ("fn", self.types_key(fqn, m), m)
        if name in g["vals"]:
            shape, p = g["vals"][name]
            ck = (p, name, -1)
            if ck not in self._gomemo:
                self._gomemo[ck] = None
                self._gomemo[ck] = self.go_eval(shape, golang.Ext.blank("", 0, 0), p, depth + 1)
            return self._gomemo[ck]
        d = self.go_named(pk, name)
        return ("type", d) if d else None

    @staticmethod
    def types_key(fqn, m):
        return fqn + "#" + m["sk"]

    def go_package_name(self, x, path, depth):
        hit = self.go_pkg_member(self.gofiles[path]["pkgdir"], x, depth)
        if hit:
            return hit
        im = self.go_import(path, x)
        if im:
            return im
        for ip in self.gofiles[path]["dots"]:
            if ip in self.goimp:
                hit = self.go_pkg_member(self.goimp[ip], x, depth)
                if hit:
                    return hit
        return None

    def go_str(self, r, m, path, depth=0):
        """The text of an expression, unknown parts as {name}; None when nothing of it is known."""
        if not r or depth > 8:
            return None
        k = r[0]
        if k == "str":
            return r[1]
        if k == "cat":
            a, b = self.go_str(r[1], m, path, depth + 1), self.go_str(r[2], m, path, depth + 1)
            if a is None and b is None:
                return None
            return (a if a is not None else self.go_hole(r[1])) + (b if b is not None else self.go_hole(r[2]))
        if k == "name":
            b = self.go_binding(r[1], m, r[2])
            if b:
                return self.go_str(b[2], m, path, depth + 1)
            v = self.gopk[self.gofiles[path]["pkgdir"]]["vals"].get(r[1])
            return self.go_str(v[0], golang.Ext.blank("", 0, 0), v[1], depth + 1) if v else None
        if k == "as" and len(r) > 2:
            return self.go_str(r[2], m, path, depth + 1)
        if k == "field" and r[1][0] == "name":
            im = None if self.go_binding(r[1][1], m, r[1][2]) else self.go_import(path, r[1][1])
            if im and im[0] == "pkg":
                v = self.gopk[im[1]]["vals"].get(r[2])
                return self.go_str(v[0], golang.Ext.blank("", 0, 0), v[1], depth + 1) if v else None
            if im == ("extpkg", "net/http") and r[2].startswith("Method"):
                return r[2][6:].upper()
        if k == "call" and r[1][0] in ("field", "name") and r[2]:
            fn = r[1][2] if r[1][0] == "field" else r[1][1]
            if fn == "Sprintf":
                s = self.go_str(r[2][0], m, path, depth + 1)
                if s is None:
                    return None
                vals = iter(r[2][1:])

                def fill(_):
                    a = next(vals, None)
                    v = self.go_str(a, m, path, depth + 1) if a else None
                    return v if v is not None else self.go_hole(a)
                return re.sub(r"%[-+# 0-9.]*[a-zA-Z]", fill, s)
            if fn in ("string", "TrimSpace", "NewReader", "Rebind", "String", "WithContext"):
                return self.go_str(r[2][-1], m, path, depth + 1)
        return None

    @staticmethod
    def go_hole(r):
        while r and r[0] == "call":
            r = r[2][0] if r[2] and r[1][0] == "name" else r[1]
        return "{" + (r[2] if r and r[0] == "field" else r[1] if r and r[0] == "name" else "") + "}"

    # ---------- interfaces ----------
    def go_satisfy(self):
        """Which types have every method of which interface: Go never says so in the source."""
        if not self.gofiles:
            return
        def shape(x):
            return x if not x else [x[0], x[2]] if x[0] == "n" else [x[0]] + [shape(y) for y in (x[1] if x[0] == "f" else x[1:])]
        sets, by = {}, defaultdict(set)
        for fqn, t in self.types.items():
            if t.get("lang") != "go" or t["kind"] in ("interface", "module"):
                continue
            ms = {}
            for c in [fqn] + self.supers(fqn):
                for m in self.types[c]["methods"]:
                    ms.setdefault(m["name"], (m, self.types_key(c, m), c))
            if ms:
                sets[fqn] = ms
                for nm in ms:
                    by[nm].add(fqn)
        self.go_impls = defaultdict(list)   # interface method key -> [(concrete method key, is mock)]
        for fqn, t in self.types.items():
            if t.get("lang") != "go" or t["kind"] != "interface":
                continue
            want = {}
            for c in [fqn] + self.supers(fqn):
                for m in self.types[c]["methods"]:
                    want.setdefault(m["name"], (m, self.types_key(c, m)))
            if not want:
                continue
            c = set.intersection(*[by.get(nm, set()) for nm in want])
            for s in sorted(c):
                ms = sets[s]
                if any(len(ms[nm][0]["ptx"]) != len(w["ptx"]) or len(ms[nm][0]["rtx"]) != len(w["rtx"]) or
                       [shape(x) for x in ms[nm][0]["ptx"]] != [shape(x) for x in w["ptx"]] and not t["tps"] for nm, (w, _) in want.items()):
                    continue
                st = self.types[s]
                if len(want) > 1 or len(by[next(iter(want))]) < 6:
                    st["implements"] = st["implements"] + [t["name"]]
                for nm, (w, wk) in want.items():
                    if ms[nm][0]["abstract"]:
                        continue
                    self.go_impls[wk].append((ms[nm][1], st["test"]))

    def go_dispatch(self):
        for k, impls in getattr(self, "go_impls", {}).items():
            if k in self.nodes:
                for dst in dict.fromkeys(d for d, mock in impls if not mock):
                    if dst in self.nodes and self.nodes[dst]["kind"] != "test":
                        self.add_edge(k, dst, "dispatch", self.nodes[dst]["line"], "exact", 0)

    # ---------- entries ----------
    def go_add(self, key, kind, label):
        have = self.go_entries.get(key)
        if have and have[0] == kind == "http":
            v0, _, p0 = have[1].partition(" ")
            v1, _, p1 = label.partition(" ")
            vs, ps = v0.split("|"), p0.split(", ")
            label = "|".join(vs + [v for v in v1.split("|") if v not in vs]) + " " + ", ".join(ps + ([p1] if p1 not in ps else []))
        elif have and not (kind == "http" and have[0] != "http"):
            return
        self.go_entries[key] = (kind, label)

    def go_find_entries(self):
        if not self.gofiles:
            return
        self._gomemo = {}
        self.go_finit = {}        # (type, field) -> (expression, method, file) it is set to
        self.go_takers = defaultdict(list)   # function that takes a router -> [(argument expressions, caller, file)]
        self.go_mounts = defaultdict(list)   # router variable or function returning one -> [(prefixes)]
        self.go_uses = defaultdict(list)     # router variable -> [(position, middleware expressions, method, file)]
        self._gokey = {id(n["m"]): k for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("lang") == "go"}
        self.go_names = defaultdict(list)
        for k, n in self.nodes.items():
            if n["kind"] == "fn" and n["t"].get("lang") == "go" and n["t"]["kind"] != "module":
                self.go_names[n["m"]["name"]].append(k)
        fns = [(k, n["m"], n["t"], n["m"]["gofile"]) for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("lang") == "go"]
        app = [x for x in fns if not self.nodes[x[0]]["kind"] == "test"]
        takers = {m["name"].split(".")[-1] for _, m, t, _ in app if any(ROUTER_TYPES.search(p[0]) for p in m["params"])}
        for k, m, t, p in app:
            for r, f, shape, *pos in m["sets"]:
                if r is not None:
                    d = self.go_eval(r, m, p)
                    if d and d[0] == "inst":
                        self.go_finit.setdefault((d[1], f), (shape, m, p))
                elif not self.go_binding(f, m, pos[0]):  # a package variable set in main or init
                    d = self.gopk[self.gofiles[p]["pkgdir"]]["vals"].get(f)
                    if d:
                        self.go_finit.setdefault((d[1], f), (shape, m, p))
            for x, pairs, _, _ in m["comps"]:
                d = self.go_tx(x, p)
                if d and d[0] == "inst":
                    for f, shape, _ in pairs:
                        self.go_finit.setdefault((d[1], f), (shape, m, p))
            for c in m["calls"]:
                if c[0] in takers and any(a[0] in ("name", "field", "call") for a in c[6]):
                    d = self.go_eval(self.go_callee(c), m, p)
                    if d and d[0] == "fn":
                        self.go_takers[d[1]].append((c[6], m, p))
        verbs = []
        for k, m, t, p in app:
            for c in m["calls"]:
                if c[0] == "Use" and c[1][0] != "none":
                    v = self.go_routervar(c[1], m, p)
                    if v:
                        self.go_uses[v].append((c[8]["p"], c[6], m, p))
                elif c[0] == "Mount" and len(c[6]) > 1 or c[0] == "Handle" and len(c[6]) == 2:
                    self.go_mount(c, m, p)
                if c[0] in VERBS and c[1][0] != "none" and c[6]:
                    verbs.append((k, c, m, p))
        methods = {}
        for k, m, t, p in app:
            for c in m["calls"]:
                if c[0] == "Methods" and c[1][0] == "call":
                    vs = [self.go_str(a, m, p) for a in c[6]]
                    if all(vs):
                        methods[(p, c[1][3])] = "|".join(vs)
        routers = {self.nodes[k]["key"] for k, c, m, p in verbs if len(c[6]) > 1 and c[0] not in ("Get", "Post", "Add")}
        self.go_routers = {k for k in routers if ROUTER_TYPES.search(self.nodes[k]["ret"]) or "http.Handler" in self.nodes[k]["ret"]}
        for k, c, m, p in verbs:
            self.go_route(k, c, m, p, methods)
        for k, m, t, p in app:
            self.go_other_entry(k, m, t, p)
        self._gowired = set()
        for k, m, t, p in app:  # registering a route is not calling its handler
            for c in m["calls"]:
                if c[0] in VERBS and c[1][0] != "none":
                    for a in c[6]:
                        d = self.go_eval(a, m, p) if a[0] in ("name", "field") else None
                        if d and d[0] == "fn" and d[1] in self.go_entries:
                            self._gowired.add((k, d[1]))

    @staticmethod
    def go_callee(c):
        return ["name", c[0], c[8]["p"]] if c[1][0] == "none" else ["field", c[1], c[0]]

    def go_routervar(self, r, m, path):
        """An identity for the router an expression names: a local, a field, or a package variable."""
        while r and r[0] == "call" and r[1][0] == "field" and r[1][2] in PASS:
            r = r[1][1]
        if r[0] == "name":
            b = self.go_binding(r[1], m, r[2])
            if b and b[2][0] in ("name", "field") and b[2] != r:
                return self.go_routervar(b[2], m, path)
            return (path, r[1], b[0] if b else -1)
        if r[0] == "field":
            d = self.go_eval(r[1], m, path)
            return ("field", d[1], r[2]) if d and d[0] == "inst" else None
        if r[0] == "call":
            d = self.go_eval(r[1], m, path)
            return ("ret", d[1]) if d and d[0] == "fn" else None
        return None

    def go_mount(self, c, m, path):
        """r.Mount("/x", sub), mux.Handle("/x/", http.StripPrefix("/x", sub)): routes of sub start with the prefix."""
        pre = self.go_str(c[6][0], m, path)
        if pre is None:
            return
        sub, strip = c[6][-1], c[0] == "Mount"
        while sub[0] == "call" and sub[2]:  # StripPrefix, or middleware around the sub-router
            fn = sub[1][2] if sub[1][0] == "field" else ""
            if fn == "StripPrefix" and len(sub[2]) > 1:
                strip = True
                sub = sub[2][1]
                continue
            d = self.go_eval(sub[1], m, path)
            if d and d[0] == "fn" and any(re.search(r"\bhttp\.Handler", x[0]) or ROUTER_TYPES.search(x[0]) for x in d[2]["params"]):
                sub = sub[2][0]
                continue
            break
        d = self.go_eval(sub, m, path)
        if not d or d[0] == "ext" and not ROUTERS.match(d[1]) or d[0] not in ("ext", "inst"):
            return
        v = self.go_routervar(sub, m, path)
        if v:
            self.go_mounts[v].append((c, m, path, pre.rstrip("/*").split(" ")[-1] if strip else ""))

    def go_prefix(self, r, m, path, depth=0):
        """[(path prefix, [(middleware expression, method, file)])] of a router expression, one per place it is mounted."""
        if depth > 12 or not r:
            return [("", [])]
        if r[0] == "call" and r[1][0] == "field":
            nm, args = r[1][2], r[2]
            up = self.go_prefix(r[1][1], m, path, depth + 1) if nm in GROUPS | PASS else None
            if nm in GROUPS:
                pre = self.go_str(args[0], m, path) if args else ""
                mws = [(a, m, path) for a in args[1:] if a[0] != "func"] if nm in ("Group", "PathPrefix") and pre is not None else []
                return [(join_path(a, pre or ""), g + mws) for a, g in up]
            if nm in PASS:
                return [(a, g + [(x, m, path) for x in args]) if nm == "With" else (a, g) for a, g in up]
        if r[0] == "call":
            d = self.go_eval(r[1], m, path)
            return self.go_mounted(("ret", d[1]), depth) if d and d[0] == "fn" else [("", [])]
        if r[0] == "name":
            b = self.go_binding(r[1], m, r[2])
            uses = [(a, mm, pp) for at, xs, mm, pp in self.go_uses.get(self.go_routervar(r, m, path), ()) if at < r[2] or mm is not m for a in xs]
            if not b:
                v = self.gopk[self.gofiles[path]["pkgdir"]]["vals"].get(r[1])
                own = self.go_finit.get((v[1], r[1])) if v else None
                base = self.go_prefix(own[0], own[1], own[2], depth + 1) if own else [("", [])]
            elif b[2][0] == "cbp":
                base = self.go_prefix(b[2][1], m, path, depth + 1)
            elif b[2][0] == "param":
                base = []
                for args, mm, pp in self.go_takers.get(self._gokey.get(id(m)), ())[:6]:
                    if b[2][1] < len(args):
                        base += self.go_prefix(args[b[2][1]], mm, pp, depth + 1)
                base = base or [("", [])]
            elif b[2][0] in ("call", "field", "name"):
                base = self.go_prefix(b[2], m, path, depth + 1)
                if b[2][0] == "call" and base == [("", [])]:  # made here: where is it mounted, or what mounts what this function returns?
                    base = self.go_mounted((path, r[1], b[0]), depth) if (path, r[1], b[0]) in self.go_mounts else \
                        self.go_mounted(("ret", self._gokey.get(id(m))), depth)
            else:
                base = [("", [])]
            return [(a, g + [u for u in uses if u not in g]) for a, g in base]
        if r[0] == "field":
            d = self.go_eval(r[1], m, path)
            own = self.go_finit.get((d[1], r[2])) if d and d[0] == "inst" else None
            uses = [(a, mm, pp) for at, xs, mm, pp in self.go_uses.get(("field", d[1], r[2]), ()) for a in xs] if own else []
            base = self.go_prefix(own[0], own[1], own[2], depth + 1) if own and own[0] != r else [("", [])]
            if own and base == [("", [])]:
                base = self.go_mounted(("field", d[1], r[2]), depth)
            return [(a, g + uses) for a, g in base]
        return [("", [])]

    def go_mounted(self, vid, depth):
        out = []
        for c, m, path, pre in self.go_mounts.get(vid, ())[:6]:
            out += [(join_path(a, pre), g) for a, g in self.go_prefix(c[1], m, path, depth + 1)]
        return out or [("", [])]

    def go_handlers(self, r, m, path, depth=0):
        """The functions an argument of a route registration stands for, the handler itself first."""
        if not r or depth > 6:
            return []
        if r[0] == "func":
            k = self._gokey.get(id(m), "").rsplit("#", 1)
            key = f"{k[0]}#{m['name']}.func{r[2]}()"
            return [key] if key in self.nodes else []
        d = self.go_eval(r, m, path)
        if r[0] in ("name", "field"):
            if d and d[0] == "fn":
                return [d[1]]
            b = self.go_binding(r[1], m, r[2]) if r[0] == "name" else None
            if b and b[2][0] in ("call", "func", "field", "name", "new") and b[2] != r:
                return self.go_handlers(b[2], m, path, depth + 1)
        if r[0] == "call":
            f = self.go_eval(r[1], m, path)
            inner = []
            for a in r[2]:
                x = self.go_eval(a, m, path)
                if a[0] == "func" or a[0] == "call" or x and (x[0] == "fn" or x[0] == "inst" and self.lookup(x[1], "ServeHTTP", -1)):
                    inner += self.go_handlers(a, m, path, depth + 1)
            if f and f[0] == "fn":
                hs = f[2]["ret"]
                if not inner:
                    if d and d[0] == "inst" and not re.search(r"Handler(Func)?$", hs):  # NewHandler(svc): its ServeHTTP
                        s = self.lookup(d[1], "ServeHTTP", -1)
                        if s:
                            return [s[0][1]]
                    return [f[1]] if "Handler" in hs or "func(" in hs or golang.WEBCTX.search(hs) else []
                return inner + [f[1]]
            return inner
        if d and d[0] == "inst":
            s = self.lookup(d[1], "ServeHTTP", -1)
            return [s[0][1]] if s else []
        return []

    def go_route(self, key, c, m, path, methods):
        name, recv, args = c[0], c[1], c[6]
        d = self.go_eval(recv, m, path)
        u = self.go_under(d) if d else None
        lib = u[1] if u and u[0] in ("ext", "extpkg") else ""
        if d and d[0] == "inst":  # type Router struct { *gin.Engine }
            if self.lookup(d[1], name, -1):
                return
            e = self.go_member(d, name)
            lib = e[1] if e and e[0] == "extfn" else ""
        verb, i = VERBS[name], 0
        if name in ("Method", "MethodFunc", "Add", "Match") or name in ("Handle", "HandlerFunc", "Handler") and len(args) >= 3:
            if len(args) < 3:
                return
            verb, i = self.go_str(args[0], m, path) or "ANY", 1
        pat = self.go_str(args[i], m, path)
        chained = recv
        while name in ("HandlerFunc", "Handler") and pat is None and chained and chained[0] == "call" and chained[1][0] == "field":  # r.Methods("GET").Path("/x").HandlerFunc(h)
            nm = chained[1][2]
            if nm in ("Path", "PathPrefix") and chained[2]:
                pat = self.go_str(chained[2][0], m, path)
                i = -1
                recv = chained[1][1]
            elif nm == "Methods":
                verb = "|".join(filter(None, (self.go_str(a, m, path) for a in chained[2]))) or verb
            chained = chained[1][1]
        if pat is None or len(args) <= i + 1:
            return
        if "asynq" in lib:
            for h in self.go_handlers(args[i + 1], m, path)[:1]:
                self.go_add(h, "queue", f"ASYNQ {pat}")
            return
        if lib and not ROUTERS.match(lib) or not lib and not (name.isupper() and pat.startswith("/")) and not (pat.startswith("/") and d is None and name in ("HandleFunc", "Handle")):
            return
        if name in ("Get", "Head", "Post", "PostForm") and lib.startswith("net/http"):  # http.Get(url), client.Post(url)
            return
        mm = re.match(r"^(?:([A-Z]+)\s+)?([^/\s]*)(/.*)?$", pat)
        if not mm:
            return
        if mm.group(1):
            verb = mm.group(1)
        pat = mm.group(3) or ("" if not mm.group(2) else "/" + mm.group(2))
        verb = methods.get((path, c[8]["e"]), verb)
        hs, mws = [], []
        rest = args[i + 1:]
        if "labstack/echo" in lib:
            hs = self.go_handlers(rest[0], m, path)
            mws = [(a, m, path) for a in rest[1:]]
        else:
            for j in range(len(rest) - 1, -1, -1):
                hs = self.go_handlers(rest[j], m, path)
                if hs:
                    mws = [(a, m, path) for a in rest[:j]]
                    break
        if not hs or hs[0] not in self.nodes or hs[0] in self.go_routers:  # a function that builds a sub-router handles nothing itself
            return
        for pre, guards in self.go_prefix(recv, m, path)[:6]:
            p = clean_route(join_path(pre, pat) if pre or pat else "/")
            if name == "Handle" and hs[0] in self.nodes and p.endswith("/") and len(p) > 1:
                p += "*"
            self.go_add(hs[0], "http", f"{verb} {p or '/'}")
            for x in hs[1:]:
                self.go_guards.append((hs[0], x, c[3]))
            for a, gm, gp in guards + mws:
                for x in self.go_handlers(a, gm, gp)[:1]:
                    self.go_guards.append((hs[0], x, c[3]))

    def go_other_entry(self, key, m, t, path):
        if t["test"]:
            return
        if m["name"] == "main" and t["kind"] == "module" and t["name"] == "main":
            rel = os.path.relpath(os.path.dirname(path), self.root).replace(os.sep, "/")
            self.go_add(key, "main", "MAIN" + ("" if rel == "." else " " + rel))
        elif m["name"] == "init" and t["kind"] == "module" and not m["params"]:
            self.go_add(key, "init", f"INIT {t['name']}")
        elif t["kind"] == "struct" and m["name"][:1].isupper() and len(m["params"]) in (1, 2):
            emb = [(x, re.fullmatch(r"Unimplemented(\w+?)(Server|Handler)", x[2])) for x in t.get("etx", ())]
            emb = [(x, s) for x, s in emb if s]
            for x, s in emb:
                if len(emb) > 1 and m["name"] not in self.go_service(x, t):
                    continue
                if ("context." in m["params"][0][0] or "Server" in m["params"][-1][0] or "Stream" in m["params"][-1][0]):
                    self.go_add(key, "grpc", f"GRPC {s.group(1)}/{m['name']}")
        for x, pairs, line, _ in m["comps"]:
            if x and x[0] == "n" and x[2] in ("Command", "App") and x[1]:
                d = self.go_tx(x, path)
                if not d or d[0] != "ext" or not re.search(r"cobra|urfave/cli", d[1]):
                    continue
                ps = {k: v for k, v, _ in pairs}
                use = self.go_str(ps.get("Use") or ps.get("Name"), m, path) or "?"
                for k in ("RunE", "Run", "Action"):
                    for h in self.go_handlers(ps[k], m, path)[:1] if k in ps else ():
                        if self.go_entries.get(h, ("",))[0] != "main":
                            self.go_add(h, "cli", "CLI " + (use.split() or ["?"])[0])
        for c in m["calls"]:
            if c[0] == "AddFunc" and len(c[6]) == 2:
                for h in self.go_handlers(c[6][1], m, path)[:1]:
                    self.go_add(h, "sched", f"SCHED cron={self.go_str(c[6][0], m, path) or '?'}")
            elif c[0] in ("Start", "StartWithOptions") and c[6]:
                d = self.go_eval(self.go_callee(c), m, path)
                if d and d[0] == "extfn" and d[1].startswith("github.com/aws/aws-lambda-go"):
                    for h in self.go_handlers(c[6][0], m, path)[:1]:
                        self.go_add(h, "event", "LAMBDA " + self.nodes[h]["short"])

    def go_service(self, x, t):
        """The methods of a gRPC service, read from the generated file its Unimplemented..Server sits in."""
        if not hasattr(self, "_gosvc"):
            self._gosvc = {}
        ip = self.gofiles[t["srcfile"]]["imp"].get(x[1])
        if (ip, x[2]) not in self._gosvc:
            found = set()
            for d, mod in self.gomods.items():
                if mod and ip and (ip == mod or ip.startswith(mod + "/")):
                    g = os.path.join(d, *ip[len(mod):].strip("/").split("/"))
                    for f in sorted(os.listdir(g)) if os.path.isdir(g) else ():
                        if f.endswith(".go"):
                            with open(os.path.join(g, f), encoding="utf8", errors="replace") as fh:
                                found |= set(re.findall(r"^func \(" + x[2] + r"\) (\w+)\(", fh.read(), re.M))
            self._gosvc[(ip, x[2])] = found
        return self._gosvc[(ip, x[2])]

    # ---------- calls ----------
    def go_resolve(self, key, t, m, name, r, line, cond, args, opts):
        path = m["gofile"]
        test = self.nodes[key]["kind"] == "test"
        kind = "async" if opts["how"] == "go" else "call"

        def link(k, conf="exact", kd=None):
            if k not in self.nodes:
                return True
            if self._tgt is None:
                self._tgt = k
            if k == key or not (conf == "likely" and (key, k, "call") in self.edges):
                self.add_edge(key, k, kd or kind, line, conf, cond)
            return True

        def ext(k, sub, label, kd, short=None, conf="exact"):
            if not test:
                self._tgt = k
                self.add_edge(key, self.ext_node(k, sub, label, short=short), kd, line, conf, cond)
            return True

        for a in args:  # functions handed over as values
            if a[0] in ("name", "field"):
                d = self.go_eval(a, m, path)
                if d and d[0] == "fn" and d[1] != key and d[1] in self.nodes and (key, d[1]) not in self._gowired:
                    link(d[1], "likely", "async" if opts["how"] == "go" else "call")
                    self._tgt = None
        if name == "<refs>":
            return True
        s = None
        for a in args[:3]:
            if a[0] in ("str", "cat", "name", "field", "call"):
                s = self.go_str(a, m, path)
                if s is not None and (node.SQL_START.match(s) or "/" in s):
                    break
        if s and SQL_CALLS.match(name) and node.SQL_START.match(s) and re.search(r"\s", s.strip()):
            tbl, v = node.sql_op(s)
            ext(f"db:{tbl}#{v}", "db", f"DB {tbl}.{v}", "db", v)
            sql = True
        else:
            sql = False
        if test and s and "/" in s and name in ("NewRequest", "NewRequestWithContext", "Get", "Post", "PostForm", "Put", "Delete", "Patch", "GET", "POST", "PUT",
                                                "DELETE", "PATCH", "Head", "Do", "Request", "Path"):
            verb = VERBS.get(name) or next((x for x in (self.go_str(a, m, path) for a in args[:2]) if x and x.isupper()), None)
            u = re.sub(r"^(\w+://[^/]*|\{\w*\})", "", s)
            hit = self.match_route(verb, u) if u.startswith("/") else None
            if hit:
                link(hit, "likely", "call")
        d = self.go_eval(self.go_callee([name, r, 0, line, 0, None, args, None, opts]), m, path)
        if d and d[0] == "fn":
            return link(d[1])
        if d and d[0] in ("type", "func", "inst", "lit"):
            return True  # a conversion, a closure whose calls are already this function's, or a function value
        if d and d[0] == "extfn":
            return self.go_library(d[1], name, r, args, m, path, ext, s) or sql
        if r[0] == "none":
            return sql or name in BASIC or self.go_binding(name, m, opts["p"]) is not None
        if sql:
            return True
        if name not in COMMON and name[:1].isupper() and self.go_eval(r, m, path) is None and not (r[0] == "name" and self.go_import(path, r[1])):
            c = [k for k in self.go_names.get(name, ()) if k != key]
            if 1 <= len(c) <= 2:
                for k in c:
                    link(k, "likely" if len(c) == 1 else "ambiguous")
                return True
        return False

    def go_chain(self, r, m, depth=0):
        """The calls of a fluent chain, outermost first, through locals: q := db.Model(&User{}); q.Where(..).Find(&x)."""
        while r and depth < 40:
            depth += 1
            if r[0] == "call" and r[1][0] == "field":
                yield r[1][2], r[2]
                r = r[1][1]
            elif r[0] == "name":
                b = self.go_binding(r[1], m, r[2])
                r = b[2] if b and b[2] != r else None
            elif r[0] == "res":
                r = r[1]
            else:
                return

    def go_library(self, dotted, name, r, args, m, path, ext, s):
        """A call into a library: does it leave the service?"""
        if GORM_LIBS.match(dotted) and name in GORM:
            nm = None
            for fn, a in [(name, args)] + list(self.go_chain(r, m)):
                if fn == "Table" and a:
                    nm = self.go_str(a[0], m, path)
                elif fn in ("Model", "NewSelect", "NewInsert") or nm is None and fn == name:
                    for x in a[:1]:
                        d = self.go_eval(x, m, path)
                        while d and d[0] in ("list", "map"):
                            d = d[1]
                        d = d if not d or d[0] != "inst" or self.go_under(d)[0] != "list" else self.go_under(d)[1]
                        if d and d[0] == "inst":
                            nm = self.types[d[1]]["name"]
                if fn in ("Model", "Table") and nm:
                    break
            nm = nm or "gorm"
            return ext(f"db:{nm}#{name}", "db", f"DB {nm}.{name}", "db", name)
        if "squirrel" in dotted and name in ("From", "Into", "Insert", "Update", "Delete") and s:
            v = {"From": "select", "Into": "insert"}.get(name, name.lower())
            return ext(f"db:{s}#{v}", "db", f"DB {s}.{v}", "db", v)
        if "mongo-driver" in dotted and name in MONGO:
            coll = self.go_coll(r, m, path) or "mongo"
            return ext(f"db:{coll}#{name}", "db", f"DB {coll}.{name}", "db", name)
        if REDIS.search(dotted) and name[:1].isupper() and name not in REDIS_SKIP and not name.startswith(("New", "With")) and r[0] != "none" \
                and not re.search(r"\.(Pool|NewClient)$", dotted):
            if name == "Do":
                name = (self.go_str(args[0], m, path) if args else None) or "do"
            return ext(f"cache:redis:{name.lower()}", "cache", f"REDIS {name.lower()}", "db", name.lower())
        if name in HTTP_FUNCS and re.match(r"net/http\.|github\.com/(go-resty|imroel/req|hashicorp/go-retryablehttp|carlmjohnson/requests)", dotted) \
                and not re.search(r"Header|Values|\bURL|Cookie|ServeMux", dotted):
            i = 0 if HTTP_FUNCS[name] else 1
            verb = HTTP_FUNCS[name] or next((v for v in (self.go_str(a, m, path) for a in args[:2]) if v and re.fullmatch(r"[A-Z]+", v)), "ANY")
            j = i + (name == "NewRequestWithContext")
            u = self.go_str(args[j], m, path) if len(args) > j else None
            u = u if u is not None else self.go_hole(args[j]) if len(args) > j else "?"
            return ext(f"http:{verb}:{u}", "http", f"HTTP {verb} {u}", "http")
        for q, lib, fns in QUEUES:
            if lib.search(dotted) and fns.match(name):
                top = s or next((self.go_str(v, m, path) or self.go_hole(v) for a in args if a[0] == "new" for k, v, _ in a[2] if k in ("Topic", "RoutingKey")), None) or name
                return ext(f"queue:{q}:{top}", "queue", f"{q.upper()} {top}", "queue")
        if LLM.search(dotted) and re.match(r"(Create|New|Generate|Stream|Chat|Embed|Call)", name) and r[0] != "none" and "." in dotted.rsplit("/", 1)[-1].replace("." + name, "", 1):
            what = LLM.search(dotted).group(1)
            return ext(f"llm:{what}:{name}", "llm", f"LLM {what}", "http")
        a = AWS.search(dotted)
        if a and name[:1].isupper() and not name.startswith("New") and "types" not in dotted:
            if a.group(1) in ("sqs", "sns") and name.startswith(("Send", "Publish")):
                return ext(f"queue:{a.group(1)}:{name}", "queue", f"{a.group(1).upper()} {name}", "queue")
            if a.group(1) == "dynamodb":
                return ext(f"db:dynamodb#{name}", "db", f"DB dynamodb.{name}", "db", name)
            return ext(f"http:AWS:{a.group(1)}.{name}", "http", f"HTTP AWS {a.group(1)}.{name}", "http")
        g = GRPC_CLIENT.search(dotted)
        if g and re.search(r"(^|/|\b)\w*(pb|proto|protos|rpc|gen)\w*(/|\b)", dotted[:g.start() + 1]) and args:
            return ext(f"http:GRPC:{g.group(1)}/{name}", "http", f"HTTP GRPC {g.group(1)}/{name}", "http")
        if dotted == "net/smtp.SendMail" or re.search(r"(gomail|go-mail|sendgrid)", dotted) and name in ("DialAndSend", "Send", "SendWithContext"):
            return ext("queue:mail", "queue", "MAIL send", "queue")
        return False

    def go_coll(self, r, m, path, depth=0):
        for fn, a in self.go_chain(r, m):
            if fn == "Collection" and a:
                return self.go_str(a[0], m, path) or self.go_hole(a[0]).strip("{}")
        while r and r[0] == "call" and r[1][0] == "field":
            r = r[1][1]
        if r and r[0] == "field" and depth < 4:
            d = self.go_eval(r[1], m, path)
            own = self.go_finit.get((d[1], r[2])) if d and d[0] == "inst" else None
            return self.go_coll(own[0], own[1], own[2], depth + 1) if own else None
        return None

    def go_extra_edges(self):
        """Middleware around routes, field reads and writes, and package variables that call nothing of ours."""
        if not self.gofiles:
            return
        for a, b, line in self.go_guards:
            if a != b and a in self.nodes and b in self.nodes:
                self.add_edge(a, b, "call", 0, "likely", 0)
        out = {s for s, _, _ in self.edges}
        for k, n in list(self.nodes.items()):
            m = n["m"]
            if m is None or n["t"].get("lang") != "go":
                continue
            if m["name"] == "<vars>" and k not in out:
                del self.nodes[k]
                continue
            path = m["gofile"]
            for r, f, line, mode in m["facc"]:
                d = self.go_eval(r, m, path)
                if d and d[0] == "inst":
                    for c in [d[1]] + self.supers(d[1]):
                        if f in self.types[c]["ftx"]:
                            self.facc.add((k, c, f, mode, line))
                            break
            for x, pairs, _, _ in m["comps"]:
                d = self.go_tx(x, path)
                if d and d[0] == "inst":
                    for f, _, line in pairs:
                        if f in self.types[d[1]]["ftx"]:
                            self.facc.add((k, d[1], f, "w", line))

    def go_file_imports(self, path, f):
        users = defaultdict(set)
        blob = None
        for al, ip in f["imp"].items():
            d = self.goimp.get(ip)
            if not d:
                continue
            if blob is None:
                try:
                    with open(path, encoding="utf8", errors="replace") as fh:
                        blob = fh.read()
                except OSError:
                    return
            for nm in set(re.findall(r"\b(?:" + re.escape(al) + "|" + re.escape(self.gopk[d]["name"]) + r")\.([A-Z]\w*)", blob)):
                g = self.gopk[d]
                q = g["types"][nm][1] if nm in g["types"] else g["fns"][nm][1]["gofile"] if nm in g["fns"] else g["vals"][nm][1] if nm in g["vals"] else None
                if q:
                    users[q].add(nm)
        for q, ns in users.items():
            for nm in ns:
                yield path, q, nm
