"""Rust on top of the shared resolver: crates and modules, impl blocks, trait objects and bounds, axum, actix, Rocket and tonic, sqlx, reqwest."""
import os
import re
from collections import defaultdict

from . import node, rust
from .java import base_type, type_args
from .paths import relpath

# What hands back the same thing, or the thing it wraps (types are kept without their wrappers).
SAME = {"lock", "read", "write", "borrow", "borrow_mut", "clone", "cloned", "copied", "as_ref", "as_mut", "unwrap", "expect", "unwrap_or_default", "unwrap_or", "unwrap_or_else",
        "to_owned", "into_inner", "deref", "deref_mut", "context", "with_context", "map_err", "ok_or", "ok_or_else", "ok", "take", "replace", "get_mut", "as_deref", "as_deref_mut",
        "or_else", "or", "inspect", "inspect_err", "filter", "iter", "iter_mut", "into_iter", "rev", "skip", "chain", "peekable", "collect", "by_ref", "skip_while", "take_while",
        "sorted", "sorted_by", "sorted_by_key", "to_vec", "drain", "as_slice", "values", "values_mut", "into_values", "boxed", "fuse", "await", "wrap_err", "wrap_err_with", "instrument",
        "timeout", "try_lock", "blocking_lock", "load_full", "load", "upgrade", "as_mut_slice", "unique", "dedup", "step_by", "into_boxed_slice", "get_or_insert_with", "insert_entry",
        "buffered", "buffer_unordered", "try_collect", "fetch_all"}
ITEM = {"first", "last", "next", "pop", "get", "find", "min_by_key", "max_by_key", "min_by", "max_by", "min", "max", "nth", "pop_front", "pop_back", "front", "back", "remove", "swap_remove",
        "first_mut", "last_mut", "next_back", "peek", "fetch_one", "fetch_optional", "recv", "try_recv", "entry", "or_insert_with", "or_insert", "or_default", "try_next"}
COMMON = {"fmt", "eq", "cmp", "hash", "drop", "into", "from", "to_string", "len", "is_empty", "push", "insert", "extend", "contains", "as_str", "as_bytes", "map", "and_then", "poll",
          "send", "write_all", "flush", "close", "parse", "min", "abs", "join", "split", "trim", "display", "spawn", "call", "name", "id", "source", "default", "index", "start", "end"}
LISTS = {"Vec", "VecDeque", "HashSet", "BTreeSet", "IndexSet", "Iter", "BinaryHeap", "LinkedList", "SmallVec", "ArrayVec", "Receiver", "UnboundedReceiver", "Sender", "UnboundedSender", "BoxStream",
         "QueryAs"}
HTTP = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD"}
SELFISH = {"new", "default", "from", "try_from", "from_str", "parse", "try_new", "with_capacity", "builder", "from_env", "open", "connect"}


def derived_builder(r):
    """Order::builder().id(1).build(): a derived builder's setters are not in the source, and it ends in an Order."""
    while r and r[0] == "call":
        r = r[1]
    return bool(r) and r[0] == "pcall" and r[1][-1] == "builder"


