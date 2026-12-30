"""C# extractor. Same shapes as the Kotlin one, so both share the typing in KtMixin; CsMixin adds ASP.NET, EF Core and mediators.

Extra expressions: ["group",receiver,path] (MapGroup) ["list",rx] (Select(x => ..)) ["each",rx] (the item of a foreach)
"""
import re

from .grammar import Lazy
from .java import _doc, _t, base_type
from .kotlin import blank

_PARSER = Lazy("tree_sitter_c_sharp")
MAX_CHAIN = 120
TYPES = ("class_declaration", "record_declaration", "struct_declaration", "interface_declaration", "enum_declaration", "record_struct_declaration")
TEST_ATTRS = {"Fact", "Theory", "Test", "TestCase", "TestCaseSource", "TestMethod", "DataTestMethod", "SkippableFact", "SkippableTheory"}
MAPS = {"MapGet": "GET", "MapPost": "POST", "MapPut": "PUT", "MapDelete": "DELETE", "MapPatch": "PATCH", "MapMethods": "ANY", "Map": "ANY"}
STRINGS = ("string_literal", "verbatim_string_literal", "raw_string_literal", "interpolated_string_expression")
MODS = {"public", "private", "protected", "internal", "static", "abstract", "virtual", "override", "async", "partial", "sealed", "const"}


def is_source(p):
    return p.endswith(".cs") and not re.search(r"(\.Designer|\.g|\.g\.i|\.generated|ModelSnapshot|AssemblyInfo|GlobalSuppressions)\.cs$", p)


def is_test_path(p):
    return re.search(r"(^|/)([\w.-]*[._-])?(\w*Tests?|tests?|Specs?)/", p.replace("\\", "/")) is not None


def cstype(s):
    """'Task<ActionResult<Order?>>' -> 'Order': what an awaited, unwrapped value of this type is."""
    s = re.sub(r"\s+", " ", s or "").replace("?", "").replace("global::", "").strip()
    while True:
        m = re.match(r"(?:[\w.]+\.)?(?:Task|ValueTask|ActionResult|Nullable)<(.*)>$", s)
        if not m:
            break
        s = m.group(1).strip()
    return "" if s.startswith("(") or s in ("void", "var", "dynamic", "Task", "ValueTask") else s


def text(n):
    s = _t(n)
    if n.type == "interpolated_string_expression":
        s = re.sub(r'^[$@]+"+|"+$', "", s)
        s = re.sub(r"\{([^{}:,]*)[^{}]*\}", r"{\1}", s)
        return re.sub(r"\{nameof\((?:\w+\.)*(\w+)\)\}", r"\1", s)
    return re.sub(r'^@?"+|"+$', "", s).replace('\\"', '"')


def value(n):
    if n is None:
        return None
    if n.type in STRINGS:
        return text(n)
    if n.type == "binary_expression" and any(c.type == "+" for c in n.children):
        vs = [(k, value(k)) for k in n.named_children]
        return "".join(v if k.type in STRINGS or k.type == "binary_expression" else "{" + _t(k) + "}" for k, v in vs)
    if n.type == "invocation_expression" and _t(n).startswith("nameof("):
        return _t(n)[7:-1].split(".")[-1]
    return _t(n)


def is_str(n):
    return n.type in STRINGS or n.type == "binary_expression" and any(c.type in STRINGS for c in n.named_children)


def attributes(n):
    out = []
    for al in n.named_children:
        if al.type != "attribute_list":
            continue
        for a in al.named_children:
            if a.type != "attribute":
                continue
            name = re.sub(r"<.*", "", _t(a.child_by_field_name("name"))).split(".")[-1]
            args = {}
            for l in a.named_children:
                for x in l.named_children if l.type == "attribute_argument_list" else ():
                    if x.type != "attribute_argument" or not x.named_children:
                        continue
                    k = x.child_by_field_name("name")
                    args[_t(k) if k is not None else "value" if "value" not in args else str(len(args))] = value(x.named_children[-1])
            out.append([name[:-9] if name.endswith("Attribute") else name, args])
    return out


def words(n):
    return [w for w in (_t(c) for c in n.named_children if c.type == "modifier") if w in MODS]


