"""TypeScript/JavaScript side of the graph: module resolution (relative paths, tsconfig paths, barrels,
CommonJS), typing rules that differ from Java, externals (Prisma, TypeORM, Mongoose, Sequelize, Knex, Kysely,
raw SQL, Redis and cache-manager, Bull, Kafka, RabbitMQ, event emitters, fetch/axios/HttpService, AI SDKs)
and entry points (NestJS decorators, Express/Fastify/Koa routes with their mount prefixes, main files)."""
import json
import os
import glob
import re
from collections import defaultdict

from . import node, sfc, ts
from .java import base_type, type_args
from .paths import relpath

EMPTY_M = {"locals": {}, "params": [], "calls": [], "name": "", "annots": []}
TS_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
UNWRAP = {"Promise", "Observable", "PromiseLike", "Awaited", "Readonly", "Required", "Partial", "Mono"}
ARRAY_ELEM = {"find", "findLast", "at", "pop", "shift"}
ARRAY_SAME = {"filter", "slice", "sort", "concat", "reverse", "toSorted", "toReversed", "splice"}
JS_COMMON = {"send", "status", "json", "then", "catch", "finally", "push", "map", "filter", "reduce", "find", "includes",
             "join", "split", "replace", "keys", "values", "entries", "log", "error", "warn", "info", "debug", "get",
             "set", "has", "delete", "add", "on", "once", "emit", "exec", "toString", "toJSON", "pick", "omit", "sort",
             "slice", "concat", "forEach", "some", "every", "resolve", "reject", "all", "next", "end", "write", "pipe",
             "use", "listen", "create", "update", "remove", "save", "findOne", "parse", "stringify", "format", "trim",
             "toLowerCase", "toUpperCase", "startsWith", "endsWith", "indexOf", "test", "match", "call", "apply", "bind",
             "assign", "freeze", "isArray", "from", "of", "max", "min", "round", "floor", "ceil", "abs", "now", "length",
             "flat", "flatMap", "fill", "unshift", "subscribe", "run", "validate", "transform", "handle", "init",
             "length", "clone", "equals", "compare", "value", "toDate", "toISOString", "getTime", "sum", "count"}


def _strip_json(txt):
    out, i, n, q = [], 0, len(txt), None
    while i < n:
        c = txt[i]
        if q:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(txt[i + 1])
                i += 2
                continue
            if c == q:
                q = None
        elif c in "\"'":
            q = c
            out.append(c)
        elif txt.startswith("//", i):
            j = txt.find("\n", i)
            i = n if j < 0 else j
            continue
        elif txt.startswith("/*", i):
            j = txt.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


class TSConfigs:
    """Nearest tsconfig.json/jsconfig.json for a directory, with `extends` followed: baseUrl and paths."""

    NAMES = ("tsconfig.json", "tsconfig.app.json", "tsconfig.base.json", "jsconfig.json")

    def __init__(self):
        self._dir = {}
        self._file = {}

    def load(self, path, depth=0):
        if path in self._file:
            return self._file[path]
        res = {"paths": None, "pbase": None, "baseUrl": None}
        self._file[path] = res
        try:
            data = json.loads(_strip_json(open(path, encoding="utf8").read()))
        except Exception:
            return res
        ext = data.get("extends")
        for e in ([ext] if isinstance(ext, str) else (ext or [])):
            if depth < 6 and isinstance(e, str) and e.startswith("."):
                p = os.path.normpath(os.path.join(os.path.dirname(path), e))
                if not p.endswith(".json"):
                    p += ".json"
                if os.path.exists(p):
                    b = self.load(p, depth + 1)
                    res.update({k: v for k, v in b.items() if v is not None})
        co = data.get("compilerOptions") or {}
        d = os.path.dirname(path)
        if co.get("baseUrl") is not None:
            res["baseUrl"] = os.path.normpath(os.path.join(d, co["baseUrl"]))
        if co.get("paths"):
            res["paths"] = co["paths"]
            res["pbase"] = res["baseUrl"] or d
        elif res["paths"] and co.get("baseUrl") is not None:
            res["pbase"] = res["baseUrl"]
        return res

    def for_dir(self, d):
        if d in self._dir:
            return self._dir[d]
        res = None
        for nm in self.NAMES:
            p = os.path.join(d, nm)
            if os.path.exists(p):
                c = self.load(p)
                if c["paths"] or c["baseUrl"]:
                    res = c
                    break
        if res is None:
            parent = os.path.dirname(d)
            res = self.for_dir(parent) if parent and parent != d else {"paths": None, "pbase": None, "baseUrl": None}
        self._dir[d] = res
        return res