class RsMixin:
    def prep_rs(self, files):
        self.rsfiles = {p: f for p, _, f in files if f.get("rs")}
        self.rs_entries = {}
        if not self.rsfiles:
            return
        self.rsmods, self.rsfns, self.rs_by_name, self.rs_ext = {}, {}, defaultdict(list), defaultdict(list)
        crates = {}
        for p, f in self.rsfiles.items():
            root, name = self.rs_crate(os.path.dirname(p), crates)
            rel = relpath(p, root)[:-3].split("/")
            base = name
            if rel[0] == "src":
                rel = rel[1:]
                if rel[:1] == ["bin"] or rel == ["main"] and os.path.exists(os.path.join(root, "src", "lib.rs")):  # a binary beside the library
                    base, rel = f"{name}.bin.{rel[1] if len(rel) > 1 else 'main'}", rel[2:]
            elif rel[0] in ("tests", "examples", "benches"):
                base, rel = f"{name}.{rel[0]}.{rel[1] if len(rel) > 1 else rel[0]}", rel[2:]
            if rel[-1:] and rel[-1] in ("mod", "main", "lib"):
                rel = rel[:-1]
            f["base"], f["package"] = base, ".".join([base] + rel)
            while f["package"] in self.rsmods:
                f["package"] += "_"
            last = os.path.basename(p)[:-3]
            f["label"] = (rel[-1] if rel else base.split(".")[-1]) if last in ("mod", "lib") or last == "main" and rel else last
            self.rsmods[f["package"]] = f
        names = {n: r for r, n in crates.values()}
        self.rscrates = set(names)
        for p, f in self.rsfiles.items():
            f["aliases"], f["stars"] = {}, []
            for s, nm, pub in f["uses"]:
                a = self.rs_abs(s, f)
                if nm == "*":
                    f["stars"].append((a, pub))
                elif nm != "_":
                    f["aliases"][nm] = a
            for nm, at in f["mods"]:
                q = self.rsfiles.get(os.path.normpath(os.path.join(os.path.dirname(p), at)))
                if q:
                    f["aliases"][nm] = q["package"]
            test = rust.is_test_path(relpath(p, self.root))
            for t in f["types"]:
                if t["kind"] == "file":
                    t["name"] = f["label"] + t["name"]
                for m in t["methods"]:
                    m["gofile"] = p
                    if t["kind"] == "file":
                        self.rsfns.setdefault((f["package"], m["name"]), (f["package"] + "." + t["name"], m))
            seen = {}
            for t in list(f["types"]):  # a struct with the name of its module, or two inline modules with one name
                while t["name"] in seen:
                    t["name"] += "_"
                seen[t["name"]] = t
            f["tsctx"] = {"kt": True, "rs": True, "rsfile": p}
            f["test"] = test
        for p, f in self.rsfiles.items():
            for t in f["types"]:
                if t["kind"] != "file":
                    self.rs_by_name[t["name"]].append((f["package"] + "." + t["name"], t, f))
        for p, f in self.rsfiles.items():  # methods live in impl blocks, in any file of the crate
            for owner, tr, ms, consts, intest, line in f["impls"]:
                o = base_type(owner)
                hit = self.rs_named(owner, f)
                t = hit[1] if hit else None
                for m in ms:
                    m["gofile"], m["rsfile"] = p, p
                if t is None:  # impl Trait for Vec<X>, impl<T: Repo> Other for T
                    t = f["types"][0] if not intest else next((x for x in f["types"] if x.get("intest") and x["kind"] == "file"), f["types"][0])
                    for m in ms:
                        if tr and self.rs_named(tr, f):
                            self.rs_ext[m["name"]].append((f, t, m, self.rs_named(tr, f)[0]))
                        m["name"] = f"{o}.{m['name']}"
                        m["sk"] = m["name"] + m["sk"][m["sk"].index("("):]
                elif tr:
                    tq = self.rs_named(tr, f)
                    t["implements"].append(tq[0] + (tr[tr.index("<"):] if "<" in tr else "") if tq else tr)
                for m in ms:
                    while any(x is not m and x["sk"] == m["sk"] for x in t["methods"]):
                        m["sk"] += "~"
                    t["methods"].append(m)
                for k, (ty, v, ln) in consts.items():
                    t["fields"][k], t["flines"][k] = ty, ln
                    if v is not None:
                        t["consts"][k] = v
        for p, f in self.rsfiles.items():
            for t in f["types"]:
                if f["test"] or t.get("intest"):
                    for m in t["methods"]:
                        if not any(a[0] == "Test" for a in m["annots"]):
                            m["annots"].append(["TestHelper", {}])
            f["types"] = [t for t in f["types"] if t["kind"] != "file" or t["methods"] or t["fields"]]

    @staticmethod
    def rs_crate(d, memo):
        """(folder of the Cargo.toml above d, crate name)"""
        up, seen = d, []
        while up not in memo:
            seen.append(up)
            c = os.path.join(up, "Cargo.toml")
            if os.path.exists(c):
                try:
                    with open(c, encoding="utf8", errors="replace") as fh:
                        m = re.search(r"^\[package\]\s*$(?:(?!^\s*\[[\w.\-\"]+\]\s*$).)*?^\s*name\s*=\s*[\"']([^\"']+)", fh.read(), re.M | re.S)
                except OSError:
                    m = None
                if m:
                    memo[up] = (up, m.group(1).replace("-", "_"))
                    break
            if os.path.dirname(up) == up:
                top = re.sub(r"[/\\\\](src|tests|examples|benches)([/\\\\].*)?$", "", d)  # no Cargo.toml above it
                memo[d] = (top, re.sub(r"\W", "_", os.path.basename(top)) or "crate")
                return memo[d]
                break
            up = os.path.dirname(up)
        for s in seen:
            memo[s] = memo[up]
        return memo[d]

    @staticmethod
    def rs_abs(s, f):
        """crate::, self:: and super:: made absolute."""
        if not s:
            return f["package"]
        if s[0] == "crate":
            return ".".join([f["base"]] + s[1:])
        if s[0] in ("self", "super"):
            pk, i = f["package"].split("."), 0
            while i < len(s) and s[i] in ("self", "super"):
                pk = pk[:-1] if s[i] == "super" else pk
                i += 1
            return ".".join(pk + s[i:])
        return ".".join(s)

    def rs_look(self, path, kind, depth=0):
        """What an absolute path names, through `pub use`: a type's fqn, a function's (container, method), or a module's file."""
        if depth > 7:
            return None
        mod, _, nm = path.rpartition(".")
        if kind == "mod" and path in self.rsmods:
            return self.rsmods[path]
        f = self.rsmods.get(mod)
        if f is None and mod:
            f = self.rs_look(mod, "mod", depth + 1)
        if not f:
            return None
        if kind == "type":
            hit = next(((f["package"] + "." + nm, t, f) for t in f["types"] if t["name"] == nm and t["kind"] != "file"), None)
        elif kind == "fn":
            hit = self.rsfns.get((f["package"], nm))
        else:
            hit = self.rsmods.get(f["package"] + "." + nm) or (f if nm in f["inl"] else None)  # mod fake { .. } is read as part of its file
        if hit:
            return hit
        al = f.get("aliases", {}).get(nm)
        if al and al != path:
            hit = self.rs_look(self.rs_first(al, f), kind, depth + 1)
            if hit:
                return hit
        for st, pub in f.get("stars", ()):
            if st != mod:
                hit = self.rs_look(self.rs_first(st, f) + "." + nm, kind, depth + 1)
                if hit:
                    return hit
        return None

    def rs_first(self, a, f):
        """`use order::X` beside `mod order;`: a path that starts at a child module."""
        h = a.split(".")[0]
        if h in self.rscrates:
            return a
        if f["package"] + "." + h in self.rsmods:
            return f["package"] + "." + a
        up = f["base"].rpartition(".")[0]  # tests/common/mod.rs, shared by the files in tests/
        return up + "." + a if f["test"] and up + "." + h in self.rsmods else a

    def rs_find(self, segs, f, kind):
        """What a path written in file f names."""
        if not segs:
            return None
        if segs[0] in ("crate", "self", "super"):
            return self.rs_look(self.rs_abs(segs, f), kind)
        rest = segs[1:]
        al = f["aliases"].get(segs[0])
        cands = [".".join([self.rs_first(al, f)] + rest)] if al else []
        cands += [".".join([f["package"]] + segs)] + [".".join([self.rs_first(s, f)] + segs) for s, _ in f["stars"]]
        if f["test"]:
            cands.append(self.rs_first(".".join(segs), f))
        if segs[0] in self.rscrates and rest:
            cands.append(".".join(segs))
        for c in cands:
            hit = self.rs_look(c, kind)
            if hit:
                return hit
        return None

    def rs_named(self, ty, f):
        s = re.sub(r"<.*", "", ty).split(".")
        return self.rs_find(s, f, "type") if s[0] else None

    def rs_ctx(self, ctx, m):
        return self.rsfiles.get((m or {}).get("rsfile") or ctx.get("rsfile"))

    # ---------- types ----------
    def rs_class(self, ty, ctx, m=None, depth=0):
        """A type's fqn, through Self, generic bounds and imports."""
        if not ty or depth > 4:
            return None
        if ty in self.types:
            return ty
        b = re.sub(r"<.*", "", ty)
        if b in self.types:
            return b
        if b == "Self":
            return ctx["fqn"] if ctx["kind"] != "file" else None
        if b.startswith("Self."):
            return None
        bd = (m or {}).get("tps", {}).get(b) or ctx.get("tps", {}).get(b)
        if bd and bd != b:
            return self.rs_class(bd, ctx, m, depth + 1)
        for f in {id(x): x for x in (self.rs_ctx(ctx, m), self.rsfiles.get(ctx.get("rsfile"))) if x}.values():
            hit = self.rs_named(b, f)
            if hit and hit[0] in self.types:
                return hit[0]
        return None

    def rs_fn(self, name, ctx, m):
        f = self.rs_ctx(ctx, m)
        hit = self.rs_find([name], f, "fn") if f else None
        return [(hit[1], self.mkey({"fqn": hit[0]}, hit[1]))] if hit else []

    def rs_path_fn(self, segs, ctx, m):
        """[(method, key)] of a::b::f, Type::f, Self::f, and the type before it."""
        f = self.rs_ctx(ctx, m)
        own = ctx["fqn"] if segs[:-1] == ["Self"] else self.rs_class(".".join(segs[:-1]), ctx, m)
        if own:
            return self.lookup(own, segs[-1], -1)[:1], own
        hit = self.rs_find(segs, f, "fn") if f else None
        return ([(hit[1], self.mkey({"fqn": hit[0]}, hit[1]))] if hit else []), None

    def rs_extension(self, name, argc, ctx, m0):
        """A project trait's method on a type from elsewhere: .on_constraint(..) of impl<T> ResultExt<T> for Result<T, E>."""
        hs = self.rs_ext.get(name, ())
        if not hs or name in SAME or name in ITEM or name in COMMON:
            return []
        src = self.rs_ctx(ctx, m0)
        ok = {}
        for _, _, _, tr in hs:  # Rust wants the trait in scope, under its own name or as _
            if tr not in ok:
                nm = tr.rpartition(".")[2]
                got = self.rs_find([nm], src, "type") if src else None
                ok[tr] = bool(got and got[0] == tr) or any(s[-1:] == [nm] and as_ == "_" for s, as_, _ in src["uses"])
        hs = [h for h in hs if ok[h[3]] and (argc < 0 or len(h[2]["params"]) == argc)]
        return [(m, self.mkey({"fqn": f["package"] + "." + t["name"]}, m)) for f, t, m, _ in hs] if len(hs) < 4 else []

    def rs_ret(self, hit, recv):
        hm, hk = hit
        o = self.types.get(hk.split("#")[0])
        r = hm["ret"]
        if not r or o is None:
            return None, None
        if r == "Self" or r.startswith("Self<"):
            return recv or (o["fqn"], None)
        b = re.sub(r"<.*", "", r)
        a = type_args(r)
        if b == "Tup":
            return re.sub(r"\bSelf\b", o["fqn"], r), o
        if o["kind"] != "file" or hm.get("rsfile"):  # resolve where it was written
            q = self.rs_class(b, o, hm)
            if q and not a:
                return q, None
        if a and a[0] == "Self" and recv:
            return f"{b}<{recv[0]}>", recv[1]
        if a:
            q = self.rs_class(a[-1], o, hm)
            if q:
                return f"{b}<{q}>", None
        return r, o

    def rs_item(self, tt, c):
        if not tt:
            return None, None
        b, a = base_type(tt), type_args(tt)
        return (a[-1], c) if a and (b in LISTS or b.endswith("Map")) else (tt, c) if not a else (None, None)

    def rs_typeof(self, r, ctx, m, depth):
        if depth > 16 or not r:
            return None, None
        k, go = r[0], lambda x: self.rs_typeof(x, ctx, m, depth + 1)
        if k == "this":
            return ctx["fqn"], None
        if k == "cast":
            q = self.rs_class(r[1], ctx, m)
            return (q, None) if q and "<" not in r[1] else (r[1] or None, ctx)
        if k == "var":
            x = r[1]
            loc = m["locals"].get(x)
            if loc is not None:
                if not isinstance(loc, list):
                    return go(["cast", loc]) if loc else (None, None)
                got = self.rs_typeof(loc, ctx, dict(m, locals={a: b for a, b in m["locals"].items() if a != x}), depth + 1)
                if got[0]:
                    return got
            for p in m["params"]:
                if p[1] == x:
                    return go(["cast", p[0]]) if p[0] else (None, None)
            f = self.rs_ctx(ctx, m)
            if x.isupper() and f:
                for t in f["types"]:
                    if t["kind"] == "file" and x in t["fields"]:
                        return t["fields"][x], self.types.get(f["package"] + "." + t["name"])
                al = f["aliases"].get(x)
                mf = self.rs_look(al.rpartition(".")[0], "mod") if al else None
                for t in mf["types"] if mf else ():
                    if t["kind"] == "file" and x in t["fields"]:
                        return t["fields"][x], self.types.get(mf["package"] + "." + t["name"])
            return None, None
        if k == "pathv":
            own = self.rs_class(".".join(r[1][:-1]), ctx, m) if len(r[1]) > 1 else None
            if own and r[1][-1] in self.types[own]["fields"]:
                return (own, None) if self.types[own]["kind"] == "enum" else (self.types[own]["fields"][r[1][-1]], self.types[own])
            return None, None
        if k == "pcall":
            if len(r[1]) == 1:
                hits = self.rs_fn(r[1][0], ctx, m)
                if hits:
                    return self.rs_ret(hits[0], None)
                q = self.rs_class(r[1][0], ctx, m) if r[1][0][:1].isupper() else None
                return q, None
            hits, own = self.rs_path_fn(r[1], ctx, m)
            if hits:
                return self.rs_ret(hits[0], (own, None) if own else None)
            if own:
                return (own, None) if r[1][-1] in SELFISH or self.types[own]["kind"] == "enum" else (None, None)
            if r[1][-2][:1].isupper() and (r[1][-1] in SELFISH):
                return r[1][-2], ctx
            return None, None
        if k in ("field", "vfield"):
            if k == "vfield":
                fq = self.rs_class(".".join(r[1]), ctx, m)
                if not fq and len(r[1]) > 1:
                    e = self.rs_class(".".join(r[1][:-1]), ctx, m)
                    ty = self.types[e]["variants"].get(r[1][-1], {}).get(r[2]) if e else None
                    return (ty, self.types[e]) if ty else (None, None)
            else:
                tt, c = go(r[1])
                fq = self.rs_class(tt, c or ctx, m if c is None or c is ctx else None) if tt else None
            ty = self.types[fq]["fields"].get(r[2]) if fq else None
            if not ty:
                return None, None
            q = self.rs_class(ty, self.types[fq])
            return (q, None) if q and "<" not in ty else (ty, self.types[fq])
        if k == "variant":
            e = self.rs_class(".".join(r[1][:-1]), ctx, m) if len(r[1]) > 1 else None
            ty = self.types[e].get("variants", {}).get(r[1][-1], {}).get(str(r[2])) if e else None
            if ty:
                return ty, self.types[e]
            q = self.rs_class(".".join(r[1]), ctx, m)
            if q and str(r[2]) in self.types[q]["fields"]:
                return self.types[q]["fields"][str(r[2])], self.types[q]
            return go(r[3]) if len(r[1]) == 1 and not q else (None, None)
        if k == "comp":
            if r[1][0] == "tup":
                return go(r[1][1][r[2]]) if r[2] < len(r[1][1]) else (None, None)
            tt, c = go(r[1])
            if tt and tt.startswith("Tup<"):
                a = type_args(tt)
                q = self.rs_class(a[r[2]], c or ctx) if r[2] < len(a) and a[r[2]] != "_" else None
                return (q, None) if q and "<" not in a[r[2]] else (a[r[2]], c) if r[2] < len(a) and a[r[2]] != "_" else (None, None)
            fq = self.rs_class(tt, c or ctx) if tt else None
            ty = self.types[fq]["fields"].get(str(r[2])) if fq else None
            if ty:
                return ty, self.types[fq]
            return (type_args(tt)[-1], c) if tt and base_type(tt).endswith("Map") and r[2] == 1 and len(type_args(tt)) == 2 else (None, None)
        if k == "arr":
            tt, c = go(r[1])
            return (f"Vec<{tt}>", c) if tt else (None, None)
        if k == "or":
            a = go(r[1])
            return a if a[0] else go(r[2])
        if k == "elem":
            return self.rs_item(*go(r[1]))
        if k == "lam":
            tt, c = go(r[1])
            if not tt or r[2] in ("map_err", "unwrap_or_else", "or_else", "ok_or_else"):
                return None, None
            if base_type(tt).endswith("Map") and r[2] not in ("and_modify", "unwrap_or_else"):
                return None, None
            return self.rs_item(tt, c)
        if k == "mapped":
            a, b = go(r[1]), go(r[2])
            return (f"Vec<{b[0]}>", b[1]) if b[0] and a[0] and (base_type(a[0]) in LISTS) else b
        if k == "call":
            n = r[2]
            if len(r) > 4 and r[4] and n in ("parse", "json", "into", "downcast_ref", "get", "extract", "collect", "deserialize", "try_get"):
                return go(["cast", r[4]]) if "_" not in re.findall(r"\w+", r[4]) else go(r[1])
            tt, c = go(r[1])
            if not tt:
                return None, None
            fq = self.rs_class(tt, c or ctx, m if c is ctx else None)
            if fq:
                hits = self.lookup(fq, n, r[3])
                if hits:
                    return self.rs_ret(hits[0], (tt, c))
                ex = self.rs_extension(n, r[3], ctx, m)
                if ex:
                    got = self.rs_ret(ex[0], (tt, c))
                    return (tt, c) if not got[0] or re.fullmatch(r"[A-Z]", got[0]) or got[0].startswith("Self.") else got
                return (tt, c) if n in SAME or derived_builder(r) else (None, None)
            b = base_type(tt)
            if type_args(tt) and (b in LISTS or b.endswith("Map")):
                if n in ("values", "into_values", "values_mut"):
                    return f"Vec<{type_args(tt)[-1]}>", c
                return (tt, c) if n in SAME else self.rs_item(tt, c) if n in ITEM else (None, None)
            return (tt, c) if n in SAME else (None, None)
        return None, None

    # ---------- entries ----------
    def rs_find_entries(self):
        if not self.rsfiles:
            return
        fns = [(k, n["m"], n["t"]) for k, n in self.nodes.items() if n["m"] is not None and n["t"].get("rs") and n["kind"] == "fn"]
        into = defaultdict(list)    # function key -> [(prefix, function that mounts it, router variable)]
        for k, m, t in fns:
            for p, kind, tgt, var in m.get("rsnests", ()):
                if kind == "fn":
                    hits = self.rs_path_fn(tgt, t, m)[0] if len(tgt) > 1 else self.rs_fn(tgt[0], t, m)
                    for _, hk in hits:
                        into[hk].append((p, k, m, var))

        def pre(k, m, var, depth=0):
            if depth > 8:
                return [""]
            if var:
                ups = [(p, v2) for p, kind, tgt, v2 in m.get("rsnests", ()) if kind == "var" and tgt == var]
                if ups:
                    return [a + "/" + p.strip("/") if p.strip("/") else a for p, v2 in ups for a in pre(k, m, v2, depth + 1)]
            ups = into.get(k, ())
            return list(dict.fromkeys(a + "/" + p.strip("/") if p.strip("/") else a for p, k2, m2, v2 in ups[:6] for a in pre(k2, m2, v2, depth + 1))) or [""]
        labels = defaultdict(list)

        def clean(p):
            p = re.sub(r"/[:]([a-z_]\w*)", r"/{\1}", re.sub(r"\{\*?(\w+)(:[^{}]*(\{[^}]*\})?)?\}", r"{\1}", p))
            p = re.sub(r"<(\w+)(\.\.)?>", r"{\1}", p)
            return "/" + "/".join(x for x in p.split("?")[0].split("/") if x)
        for k, m, t in fns:
            for verb, path, h, line, var in m.get("rsroutes", ()):
                if h[0] == "fn" and len(h) == 2 and "." in h[1]:
                    hk = next((x[1] for x in self.methods.get(self.rs_file(m, t), ()) if x[0]["name"] == h[1]), None)
                else:
                    hits = self.rs_path_fn(h, t, m)[0] if len(h) > 1 else self.rs_fn(h[0], t, m)
                    hk = hits[0][1] if hits else None
                if hk in self.nodes:
                    for p in pre(k, m, var):
                        labels[hk].append((verb, clean(self.render_consts(p + "/" + path.lstrip("/"), t))))
        for k, m, t in fns:
            e = None
            at = next(((a[0], a[1]["value"]) for a in m["annots"] if a[0] in rust.VERBS and "value" in a[1]), None)
            if k in labels:
                e = ("http", self.cs_label(labels[k]))
            elif at:
                e = ("http", self.cs_label([(rust.VERBS[at[0]], clean(p + "/" + at[1].lstrip("/"))) for p in pre(k, m, "")]))
            elif m["name"] == "main" and t["kind"] == "file" and re.search(r"(^|/)(main|build|bin/[^/]+|examples/[^/]+)\.rs$|/bin/[^/]+/main\.rs$", t["file"].replace("\\", "/")):
                if t["file"].endswith("build.rs"):
                    continue
                e = ("main", "MAIN")
            elif m.get("trait") and not self.rs_class(m["trait"], t, m) and m.get("slf"):
                b = base_type(m["trait"])
                if any("Request<" in r for r in m["raw"][0]) and "Response<" in m["raw"][1]:
                    e = ("grpc", f"GRPC {b}/{''.join(w.capitalize() for w in m['name'].split('_'))}")
                elif b not in ("Drop", "Display", "Debug", "From", "Into", "Default", "Clone", "PartialEq", "Ord", "PartialOrd", "Hash", "Deref", "DerefMut", "Iterator", "FromStr", "AsRef", "Error",
                               "Serialize", "Deserialize", "TryFrom", "Add", "Sub", "Index", "Borrow", "ToString", "Encode", "Decode", "Type", "Eq", "IndexMut", "AsMut", "Read", "Write",
                               "Extend", "IntoIterator", "Visitor", "Not", "Neg", "Mul", "Div", "AddAssign", "Any"):
                    e = ("callback", f"CALLBACK {t['name']}.{m['name']} ({b})")
            elif any(a[0] in ("no_mangle", "wasm_bindgen", "tauri::command", "command", "pyfunction", "napi") for a in m["annots"]):
                e = ("callback", f"EXPORT {m['name']}")
            if e:
                self.rs_entries[k] = e

    def rs_file(self, m, t):
        f = self.rs_ctx(t, m)
        return f["package"] + "." + next((x["name"] for x in f["types"] if x["kind"] == "file"), "")

    # ---------- calls ----------
    def rs_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        test = self.nodes[key]["kind"] == "test"

        def ext(k, sub, label, kind, short=None):
            self.add_edge(key, self.ext_node(k, sub, label, short=short), kind, line, "exact", cond)
            return True
        ref = opts.get("ref")
        if test and name in ("uri", "get", "post", "put", "delete", "patch") and raw and raw.startswith("/"):
            hit = self.match_route(HTTP.get(name), raw)
            if hit:
                self.add_edge(key, hit, "call", line, "likely", cond)
                return True
        if opts.get("macro") and not raw:
            return False
        builder = name in ("new", "with_arguments") and r[0] == "path" and re.sub(r"<.*", "", str(r[1][-1])) == "QueryBuilder"
        if raw and (builder or re.match(r"(query|sql_query|execute|prepare|fetch)", name)) and re.match(r"\s*(select|insert|update|delete|with|replace)\b", raw, re.I):
            if test:
                return True
            tb, v = node.sql_op(raw)
            return ext(f"db:{tb}#{v}", "db", f"DB {tb}.{v}", "db", v)
        if r[0] == "none":
            hits = self.rs_fn(name, t, m)
            return self.link(key, hits, line, "exact" if not ref else "likely", cond) if hits else False
        if r[0] == "path":
            hits, own = self.rs_path_fn(r[1] + [name], t, m)
            if hits:
                self._tgt = hits[0][1]
                return self.link(key, hits, line, "exact" if not ref else "likely", cond)
            if own and name in self.types[own]["fields"]:
                self.facc.add((key, own, name, "r", line))
                return True
            if r[1] == ["reqwest"] and name == "get" and not test:
                u = raw or "?"
                return ext(f"http:GET:{u}", "http", f"HTTP GET {u}", "http")
            return False
        tt, c = self.rs_typeof(r, t, m, 0)
        if not tt:
            ex = self.rs_extension(name, argc, t, m)
            return self.link(key, ex, line, "likely", cond) if ex else False
        fq = self.rs_class(tt, c or t, m if c is t else None)
        if fq:
            hits = self.lookup(fq, name, argc)
            if not hits and r[0] == "var" and r[1] in m["locals"]:  # let record = Record::from(record.bytes()): the parameter, before the let
                p = next((p[0] for p in m["params"] if p[1] == r[1] and p[0]), None)
                q = self.rs_class(p, t, m) if p else None
                hits = self.lookup(q, name, argc) if q else hits
            if hits:
                return self.link(key, hits[:1], line, "exact", cond)
        ex = self.rs_extension(name, argc, t, m)
        if ex:
            return self.link(key, ex, line, "likely", cond)
        if fq:
            return False
        b = base_type(tt)
        if test:
            return False
        if b in ("Client", "ClientWithMiddleware") and name in HTTP:
            u = raw or (self.arg_text(a0, t) if a0 else "?")
            return ext(f"http:{HTTP[name]}:{u}", "http", f"HTTP {HTTP[name]} {u}", "http")
        if b in ("MultiplexedConnection", "ConnectionManager", "ConnectionLike") and name not in SAME or b == "Connection" and re.match(r"(get|set|del|expire|incr|hget|hset|publish)(_\w+)?$", name) and argc:
            return ext(f"cache:redis:{name}", "cache", f"REDIS {name}", "db", name)
        return False