def params(n):
    """([[type, name, attributes]], [raw text], type of a `this` parameter)."""
    out, raws, ext = [], [], ""
    if n is None:
        return out, raws, ext
    for c in n.named_children:
        if c.type != "parameter":
            continue
        t, nm = _t(c.child_by_field_name("type")), _t(c.child_by_field_name("name"))
        if any(_t(x) == "this" for x in c.children if x.type == "modifier"):
            ext, raws = cstype(t), raws + ["this " + t + " " + nm]
            continue
        out.append([cstype(t), nm, [a[0] for a in attributes(c)]])
        raws.append(re.sub(r"\s+", " ", t) + " " + nm)
    ty, nm = n.child_by_field_name("type"), n.child_by_field_name("name")  # params T[] xs sits in the list itself
    if ty is not None and nm is not None:
        out.append([re.sub(r"\[\]$", "", cstype(_t(ty))) + "...", _t(nm), []])
        raws.append("params " + _t(ty) + " " + _t(nm))
    return out, raws, ext


class _Body:
    def __init__(self, ext, name, scope=None):
        self.x, self.name = ext, name
        self.calls, self.locals, self.throws, self.facc, self.routes = [], dict(scope or {}), [], [], []

    @staticmethod
    def targ(n):
        l = next((c for c in n.named_children if c.type == "type_argument_list"), None) if n is not None and n.type == "generic_name" else None
        return cstype(_t(l.named_children[0])) if l is not None and l.named_children else ""

    @staticmethod
    def simple(n):
        return _t(n.named_children[0]) if n is not None and n.type == "generic_name" else _t(n)

    def lam_env(self, lam, recv, nm, targ, env):
        e2 = dict(env)
        ps = lam.child_by_field_name("parameters")
        if ps is None:
            return e2
        if ps.type == "implicit_parameter":
            e2[_t(ps)] = ["cast", targ] if targ else ["lam", recv, nm, 0]
            return e2
        i = 0
        for p in ps.named_children:
            if p.type in ("parameter", "implicit_parameter"):
                t = p.child_by_field_name("type")
                pn = _t(p.child_by_field_name("name")) or _t(p)
                e2[pn] = ["cast", cstype(_t(t))] if t is not None else ["cast", targ] if targ and not i else ["lam", recv, nm, i]
                i += 1
        return e2

    def callee(self, f, env, d=0):
        """(receiver shape, name, type argument)"""
        if f.type == "member_access_expression":
            nm, ob = f.child_by_field_name("name"), f.child_by_field_name("expression")
            if ob is None:  # the grammar leaves out this and base
                return (["super"] if _t(f).startswith("base") else ["this"]), self.simple(nm), self.targ(nm)
            return self.rx(ob, env, d + 1), self.simple(nm), self.targ(nm)
        if f.type == "member_binding_expression":
            nm = f.child_by_field_name("name")
            return env.get("?") or ["other"], self.simple(nm), self.targ(nm)
        if f.type == "conditional_access_expression":  # p?.Run() in older grammars: the call sits around the ?.
            k = f.named_children
            return self.callee(k[-1], dict(env, **{"?": self.rx(k[0], env, d + 1)}), d + 1)
        if f.type in ("identifier", "generic_name"):
            return ["none"], self.simple(f), self.targ(f)
        return ["none"], None, ""

    @staticmethod
    def args(n):
        a = n.child_by_field_name("arguments") or next((c for c in n.named_children if c.type == "argument_list"), None)
        return [c.named_children[-1] for c in a.named_children if c.type == "argument" and c.named_children] if a is not None else []

    def rx(self, n, env, d=0):
        if n is None:
            return ["none"]
        if d > MAX_CHAIN:
            return ["other"]
        ty = n.type
        if ty == "identifier":
            return env.get(_t(n)) or ["name", _t(n)]
        if ty in ("this", "this_expression"):
            return ["this"]
        if ty in ("base", "base_expression"):
            return ["super"]
        if ty in ("await_expression", "parenthesized_expression", "postfix_unary_expression", "checked_expression") and n.named_children:
            return self.rx(n.named_children[0], env, d + 1)
        if ty == "generic_name":
            return ["cast", _t(n)]
        if ty == "member_access_expression":
            r, nm, _ = self.callee(n, env, d)
            return ["field", r, nm]
        if ty == "member_binding_expression":
            return ["field", env.get("?") or ["other"], self.simple(n.child_by_field_name("name"))]
        if ty == "conditional_access_expression":
            k = n.named_children
            return self.rx(k[-1], dict(env, **{"?": self.rx(k[0], env, d + 1)}), d + 1)
        if ty == "invocation_expression":
            f = n.child_by_field_name("function")
            r, nm, targ = self.callee(f, env, d) if f is not None else (["none"], None, "")
            if not nm:
                return ["other"]
            args = self.args(n)
            if nm == "MapGroup":
                return ["group", r, value(args[0]) if args and is_str(args[0]) else ""]
            if nm in ("Select", "SelectMany", "ConvertAll") and args and args[0].type == "lambda_expression":
                b = args[0].child_by_field_name("body")
                if b is not None and b.type != "block":
                    v = self.rx(b, self.lam_env(args[0], r, nm, "", env), d + 1)
                    return v if nm == "SelectMany" else ["list", v]
            return ["call", r, nm, len(args)] + ([targ] if targ else [])
        if ty == "object_creation_expression":
            return ["new", cstype(_t(n.child_by_field_name("type")))]
        if ty == "cast_expression":
            return ["cast", cstype(_t(n.child_by_field_name("type")))]
        if ty == "as_expression":
            return ["cast", cstype(_t(n.child_by_field_name("right")))]
        if ty == "array_creation_expression":
            return ["cast", cstype(_t(n.child_by_field_name("type")))]
        if ty == "element_access_expression":
            return ["elem", self.rx(n.child_by_field_name("expression"), env, d + 1)]
        if ty == "binary_expression" and any(c.type == "??" for c in n.children):
            return ["or", self.rx(n.child_by_field_name("left"), env, d + 1), self.rx(n.child_by_field_name("right"), env, d + 1)]
        if ty == "conditional_expression":
            return ["or", self.rx(n.child_by_field_name("consequence"), env, d + 1), self.rx(n.child_by_field_name("alternative"), env, d + 1)]
        if ty == "assignment_expression":
            return self.rx(n.child_by_field_name("right"), env, d + 1)
        if ty in STRINGS:
            return ["lit", "string"]
        if ty == "integer_literal":
            return ["lit", "int"]
        if ty == "boolean_literal":
            return ["lit", "bool"]
        return ["other"]

    @staticmethod
    def first(args):
        a = args[0] if args else None
        if a is None:
            return None
        if is_str(a):
            return ["str", value(a)]
        return ["name", _t(a).split(".")[-1]] if a.type in ("identifier", "member_access_expression") else None

    def call(self, nm, r, n, args, line, cond, env, targ):
        a0 = self.first(args)
        raw = value(args[0]) if args and is_str(args[0]) else None
        o = {"imp": []}
        if targ:
            o["targ"] = targ
        if nm in ("Send", "SendAsync") and args and args[0].type == "object_creation_expression" and len(self.args(args[0])) > 1:
            q = self.args(args[0])  # new HttpRequestMessage(HttpMethod.Post, url)
            if _t(args[0].child_by_field_name("type")).endswith("HttpRequestMessage"):
                o["req"] = [_t(q[0]).split(".")[-1].upper(), value(q[1])]
        self.calls.append([nm, r, len(args), line, cond, a0, [self.rx(x, env) for x in args[:8]], raw, o])

    def walk(self, body, env=None):
        stack = [(body, 0, env or {}, None, "")]
        while stack:
            n, cond, env, up, how = stack.pop()
            ty = n.type
            ln = n.start_point[0] + 1
            if ty == "comment":
                continue
            if ty == "invocation_expression":
                f = n.child_by_field_name("function")
                r, nm, targ = self.callee(f, env) if f is not None else (["none"], None, "")
                args = self.args(n)
                if nm == "nameof" and r == ["none"]:
                    continue
                if nm:
                    if nm in MAPS and r != ["none"] and self.route(nm, r, args, env, n):
                        args = []
                    else:
                        at = f.child_by_field_name("name") if f.type != "identifier" else f
                        self.call(nm, r, n, args, (at if at is not None else n).start_point[0] + 1, cond, env, targ)
                    for x in args:
                        if x.type in ("lambda_expression", "anonymous_method_expression"):
                            b = x.child_by_field_name("body") or x.named_children[-1]
                            stack.append((b, cond, self.lam_env(x, r, nm, targ, env), x, ""))
                        elif x.type in ("identifier", "member_access_expression") and _t(x)[-1:] != ")" and self.simple(x)[:1].isupper() or \
                                x.type == "member_access_expression":
                            q = self.callee(x, env)  # items.Select(Convert): a method handed over by name, if it is one
                            self.calls.append([q[1], q[0], -1, x.start_point[0] + 1, cond, None, [], None, {"imp": [], "ref": 1}])
                            stack.append((x, cond, env, n, ""))
                        else:
                            stack.append((x, cond, env, n, ""))
                    if f.type == "conditional_access_expression":
                        stack.append((f.named_children[0], cond, env, n, ""))
                    if f.type == "member_access_expression":
                        ob = f.child_by_field_name("expression")
                        if ob is not None:
                            stack.append((ob, cond, env, n, ""))
                    continue
            elif ty in ("object_creation_expression", "implicit_object_creation_expression"):
                t = cstype(_t(n.child_by_field_name("type"))) if ty[0] == "o" else ""
                if not t and up is not None and up.type == "variable_declarator":
                    t = cstype(_t(up.parent.child_by_field_name("type")))
                t = t or how
                if t:
                    args = self.args(n)
                    self.call("<init>", ["new", t], n, args, ln, cond, env, "")
                    ini = n.child_by_field_name("initializer") or next((c for c in n.named_children if c.type == "initializer_expression"), None)
                    for a in ini.named_children if ini is not None else ():
                        if a.type == "assignment_expression" and a.child_by_field_name("left").type == "identifier":
                            self.facc.append([["new", t], _t(a.child_by_field_name("left")), a.start_point[0] + 1, "w"])
                    if up is not None and up.type in ("throw_statement", "throw_expression"):
                        self.throws.append(base_type(t))
            elif ty == "conditional_access_expression":
                k = n.named_children
                e2 = dict(env)
                e2["?"] = self.rx(k[0], env)
                if k[-1].type == "member_binding_expression":
                    self.facc.append([e2["?"], self.simple(k[-1].child_by_field_name("name")), ln, "r"])
                stack += [(k[-1], cond, e2, n, ""), (k[0], cond, env, n, "")]
                continue
            elif ty == "variable_declaration":
                t = _t(n.child_by_field_name("type"))
                for v in n.named_children:
                    if v.type == "variable_declarator":
                        nm = _t(v.child_by_field_name("name"))
                        ini = v.named_children[-1] if len(v.named_children) > 1 else None
                        self.locals[nm] = cstype(t) if t != "var" else self.rx(ini, env) if ini is not None else ""
            elif ty == "foreach_statement":
                t, l = _t(n.child_by_field_name("type")), n.child_by_field_name("left")
                if l is not None and l.type == "identifier":
                    self.locals[_t(l)] = cstype(t) if t != "var" else ["each", self.rx(n.child_by_field_name("right"), env)]
            elif ty in ("declaration_pattern", "declaration_expression", "recursive_pattern", "catch_declaration"):
                t, nm = n.child_by_field_name("type"), n.child_by_field_name("name")
                if t is not None and nm is not None and _t(t) != "var":
                    self.locals[_t(nm)] = cstype(_t(t))
            elif ty == "assignment_expression":
                l = n.child_by_field_name("left")
                if l is not None and l.type == "identifier" and (up is None or up.type != "initializer_expression"):
                    if _t(l) not in env and _t(l) not in self.locals:
                        self.facc.append([["this"], _t(l), ln, "w"])
            elif ty == "member_access_expression":
                r, nm, _ = self.callee(n, env)
                self.facc.append([r, nm, n.end_point[0] + 1, "w" if how == "target" else "r"])
            elif ty == "identifier" and up is not None and up.type not in ("variable_declarator", "parameter", "declaration_pattern", "generic_name") \
                    and how != "target" and _t(n) not in env and _t(n) not in self.locals:
                self.facc.append([["this"], _t(n), ln, "r"])
            elif ty == "local_function_statement":
                e2 = dict(env)
                for p in params(n.child_by_field_name("parameters"))[0]:
                    e2[p[1]] = ["cast", p[0]]
                b = n.child_by_field_name("body")
                if b is not None:
                    stack.append((b, cond, e2, n, ""))
                continue
            elif ty == "lambda_expression":
                b = n.child_by_field_name("body")
                if b is not None:
                    stack.append((b, cond, self.lam_env(n, ["other"], "", "", env), n, ""))
                continue
            kids = []
            c0 = n.child_by_field_name("condition") if ty in ("if_statement", "conditional_expression", "while_statement") else None
            named = [n.child_by_field_name(f) for f in ("type", "name", "returns")]
            for c in n.named_children:
                if c.type in ("modifier", "type_argument_list", "predefined_type", "implicit_type", "attribute_list") or \
                        c in named:
                    continue
                guard = c0 is not None and c != c0 or ty in ("catch_clause", "switch_section", "switch_expression_arm") or \
                    ty == "binary_expression" and c == n.child_by_field_name("right") and any(x.type in ("&&", "||", "??") for x in n.children)
                kids.append((c, 1 if guard else cond, env, n, "target" if ty == "assignment_expression" and c == n.child_by_field_name("left") else ""))
            stack.extend(reversed(kids))

    def route(self, nm, r, args, env, n):
        """app.MapGet("/x", handler): a lambda becomes a function of its own, a method is found by name."""
        path = next((value(a) for a in args[:2] if is_str(a)), None)
        h = [a for a in args if not is_str(a) and a.type in ("lambda_expression", "identifier", "member_access_expression", "anonymous_method_expression")]
        if not h or path is None and h[0].type == "lambda_expression" or nm == "Map" and path is None:
            return False
        h = h[-1]
        verb = MAPS[nm]
        if h.type != "lambda_expression":
            q = self.callee(h, env)
            self.routes.append([verb, path or "", r, ["ref", q[0], q[1]], n.start_point[0] + 1])
            return True
        self.x.nroute += 1
        name = f"{self.name}.{nm}{self.x.nroute}"
        m = blank(name, n)
        ps = h.child_by_field_name("parameters")
        if ps is not None and ps.type == "parameter_list":
            m["params"], raws, _ = params(ps)
            m["raw"] = [raws, "", ""]
        b = _Body(self.x, name, {k: v for k, v in self.locals.items() if k not in [p[1] for p in m["params"]]})
        scope = {k: v for k, v in env.items() if k not in [p[1] for p in m["params"]]}
        b.walk(h.child_by_field_name("body"), scope)
        m.update(calls=b.calls, locals=b.locals, throws=sorted(set(b.throws)), facc=b.facc, csenc=self.name, mods=["static"])
        self.x.extra.append(m)
        self.routes.append([verb, path or "", r, ["fn", name], n.start_point[0] + 1])
        return True


