"""Ruby on top of the shared resolver: constants, reopened classes, mixins, Rails (routes, callbacks, associations, scopes, jobs, mailers), RSpec and Minitest.

Nothing is declared in Ruby, so a type here is what an expression is seen to hold: ("i", class) an instance, ("c", class) the class itself, ("l", class) a list or a relation.
The third part is False when only a name says so (`user` is probably a User); such calls are marked as likely.
"""
import os
import re
from collections import defaultdict

from . import node, ruby
from .paths import relpath

SAME = {"tap", "dup", "clone", "reload", "itself", "freeze", "presence", "lock!", "then", "with_lock", "decorate", "unscoped", "to_a", "compact", "uniq", "sort_by", "sort", "reverse", "select",
        "reject", "filter", "shuffle", "to_ary", "lazy", "sort_by!", "compact_blank", "strict_loading", "becomes", "in_groups_of", "each_slice", "take_while", "drop_while", "partition"}
QUERY = {"all", "where", "order", "includes", "joins", "left_joins", "left_outer_joins", "limit", "offset", "not", "or", "and", "merge", "preload", "eager_load", "references", "group", "having", "distinct",
         "reorder", "unscope", "rewhere", "none", "select", "readonly", "extending", "from", "lock", "in_batches", "find_each", "find_in_batches", "unscoped", "with", "page", "per", "paginate",
         "recent", "each", "each_with_index", "load", "records", "in_order_of", "excluding", "without", "joining", "find_by_sql", "reselect", "annotate", "optimizer_hints", "uniq!", "where!"}
ONE = {"find", "find_by", "find_by!", "first", "first!", "last", "last!", "take", "take!", "sole", "find_sole_by", "create", "create!", "new", "build", "find_or_create_by", "find_or_create_by!",
       "find_or_initialize_by", "first_or_initialize", "first_or_create", "first_or_create!", "create_or_find_by", "create_or_find_by!", "sample", "detect", "min_by", "max_by", "second", "third", "pop", "shift", "create_with", "instance", "find_signed", "find_signed!",
       "allocate", "friendly", "upsert"}
WRITE = {"create", "create!", "save", "save!", "update", "update!", "destroy", "destroy!", "destroy_all", "find_or_create_by", "find_or_create_by!", "create_or_find_by", "create_or_find_by!", "first_or_create", "first_or_create!", "touch",
         "update_attribute", "toggle!", "increment!", "destroy_by"}
ENDS = WRITE | {"find", "find_by", "find_by!", "first", "last", "take", "exists?", "count", "sum", "pluck", "pick", "ids", "average", "minimum", "maximum", "delete", "delete_all", "update_all", "insert",
                "insert_all", "insert_all!", "upsert", "upsert_all", "update_columns", "update_column", "find_each", "find_in_batches", "in_batches", "find_by_sql", "any?", "none?", "to_a", "sole", "each",
                "reload", "size", "empty?", "map", "each_with_index", "increment_counter", "decrement_counter", "update_counters"}
LISTY = {"to_a", "each", "size", "empty?", "map", "each_with_index", "any?", "none?", "sum", "count", "first", "last", "find", "take", "minimum", "maximum", "insert", "delete"}
ENQ = {"perform_async", "perform_later", "perform_in", "perform_at", "perform_bulk", "push_bulk", "perform_inline", "perform_now", "perform_sync", "enqueue", "enqueue_at", "enqueue_in", "perform_with_priority"}
REDIS = {"get", "set", "setex", "del", "incr", "decr", "incrby", "expire", "exists", "exists?", "hget", "hset", "hgetall", "hmset", "hdel", "zadd", "zrem", "zrange", "zrevrange", "zrangebyscore", "zscore",
         "zcard", "sadd", "srem", "smembers", "sismember", "scard", "lpush", "rpush", "lpop", "rpop", "lrange", "llen", "publish", "mget", "mset", "pipelined", "multi", "ttl", "setnx", "zremrangebyrank",
         "zincrby", "hincrby", "ltrim", "keys", "scan", "eval", "evalsha", "call", "blpop", "brpop", "persist"}