class TSMixin:
    # ---------- module resolution ----------
    def prep_ts(self, files, roots):
        self.tsfiles = {p: f for p, lib, f in files if f.get("lang") == "ts"}
        if not self.tsfiles:
            self.has_ts = False
            return
        self.has_ts = True
        self.cfgs = TSConfigs()
        self._lib_of = {p: lib for p, lib, f in files}
        libroots = [r for r, l in roots if l]
        for p, f in self.tsfiles.items():
            base = self.root
            prefix = []
            if self._lib_of[p]:
                for lr in libroots:
                    if p.startswith(lr.rstrip("/") + "/"):
                        base, prefix = lr, [os.path.basename(lr.rstrip("/"))]
                        break
            rel = relpath(os.path.dirname(p), base)
            parts = prefix + [x.replace(".", "_") for x in rel.split("/") if x not in (".", "")]
            f["package"] = ".".join(parts + [ts.modname(p)])
            f["modfqn"] = f["package"] + "." + next((t["name"] for t in f["types"] if t["kind"] == "module"), ts.modname(p))
            if not any(t["kind"] == "module" for t in f["types"]):
                continue
        self._spec = {}
        self._exp = {}
        self.ts_autos()
        self.appconf = {}
        for p, f in self.tsfiles.items():
            if not self._lib_of[p] or not self.appconf:
                for k, v in f.get("appconf", {}).items():
                    self.appconf.setdefault(k, v)
        for p, f in self.tsfiles.items():
            ctx = {"lang": "ts", "tsmap": {}, "fnimp": {}, "valimp": {}, "objmap": {}, "modelmap": {}, "extimp": {},
                   "modfqn": f["modfqn"], "routerfile": p, "sfcfile": bool(f.get("sfc")),
                   "sfcown": bool(f.get("sfc")) and not f.get("exposes")}  # what a component declares is its own unless it exposes it
            for local, imported, spec in f["rawimports"]:
                d = self.import_target(p, imported, spec)
                self.bind(ctx, local, d)
            for var, model in f.get("models", {}).items():
                ctx["modelmap"][var] = model
                ctx["tsmap"].setdefault(var, f["modfqn"])
            for var, members in f.get("objmembers", {}).items():
                ctx["objmap"][var] = (f["modfqn"], members)
                ctx["tsmap"].setdefault(var, f["modfqn"])
            f["tsctx"] = ctx
            # top-level code only matters in the file that starts the server
            mod = next(t for t in f["types"] if t["kind"] == "module")
            if any(m["name"] == "<module>" for m in mod["methods"]):
                main = any(c[0] in ("listen", "createServer", "bootstrapApplication", "createApp", "createSSRApp", "createRoot", "hydrateRoot") and not f.get("sfc") or
                           (c[0] in ("create", "createApplicationContext", "createMicroservice") and c[1] == ["name", "NestFactory"])
                           for t in f["types"] for m in t["methods"] for c in m["calls"])
                if not main:
                    mod["methods"] = [m for m in mod["methods"] if m["name"] != "<module>"]

    def bind(self, ctx, local, d):
        if d is None:
            return
        k = d[0]
        if k in ("type", "mod"):
            ctx["tsmap"][local] = d[1]
        elif k == "fn":
            ctx["fnimp"][local] = (d[1], d[2])
        elif k == "obj":
            ctx["tsmap"][local] = d[1]
            ctx["objmap"][local] = (d[1], d[2])
        elif k == "model":
            ctx["tsmap"][local] = d[1]
            ctx["modelmap"][local] = d[2]
        elif k in ("new", "val"):
            ctx["valimp"][local] = d
        elif k == "ext":
            ctx["extimp"][local] = (d[1], d[2])

    def resolve_spec(self, frm, spec):
        ck = (os.path.dirname(frm), spec)
        if ck in self._spec:
            return self._spec[ck]
        bases = []
        if spec.startswith("."):
            bases.append(os.path.normpath(os.path.join(os.path.dirname(frm), spec)))
        else:
            cfg = self.cfgs.for_dir(os.path.dirname(frm))
            for pat, targets in (cfg.get("paths") or {}).items():
                if "*" in pat:
                    pre, _, suf = pat.partition("*")
                    if spec.startswith(pre) and spec.endswith(suf) and len(spec) >= len(pre) + len(suf):
                        mid = spec[len(pre):len(spec) - len(suf)] if suf else spec[len(pre):]
                        bases += [os.path.normpath(os.path.join(cfg["pbase"], t.replace("*", mid))) for t in targets]
                elif pat == spec:
                    bases += [os.path.normpath(os.path.join(cfg["pbase"], t)) for t in targets]
            if cfg.get("baseUrl"):
                bases.append(os.path.normpath(os.path.join(cfg["baseUrl"], spec)))
        hit = None
        m = re.match(r"(\$lib|@|~|@@|~~)/(.+)", spec)
        if m:  # the folders Vite, Nuxt and SvelteKit set up without a tsconfig in the repository
            d = os.path.dirname(frm)
            while len(d) >= len(self.root):
                bases += [os.path.normpath(os.path.join(d, x, m.group(2))) for x in (("src/lib",) if m.group(1) == "$lib" else ("src", "app", "resources/js", "resources/assets/js", ""))]
                d = os.path.dirname(d)
        for b in bases:
            cands = [b] + [b + e for e in TS_EXTS] + [os.path.join(b, "index" + e) for e in TS_EXTS]
            m = re.match(r"(.*)\.(js|jsx|mjs|cjs)$", b)
            if m:
                cands += [m.group(1) + e for e in (".ts", ".tsx", ".mts", ".cts")]
            hit = next((c for c in cands if c in self.tsfiles), None)
            if hit:
                break
        self._spec[ck] = hit
        return hit

    def import_target(self, frm, imported, spec):
        tgt = self.resolve_spec(frm, spec)
        if tgt is None:
            return ("ext", spec, imported)
        if imported == "*":
            return ("mod", self.tsfiles[tgt]["modfqn"])
        return self.export_target(tgt, imported, 0)

    def name_in_file(self, p, local, depth):
        f = self.tsfiles[p]
        pkg = f["package"]
        for t in f["types"]:
            if t["name"] == local and t["kind"] != "module":
                return ("type", pkg + "." + local)
        mod = next(t for t in f["types"] if t["kind"] == "module")
        if any(m["name"] == local for m in mod["methods"]):
            return ("fn", f["modfqn"], local)
        if local in f.get("objmembers", {}):
            return ("obj", f["modfqn"], f["objmembers"][local])
        if local in f.get("models", {}):
            return ("model", f["modfqn"], f["models"][local])
        if local in mod["fields"] or local in mod.get("vals", {}) or local in mod["consts"]:
            return ("val", f["modfqn"], local)
        for loc, imported, spec in f["rawimports"]:
            if loc == local and depth < 8:
                tgt = self.resolve_spec(p, spec)
                if tgt is None:
                    return ("ext", spec, imported)
                if imported == "*":
                    return ("mod", self.tsfiles[tgt]["modfqn"])
                return self.export_target(tgt, imported, depth + 1)
        return None

    def export_target(self, p, name, depth):
        ck = (p, name)
        if ck in self._exp:
            return self._exp[ck]
        self._exp[ck] = None
        f = self.tsfiles[p]
        res = None
        if depth < 10:
            if name == "default":
                d = f.get("default")
                if d:
                    if d[0] == "name":
                        res = self.name_in_file(p, d[1], depth)
                    elif d[0] == "fn":
                        res = ("fn", f["modfqn"], d[1])
                    elif d[0] == "obj":
                        res = ("obj", f["modfqn"], d[1])
                    elif d[0] == "model":
                        res = ("model", f["modfqn"], d[1])
                    elif d[0] == "new":
                        tt = self.name_in_file(p, d[1], depth)
                        if tt and tt[0] == "type":
                            res = ("new", tt[1])
                if res is None and not d:
                    for ex, nm, src in f.get("reexports", []):
                        if ex == "default":
                            tgt = self.resolve_spec(p, src)
                            res = self.export_target(tgt, nm, depth + 1) if tgt else ("ext", src, nm)
                    if res is None and (f.get("exports") or f.get("reexports")):
                        res = ("mod", f["modfqn"])
            if res is None and name in f.get("exports", {}):
                res = self.name_in_file(p, f["exports"][name], depth)
            if res is None:
                for ex, nm, src in f.get("reexports", []):
                    if ex == name:
                        tgt = self.resolve_spec(p, src)
                        if tgt is None:
                            res = ("ext", src, nm)
                        elif nm == "*":
                            res = ("mod", self.tsfiles[tgt]["modfqn"])
                        else:
                            res = self.export_target(tgt, nm, depth + 1)
                        break
            if res is None:
                for ex, nm, src in f.get("reexports", []):
                    if ex == "*":
                        tgt = self.resolve_spec(p, src)
                        if tgt:
                            res = self.export_target(tgt, name, depth + 1)
                            if res:
                                break
            if res is None and name != "default":
                res = self.name_in_file(p, name, depth)
        self._exp[ck] = res
        return res

    # ---------- typing ----------
    def unwrap(self, tt):
        while tt:
            b = base_type(tt)
            if b in UNWRAP and type_args(tt):
                tt = type_args(tt)[0]
            else:
                break
        return tt

    def ts_typeof_name(self, x, ctx, m, depth):
        mt = self.types.get(ctx.get("modfqn"))
        if mt is not None:
            if mt["fields"].get(x):
                return mt["fields"][x], mt
            v = mt.get("vals", {}).get(x)
            if v is not None and v[0] != "name" or (v is not None and v[1] != x):
                return self.typeof(v, mt, EMPTY_M, depth + 1)
        d = ctx["valimp"].get(x)
        if d:
            if d[0] == "new":
                return d[1], None
            vt = self.types.get(d[1])
            if vt is not None:
                if vt["fields"].get(d[2]):
                    return vt["fields"][d[2]], vt
                v = vt.get("vals", {}).get(d[2])
                if v is not None:
                    return self.typeof(v, vt, EMPTY_M, depth + 1)
        if x in ctx["modelmap"]:
            return f"Model<{ctx['modelmap'][x]}>", None
        return None, None

    def ts_bare(self, t, name, argc):
        """foo(): a function of this file, or one it imports."""
        mod = t.get("modfqn")
        hits = self.lookup(mod, name, argc) if mod else []
        if hits:
            return hits
        imp = t["fnimp"].get(name)
        if imp:
            return self.lookup(imp[0], imp[1], argc)
        at = self._auto.get(name) if self.nuxt and name not in t["extimp"] else None
        return self.lookup(at[0], at[1], argc) if at else []

    def ts_autos(self):
        """What a file can use without importing it: Nuxt's composables, utils and components, and components a Vue app registers."""
        self.nuxt = any(os.path.exists(os.path.join(self.root, "nuxt.config" + e)) for e in (".ts", ".js", ".mjs"))
        seen = defaultdict(set)
        for p, f in self.tsfiles.items():
            q = p.replace("\\", "/")
            if f.get("sfc"):
                cls = next((t for t in f["types"] if t["name"] == f["sfc"] and t["kind"] == "class"), None)
                at = (f["package"] + "." + f["sfc"], "render") if cls else (f["modfqn"], f["sfc"])
                names = {f["sfc"]}
                m = re.search(r"/components/(.+)\.vue$", q)
                if m:  # components/account/FollowButton.vue is <AccountFollowButton>
                    full = ""
                    for x in m.group(1).split("/"):
                        x = sfc.pascal(re.sub(r"\.(client|server|global)$", "", x))
                        full = x if x.startswith(full) else full + ("" if x == "Index" else x)
                    names.add(full)
                for x in names:
                    seen[x].add(at)
            elif self.nuxt and re.search(r"/(composables|utils|stores)/", q) and not ts.is_test_path(p):
                for ex, local in f.get("exports", {}).items():
                    seen[ex].add((f["modfqn"], local))
        self._auto = {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}

    def ts_member(self, fq, rbase, name, argc, ctx):
        """X.name() where X is a module namespace or an object of functions."""
        hits = self.lookup(fq, name, argc)
        if hits:
            return hits
        if rbase and rbase[0] == "name" and rbase[1] in ctx.get("objmap", {}):
            mf, members = ctx["objmap"][rbase[1]]
            mapped = members.get(name)
            if mapped:
                hits = self.lookup(mf, mapped, argc)
                if hits:
                    return hits
                p = self.mod_file.get(mf)
                if p:
                    d = self.name_in_file(p, mapped.split(".")[-1], 0)
                    if d and d[0] == "fn":
                        return self.lookup(d[1], d[2], argc)
        p = self.mod_file.get(fq)
        if p:
            d = self.export_target(p, name, 0)
            if d and d[0] == "fn":
                return self.lookup(d[1], d[2], argc)
            f = self.tsfiles[p]
            dd = f.get("default")
            if dd and dd[0] == "obj" and name in dd[1]:
                d = self.name_in_file(p, dd[1][name], 0)
                if d and d[0] == "fn":
                    return self.lookup(d[1], d[2], argc)
        return []

    # ---------- constants ----------
    def ts_const(self, expr, t):
        """A string constant's value from its name: X, this.X, Class.X, Enum.X, imported X."""
        expr = expr.strip()
        if t is None or t.get("lang") != "ts":
            return None
        mc = re.match(r"^([\w$]+(?:\.[\w$]+)*)\((.*)\)$", expr, re.S)
        if mc:  # A.name(...) that returns a constant
            parts = mc.group(1).split(".")
            fq = t["fqn"] if parts[0] == "this" else self.resolve_type(parts[0], t) if len(parts) == 2 else t.get("modfqn")
            if fq is None and len(parts) == 1:
                d = t["fnimp"].get(parts[0]) if isinstance(t.get("fnimp"), dict) else None
                fq = d[0] if isinstance(d, (list, tuple)) and d else None
            for c in ([fq] + self.supers(fq)) if fq in self.types else []:
                for mm in self.types[c]["methods"]:
                    if mm["name"] == parts[-1] and mm.get("retstr"):
                        return self.ts_render(mm["retstr"], self.types[c])
            return None
        if not re.match(r"^[\w$]+(\.[\w$]+)*$", expr):
            return None
        parts = expr.split(".")
        if parts[0] == "this" and len(parts) == 2:
            for c in [t["fqn"]] + self.supers(t["fqn"]):
                v = self.types.get(c, {}).get("consts", {}).get(parts[1])
                if v is not None:
                    return v
            return None
        if len(parts) == 1:
            mt = self.types.get(t.get("modfqn"))
            if mt and parts[0] in mt["consts"]:
                return mt["consts"][parts[0]]
            d = t["valimp"].get(parts[0])
            if d and d[0] == "val":
                return self.types.get(d[1], {}).get("consts", {}).get(d[2])
            return None
        if len(parts) == 2:
            fq = self.resolve_type(parts[0], t)
            if fq:
                return self.types[fq]["consts"].get(parts[1])
        return None

    def ts_render(self, s, t):
        if s is None:
            return "?"
        if t is None or t.get("lang") != "ts":
            return s
        parts, i, depth, start = [], 0, 0, None  # split into text and top-level {placeholders}, braces balanced
        for j, ch in enumerate(s):
            if ch == "{":
                if depth == 0:
                    parts.append(("t", s[i:j])); start = j
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
                if depth == 0:
                    parts.append(("x", s[start + 1:j])); i = j + 1
        if depth:
            return s
        parts.append(("t", s[i:]))
        holes = [p for p in parts if p[0] == "x"]
        if len(holes) == 1 and not "".join(p[1] for p in parts if p[0] == "t"):
            v = self.ts_const(holes[0][1], t)
            return v if v is not None else s
        out = []
        for kind, x in parts:
            if kind == "t":
                out.append(x)
                continue
            v = self.ts_const(x, t)  # a value with alternatives reads best, inside a longer string, as its first URL-like one
            if v and " | " in v:
                alts = v.split(" | ")
                v = next((a for a in alts if re.match(r"https?://", a)), alts[0])
                if re.match(r"https?://", v):  # remember the other bases, so the HTTP target can name them
                    if not hasattr(self, "url_alts"):
                        self.url_alts = {}
                    self.url_alts.setdefault(v, set()).update(a for a in alts if a != v and re.match(r"https?://", a))
            out.append(v if v else "{" + x + "}")
        return "".join(out)

    def ann_render(self, v, t):
        if isinstance(v, list):
            return [self.ann_render(x, t) for x in v]
        if isinstance(v, dict):
            return {k: self.ann_render(x, t) for k, x in v.items()}
        if isinstance(v, str):
            c = self.ts_const(v, t)
            if c is None and "{" in v:
                return self.ts_render(v, t)
            return c if c is not None else v
        return v

    # ---------- externals ----------
    def rx_root(self, r):
        """this.a.b.c() -> (['this'], 'a'); x.y() -> (['name','x'], None); unwraps calls."""
        while r and r[0] in ("call", "field"):
            if r[0] == "field" and r[1] == ["this"]:
                return ["this"], r[2]
            r = r[1]
        return r, None

    def ts_ext(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        raw = raw or []
        u0 = raw[0] if raw else None
        root, first = self.rx_root(r)
        spec = t["extimp"].get(root[1], ("", ""))[0] if root and root[0] == "name" else ""
        tt, c2 = self.typeof(r, t, m) if r[0] != "none" else (None, None)
        b = base_type(tt) if tt else ""
        rt, rb = None, ""
        if first:
            rt, _ = self.typeof(["field", ["this"], first], t, m)
            rb = base_type(rt) if rt else ""
        elif root and root[0] == "name" and root != r:
            rt, _ = self.typeof(root, t, m)
            rb = base_type(rt) if rt else ""

        def ext(k, sub, label, kind, short=None):
            self.add_edge(key, self.ext_node(k, sub, label, short=short), kind, line, "exact", cond)
            self._tgt = k
            return True

        # --- language models ---
        if r[0] == "none" and name in node.LLM_FUNCS and node.LLM_SPECS.match(t["extimp"].get(name, ("", ""))[0]):
            return ext(f"llm:ai:{name}", "llm", f"LLM {name}", "http")
        if name in ("create", "stream", "parse", "generateContent", "invoke") and (node.LLM_SPECS.match(spec or "") or
                                                                                     rb in ("OpenAI", "Anthropic", "GoogleGenerativeAI", "ChatOpenAI", "ChatAnthropic")):
            what = spec or rb
            return ext(f"llm:{what}:{name}", "llm", f"LLM {what}", "http")
        # --- HTTP ---
        verb, url = None, None
        if (r[0] == "none" and name in ("fetch", "$fetch", "ofetch") and not self.ts_bare(t, name, argc)) or \
                (name == "fetch" and r in (["name", "globalThis"], ["name", "window"], ["name", "global"], ["name", "self"])):
            verb, url = (opts.get("method") or "GET").upper(), u0
        elif r[0] == "none" and name in ("axios", "got", "ky", "request", "superagent") and node.HTTP_SPECS.match(t["extimp"].get(name, ("", ""))[0]):
            verb, url = (opts.get("method") or "GET").upper(), opts.get("url") or u0
        elif name in node.HTTP_METHODS and (node.HTTP_SPECS.match(spec or "") or b in node.HTTP_TYPES or rb in node.HTTP_TYPES
                                            or (root and root[0] == "name" and root[1] in ("axios", "http", "httpClient", "apiClient"))):
            verb = node.HTTP_METHODS[name]
            url = u0 if name not in ("request", "fetch") or not opts.get("url") else opts.get("url")
            if verb == "HTTP":
                verb = (opts.get("method") or "ANY").upper()
        if verb:
            pn = [p[1].rstrip("?") for p in m["params"]]
            pr = self.param_ref(pn, url)
            if pr:
                self.http_wrap[key] = (pr[0], verb) + pr[1:]
            elif url and url.startswith("{") and pn and re.search(r"url|input|uri|endpoint|path|resource|href", pn[0], re.I):
                self.http_wrap[key] = (0, verb)
            url = self.ts_render(url or "?", t)
            return ext(f"http:{verb}:{url}", "http", f"HTTP {verb} {url}", "http")
        # --- databases ---
        if r[0] == "field" and (name in node.PRISMA_OPS) and self.is_prisma(r[1], t, m):
            tbl = self.prisma_model(r[2])
            for nw in opts.get("_nested", []) if name in node.PRISMA_WRITE else []:  # data: { accounts: { create } }
                path, op = nw.rsplit(":", 1)
                mdl = tbl
                for fld in path.split("."):
                    mdl = self.prisma_field(mdl, fld)
                self.add_edge(key, self.ext_node(f"db:{mdl}#{op}<{tbl}", "db", f"DB {mdl}.{op} (nested in {tbl}.{name})", short=op),
                              "db", line, "exact", cond)
            return ext(f"db:{tbl}#{name}", "db", f"DB {tbl}.{name}", "db", short=name)
        if name in node.PRISMA_RAW and self.is_prisma(r, t, m):
            tbl = node.sql_table(u0) if u0 and node.SQL_START.match(u0) else "prisma"
            return ext(f"db:{tbl}#{name}", "db", f"DB {tbl}.{name}", "db", short=name)
        if b in ("Repository", "MongoRepository", "TreeRepository") and name in node.TYPEORM_OPS and type_args(tt):
            ent = base_type(type_args(tt)[0])
            return ext(f"db:{ent}#{name}", "db", f"DB {ent}.{name}", "db", short=name)
        if r[0] == "call" and r[2] in ("getRepository", "getMongoRepository", "getTreeRepository") and name in node.TYPEORM_OPS and len(r) > 4 and r[4]:
            ent = r[4].strip("{}").split(".")[-1]
            return ext(f"db:{ent}#{name}", "db", f"DB {ent}.{name}", "db", short=name)
        if b in ("EntityManager", "DataSource", "QueryRunner") and name in node.TYPEORM_OPS and u0:
            ent = u0.strip("{}").split(".")[-1] if u0.startswith("{") else u0
            return ext(f"db:{ent}#{name}", "db", f"DB {ent}.{name}", "db", short=name)
        model = None
        if r[0] == "name" and r[1] in t.get("modelmap", {}) and r[1] not in m["locals"]:
            model = t["modelmap"][r[1]]
        elif b == "Model" and type_args(tt):
            model = re.sub(r"Document$|Doc$|Entity$", "", base_type(type_args(tt)[0]))
        elif r[0] == "this" and m.get("schema") in ("statics", "query"):
            ms = list(self.types.get(t.get("modfqn"), {}).get("models", {}).values()) or list(t.get("modelmap", {}).values())
            model = ms[0] if ms else None
        if model and (name in node.MONGOOSE_OPS or name in node.SEQUELIZE_OPS):
            return ext(f"db:{model}#{name}", "db", f"DB {model}.{name}", "db", short=name)
        if b.startswith("Doc~") and name in ("save", "remove", "deleteOne", "updateOne", "populate", "destroy", "reload", "increment"):
            mdl = b[4:]
            return ext(f"db:{mdl}#{name}", "db", f"DB {mdl}.{name}", "db", short=name)
        if r[0] == "name" and r[1] not in m["locals"] and name in (node.SEQUELIZE_OPS | node.TYPEORM_OPS):
            fq = self.resolve_type(r[1], t)
            if fq and self.types[fq]["kind"] == "class" and not self.lookup(fq, name, argc) and \
                    {"BaseEntity", "Model"} & {re.sub(r"[<(].*", "", s) for s in self.all_ext_supers(fq)}:
                ent = self.types[fq]["name"]
                return ext(f"db:{ent}#{name}", "db", f"DB {ent}.{name}", "db", short=name)
        chain, base = self.chain_names(r)
        if base and base[0] == "call" and base[2] in ("knex", "db", "trx", "database", "k") and len(base) > 4 and base[4] \
                and name in ("select", "first", "pluck", "insert", "update", "del", "delete", "count", "increment", "decrement", "truncate", "then"):
            tbl = base[4]
            return ext(f"db:{tbl}#{name}", "db", f"DB {tbl}.{name}", "db", short=name)
        if name in ("execute", "executeTakeFirst", "executeTakeFirstOrThrow", "stream", "compile"):
            rr = r
            while rr and rr[0] == "call":
                if rr[2] in node.KYSELY and len(rr) > 4 and rr[4]:
                    tbl, verb2 = rr[4].split(" ")[0], node.KYSELY[rr[2]]
                    return ext(f"db:{tbl}#{verb2}", "db", f"DB {tbl}.{verb2}", "db", short=verb2)
                rr = rr[1]
        if r[0] == "call" and r[2] == "collection" and len(r) > 4 and r[4] and name in node.MONGO_OPS:
            return ext(f"db:{r[4]}#{name}", "db", f"DB {r[4]}.{name}", "db", short=name)
        if name in ("query", "execute", "raw", "none", "one", "oneOrNone", "many", "manyOrNone", "any", "sql", "unsafe") and u0 \
                and node.SQL_START.match(u0) and not self.lookup_any(r, t, m, name, argc):
            tbl = node.sql_table(u0)
            v = u0.split()[0].lower()
            return ext(f"db:{tbl}#{v}", "db", f"DB {tbl}.{v}", "db", short=v)
        # --- caches ---
        cachey = (b in node.REDIS_TYPES or rb in node.REDIS_TYPES or node.REDIS_SPECS.match(spec or "") or
                  (first and re.match(r"^(redis|redisClient|cache|cacheManager|client)$", first) and
                   any(node.REDIS_SPECS.match(s) for s, _ in t["extimp"].values())))
        if cachey and (name in node.REDIS_OPS or name.lower() in node.REDIS_OPS or name in ("delete", "iterator")):
            kindc = "CACHE" if (b in ("Cache", "Keyv") or rb in ("Cache", "Keyv")) else "REDIS"
            return ext(f"cache:redis:{name}", "cache", f"{kindc} {name}", "db", short=name)
        # --- queues and events ---
        qb = b if b in node.QUEUE_TYPES else (rb if rb in node.QUEUE_TYPES and r[0] == "field" and r[1] == ["this"] else "")
        if qb and name in node.QUEUE_TYPES[qb][1]:
            kind = node.QUEUE_TYPES[qb][0]
            dest = None
            if kind == "bull" and first:
                for c in [t["fqn"]] + self.supers(t["fqn"]):
                    for a in self.types.get(c, {}).get("fannots", {}).get(first, []):
                        if a[0] in ("InjectQueue", "InjectFlowProducer"):
                            dest = self.ts_render("{" + str(a[1].get("value", "")) + "}", t)
                if dest is None:
                    dest = re.sub(r"Queue$", "", first)
            elif kind == "kafka":
                dest = opts.get("topic") or self.ts_render(u0, t)
            else:
                dest = self.ts_render(u0 or opts.get("topic") or opts.get("QueueUrl") or "?", t)
            dest = dest.strip("{}")
            k = ext(f"queue:{kind}:{dest}", "queue", f"{kind.upper()} {dest}", "queue")
            for ek, lab in self.ts_entries.items():
                if lab[1] == f"BULL {dest}" or lab[1].startswith(f"BULL {dest} job"):
                    job = self.ts_render(u0, t).strip("{}") if u0 and name == "add" and argc >= 2 else None
                    if job is None or lab[1].endswith(f"job {job}") or lab[1] == f"BULL {dest}":
                        self.add_edge(key, ek, "async", line, "likely", cond)
            return k
        if (b in node.EVENT_TYPES or rb in node.EVENT_TYPES) and name in ("emit", "emitAsync"):
            ev = self.ts_render(u0 or "?", t).strip("{}")
            ext(f"queue:event:{ev}", "queue", f"EVENT {ev}", "queue")
            for ek, lab in self.ts_entries.items():
                if lab[1] == f"EVENT {ev}":
                    self.add_edge(key, ek, "async", line, "exact", cond)
            return True
        if spec == "kafkajs" and name == "send" and opts.get("topic"):
            return ext(f"queue:kafka:{opts['topic']}", "queue", f"KAFKA {opts['topic']}", "queue")
        return False

    def lookup_any(self, r, t, m, name, argc):
        tt, c2 = self.typeof(r, t, m) if r[0] != "none" else (None, None)
        fq = self.resolve_type(tt, c2) if tt else None
        return bool(fq and self.lookup(fq, name, argc))

    def prisma_schema(self):
        """model -> {field: model type} from the nearest schema.prisma (in the roots, or up to four folders above)."""
        if hasattr(self, "_pschema"):
            return self._pschema
        self._pschema = {}
        cands = []
        d = os.path.abspath(self.root)
        for _ in range(5):
            cands += [os.path.join(d, "prisma", "schema.prisma"), os.path.join(d, "schema.prisma")]
            if os.path.isdir(os.path.join(d, "prisma")):
                cands += sorted(glob.glob(os.path.join(d, "prisma", "schema", "*.prisma")))
            d = os.path.dirname(d)
        for c in cands:
            if not os.path.isfile(c):
                continue
            cur = None
            for ln in open(c, encoding="utf8", errors="replace"):
                mm = re.match(r"\s*model\s+(\w+)\s*\{", ln)
                if mm:
                    cur = self._pschema.setdefault(mm.group(1), {})
                elif ln.strip().startswith("}"):
                    cur = None
                elif cur is not None:
                    f = re.match(r"\s*(\w+)\s+(\w+)", ln)
                    if f:
                        cur[f.group(1)] = f.group(2)
            if self._pschema:
                break
        return self._pschema

    def prisma_model(self, accessor):
        """prisma.accountBalance -> AccountBalance (the schema's spelling when it has one)."""
        sc = self.prisma_schema()
        for mdl in sc:
            if mdl.lower() == accessor.lower():
                return mdl
        return node.db_table(accessor)

    def prisma_field(self, mdl, fld):
        sc = self.prisma_schema()
        if mdl in sc and fld in sc[mdl] and sc[mdl][fld] in sc:
            return sc[mdl][fld]
        b = fld[:1].upper() + fld[1:]
        return b[:-1] if b.endswith("s") and b[:-1] in sc else b if not sc or b in sc else b

    def is_prisma(self, r, t, m):
        tt, c2 = self.typeof(r, t, m)
        if tt:
            b = base_type(tt)
            if b in ("PrismaClient", "PrismaService", "TransactionClient", "Prisma.TransactionClient") or b.endswith("TransactionClient"):
                return True
            fq = self.resolve_type(tt, c2)
            if fq and any(re.sub(r"[<(].*", "", s) in ("PrismaClient",) for s in self.all_ext_supers(fq)):
                return True
            if fq:
                return False
        last = r[2] if r[0] == "field" else (r[1] if r[0] == "name" else "")
        return bool(re.match(r"^(prisma\w*|tx|trx|transaction|prismaClient)$", last or "", re.I))

    # ---------- entries ----------
    def ts_find_entries(self):
        """Framework entry points, labelled before calls are resolved (tests reach routes by URL)."""
        self.ts_entries = {}
        self.http_wrap = {}
        self.mod_file = {f["modfqn"]: p for p, f in self.tsfiles.items()}
        if not self.has_ts:
            return
        for key, n in self.nodes.items():
            t, m = n["t"], n["m"]
            if m is None or t.get("lang") != "ts" or t["test"] or n["kind"] not in ("fn",):
                continue
            tr = dict(t, annots=self.ann_render(t["annots"], t))
            mr = dict(m, annots=self.ann_render(m["annots"], t))
            e = node.entry_for(tr, mr, self.appconf)
            if e is None and (t["kind"] == "module" or t.get("sfcfile")):
                e = sfc.entry(n["file"], n["short"] if t["kind"] == "module" else self.tsfiles[n["file"]].get("sfc") if m["name"] == "render" else "", self.tsfiles[n["file"]].get("sfc"), self.nuxt, self.tsfiles[n["file"]].get("objmembers", {}).get("actions")) \
                    if n["file"] in self.tsfiles else None
            if e is None and m["name"] == "<module>":
                e = ("main", "MAIN")
            if e is None and m["name"] == "<init>" and [c for c in m["calls"] if c[0] != "<init>"] and \
                    {a[0] for a in t["annots"]} & {"Injectable", "Controller", "Resolver", "Processor", "WebSocketGateway", "Module", "Catch"}:
                e = ("init", f"INIT {t['name']} constructor")  # Nest builds it at startup
            if e is None and m.get("factory") and m["calls"]:
                e = ("init", f"INIT {m['factory']} factory in {t['name']}")
            if e:
                self.ts_entries[key] = e
        for p, f in self.tsfiles.items():  # pages of a client-side router
            for path, ref in f.get("pages", ()):
                d = self.import_target(p, "default", ref[1]) if ref[0] == "imp" else self.name_in_file(p, ref[1], 0)
                hits = self.lookup(d[1], d[2], -1) if d and d[0] == "fn" else self.lookup(d[1], "render", 0) if d and d[0] == "type" else []
                k, at = hits[0][1] if hits else None, re.sub(r":(\w+)[?*+]?(?:\([^)]*\))?", r"{\1}", path)
                had = self.ts_entries.get(k)
                if had and had[1].startswith("PAGE ") and at not in had[1][5:].split(", "):  # one page, several paths
                    self.ts_entries[k] = ("http", had[1] + ", " + at)
                elif not had and k in self.nodes and self.nodes[k]["kind"] == "fn":
                    self.ts_entries[k] = ("http", "PAGE " + at)
        # Express / Fastify / Koa: routes registered on routers, routers mounted under prefixes
        mounts_into = defaultdict(list)
        for p, f in self.tsfiles.items():
            ctx = f["tsctx"]
            for mt in f.get("mounts", []):
                parent = self.router_id(p, mt["recv"])
                child = self.router_ref(p, ctx, mt["ref"]) if mt["ref"] != ["fn"] else None
                if child and mt["kind"] in ("use", "register") and (mt["path"] is not None or child[1] != "fn"):
                    if child[1] == "fn":
                        child = (child[0], "*")
                    mounts_into[child].append((parent, mt["path"] or ""))
                elif mt["path"] is None and mt["ref"] != ["fn"]:
                    k = self.ref_key(p, ctx, mt["ref"])
                    if k and k not in self.ts_entries:
                        nm = self.nodes[k]["name"]
                        kind = "FILTER" if len(self.nodes[k]["params"]) == 4 else "MIDDLEWARE"
                        self.ts_entries[k] = ("callback", f"{kind} {nm} (every request)")
        memo = {}

        def prefix(rid, depth=0):
            if rid in memo:
                return memo[rid]
            memo[rid] = ""
            ups = mounts_into.get(rid) or mounts_into.get((rid[0], "*")) or []
            res = ""
            if ups and depth < 12:
                parent, path = ups[0]
                res = node.join(prefix(parent, depth + 1), path).rstrip("/") if (prefix(parent, depth + 1) or path) else ""
            memo[rid] = res
            return res

        for p, f in self.tsfiles.items():
            if self._lib_of.get(p) is None or not f.get("routes"):
                continue
            ctx = f["tsctx"]
            for rt in f["routes"]:
                rid = self.router_id(p, rt["recv"])
                pre = prefix(rid)
                label = f"{rt['verb']} {node.join(pre, rt['path'])}"
                h = rt["handler"]
                if h[0] == "fn":
                    k = next((k for m, k in self.lookup(f["modfqn"], h[1], -1)), None)
                else:
                    k = self.ref_key(p, ctx, h)
                if k and k in self.nodes and k not in self.ts_entries:
                    self.ts_entries[k] = ("http", label)

    def router_id(self, p, recv):
        if recv and recv[0] == "name":
            return (p, recv[1])
        if recv and recv[0] == "field" and recv[1] == ["this"]:
            return (p, "this." + recv[2])
        return (p, "*")

    def router_ref(self, p, ctx, ref):
        """What a mount points at: (file, router variable) or (file, 'fn') for a plugin function."""
        if ref[0] == "name":
            x = ref[1]
            f = self.tsfiles[p]
            if any(self.router_id(p, rt["recv"]) == (p, x) for rt in f.get("routes", [])) or \
                    any(self.router_id(p, mt["recv"]) == (p, x) for mt in f.get("mounts", [])):
                return (p, x)
            for loc, imported, spec in f["rawimports"]:
                if loc == x:
                    tgt = self.resolve_spec(p, spec)
                    return self.exported_router(tgt, imported, 0) if tgt else None
            mod = self.types.get(ctx["modfqn"])
            if mod and any(m["name"] == x for m in mod["methods"]):
                return (p, "fn")
            return (p, x)
        if ref[0] == "call" and ref[1] == ["none"]:
            imp = ctx["fnimp"].get(ref[2])
            if imp:
                return (self.mod_file.get(imp[0]), "fn")
            return (p, "fn")
        if ref[0] == "field" and ref[1][0] == "new":
            fq = self.resolve_type(ref[1][1], self.types.get(ctx["modfqn"]) or None)
            if fq:
                return (self.types[fq]["file"], "this." + ref[2])
        return None

    def exported_router(self, p, name, depth):
        f = self.tsfiles[p]
        if name in ("default", "*"):
            d = f.get("default")
            if d and d[0] == "name":
                x = d[1]
                for loc, imported, spec in f["rawimports"]:
                    if loc == x and depth < 8:
                        tgt = self.resolve_spec(p, spec)
                        return self.exported_router(tgt, imported, depth + 1) if tgt else None
                mod = self.types.get(f["modfqn"])
                if mod and any(m["name"] == x for m in mod["methods"]):
                    return (p, "fn")
                return (p, x)
            if d and d[0] == "fn":
                return (p, "fn")
            for ex, nm, src in f.get("reexports", []):
                if ex == "default" and depth < 8:
                    tgt = self.resolve_spec(p, src)
                    return self.exported_router(tgt, nm, depth + 1) if tgt else None
            return (p, "*")
        x = f.get("exports", {}).get(name, name)
        for ex, nm, src in f.get("reexports", []):
            if ex == name and depth < 8:
                tgt = self.resolve_spec(p, src)
                return self.exported_router(tgt, nm, depth + 1) if tgt else None
        mod = self.types.get(f["modfqn"])
        if mod and any(m["name"] == x for m in mod["methods"]):
            return (p, "fn")
        return (p, x)

    def ref_key(self, p, ctx, ref):
        """A function reference (userController.createUser, createUser, ns.fn) -> its node key."""
        mod = self.types.get(ctx["modfqn"])
        if ref[0] == "name":
            hits = self.ts_bare(dict(ctx, **{"fnimp": ctx["fnimp"]}), ref[1], -1)
            return hits[0][1] if hits else None
        if ref[0] == "field" and mod is not None:
            base = ref[1]
            tt, c2 = self.typeof(base, mod, EMPTY_M)
            fq = self.resolve_type(tt, c2) if tt else None
            if fq is None and base[0] == "name":
                fq = self.resolve_type(base[1], mod)
            if fq:
                hits = self.ts_member(fq, base, ref[2], -1, ctx)
                return hits[0][1] if hits else None
        return None

    def ts_typeof_call(self, r, ctx, m, depth):
        name, argc = r[2], r[3]
        rb = r[1]
        if rb[0] == "none":
            hits = self.ts_bare(ctx, name, argc)
            return self.ret_of(hits, depth)
        if rb[0] == "name" and rb[1] in ctx.get("modelmap", {}) and rb[1] not in m["locals"] and \
                name in (node.MONGOOSE_OPS | node.SEQUELIZE_OPS):
            return f"Doc~{ctx['modelmap'][rb[1]]}", None
        tt, c2 = self.typeof(rb, ctx, m, depth + 1)
        fq = None
        if tt:
            bt = base_type(tt)
            if bt == "Model" and type_args(tt) and name in (node.MONGOOSE_OPS | node.SEQUELIZE_OPS):
                return "Doc~" + re.sub(r"Document$|Doc$", "", base_type(type_args(tt)[0])), None
            if tt.endswith("[]") or bt in ("Array", "ReadonlyArray"):
                elem = tt[:-2] if tt.endswith("[]") else (type_args(tt)[0] if type_args(tt) else None)
                if name in ARRAY_ELEM:
                    return elem, c2
                if name in ARRAY_SAME:
                    return tt, c2
                return None, None
            if bt == "Map" and name == "get" and len(type_args(tt)) == 2:
                return type_args(tt)[1], c2
            fq = self.resolve_type(tt, c2)
        if fq is None and rb[0] == "name" and rb[1] not in m["locals"] and not any(p[1].rstrip("?") == rb[1] for p in m["params"]):
            fq = self.resolve_type(rb[1], ctx)
        if fq is None:
            return None, None
        hits = self.ts_member(fq, rb, name, argc, ctx) if self.types[fq]["kind"] == "module" else self.lookup(fq, name, argc, up=True)
        return self.ret_of(hits, depth)

    def ret_of(self, hits, depth):
        if not hits:
            return None, None
        hm, hk = hits[0]
        owner = self.types.get(hk.split("#")[0])
        if hm["ret"]:
            return hm["ret"], owner
        if hm.get("retrx") and owner is not None and depth < 6:
            return self.typeof(hm["retrx"], owner, hm, depth + 2)
        return None, None

    def ts_resolve(self, key, t, m, name, r, argc, line, cond, args, raw):
        """Calls from TS/JS code once externals are ruled out. Returns True when linked."""
        if r[0] == "none":
            hits = self.ts_bare(t, name, argc)
            if not hits and name[:1].isupper():  # <Page/> where Page is a class component
                fq = self.resolve_type(name, t)
                hits = self.lookup(fq, "render", 0) if fq and self.types[fq]["kind"] != "module" else []
            if not hits and t.get("sfcfile") and name[:1].isupper() and name in self._auto and name not in t["extimp"]:
                hits = self.lookup(*self._auto[name], -1)
                if hits:  # app.component(..) registers it somewhere, or a plugin does
                    self.add_edge(key, hits[0][1], "call", line, "likely", cond)
                    return True
            return self.ts_link(key, hits, line, cond, raw) if hits else False
        tt, c2 = self.typeof(r, t, m)
        fq = None
        if tt and not (tt.endswith("[]") or base_type(tt) in ("Array", "ReadonlyArray", "Map", "Set", "Record", "Object", "string", "number", "boolean", "any", "unknown")):
            fq = self.resolve_type(tt, c2)
        if fq is None and r[0] == "name" and r[1] not in m["locals"] and not any(p[1].rstrip("?") == r[1] for p in m["params"]):
            fq = self.resolve_type(r[1], t)
        if fq:
            if self.types[fq]["kind"] == "module":
                hits = self.ts_member(fq, r[1] if r[0] == "field" else r, name, argc, t)
            else:
                hits = self.by_args(self.lookup(fq, name, argc), args, t, m)
            if hits:
                return self.ts_link(key, hits, line, cond, raw)
            if tt is None or fq:
                # an injected interface or abstract class: the implementations this service has
                return False
        if tt is None and name not in JS_COMMON and len(name) > 3 and not (r[0] == "name" and r[1] in t["extimp"]) \
                and not (r[0] == "field" and r[1] == ["this"]):
            root, first = self.rx_root(r)
            if root and root[0] == "name" and (root[1] in t["extimp"] or root[1] in ("console", "Math", "JSON", "Object", "Array", "Promise", "process", "Date", "Number", "String", "res", "req", "reply", "ctx", "next", "window", "document")):
                return False
            c = [k for k in self.ts_names.get(name, []) if k != key]
            if 1 <= len(c) <= 2:
                for k in c:
                    self.add_edge(key, k, "call", line, "likely" if len(c) == 1 else "ambiguous", cond)
                return True
        return False

    def ts_link(self, key, hits, line, cond, raw):
        ok = self.link(key, hits, line, "exact", cond)
        if ok and raw:
            self._ts_sites.append((key, hits[0][1], raw, line, cond, self._opts))
        return ok

    @staticmethod
    def param_ref(pn, url):
        """'{url}' -> (index of the parameter it is, and the key when it comes from a destructured object)."""
        if not url or not re.fullmatch(r"\{[\w$]+\}", url):
            return None
        x = url[1:-1]
        if x in pn:
            return (pn.index(x),)
        for i, p in enumerate(pn):
            if re.search(r"[{,]\s*" + re.escape(x) + r"\s*[,}=]", p):
                return (i, x)
        return None

    @staticmethod
    def wrap_url(w, raw, opts):
        if len(w) > 2:
            return opts.get(w[2]) or "?"
        return raw[w[0]] if w[0] < len(raw) else "?"

    def ts_refs(self):
        """A function handed to another (a callback, a handler in an options object) breaks like a call when it changes."""
        for key, n in list(self.nodes.items()):
            m, t = n["m"], n["t"]
            if m is None or t.get("lang") != "ts" or not m.get("refs"):
                continue
            own = {p[1].rstrip("?").lstrip(".") for p in m["params"]}
            for nm, line in m["refs"]:
                if nm in own or nm in t["valimp"] or nm in t["extimp"]:
                    continue
                for _, k in self.ts_bare(t, nm, -1)[:1]:
                    if k != key and k in self.nodes and (key, k, "call") not in self.edges and self.nodes[k]["kind"] != "test":
                        self.add_edge(key, k, "call", line, "likely", 1)

    def ts_wrappers(self):
        """Calls into a function that fetches the URL it was given: the caller is what calls that URL."""
        changed = True
        rounds = 0
        while changed and rounds < 4:
            changed = False
            rounds += 1
            for key, hk, raw, line, cond, opts in self._ts_sites:
                w = self.http_wrap.get(hk)
                if not w or key in self.http_wrap:
                    continue
                url = self.wrap_url(w, raw, opts)
                n = self.nodes.get(key)
                if n is None or n["m"] is None or n["kind"] == "test":
                    continue
                pn = [p[1].rstrip("?") for p in n["m"]["params"]]
                pr = self.param_ref(pn, url)
                if pr:
                    self.http_wrap[key] = (pr[0], w[1]) + pr[1:]
                    changed = True
        used = set()
        for key, hk, raw, line, cond, opts in self._ts_sites:
            w = self.http_wrap.get(hk)
            if not w or key in self.http_wrap:
                continue
            verb = w[1]
            verb = (opts.get("method") or verb).upper() if not str(opts.get("method", "")).startswith("{") else verb
            n = self.nodes.get(key)
            if n is None or n["kind"] == "test":
                continue
            url = self.ts_render(self.wrap_url(w, raw, opts), n["t"])
            k = self.ext_node(f"http:{verb}:{url}", "http", f"HTTP {verb} {url}")
            self.add_edge(key, k, "http", line, "exact", cond, via=hk)
            used.add(hk)
        # a wrapper's own call to '{input}' says nothing: its callers now carry the real URLs
        for (src, dst, kind) in [e for e in self.edges if e[0] in used and e[2] == "http"]:
            if re.fullmatch(r"http:[A-Z]+:\{[^{}]*\}", dst):
                del self.edges[(src, dst, kind)]
                if not any(e[1] == dst for e in self.edges):
                    self.nodes.pop(dst, None)