class Ext:
    def __init__(self, path):
        self.path, self.extra, self.nroute = path, [], 0
        self.out = {"path": path, "kt": True, "cs": True, "package": "", "imports": [], "static_imports": [], "types": [], "aliases": {},
                    "globals": [], "refs": []}

    def run(self, root):
        top = []
        self.scan(root, top)
        if top:  # Program.cs without a class
            t = self.new_type("Program", "class", 1, root.end_point[0] + 1)
            t["top"] = True
            m = blank("Main", root)
            m["params"], m["line"], m["mods"] = [["string...", "args", []]], top[0].start_point[0] + 1, ["static"]
            m["raw"], m["csmain"] = [["string[] args"], "", ""], True
            b = _Body(self, "Main")
            for c in top:
                if c.named_children and c.named_children[0].type == "local_function_statement":
                    self.method(c.named_children[0], t)
                else:
                    b.walk(c)
            self.fill(m, b)
            self.add(t, m)
            t["methods"] += self.extra
            self.extra = []
            self.out["types"].append(t)
        refs, st = set(), [root]
        while st:
            n = st.pop()
            if n.type == "identifier":
                refs.add(n.text)
            elif n.type not in ("comment", "string_literal"):
                st.extend(n.named_children)
        self.out["refs"] = sorted(x for x in (r.decode("utf8", "replace") for r in refs) if x[:1].isupper())
        return self.out

    def scan(self, n, top):
        for c in n.named_children:
            if c.type == "using_directive":
                self.using(c)
            elif c.type in ("namespace_declaration", "file_scoped_namespace_declaration"):
                self.out["package"] = self.out["package"] or _t(c.child_by_field_name("name"))
                b = c.child_by_field_name("body")
                self.scan(b if b is not None else c, top)
            elif c.type in TYPES:
                self.cls(c, "")
            elif c.type == "global_statement":
                top.append(c)
            elif c.type == "declaration_list" or c.type.startswith("preproc"):
                self.scan(c, top)

    def using(self, c):
        s = re.sub(r"\s+", " ", _t(c)).rstrip("; ")
        m = re.match(r"(global )?using (static )?(?:(\w+) = )?(.+)$", s)
        if not m:
            return
        q = m.group(4).replace("global::", "")
        if m.group(3):
            self.out["aliases"][m.group(3)] = q
        elif m.group(2):
            self.out["static_imports"].append(q + ".*")
        else:
            self.out["imports"].append(q + ".*")
            if m.group(1):
                self.out["globals"].append(q + ".*")

    @staticmethod
    def new_type(name, kind, line, end):
        return {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [], "implements": [],
                "fields": {}, "methods": [], "consts": {}, "flines": {}, "fcols": {}, "fvals": {}, "kt": True, "cs": True}

    @staticmethod
    def add(t, m):
        m["sk"] = m["name"] + "(" + ",".join(base_type(p[0]) for p in m["params"]) + ")" + ("@" + base_type(m["ext"]) if m["ext"] else "")
        while any(x["sk"] == m["sk"] for x in t["methods"]):
            m["sk"] += "~"
        t["methods"].append(m)

    @staticmethod
    def fill(m, b):
        m["calls"] += b.calls
        m["locals"].update(b.locals)
        m["throws"] = sorted(set(m["throws"]) | set(b.throws))
        m["facc"] += b.facc
        if b.routes:
            m["csroutes"] = b.routes

    def cls(self, n, outer):
        name = (outer + "." if outer else "") + _t(n.child_by_field_name("name"))
        kind = {"interface_declaration": "interface", "enum_declaration": "enum", "record_declaration": "record"}.get(n.type, "class")
        t = self.new_type(name, kind, n.start_point[0] + 1, n.end_point[0] + 1)
        t["annots"], t["mods"], t["doc"] = attributes(n), words(n), _doc(n)
        pl = next((c for c in n.named_children if c.type == "parameter_list"), None)
        if pl is not None:  # a primary constructor: its parameters are in scope in every member
            for p in params(pl)[0]:
                t["fields"][p[1]] = p[0].replace("...", "[]")
                t["flines"][p[1]] = pl.start_point[0] + 1
        bl = next((c for c in n.named_children if c.type == "base_list"), None)
        for c in bl.named_children if bl is not None and kind != "enum" else ():
            if c.type == "argument_list":
                continue
            if c.type == "primary_constructor_base_type":
                c = c.named_children[0]
            s = re.sub(r"\s+", " ", _t(c)).replace("global::", "")
            iface = re.match(r"I[A-Z]", s.split("<")[0].split(".")[-1]) is not None
            t["implements" if iface and kind != "interface" else "extends"].append(s)
        self.out["types"].append(t)
        b = n.child_by_field_name("body")
        self.members(b, t)
        t["methods"] += self.extra
        self.extra = []

    def members(self, b, t):
        for c in b.named_children if b is not None else ():
            if c.type in TYPES:
                keep, self.extra = self.extra, []
                self.cls(c, t["name"])
                self.extra = keep
            elif c.type in ("method_declaration", "operator_declaration", "local_function_statement"):
                self.method(c, t)
            elif c.type == "constructor_declaration":
                m = blank("<init>", c)
                m["params"], m["raw"], _ = params(c.child_by_field_name("parameters"))
                m["annots"], m["mods"], m["doc"] = attributes(c), words(c), _doc(c)
                b2 = _Body(self, t["name"].split(".")[-1])
                ci = next((x for x in c.named_children if x.type == "constructor_initializer"), None)
                if ci is not None:
                    a = _Body.args(ci)
                    b2.call("<init>", ["super"] if re.match(r":\s*base", _t(ci)) else ["this"], ci, a, ci.start_point[0] + 1, 0, {}, "")
                    b2.walk(ci)
                if c.child_by_field_name("body") is not None:
                    b2.walk(c.child_by_field_name("body"))
                self.fill(m, b2)
                self.add(t, m)
            elif c.type in ("field_declaration", "event_field_declaration"):
                vd = next((x for x in c.named_children if x.type == "variable_declaration"), None)
                for v in vd.named_children if vd is not None else ():
                    if v.type == "variable_declarator":
                        ini = v.named_children[-1] if len(v.named_children) > 1 else None
                        self.field(t, _t(v.child_by_field_name("name")), _t(vd.child_by_field_name("type")), v, ini, attributes(c))
            elif c.type == "property_declaration":
                v = c.child_by_field_name("value")
                nm = _t(c.child_by_field_name("name"))
                arrow = v is not None and v.type == "arrow_expression_clause"
                self.field(t, nm, _t(c.child_by_field_name("type")), c.child_by_field_name("name"), None if arrow else v, attributes(c))
                if arrow and v.named_children and is_str(v.named_children[0]):
                    t["consts"][nm] = value(v.named_children[0])
                bodies = [v] if arrow else []
                for a in c.child_by_field_name("accessors").named_children if c.child_by_field_name("accessors") is not None else ():
                    if a.child_by_field_name("body") is not None:
                        bodies.append(a.child_by_field_name("body"))
                if bodies:
                    m = blank(nm, c)
                    m["ret"], m["raw"], m["ktget"] = t["fields"][nm], [[], _t(c.child_by_field_name("type")), ""], True
                    m["annots"], m["mods"] = attributes(c), words(c)
                    b2 = _Body(self, nm)
                    for x in bodies:
                        b2.walk(x)
                    self.fill(m, b2)
                    if m["calls"]:
                        self.add(t, m)
            elif c.type == "enum_member_declaration":
                nm = _t(c.child_by_field_name("name"))
                t["fields"][nm] = t["name"]
                t["flines"][nm] = c.start_point[0] + 1
            elif c.type.startswith("preproc") or c.type == "ERROR":
                self.members(c, t)

    @staticmethod
    def field(t, name, ty, at, ini, ans):
        t["fields"][name] = cstype(ty) or ty
        t["flines"][name] = at.start_point[0] + 1
        if ini is not None and is_str(ini):
            t["consts"][name] = value(ini)
        col = next((a[1].get("value") or a[1].get("Name") for a in ans if a[0] in ("Column", "JsonPropertyName", "JsonProperty", "BsonElement")), None)
        if isinstance(col, str) and col:
            t["fcols"][name] = col

    def method(self, c, t):
        name = _t(c.child_by_field_name("name"))
        if not name:
            return
        m = blank(name, c)
        rt = c.child_by_field_name("returns") or c.child_by_field_name("type")
        m["ret"] = cstype(_t(rt))
        m["params"], raws, m["ext"] = params(c.child_by_field_name("parameters"))
        m["raw"] = [raws, re.sub(r"\s+", " ", _t(rt)), ""]
        m["annots"], m["mods"], m["doc"] = attributes(c), words(c), _doc(c)
        if any(a[0] in TEST_ATTRS for a in m["annots"]):
            m["annots"].append(["Test", {}])
        fb = c.child_by_field_name("body")
        m["abstract"] = fb is None
        if fb is not None:
            b = _Body(self, name)
            b.walk(fb)
            self.fill(m, b)
        self.add(t, m)


def extract(path, data):
    return Ext(path).run(_PARSER.parse(data[3:] if data[:3] == b"\xef\xbb\xbf" else data).root_node)


def signature(shown, m):
    if m["name"] == "<init>":
        raws, ret = m["raw"] or [], ""
    else:
        raws, ret = (m["raw"] or [[], ""])[:2]
    if m.get("ktget"):
        return f"{ret} {shown}"
    return (ret + " " if ret else "") + f"{shown}({', '.join(raws)})"
