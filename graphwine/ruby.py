"""Ruby extractor: classes and modules, Rails macros, the routes file, RSpec and Minitest.

Expressions: ["const","A.B"] ["self"] ["super"] ["none"] ["var",x] ["ivar","@x"] ["call",receiver,name,[args],opts] ["blk",receiver,name,i] ["elem",r] ["arr",x] ["or",a,b]
             ["str"] ["other"]
"""
import re

from .grammar import Lazy
from .java import _t
from .kotlin import blank

_PARSER = Lazy("tree_sitter_ruby")
MAX_CHAIN = 90
VERBS = {"get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE", "head": "HEAD", "options": "OPTIONS"}
ASSOC = {"has_many": 1, "has_and_belongs_to_many": 1, "has_one": 0, "belongs_to": 0, "embeds_many": 1, "embeds_one": 0, "embedded_in": 0}
HOOK = re.compile(r"^(before|after|around)_(validation|save|create|update|destroy|commit|create_commit|update_commit|destroy_commit|save_commit|rollback|initialize|find|touch)$")
FILTER = re.compile(r"^(prepend_|append_|skip_)?(before|after|around)_(action|filter)$")
GROUPS = {"describe", "context", "feature", "shared_examples", "shared_examples_for", "shared_context", "xdescribe", "fdescribe"}
CASES = {"it", "specify", "scenario", "example", "test", "should", "fit", "xit", "its"}
COND = {"if", "unless", "elsif", "while", "until", "if_modifier", "unless_modifier", "while_modifier", "until_modifier", "conditional", "case", "case_match"}
SKIP = {"comment", "simple_symbol", "string_content", "integer", "float", "nil", "true", "false", "heredoc_beginning", "hash_key_symbol", "superclass", "exceptions", "exception_variable"}


def is_source(p):
    return p.endswith((".rb", ".rake")) or re.search(r"(^|[/\\])Rakefile$", p) is not None


def is_test_path(p):
    p = p.replace("\\", "/")
    return re.search(r"(^|/)(spec|test|features)/", p) is not None or p.endswith(("_spec.rb", "_test.rb"))


def camel(s):
    return ".".join("".join(w[:1].upper() + w[1:] for w in p.split("_")) for p in s.strip("/").split("/"))


def singular(w):
    for a, b in ((r"(status|alias)es$", r"\1"), (r"ies$", "y"), (r"(ss|sh|ch|x|z)es$", r"\1"), (r"people$", "person"), (r"children$", "child"), (r"(news|series|status|media|ss|us)$", r"\1"), (r"s$", "")):
        if re.search(a, w):
            return re.sub(a, b, w)
    return w


def sym(n):
    """The text of a symbol or a plain string."""
    if n is None:
        return None
    if n.type in ("simple_symbol", "hash_key_symbol"):
        return _t(n).strip(":\"'")
    if n.type == "string":
        return "".join(_t(c) if c.type != "interpolation" else "{" + re.sub(r"^#\{|\}$|\(.*", "", _t(c)) + "}" for c in n.named_children)
    if n.type == "delimited_symbol":
        return "".join(_t(c) for c in n.named_children)
    return None


def syms(n):
    if n is None:
        return []
    if n.type in ("array", "symbol_array", "string_array"):
        return [x for c in n.named_children for x in ([_t(c)] if c.type in ("bare_symbol", "bare_string") else [sym(c)]) if x]
    return [sym(n)] if sym(n) else []


def const(n):
    return re.sub(r"\s", "", _t(n)).replace("::", ".")


def args_of(n):
    """(positional nodes, {key: value node}, block argument)"""
    a = n.child_by_field_name("arguments")
    pos, kw, blk = [], {}, None
    for c in a.named_children if a is not None else ():
        if c.type == "pair":
            k = c.child_by_field_name("key")
            kw[sym(k) or _t(k)] = c.child_by_field_name("value")
        elif c.type == "block_argument":
            blk = c.named_children[0] if c.named_children else None
        elif c.type == "hash" and c == a.named_children[-1]:
            for p in c.named_children:
                if p.type == "pair":
                    k = p.child_by_field_name("key")
                    kw[sym(k) or _t(k)] = p.child_by_field_name("value")
            pos.append(c)
        elif c.type != "comment":
            pos.append(c)
    return pos, kw, blk


def body_of(b):
    return b.child_by_field_name("body") if b is not None else None


SQL_CALLS = {"execute", "exec_query", "exec_update", "exec_insert", "exec_delete", "select_all", "select_value", "select_values", "select_one", "select_rows", "update", "insert", "delete", "query"}


def heredoc(n):
    """The text of <<~SQL ... SQL, which the grammar keeps after the statement that opens it."""
    b = n
    while b.type == "call" and b.child_by_field_name("receiver") is not None:
        b = b.child_by_field_name("receiver")
    if b.type != "heredoc_beginning":
        return None
    top = b
    while top.parent is not None:
        for c in top.parent.named_children:
            if c.type == "heredoc_body" and c.start_byte >= b.end_byte:
                return "".join(_t(x) if x.type == "heredoc_content" else "?" for x in c.named_children if x.type != "heredoc_end")
        top = top.parent
    return None