WEB = {"HTTP", "Faraday", "HTTParty", "RestClient", "Net.HTTP", "Typhoeus", "Excon", "HTTPX", "Curl"}
COMMON = {"new", "call", "to_s", "id", "name", "each", "map", "to_h", "to_json", "as_json", "inspect", "hash", "size", "length", "first", "last", "empty?", "nil?", "present?", "blank?", "any?", "include?",
          "key?", "is_a?", "respond_to?", "class", "raise", "puts", "print", "format", "join", "split", "strip", "merge", "push", "pop", "delete", "get", "set", "post", "put", "patch", "head", "update", "create",
          "save", "destroy", "find", "where", "order", "render", "redirect_to", "params", "request", "response", "session", "cookies", "flash", "respond_to", "head", "logger", "perform", "run", "start", "stop",
          "close", "open", "read", "write", "type", "value", "values", "keys", "key", "status", "body", "headers", "url", "path", "title", "text", "content", "data", "options", "config", "count", "sum", "to_i",
          "to_a", "match?", "match", "valid?", "errors", "execute", "process", "load", "fetch", "expect", "eq", "to", "not_to", "is_expected", "be", "describe", "it", "context", "allow", "receive", "with", "and_return",
          "add", "remove", "clear", "reset", "index", "show", "edit", "message", "result", "user", "code", "send", "handle", "parse", "display", "level", "tag", "link", "label", "test", "select", "filter"}