class _Body:
    def __init__(self, ext, params=()):
        self.x, self.locals, self.calls, self.facc, self.ivars, self.throws = ext, {}, [], [], {}, []
        self.params = set(params)
        self.strs = {}  # local -> the text it holds, for SQL kept in a variable

    def rx(self, n, d=0):
        if n is None or d > MAX_CHAIN:
            return ["other"]
        ty = n.type
        if ty in ("constant", "scope_resolution"):
            return ["const", const(n)]
        if ty == "self":
            return ["self"]
        if ty == "instance_variable":
            return ["ivar", _t(n)]
        if ty == "identifier":
            x = _t(n)
            return ["var", x] if x in self.locals or x in self.params else ["call", ["none"], x, [], {}]
        if ty == "call":
            mn = n.child_by_field_name("method")
            nm = _t(mn) if mn is not None else "call"
            r = n.child_by_field_name("receiver")
            pos, kw, blk = args_of(n)
            o = {}
            if pos and sym(pos[0]):
                o["s"] = sym(pos[0])
            if blk is not None and sym(blk):
                o["amp"] = sym(blk)
            b = n.child_by_field_name("block")
            if b is not None and nm in ("map", "flat_map", "then", "yield_self", "collect", "filter_map", "with", "synchronize", "transaction", "tap", "fetch"):
                o["ret"] = self.last(body_of(b), d + 1)
            return ["call", self.rx(r, d + 1) if r is not None else ["none"], nm, [self.rx(a, d + 1) for a in pos[:2]], o]
        if ty == "super":
            return ["call", ["super"], "super", [], {}]
        if ty in ("parenthesized_statements", "begin", "then", "body_statement", "block_body"):
            return self.last(n, d + 1)
        if ty in ("binary",):
            op = _t(n.child_by_field_name("operator"))
            if op in ("||", "or"):
                return ["or", self.rx(n.child_by_field_name("left"), d + 1), self.rx(n.child_by_field_name("right"), d + 1)]
            return self.rx(n.child_by_field_name("right"), d + 1) if op in ("&&", "and") else ["other"]
        if ty in ("assignment", "operator_assignment"):
            return self.rx(n.child_by_field_name("right"), d + 1)
        if ty in ("conditional", "if", "unless"):
            a, b = self.rx(n.child_by_field_name("consequence"), d + 1), self.rx(n.child_by_field_name("alternative"), d + 1)
            return a if b == ["other"] else b if a == ["other"] else ["or", a, b]
        if ty == "else":
            return self.last(n, d + 1)
        if ty in ("if_modifier", "unless_modifier", "rescue_modifier"):
            return self.rx(n.child_by_field_name("body"), d + 1)
        if ty == "return":
            return self.rx(n.named_children[0].named_children[0], d + 1) if n.named_children and n.named_children[0].named_children else ["other"]
        if ty == "element_reference":
            return ["elem", self.rx(n.child_by_field_name("object"), d + 1)]
        if ty == "array":
            return ["arr", self.rx(n.named_children[0], d + 1)] if n.named_children else ["other"]
        if ty in ("string", "heredoc_beginning", "simple_symbol"):
            return ["str"]
        return ["other"]

    def last(self, b, d=0):
        ks = [c for c in b.named_children if c.type not in ("comment", "rescue", "ensure", "else", "heredoc_body")] if b is not None else []
        return self.rx(ks[-1], d + 1) if ks else ["other"]

    def bind(self, x, s):
        old = self.locals.get(x)
        self.locals[x] = s if old is None or old == ["other"] or old == s else old if s == ["other"] or len(repr(old)) > 600 else ["or", old, s]

    def block(self, b, recv, nm, stack, cond):
        ps = b.child_by_field_name("parameters")
        for i, p in enumerate(ps.named_children if ps is not None else ()):
            q = p.child_by_field_name("name") if p.type != "identifier" else p
            if p.type == "destructured_parameter":
                for c in p.named_children:
                    self.bind(_t(c), ["other"])
            elif q is not None:
                self.bind(_t(q), ["blk", recv, nm, i])
        if ps is None:
            for x in ("it", "_1"):
                if re.search(rb"\b" + x.encode() + rb"\b", b.text):
                    self.bind(x, ["blk", recv, nm, 0])
        if body_of(b) is not None:
            stack.append((body_of(b), cond))

    def walk(self, body, cond0=0):
        stack = [(body, cond0)]
        while stack:
            n, cond = stack.pop()
            ty, ln = n.type, n.start_point[0] + 1
            if ty in SKIP:
                continue
            if ty in ("method", "singleton_method", "class", "module"):
                self.x.item(n)
                continue
            if ty == "identifier":
                x = _t(n)
                if x not in self.locals and x not in self.params:
                    self.calls.append([x, ["none"], 0, ln, cond, None, [], None, {"bare": 1}])
                continue
            if ty in ("constant", "scope_resolution"):
                self.x.refs.add(const(n))
                continue
            if ty == "instance_variable":
                self.facc.append([["self"], _t(n)[1:], ln, "r"])
                continue
            if ty == "super":
                self.calls.append(["super", ["super"], 0, ln, cond, None, [], None, {}])
                continue
            if ty in ("lambda", "block", "do_block"):
                self.block(n if ty != "lambda" else n.child_by_field_name("body") or n, ["other"], "", stack, cond)
                ps = n.child_by_field_name("parameters")
                for p in ps.named_children if ps is not None else ():
                    q = p if p.type == "identifier" else p.child_by_field_name("name")
                    if q is not None:
                        self.bind(_t(q), ["other"])
                continue
            if ty == "call":
                self.call(n, stack, cond, ln)
                continue
            if ty in ("assignment", "operator_assignment"):
                l, r = n.child_by_field_name("left"), n.child_by_field_name("right")
                if l.type == "identifier":
                    self.bind(_t(l), self.rx(r))
                    x = heredoc(r) if r is not None and r.type == "heredoc_beginning" or r is not None and r.type == "call" and _t(r).startswith("<<") else sym(r)
                    if x and re.match(r"\s*(select|insert|update|delete|with)\b", x, re.I):
                        self.strs[_t(l)] = x
                elif l.type == "instance_variable":
                    s = self.rx(r)
                    if s != ["other"]:
                        old = self.ivars.get(_t(l))
                        self.ivars[_t(l)] = s if old is None or old == s else ["or", old, s] if len(repr(old)) < 400 else old
                    self.facc.append([["self"], _t(l)[1:], ln, "w"])
                elif l.type == "call":
                    q = l.child_by_field_name("receiver")
                    nm = _t(l.child_by_field_name("method"))
                    rs = self.rx(q)
                    self.calls.append([nm + "=", rs, 1, ln, cond, None, [self.rx(r)], None, {"set": 1}])
                    self.facc.append([rs, nm, ln, "w"])
                    if q is not None and q.type != "self":
                        stack.append((q, cond))
                elif l.type == "left_assignment_list":
                    rs = r.named_children if r is not None and r.type in ("array", "right_assignment_list") else ()
                    for i, c in enumerate(l.named_children):
                        s = self.rx(rs[i]) if i < len(rs) else ["other"]
                        if c.type == "identifier":
                            self.bind(_t(c), s)
                        elif c.type == "instance_variable" and s != ["other"]:
                            self.ivars.setdefault(_t(c), s)
                elif l.type == "element_reference":
                    stack.append((l, cond))
                if r is not None:
                    stack.append((r, 1 if ty == "operator_assignment" and _t(n.child_by_field_name("operator")) in ("||=", "&&=") else cond))
                continue
            if ty == "for":
                p = n.child_by_field_name("pattern")
                v = n.child_by_field_name("value")
                if p is not None and p.type == "identifier":
                    self.bind(_t(p), ["elem", self.rx(v.named_children[0] if v is not None and v.type == "in" and v.named_children else v)])
                stack += [(x, cond) for x in (n.child_by_field_name("body"), v) if x is not None]
                continue
            if ty == "rescue":
                v = n.child_by_field_name("variable")
                if v is not None and v.named_children:
                    self.bind(_t(v.named_children[0]), ["other"])
            c0 = n.child_by_field_name("condition") or n.child_by_field_name("value") if ty in COND else None
            for c in reversed(n.named_children):
                g = cond
                if c0 is not None and c != c0 or ty in ("rescue", "when", "in_clause") or \
                        ty == "binary" and _t(n.child_by_field_name("operator")) in ("&&", "||", "and", "or") and c == n.child_by_field_name("right"):
                    g = 1
                if ty == "pair" and c == n.child_by_field_name("key") and c.type in ("hash_key_symbol", "simple_symbol"):
                    continue
                stack.append((c, g))

    def call(self, n, stack, cond, ln):
        mn, r = n.child_by_field_name("method"), n.child_by_field_name("receiver")
        nm = _t(mn) if mn is not None else "call"
        at = mn.start_point[0] + 1 if mn is not None else ln
        pos, kw, blk = args_of(n)
        rs = self.rx(r) if r is not None else ["none"]
        s = sym(pos[0]) if pos else None
        if s is None and pos and nm in SQL_CALLS:
            s = self.strs.get(_t(pos[0])) if pos[0].type == "identifier" else heredoc(pos[0])
        o = {}
        if len(pos) > 1 and sym(pos[1]) is not None:
            o["a1"] = sym(pos[1])
        if pos and pos[0].type in ("identifier", "call") and re.match(r"\w+_(path|url)\b", _t(pos[0])):
            o["path"] = re.match(r"\w+", _t(pos[0])).group(0)
        if mn is not None and mn.type == "super":
            nm, rs = "super", ["super"]
        if nm in ("send", "public_send", "__send__", "try", "try!", "method") and s and pos[0].type == "simple_symbol":
            self.calls.append([s, rs, -1, at, cond, None, [], None, {}])
        elif nm == "raise" and pos and pos[0].type in ("constant", "scope_resolution"):
            self.throws.append(const(pos[0]).split(".")[-1])
        if nm == "raise" and pos and pos[0].type in ("constant", "scope_resolution"):
            self.calls.append(["new", ["const", const(pos[0])], -1, at, cond, None, [], None, {}])
        elif nm not in ("lambda", "proc", "loop", "require", "require_relative", "puts", "private", "attr_reader"):
            self.calls.append([nm, rs, len(pos), at, cond, ["str", s] if s is not None else None, [self.rx(a) for a in pos[:3]], s, o])
        b = n.child_by_field_name("block")
        if b is not None:
            self.block(b, rs, nm, stack, cond)
        if blk is not None:
            x = sym(blk)
            if x:   # items.map(&:price)
                self.calls.append([x, ["blk", rs, nm, 0], 0, at, cond, None, [], None, {}])
            else:
                stack.append((blk, cond))
        a = n.child_by_field_name("arguments")
        if a is not None:
            stack += [(c, cond) for c in reversed(a.named_children) if c != blk and c.type != "block_argument"]
        if r is not None:
            stack.append((r, cond))