class RbMixin:
    def prep_rb(self, files):
        self.rbfiles = {p: f for p, _, f in files if f.get("rb")}
        self.rb_entries, self.rb_named, self.rb_routes = {}, {}, []
        if not self.rbfiles:
            return
        self.rbby, self.rbfns, self.rblow, self.rbuniq, self.rbwho = {}, defaultdict(list), {}, defaultdict(set), {}
        self._rbt, self._rbc, self._rblk = {}, {}, {}
        for p, f in sorted(self.rbfiles.items()):
            rel = relpath(p, self.root)
            f["test"] = ruby.is_test_path(rel)
            f["tsctx"] = {"kt": True, "rb": True, "rbfile": p}
            stem = re.sub(r"\.(rb|rake)$", "", rel)
            f["package"] = re.sub(r"[^\w.]", "_", stem.replace(".", "_").replace("/", ".")) if f["test"] else ""
            out, own = [], {}
            for t in f["types"]:
                if t["kind"] == "file" and not f["test"]:
                    t["name"] = re.sub(r"\W", "_", stem.replace("/", "_") if t["name"] + "~" in self.rbby else t["name"]) + "~"
                    self.rbby.setdefault(t["name"], None)
                for m in t["methods"]:
                    m["gofile"] = p
                home = own if f["test"] else self.rbby
                old = home.get(t["name"])
                if old is not None and t["kind"] != "file":  # reopened, here or in another file
                    self.rb_merge(old, t)
                    continue
                home[t["name"]] = t
                out.append(t)
            f["types"] = out
            for t in out:
                seen = {}
                if f["test"]:
                    setup = [m["name"] for m in t["methods"] if m["name"] == "setup"]
                    for m in t["methods"]:
                        if any(a[0] == "Test" for a in m["annots"]):
                            m["calls"] += [[h, ["none"], 0, m["line"], 0, None, [], None, {}] for h in setup]
                        elif not any(a[0] == "TestHelper" for a in m["annots"]):
                            m["annots"].append(["TestHelper", {}])
        for p, f in self.rbfiles.items():
            for t in f["types"]:
                fq = (f["package"] + "." if f["package"] else "") + t["name"]
                seen = set()
                for m in t["methods"]:
                    while m["sk"] in seen:
                        m["sk"] += "~"
                    seen.add(m["sk"])
                    if t["kind"] == "file" and m.get("grp") is None:  # a spec's let is its own business
                        self.rbfns[m["name"]].append((fq, m))
                    if not f["test"]:
                        self.rbuniq[m["name"]].add(fq)
                if t["kind"] != "file" and not f["test"]:
                    self.rblow.setdefault(re.sub(r"[._]", "", fq).lower(), fq)
        for p, f in self.rbfiles.items():
            if f["routes"] and not f.get("sub"):
                self.rb_routes += self.rb_flat(f["routes"], p, "", "", "", 0)

    @staticmethod
    def rb_merge(a, b):
        a["methods"] += b["methods"]
        for k in ("extends", "implements", "hooks", "filters", "scopes"):
            a[k] += [x for x in b[k] if x not in a[k]]
        for k in ("fields", "flines", "ivars", "assoc", "deleg", "consts"):
            for x, y in b[k].items():
                a[k].setdefault(x, y)
        a["macros"] = a.get("macros", []) + b.get("macros", [])

    def rb_flat(self, rs, p, pre, md, nm, d):
        out = []
        for r in rs:
            if r[0] == "draw":
                sub = next((x for q, x in self.rbfiles.items() if x.get("sub") == r[1]), None)
                if sub and d < 5:
                    out += self.rb_flat(sub["routes"], sub["path"], pre + r[2].rstrip("/"), "/".join(x for x in (md, r[3]) if x), "_".join(x for x in (nm, r[4]) if x), d + 1)
            else:
                out.append([r[0], (pre + r[1]).rstrip("/") or "/", "/".join(x for x in (md, r[2]) if x), r[3], r[4], "_".join(x for x in (nm, r[5]) if x), p])
        return out

    # ---------- constants ----------
    def rb_const(self, name, ctx):
        """A constant as Ruby looks it up: the classes around, their ancestors, then the top."""
        if not name:
            return None
        if name in self.types and name.startswith(ctx["pkg"] + ".") and ctx["pkg"]:
            return name
        ck = (name, ctx["fqn"])
        if ck in self._rbc:
            return self._rbc[ck]
        self._rbc[ck] = None
        n = name.lstrip(".")
        hit, nest = None, ctx["name"].split(".") if ctx["kind"] != "file" else []
        for i in range(len(nest), -1, -1) if not name.startswith(".") else (0,):
            q = ".".join(nest[:i] + [n])
            for c in ((ctx["pkg"] + "." + q,) if ctx["pkg"] else ()) + (q,):
                if c in self.types and self.types[c].get("rb") and not (c == ctx["fqn"] and i == len(nest) and nest):
                    hit = c
                    break
            if hit:
                break
        if hit is None and ctx["kind"] != "file":
            for s in self.sup.get(ctx["fqn"], ()) if hasattr(self, "sup") else ():
                if s + "." + n in self.types:
                    hit = s + "." + n
                    break
        self._rbc[ck] = hit
        return hit

    # ---------- what an expression holds ----------
    def rb_typed(self, r, t, m):
        ty = self.rb_ty(r, t, m)
        return (ty[1], None) if ty and ty[0] in "ic" else (None, None)

    def rb_look(self, fq, name, static=None):
        """Methods called name on a class: its own, its parents' and what it mixes in. static picks class or instance methods where both exist."""
        ck = (fq, name, static)
        if ck in self._rblk:
            return self._rblk[ck]
        out = []
        for c in [fq] + self.supers(fq):
            ms = self.mbn.get((c, name), ())
            if ms and static is not None:
                ms = [x for x in ms if ("static" in x[0]["mods"]) == static] or [x for x in ms if "modfn" in x[0]["mods"] or self.types[c].get("module") or static is None or name == "<init>"]
            if ms:
                out = list(ms)
                break
        self._rblk[ck] = out
        return out

    def rb_named_type(self, x):
        """user, @user, current_user -> User; orders -> a list of them."""
        x = re.sub(r"^(current|new|old|other|target|parent|existing|the|a|my|first|last)_", "", x.strip("@?!"))
        if len(x) < 3:
            return None
        for w, k in ((x, "i"), (ruby.singular(x), "l")):
            fq = self.rblow.get(w.replace("_", "").lower())
            if fq and "." not in fq and not self.types[fq].get("module"):
                return (k if w != x or k == "i" else "i"), fq, False
        return None

    def rb_ty(self, r, t, m, d=0):
        if d > 14 or not r:
            return None
        go = lambda x: self.rb_ty(x, t, m, d + 1)
        k = r[0]
        if k == "self":
            return ("c" if "static" in m["mods"] else "i", t["fqn"], True) if t["kind"] != "file" else None
        if k == "const":
            fq = self.rb_const(r[1], t)
            if fq:
                return "c", fq, True
            nm = r[1].lstrip(".")
            own = next((self.types[c] for c in [t["fqn"]] + self.supers(t["fqn"]) if nm in self.types[c].get("ivars", ())), None)
            return self.rb_ty(own["ivars"][nm], own, m, d + 1) if own else ("x", nm, True)
        if k == "var":
            s = m["locals"].get(r[1])
            got = self.rb_ty(s, t, dict(m, locals={a: b for a, b in m["locals"].items() if a != r[1]}), d + 1) if s else None
            return got or self.rb_named_type(r[1])
        if k == "ivar":
            ck = (t["fqn"], r[1])
            if ck not in self._rbt:
                self._rbt[ck] = None
                for c in [t["fqn"]] + self.supers(t["fqn"]):
                    s = self.types[c].get("ivars", {}).get(r[1])
                    if s:
                        self._rbt[ck] = self.rb_ty(s, self.types[c], {"locals": {}, "mods": [], "params": []}, d + 1)
                        break
            return self._rbt[ck] or self.rb_named_type(r[1])
        if k == "or":
            return go(r[1]) or go(r[2])
        if k == "arr":
            x = go(r[1])
            return ("l", x[1], x[2]) if x and x[0] == "i" else None
        if k == "elem":
            x = go(r[1])
            return ("i", x[1], x[2]) if x and x[0] == "l" else None
        if k == "blk":
            x = go(r[1])
            if x and x[0] == "l":
                at = 1 if r[2] in ("inject", "reduce", "each_with_object_index") else 0
                return ("i", x[1], x[2]) if r[3] == at and r[2] not in ("find_in_batches", "in_batches", "each_slice") else ("l", x[1], x[2]) if r[3] == 0 else None
            if x and x[0] in "ic" and r[2] in ("tap", "then", "yield_self", "new", "create", "create!") and r[3] == 0:
                return "i", x[1], x[2]
            if x and x[0] == "x":
                return x
            return None
        if k != "call":
            return None
        n, o = r[2], r[4]
        if r[1] == ["none"]:
            if n in ("create", "build", "build_stubbed", "create_list", "build_list", "Fabricate", "fabricate") and o.get("s") and t["test"]:
                fq = self.rblow.get(o["s"].replace("_", "").lower())
                return ("l" if n.endswith("list") else "i", fq, True) if fq else None
            if n == "described_class" and m.get("desc"):
                return go(["const", m["desc"]])
            if n == "subject" and t["test"] and not any(x[0]["name"] == "subject" for x in self.methods[t["fqn"]]) and m.get("desc"):
                x = go(["const", m["desc"]])
                return ("i", x[1], x[2]) if x else None
            hits = self.rb_self(n, t, m)
            if hits:
                return self.rb_ret(hits[0], (("c" if "static" in m["mods"] else "i"), t["fqn"], True), d) or self.rb_named_type(n)
            x = self.rb_member(("c" if "static" in m["mods"] else "i", t["fqn"], True), n, r, t, m, d) if t["kind"] != "file" else None
            return x or (self.rb_named_type(n) if n not in ("params", "session", "request", "response") else None)
        if r[1] == ["super"]:
            return None
        x = go(r[1])
        if x is None:
            if o.get("ret") and n in ("map", "flat_map", "collect", "filter_map"):
                y = go(o["ret"])
                return ("l", y[1], y[2]) if y and y[0] in "il" else None
            return go(o["ret"]) if o.get("ret") else self.rb_named_type(n) if n not in COMMON else None
        return self.rb_member(x, n, r, t, m, d)

    def rb_member(self, x, n, r, t, m, d):
        k, fq, sure = x
        o = r[4]
        if k == "x":
            return x if n in ("current", "new", "with", "client", "connection", "headers", "timeout", "auth", "cache", "follow", "start", "pool", "redis") else None
        if n in ("map", "flat_map", "collect", "filter_map") and k == "l":
            y = self.rb_ty(o["ret"], t, m, d + 1) if o.get("ret") else None
            if o.get("amp"):
                y = self.rb_member(("i", fq, sure), o["amp"], ["call", ["other"], o["amp"], [], {}], t, m, d + 1)
            return ("l", y[1], y[2]) if y and y[0] in "il" else None
        hits = self.rb_look(fq, n, True if k in "cl" else False)
        if hits and not (n == "new" and k == "c"):
            if n in {s for c in [fq] + self.supers(fq) for s in self.types[c].get("scopes", ())}:
                return "l", fq, sure
            return self.rb_ret(hits[0], x, d)
        for c in [fq] + self.supers(fq):
            tc = self.types[c]
            a = tc.get("assoc", {}).get(n) or (tc.get("assoc", {}).get(re.sub(r"^(build|create|reload)_|!$", "", n)) if k == "i" else None)
            if a:
                q = self.rb_const(a[1], tc) or self.rb_const(a[1], self.types[fq])
                return ("l" if a[0] else "i", q, sure) if q else None
            if n in tc.get("deleg", {}) and d < 12:
                to, nm = tc["deleg"][n]
                y = self.rb_member(("i", fq, sure), to, ["call", ["other"], to, [], {}], t, m, d + 1) if to not in ("class", "self") else ("c", fq, sure)
                return self.rb_member(y, nm, ["call", ["other"], nm, [], {}], t, m, d + 1) if y else None
            if k == "i" and n in tc["fields"] and "@" + n in tc["ivars"]:
                return self.rb_ty(["ivar", "@" + n], tc, {"locals": {}, "mods": [], "params": []}, d + 1)
        if n == "class":
            return "c", fq, sure
        if n == "connection" and k in "ci" and self.rb_model(fq):  # Comment.connection.exec_query(sql)
            return "x", "ActiveRecord.Base", True
        if k == "c":
            return ("i", fq, sure) if n in ONE else ("l", fq, sure) if n in QUERY else x if n in ("set", "with", "with_options") else None
        if k == "l":
            return ("i", fq, sure) if n in ONE else x if n in QUERY or n in SAME else None
        return x if n in SAME else None

    def rb_ret(self, hit, recv, d):
        m, k = hit
        o = self.types.get(k.split("#")[0])
        if o is None:
            return None
        if m["name"] == "<init>":
            return "i", recv[1], recv[2]
        if m.get("yret"):
            q = self.rb_const(m["yret"], o)
            if q:
                return "i", q, True
        if not m.get("rets"):
            return None
        if m["rets"] == ["self"]:
            return recv
        ck = (k, recv[1])
        if ck not in self._rbt:
            self._rbt[ck] = None
            t2 = self.types[recv[1]] if recv[1] in self.types and o["kind"] != "file" and o["fqn"] in self.supers(recv[1]) and self.types[recv[1]].get("rb") else o
            self._rbt[ck] = self.rb_ty(m["rets"], t2 if o.get("module") or m["rets"][:2] == ["call", ["none"]] else o, m, d + 1)
        return self._rbt[ck]

    def rb_self(self, name, t, m):
        """A bare call: this class and what it mixes in, the classes that mix this module in, a spec's let, a top-level method."""
        if t["test"]:
            here = [x for x in self.methods[t["fqn"]] if x[0]["name"] == name and x[0].get("grp") is not None]
            if here:
                g = m.get("grp") or []
                n = [x for x in here if x[0]["grp"] == g[:len(x[0]["grp"])] and x[0] is not m] or here
                return [max(n, key=lambda x: len(x[0]["grp"]))]
        if t["kind"] != "file":
            hits = self.rb_look(t["fqn"], name, "static" in m["mods"])
            if hits:
                return hits[:1]
            if t.get("module"):
                seen = {}
                for s in self.all_subs(t["fqn"]):
                    for h in self.mbn.get((s, name), ()):
                        seen[h[1]] = h
                if 0 < len(seen) <= 3:
                    return [seen[k] for k in sorted(seen)]
        fns = [(mm, fq + "#" + mm["sk"]) for fq, mm in self.rbfns.get(name, ())]
        here = [x for x in fns if x[1].startswith(t["fqn"] + "#")]
        return here[:1] or [x for x in fns if not self.types[x[1].split("#")[0]]["test"] or t["test"]][:1]

    # ---------- entries ----------
    def rb_find_entries(self):
        if not self.rbfiles:
            return
        labels = defaultdict(list)
        for verb, path, ctl, act, line, name, at in self.rb_routes:
            fq = self.rblow.get(re.sub(r"[/_\-]", "", ctl).lower() + "controller")
            hit = next((h for h in self.rb_look(fq, act, False)), None) if fq else None
            if hit and hit[1] in self.nodes:
                labels[hit[1]].append((verb, path))
                self.decl.setdefault(hit[1], []).append((at, line))
                if name:
                    self.rb_named.setdefault(name, []).append((verb, hit[1]))
        for k, n in self.nodes.items():
            m, t = n["m"], n["t"]
            if m is None or not t.get("rb") or n["kind"] != "fn":
                continue
            ext = {x.lstrip(".") for x in self.all_ext_supers(t["fqn"])}
            e = None
            if k in labels:
                e = ("http", self.cs_label(labels[k]))
            elif m.get("sinatra"):
                e = ("http", m["sinatra"][0] + " " + re.sub(r":([a-z_]+)", r"{\1}", m["sinatra"][1]))
            elif m.get("task"):
                e = ("cli", f"RAKE {m['name']}")
            elif "script" in m["mods"]:
                e = ("main", "MAIN")
            elif m["name"] == "perform" and "static" not in m["mods"] and (ext & {"Sidekiq.Worker", "Sidekiq.Job", "ApplicationJob", "ActiveJob.Base", "Resque.Job", "Que.Job"} or
                                                                          any(re.search(r"(^|\.)Application(Job|Worker)$", s) for s in self.supers(t["fqn"]))):
                e = ("queue", f"JOB {t['name']}")
            elif "ApplicationCable.Channel" in ext or any(s.endswith("ApplicationCable.Channel") for s in self.supers(t["fqn"])):
                if "static" not in m["mods"] and m["name"] in ("subscribed", "unsubscribed", "receive"):
                    e = ("event", f"CHANNEL {t['name']}.{m['name']}")
            elif any(h[0] == "rescue_from" and h[1] == m["name"] for h in t["hooks"]):
                e = ("callback", f"CALLBACK {t['name']}.{m['name']} (rescue_from)")
            if e:
                self.rb_entries[k] = e
        self.rb_wire(labels)

    def rb_wire(self, labels):
        """Edges that Rails makes: an action runs its before_action methods, a delegated method calls the real one."""
        for k in labels:
            n = self.nodes[k]
            act, skip = n["m"]["name"], set()
            ctls = {n["owner"]} | {s for s in self.all_subs(n["owner"]) if not any(x[0]["name"] == act for x in self.methods[s])}
            for own in sorted(ctls)[:1]:
                for c in [own] + self.supers(own):
                    for how, nm, only, off, line, cond in self.types[c].get("filters", ()):
                        if only and act not in only or act in off:
                            continue
                        if how.startswith("skip"):
                            skip.add(nm)
                            continue
                        for h in self.rb_look(own, nm, False)[:1] if nm not in skip else ():
                            if h[1] in self.nodes and h[1] != k:
                                self.add_edge(k, h[1], "call", n["line"], "exact", 1 if cond else 0)

    # ---------- calls ----------
    def rb_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        test = self.nodes[key]["kind"] == "test"

        def ext(k, sub, label, kind, short=None):
            if test:
                return True
            self.add_edge(key, self.ext_node(k, sub, label, short=short), kind, line, "exact", cond)
            return True
        if test and name in ruby.VERBS and r == ["none"]:
            hit = None
            v = ruby.VERBS[name]
            if raw and raw.startswith("/"):
                hit = self.match_route(v, re.sub(r"\{[^}]*\}", "1", raw))
            elif opts.get("path"):
                named = self.rb_named.get(re.sub(r"_(path|url)$", "", opts["path"]), ())
                hit = next((k for vs, k in named if v in vs.split("|") or vs == "ANY"), None)
                if hit is None and named:  # posts_path also names the create action, through its path
                    p = next((x[1] for x in self.rb_routes if x[5] == re.sub(r"_(path|url)$", "", opts["path"])), None)
                    hit = self.match_route(v, re.sub(r"\{[^}]*\}", "1", p)) if p else None
            elif raw and m.get("desc", None) or raw and t["name"].endswith("ControllerTest"):
                fq = self.rb_const(m.get("desc") or t["name"][:-4], t)
                hit = next((h[1] for h in self.rb_look(fq, raw, False)), None) if fq else None
            if hit in self.nodes:
                self.add_edge(key, hit, "call", line, "likely", cond)
                return True
        if opts.get("task"):
            hit = next(((mm, fq + "#" + mm["sk"]) for nm, xs in self.rbfns.items() if nm.split(":")[-1] == name for fq, mm in xs if mm.get("task")), None)
            return self.link(key, [hit], line, "likely", cond) if hit else True
        if r == ["super"]:
            nm = m["name"]
            for c in self.supers(t["fqn"]):
                hits = [x for x in self.mbn.get((c, nm), ()) if ("static" in x[0]["mods"]) == ("static" in m["mods"])]
                if hits:
                    return self.link(key, hits[:1], line, "exact", cond)
            return True
        if r == ["none"]:
            hits = self.rb_self(name, t, m)
            if hits:
                return hits[0][1] == key and opts.get("bare") or self.link(key, hits, line, "exact", cond)
            if t["kind"] != "file" and self.rb_guess(key, name, r, line, cond):  # a method some other mixin brings
                return True
            if opts.get("bare") and t["kind"] != "file":
                self.rb_deleg(key, t["fqn"], name, line, cond, t, m)
            if t["kind"] == "file" or opts.get("bare"):
                return True if opts.get("bare") else False
            x = ("c" if "static" in m["mods"] else "i", t["fqn"], True)
        else:
            x = self.rb_ty(r, t, m)
        if x is None:
            return self.rb_guess(key, name, r, line, cond)
        k, fq, sure = x
        if k == "x":
            top = fq.split(".")[0]
            u = raw or "?"
            if fq in WEB or top in WEB:
                v = ruby.VERBS.get(re.sub(r"_response$|_form$", "", name))
                return ext(f"http:{v}:{u}", "http", f"HTTP {v} {u}", "http") if v else False
            if top == "Redis" and name in REDIS:
                return ext(f"cache:redis:{name}", "cache", f"REDIS {name}", "db", name)
            if fq == "Rails" and r[0] == "call" and r[2] == "cache" and name in ("fetch", "read", "write", "delete", "exist?", "increment"):
                return ext(f"cache:rails:{name}", "cache", f"CACHE {name}", "db", name)
            if fq == "ActiveRecord.Base" and raw and re.match(r"\s*(select|insert|update|delete|with)\b", raw, re.I):
                tb, v = node.sql_op(raw)
                return ext(f"db:{tb}#{v}", "db", f"DB {tb}.{v}", "db", v)
            return False
        conf = "exact" if sure else "likely"
        if name in ENQ and k == "c" or name in ENQ and r[0] == "call" and r[2] == "set":
            hits = self.rb_look(fq, name, True) or self.rb_look(fq, "perform", False)
            if hits and hits[0][1] in self.nodes:
                self.add_edge(key, hits[0][1], "call" if re.search(r"now|inline|sync$", name) and name != "perform_async" else "async", line, conf, cond)
                return True
        if name == "new" and k in "cl":
            hits = self.rb_look(fq, "new", True) or self.rb_look(fq, "<init>", False)
            self._tgt = fq
            return self.link(key, hits[:1], line, conf, cond) if hits else True
        hits = self.rb_look(fq, name, k != "i") or (self.rb_look(fq, name, False) if k == "c" and self.rb_mailer(fq) else [])
        if hits and k == "l" and "static" not in hits[0][0]["mods"]:
            hits = []
        if hits:
            if name in self.types[hits[0][1].split("#")[0]].get("scopes", ()) and not test:
                self.link(key, hits[:1], line, conf, cond)
                return True
            return self.link(key, hits[:1], line, conf, cond)
        if self.rb_deleg(key, fq, name, line, cond, t, m, conf):
            return True
        if self.rb_model(fq):
            nm = self.types[fq]["name"].replace(".", "::")
            if name in WRITE:
                for h in self.rb_hooks(fq, name):
                    if h != key:
                        self.add_edge(key, h, "call", line, "likely", 1)
            if name in ENDS and (k == "c" and name not in ("to_a", "each", "map", "size") or k == "l" or k == "i" and name in WRITE | {"delete", "update_columns", "update_column", "reload"}):
                return ext(f"db:{nm}#{name}", "db", f"DB {nm}.{name}", "db", name)
        fld = name[:-1] if opts.get("set") else name
        for c in [fq] + self.supers(fq):
            if fld in self.types[c]["fields"]:
                self.facc.add((key, c, fld, "w" if opts.get("set") else "r", line))
                return True
        return False

    def rb_deleg(self, key, fq, name, line, cond, t, m, conf="exact"):
        for c in [fq] + self.supers(fq):
            d = self.types[c].get("deleg", {}).get(name)
            if d:
                y = self.rb_member(("i", fq, True), d[0], ["call", ["other"], d[0], [], {}], t, m, 1) if d[0] not in ("class", "self") else ("c", fq, True)
                hits = self.rb_look(y[1], d[1], y[0] != "i") if y and y[0] in "icl" else []
                return bool(hits) and self.link(key, hits[:1], line, conf, cond)
        return False

    def rb_guess(self, key, name, r, line, cond):
        """Nothing says what this is called on. A name only one class has, and that is not an everyday word, is worth showing as a guess."""
        own = self.rbuniq.get(name, ())
        if len(own) == 1 and name not in COMMON and len(name) > 5 and ("_" in name or name[-1] in "?!"):
            fq = next(iter(own))
            hits = self.mbn.get((fq, name), ())
            if hits and "static" not in hits[0][0]["mods"]:
                return self.link(key, hits[:1], line, "likely", cond)
        return False

    def rb_mailer(self, fq):
        """UserMailer.welcome(user) runs the instance method."""
        return any(re.search(r"(^|\.)(ApplicationMailer|ActionMailer\.Base|Mailer)$", x) for x in list(self.all_ext_supers(fq)) + self.supers(fq))

    def rb_model(self, fq):
        if (fq, "model") not in self._rbt:
            ex = self.all_ext_supers(fq)
            self._rbt[(fq, "model")] = any(x.lstrip(".") in ("ActiveRecord.Base", "ApplicationRecord", "Sequel.Model") or x.endswith("ActiveRecord.Base") for x in ex) or bool(self.types[fq].get("assoc"))
        return self._rbt[(fq, "model")]

    def rb_hooks(self, fq, name):
        """What before_save, after_create and the like run when a record is written."""
        kind = "destroy" if "destroy" in name else "create" if "create" in name else "update" if name.startswith("update") else ""
        out = []
        for c in [fq] + self.supers(fq):
            for hk, nm, _ in self.types[c].get("hooks", ()):
                w = re.sub(r"^(before|after|around)_|_commit$", "", hk)
                if name == "touch" and w not in ("touch", "commit") or name in ("update_attribute", "toggle!", "increment!") and w.startswith("validat"):
                    continue  # these skip validation, and touch the other callbacks too
                if hk == "rescue_from" or w in ("initialize", "find", "rollback") or w == "touch" and name != "touch" or re.search(r"perform|enqueue|deliver", hk):
                    continue
                if kind == "destroy" and w not in ("destroy", "commit") or kind != "destroy" and w == "destroy" or kind == "create" and w == "update" or kind == "update" and w == "create":
                    continue
                out += [h[1] for h in self.rb_look(fq, nm, False)[:1] if h[1] in self.nodes]
        return list(dict.fromkeys(out))

    def rb_file_imports(self, path, f):
        ctx = [t for t in self.types.values() if t.get("rbfile") == path and t["file"] == path]
        ctx = max(ctx, key=lambda t: len(t["name"])) if ctx else None
        for c in f.get("refs", ()) if ctx else ():
            fq = self.rb_const(c, ctx)
            if fq and self.types[fq]["file"] != path:
                yield path, self.types[fq]["file"], c.split(".")[-1]