class Ext:
    def __init__(self, path):
        self.path, self.refs = path, set()
        stem = re.split(r"[/\\]", path)[-1]
        self.out = {"path": path, "kt": True, "rb": True, "package": "", "imports": [], "static_imports": [], "types": [], "routes": []}
        self.file = self.type(re.sub(r"\.(rb|rake)$", "", stem).replace(".", "_"), "file", 1, 1)
        self.cur, self.static, self.grp, self.ngrp, self.desc = self.file, False, [], 0, None
        self.hooks, self.ns = [[[], []]], []   # [describe block, its before blocks]; rake namespaces

    def type(self, name, kind, line, end):
        t = {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {},
             "flines": {}, "fcols": {}, "fvals": {}, "kt": True, "rb": True, "ivars": {}, "assoc": {}, "hooks": [], "filters": [], "scopes": [], "deleg": {}}
        self.out["types"].append(t)
        return t

    def run(self, root):
        self.file["end"] = root.end_point[0] + 1
        self.body(root)
        self.out["refs"] = sorted(self.refs)
        if not self.file["methods"] and not self.file["fields"]:
            self.out["types"].remove(self.file)
        return self.out

    # ---------- items ----------
    def body(self, b):
        """Statements of a file, class or module body."""
        rest = []
        for c in b.named_children if b is not None else ():
            if not self.item(c):
                rest.append(c)
        if self.cur is self.file and rest and re.search(r"(^|[/\\])(bin|exe|script|scripts)[/\\][^/\\]+$", self.path):
            m = blank("main", b)
            bd = _Body(self)
            for c in rest:
                bd.walk(c)
            self.fill(m, bd)
            m["mods"] = ["static", "script"]
            self.file["methods"].append(m)

    def item(self, c):
        ty = c.type
        if ty in ("class", "module"):
            nm = const(c.child_by_field_name("name")).lstrip(".")
            pre = self.cur["name"] + "." if self.cur is not self.file and not _t(c.child_by_field_name("name")).startswith("::") else ""
            keep = self.cur, self.static
            t = self.cur = self.type(pre + nm, "class" if ty == "class" else "interface", c.start_point[0] + 1, c.end_point[0] + 1)
            t["module"] = ty == "module"
            t["doc"] = self.doc(c)
            s = c.child_by_field_name("superclass")
            if s is not None and s.named_children:
                x = s.named_children[0]
                if x.type in ("constant", "scope_resolution"):
                    t["extends"] = [const(x)]
                    self.refs.add(const(x))
                elif x.type == "call":
                    self.struct(x, t)
                    t["extends"] = [const(y) for y in args_of(x)[0] if y.type in ("constant", "scope_resolution")][:1]
            self.static = False
            self.body(c.child_by_field_name("body"))
            self.cur, self.static = keep
        elif ty == "method" or ty == "singleton_method":
            self.cur["methods"].append(self.method(c, self.static or ty == "singleton_method"))
        elif ty == "singleton_class":
            keep, self.static = self.static, True
            self.body(c.child_by_field_name("body"))
            self.static = keep
        elif ty == "alias":
            self.alias(_t(c.child_by_field_name("name")).lstrip(":"), _t(c.child_by_field_name("alias")).lstrip(":"), c)
        elif ty == "assignment" and c.child_by_field_name("left").type == "constant":
            nm, r = _t(c.child_by_field_name("left")), c.child_by_field_name("right")
            if r is not None and r.type == "call" and _t(r.child_by_field_name("method")) in ("new", "define") and _t(r.child_by_field_name("receiver")) in ("Struct", "Class", "Module", "Data"):
                keep = self.cur, self.static
                t = self.type((self.cur["name"] + "." if self.cur is not self.file else "") + nm, "class", c.start_point[0] + 1, c.end_point[0] + 1)
                self.struct(r, t)
                if _t(r.child_by_field_name("receiver")) == "Class":
                    t["extends"] = [const(y) for y in args_of(r)[0]][:1]
                self.cur, self.static = t, False
                self.body(body_of(r.child_by_field_name("block")))
                self.cur, self.static = keep
            else:
                self.cur["fields"][nm], self.cur["flines"][nm] = "", c.start_point[0] + 1
                self.cur["ivars"][nm] = _Body(self).rx(r)
                if sym(r) is not None:
                    self.cur["consts"][nm] = sym(r)
                return False
        elif ty == "call":
            return self.macro(c)
        elif ty in ("if", "unless", "if_modifier", "unless_modifier", "begin", "then", "else", "parenthesized_statements"):
            for x in c.named_children:
                self.item(x)
            return False
        else:
            return ty == "comment"
        return True

    def struct(self, call, t):
        for a in args_of(call)[0]:
            if a.type == "simple_symbol":
                t["fields"][sym(a)], t["flines"][sym(a)] = "", a.start_point[0] + 1

    def alias(self, new, old, c):
        m = blank(new, c)
        m["calls"] = [[old, ["self"], -1, m["line"], 0, None, [], None, {}]]
        m["rets"] = ["call", ["self"], old, [], {}]
        self.add(m, self.static)

    def add(self, m, static=False):
        if static:
            m["mods"].append("static")
            m["sk"] = "self." + m["sk"]
        m["raw"] = m["raw"] or [[], ""]
        self.cur["methods"].append(m)

    @staticmethod
    def doc(c):
        p, out = c.prev_named_sibling, []
        while p is not None and p.type == "comment" and p.end_point[0] >= c.start_point[0] - 1 - len(out):
            out.insert(0, _t(p).lstrip("#").strip())
            p = p.prev_named_sibling
        s = " ".join(x for x in out if not x.startswith(("@", "frozen_string", "rubocop", "=")))
        return (re.match(r"(.+?[.!?])(\s|$)", s) or re.match(r"(.*)", s)).group(1)[:200] if s else ""

    def method(self, c, static):
        nm = _t(c.child_by_field_name("name"))
        m = blank("<init>" if nm == "initialize" else nm, c)
        m["doc"] = self.doc(c)
        p = c.prev_named_sibling
        if p is not None and p.type == "comment":
            y = re.search(r"@return \[([A-Z][\w:]*)", _t(p))
            if y:
                m["yret"] = y.group(1).replace("::", ".")
        ps = c.child_by_field_name("parameters")
        raws = [re.sub(r"\s+", " ", _t(x)) for x in ps.named_children] if ps is not None else []
        names = [(_t(x) if x.type == "identifier" else _t(x.child_by_field_name("name"))) for x in ps.named_children] if ps is not None else []
        m["params"] = [["", x, []] for x in names if x]
        m["raw"] = [raws, ""]
        m["sk"] = m["name"] + "(" + ",".join(x for x in names if x) + ")"
        if static:
            m["mods"].append("static")
            m["sk"] = "self." + m["sk"]
        b = _Body(self, names)
        fb = c.child_by_field_name("body")
        if fb is not None:
            b.walk(fb)
            m["rets"] = b.last(fb) if fb.type in ("body_statement", "block_body") else b.rx(fb)
        self.fill(m, b)
        if re.match(r"test_", nm) and is_test_path(self.path):
            m["annots"].append(["Test", {}])
        return m

    def fill(self, m, b):
        m["calls"], m["locals"], m["facc"], m["throws"] = b.calls, b.locals, b.facc, list(dict.fromkeys(b.throws))
        m["raw"] = m["raw"] or [[], ""]
        for k, s in b.ivars.items():
            old = self.cur["ivars"].get(k)
            self.cur["ivars"][k] = s if old is None else old if old == s or len(repr(old)) > 600 else ["or", old, s]
            self.cur["fields"].setdefault(k[1:], "")
            self.cur["flines"].setdefault(k[1:], m["line"])

    def block_method(self, name, b, c, annot=None, static=False, params=True):
        """A method out of a block: define_method, scope, let, it, a rake task, a Sinatra route."""
        m = blank(name, c)
        bd = _Body(self)
        st = []
        if b is not None:
            if b.type == "lambda":
                ps = b.child_by_field_name("parameters")
                for p in ps.named_children if ps is not None else ():
                    q = p if p.type == "identifier" else p.child_by_field_name("name")
                    if q is not None:
                        bd.params.add(_t(q))
                b = b.child_by_field_name("body")
            else:
                ps = b.child_by_field_name("parameters")
                for p in ps.named_children if ps is not None else ():
                    q = p if p.type == "identifier" else p.child_by_field_name("name")
                    if q is not None:
                        bd.params.add(_t(q))
            bb = body_of(b) if b is not None and b.type in ("block", "do_block") else b
            if bb is not None:
                bd.walk(bb)
                m["rets"] = bd.last(bb) if bb.type in ("body_statement", "block_body") else bd.rx(bb)
        self.fill(m, bd)
        m["params"] = [["", p, []] for p in sorted(bd.params)] if params else []
        if annot:
            m["annots"].append([annot, {}])
        self.add(m, static)
        return m

    # ---------- macros ----------
    def macro(self, c):
        mn = c.child_by_field_name("method")
        nm, r, b = _t(mn), c.child_by_field_name("receiver"), c.child_by_field_name("block")
        pos, kw, blk = args_of(c)
        cur, ln = self.cur, c.start_point[0] + 1
        s0 = sym(pos[0]) if pos else None
        if r is not None:
            rt = _t(r)
            if nm == "draw" and b is not None and re.search(r"routes$|Routes$", rt):
                self.out["routes"] = _Routes(self).run(body_of(b))
                return True
            if rt in ("RSpec", "::RSpec") and nm in GROUPS and b is not None:
                return self.group(c, pos, b)
            if rt in ("FactoryBot", "Fabricator", "RSpec", "Rails.application", "Sidekiq") or b is None:
                return False
            if nm in ("class_eval", "included", "prepended", "to_prepare", "instance_eval"):
                self.body(body_of(b))
                return True
            return False
        test = is_test_path(self.path)
        if test and nm in GROUPS and b is not None:
            return self.group(c, pos, b)
        if test and nm in CASES and b is not None:
            kids = [x for x in (body_of(b).named_children if body_of(b) is not None else ())]
            m = self.block_method(s0 or (re.sub(r"\s+", " ", _t(kids[0]))[:70] if kids else nm), b, c, "Test")
            m["grp"], m["sk"], m["spec"] = list(self.grp), f"{m['name'][:80]}@{ln}", nm != "test"
            for g in range(len(self.grp) + 1):
                m["calls"] += [[h, ["none"], 0, ln, 0, None, [], None, {}] for h in self.hooks_of(self.grp[:g])]
            return True
        if test and b is not None and nm in ("let", "let!", "subject", "subject!", "before", "after", "around", "setup", "teardown", "background"):
            name = s0 if nm.startswith(("let", "subject")) and s0 else "subject" if nm.startswith("subject") else f"{nm}@{ln}"
            m = self.block_method(name, b, c, "TestHelper", params=False)
            m["grp"], m["sk"] = list(self.grp), f"{name}@{ln}"
            if nm in ("before", "setup", "background", "around", "let!", "after"):
                next(h for h in self.hooks if h[0] == self.grp)[1].append(name)
            return True
        if nm in ("include", "extend", "prepend"):
            for x in pos:
                if x.type in ("constant", "scope_resolution"):
                    cur["implements"].append(const(x))
                    self.refs.add(const(x))
        elif nm in ("attr_reader", "attr_accessor", "attr_writer", "attribute", "cattr_accessor", "mattr_accessor", "class_attribute", "thread_mattr_accessor", "attributes", "store_accessor", "property",
                    "field", "option", "param"):
            for x in pos:
                if sym(x):
                    cur["fields"].setdefault(sym(x), "")
                    cur["flines"][sym(x)] = ln
        elif nm in ASSOC and s0:
            cn = sym(kw.get("class_name")) if "class_name" in kw else None
            cur["assoc"][s0] = [ASSOC[nm], (cn or camel(singular(s0) if ASSOC[nm] else s0)).replace("::", ".").lstrip("."), bool(cn)]
            cur["fields"][s0], cur["flines"][s0] = ("[" + cur["assoc"][s0][1] + "]" if ASSOC[nm] else cur["assoc"][s0][1]), ln
            if b is not None:
                self.body(body_of(b))
        elif nm in ("scope", "named_scope") and s0 and cur is not self.file:
            f = pos[1] if len(pos) > 1 else b
            f = b if f is not None and f.type != "lambda" and b is not None else f
            if f is not None and f.type == "call":
                f = f.child_by_field_name("block") or f
            self.block_method(s0, f, c, static=True)
            cur["scopes"].append(s0)
        elif HOOK.match(nm) or nm in ("validate", "after_perform", "before_perform", "around_perform", "before_enqueue", "after_enqueue", "before_deliver", "after_deliver"):
            names = [sym(x) for x in pos if sym(x)]
            for f in [x for x in pos if x.type == "lambda"] + ([b] if b is not None else []):
                names.append(f"{nm}@{ln}")
                self.block_method(f"{nm}@{ln}", f, c)
            cur["hooks"] += [[nm, x, ln] for x in names]
        elif FILTER.match(nm):
            names = [sym(x) for x in pos if sym(x)]
            for f in [x for x in pos if x.type == "lambda"] + ([b] if b is not None else []):
                names.append(f"{nm}@{ln}")
                self.block_method(f"{nm}@{ln}", f, c)
            cur["filters"] += [[nm, x, syms(kw.get("only")), syms(kw.get("except")), ln, "if" in kw or "unless" in kw] for x in names]
        elif nm == "rescue_from" and sym(kw.get("with")):
            cur["hooks"].append(["rescue_from", sym(kw["with"]), ln])
        elif nm in ("delegate", "def_delegators", "def_delegator") and pos:
            to = sym(kw.get("to")) if nm == "delegate" else (s0 or "").lstrip("@")
            pre = kw.get("prefix")
            pre = "" if pre is None or _t(pre) == "false" else (to if _t(pre) == "true" else sym(pre) or "") + "_"
            for x in (pos if nm == "delegate" else pos[1:]):
                if sym(x) and to:
                    cur["deleg"][pre + sym(x)] = [to, sym(x)]
        elif nm in ("define_method", "define_singleton_method") and s0:
            self.block_method(s0, b or (pos[1] if len(pos) > 1 else None), c, static=self.static or nm != "define_method")
        elif nm in ("alias_method", "alias_attribute") and len(pos) > 1 and s0 and sym(pos[1]):
            self.alias(s0, sym(pos[1]), c)
        elif nm in ("class_methods", "module_function", "included", "prepended", "concerning", "with_options", "private", "public", "protected", "private_class_method", "helper_method", "memoize",
                    "memo_wise", "concern", "suppress", "no_commands", "private_constant", "public_class_method"):
            for x in pos:
                if x.type in ("method", "singleton_method", "call"):
                    self.item(x)
            if nm == "module_function" and pos and s0:
                for m in cur["methods"]:
                    if m["name"] in [sym(x) for x in pos]:
                        m["mods"].append("modfn")
            if b is not None:
                keep, self.static = self.static, nm == "class_methods" or self.static
                self.body(body_of(b))
                self.static = keep
        elif nm == "task" and (pos or kw) and b is not None:
            name = s0 or next(iter(kw), "task")
            m = self.block_method(":".join(self.ns + [name]), b, c)
            m["task"] = 1
            if s0 is None or kw:
                m["calls"] += [[d.split(":")[-1], ["none"], 0, ln, 0, None, [], None, {"task": 1}] for v in kw.values() for d in syms(v)]
        elif nm == "namespace" and s0 and b is not None:
            self.ns = self.ns + [s0]
            self.body(body_of(b))
            self.ns = self.ns[:-1]
        elif nm in VERBS and s0 and s0.startswith("/") and b is not None and not test:  # Sinatra
            m = self.block_method(f"{VERBS[nm]} {s0}", b, c, params=False)
            m["sinatra"] = [VERBS[nm], s0]
        else:
            for x in pos:
                if x.type in ("method", "singleton_method"):
                    self.item(x)
            if b is None and cur is not self.file and pos:  # validates_with X, a project's own class-level macro
                cur.setdefault("macros", []).append([nm, ln, [const(x) for x in pos if x.type in ("constant", "scope_resolution")]])
            for x in pos:
                if x.type in ("constant", "scope_resolution"):
                    self.refs.add(const(x))
            return False
        return True

    def hooks_of(self, grp):
        return [h for g, hs in self.hooks if g == grp for h in hs]

    def group(self, c, pos, b):
        self.ngrp += 1
        keep = self.desc
        if pos and pos[0].type in ("constant", "scope_resolution"):
            self.desc = const(pos[0])
            self.refs.add(self.desc)
        self.grp = self.grp + [self.ngrp]
        self.hooks.append([list(self.grp), []])
        n0 = len(self.cur["methods"])
        self.body(body_of(b))
        for m in self.cur["methods"][n0:]:
            m.setdefault("desc", self.desc)
            m.setdefault("grp", list(self.grp))
        self.grp, self.desc = self.grp[:-1], keep
        return True


class _Routes:
    """config/routes.rb, read without running it: [verb, path, controller, action, line, name], or ["draw", file, path prefix, module, name prefix]."""
    ALL = (("index", "GET", ""), ("create", "POST", ""), ("new", "GET", "/new"), ("edit", "GET", "/{id}/edit"), ("show", "GET", "/{id}"), ("update", "PATCH|PUT", "/{id}"),
           ("destroy", "DELETE", "/{id}"))

    def __init__(self, ext):
        self.out, self.concerns, self.x = [], {}, ext

    def run(self, body):
        self.walk(body, {"p": "", "m": "", "n": "", "c": None, "on": "", "res": None})
        return self.out

    @staticmethod
    def path(*ps):
        s = "/".join(p.strip("/") for p in ps if p and p.strip("/"))
        s = re.sub(r"\(\.:?\w+\)|\(|\)", "", s)
        return "/" + re.sub(r"[:*](\w+)", r"{\1}", s)

    @staticmethod
    def name(*ps):
        return "_".join(re.sub(r"\W+", "_", p).strip("_") for p in ps if p and re.sub(r"\W+", "_", p).strip("_"))

    def add(self, verb, path, ctl, act, line, name, ctx):
        if ctl and act:
            self.out.append([verb, path or "/", (ctl[1:] if ctl.startswith("/") else (ctx["m"] + "/" if ctx["m"] else "") + ctl), act, line, name])

    def walk(self, body, ctx, d=0):
        for c in body.named_children if body is not None and d < 25 else ():
            if c.type in ("if", "unless", "then", "else", "if_modifier", "unless_modifier", "begin", "body_statement"):
                self.walk(c, ctx, d + 1)
            elif c.type == "call":
                self.one(c, ctx, d)

    def one(self, c, ctx, d):
        nm, b = _t(c.child_by_field_name("method")), body_of(c.child_by_field_name("block"))
        pos, kw, _ = args_of(c)
        ln, s0 = c.start_point[0] + 1, sym(pos[0]) if pos else None
        k = lambda x: sym(kw.get(x))
        has = lambda x: x in kw and kw[x] is not None and _t(kw[x]) not in ("nil", "false")
        if nm in ("namespace", "scope"):
            p = k("path") if "path" in kw else s0 if nm == "namespace" or pos else ""
            md = k("module") if "module" in kw else s0 if nm == "namespace" else ""
            as_ = k("as") if "as" in kw else s0 if nm == "namespace" else ""
            sep = (ctx["m"] + "/" if ctx["m"] else "")
            self.walk(b, dict(ctx, p=self.path(ctx["p"], p or ""), m=sep + md if md else ctx["m"], n=self.name(ctx["n"], as_ or ""), c=k("controller") or ctx["c"]), d + 1)
        elif nm in ("resources", "resource"):
            many = nm == "resources"
            for x in pos:
                s = sym(x)
                if s:
                    self.res(s, many, kw, b, ctx, ln, d)
        elif nm in ("member", "collection", "new") and ctx["res"]:
            r = ctx["res"]
            self.walk(b, dict(ctx, p=r["one"] if nm == "member" else r["all"], on=nm), d + 1)
        elif nm == "concern" and s0:
            self.concerns[s0] = b
        elif nm == "concerns":
            for x in pos:
                for s in syms(x):
                    self.walk(self.concerns.get(s), ctx, d + 1)
        elif nm == "draw" and s0:
            self.out.append(["draw", s0, ctx["p"], ctx["m"], ctx["n"], ln])
        elif nm == "root":
            to = s0 or k("to")
            if to and "#" in to:
                self.add("GET", self.path(ctx["p"]), *to.split("#"), ln, self.name(ctx["n"], "root"), ctx)
        elif nm in VERBS or nm == "match":
            verb = VERBS.get(nm) or "|".join(v.upper() for v in syms(kw.get("via"))) or "ANY"
            verb = "ANY" if verb == "ALL" else verb
            items = [(sym(x), None) for x in pos if sym(x)] or [(p, sym(v)) for p, v in kw.items() if sym(v) and "#" in sym(v) and p not in ("to",)][:1]
            r = ctx["res"]
            on = k("on") or ctx["on"]
            for p, to in items:
                to = to or k("to") or (pos[1] is not None and sym(pos[1]) if len(pos) > 1 else None)
                base = (r["one"] if on == "member" else r["all"] if on in ("collection", "new") else r["nest"]) if r else ctx["p"]
                ctl, act = (to.split("#") + [None])[:2] if to and "#" in to else (None, to)
                ctl = ctl or k("controller") or (r["ctl"] if r else ctx["c"])
                if ctl is None and "/" in p.strip("/"):  # get "photos/show"
                    ctl = "/".join(p.strip("/").split("/")[:-1])
                act = act or k("action") or p.strip("/").split("/")[-1].split("(")[0].replace("-", "_")
                nn = k("as") if "as" in kw else re.sub(r"[:*(].*", "", p)
                self.add(verb, self.path(base, p), ctl, act, ln, self.name(nn if r and on == "member" else ctx["n"], ctx["n"] + "_" + r["one_n"] if r and on == "member" else r["all_n"] if r and on else "",
                                                                          "" if r and on == "member" else nn), ctx)
        elif nm == "devise_for" or nm == "mount":
            return
        elif b is not None:
            self.walk(b, dict(ctx, c=k("controller") or (s0 if nm == "controller" else None) or ctx["c"]), d + 1)

    def res(self, s, many, kw, b, ctx, ln, d):
        k = lambda x: sym(kw.get(x))
        r0 = ctx["res"]
        base = (r0["nest"] if not ctx["on"] else ctx["p"]) if r0 else ctx["p"]
        pp = k("path") if "path" in kw else s
        prm = k("param") or "id"
        all_, name = self.path(base, pp or ""), k("as") or s.replace("/", "_")
        sg = singular(name) if many else name
        one = self.path(all_, ":" + prm) if many else all_
        ctl = k("controller") or (s if many else s if s.endswith("s") else re.sub(r"y$", "ie", s) + "s")
        only = syms(kw.get("only")) if "only" in kw else None
        off = syms(kw.get("except")) if "except" in kw else []
        c2 = dict(ctx, m=(ctx["m"] + "/" if ctx["m"] else "") + k("module")) if k("module") else ctx
        n0 = self.name(ctx["n"], r0["one_n"] if r0 else "")
        for act, verb, suf in self.ALL:
            if only is not None and act not in only or act in off or act == "index" and not many or "only" in kw and only == [] and _t(kw["only"]) in ("[]", ":none"):
                continue
            p = all_ + suf.replace("{id}", "{" + prm + "}") if many else all_ + suf.replace("/{id}", "")
            nn = {"index": self.name(n0, name if name != sg else name + "_index"), "create": "", "new": self.name("new", n0, sg), "edit": self.name("edit", n0, sg)}.get(act, self.name(n0, sg))
            self.add(verb, re.sub(r"^//", "/", p), ctl, act, ln, nn if act != "create" else self.name(n0, name if many else sg), c2)
        nest = self.path(all_, ":" + (sg + "_" + prm)) if many else all_
        me = {"one": one, "all": all_, "nest": nest, "ctl": ctl, "one_n": self.name(r0["one_n"] if r0 else "", sg), "all_n": self.name(r0["one_n"] if r0 else "", name)}
        c3 = dict(c2, res=me, on="", c=None)
        for s2 in syms(kw.get("concerns")):
            self.walk(self.concerns.get(s2), c3, d + 1)
        self.walk(b, c3, d + 1)


def extract(path, data):
    if data[:2] == b"#!" and b"ruby" not in data[:60]:
        data = b""
    e = Ext(path)
    root = _PARSER.parse(data).root_node
    if re.search(r"[/\\]config[/\\]routes[/\\].+\.rb$", path):
        e.out["routes"] = _Routes(e).run(root)
        e.out["sub"] = re.split(r"[/\\]routes[/\\]", path)[-1][:-3].replace("\\", "/")
        e.out["types"] = []
        e.out["refs"] = []
        return e.out
    return e.run(root)


def signature(shown, m):
    raws = (m["raw"] or [[]])[0]
    return ("self." if "static" in m["mods"] and "script" not in m["mods"] else "") + shown + (f"({', '.join(raws)})" if raws else "")
