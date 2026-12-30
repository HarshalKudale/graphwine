"""Kotlin extractor. Gives the same shapes as the Java one, so Spring, repositories, clients and calls between Java and
Kotlin files go through the same resolver; KtMixin adds what Kotlin has on top.

Extra expressions: ["or",a,b] (a ?: b) ["elem",rx] ["lam",receiver,function,i] (a lambda's it or parameter) ["ext"] (this in an extension)
"""
import hashlib
import re

import tree_sitter_kotlin as tsk
from tree_sitter import Language, Parser

from .java import _doc, _t, base_type

_PARSER = Parser(Language(tsk.language()))
MAX_CHAIN = 120
SCOPE_THIS = {"apply", "run", "with", "buildString", "buildList", "buildMap"}
VERBS = {"get", "post", "put", "delete", "patch", "head", "options", "webSocket", "sse"}
DROP = {"value_argument", "parenthesized_expression", "annotated_lambda"}


def is_test_path(p):
    return re.search(r"(^|/)(src/)?(test|\w+Test|testFixtures|integrationTest)/", p.replace("\\", "/")) is not None


def _k(n, *ty):
    return [c for c in n.named_children if c.type in ty]


def _k1(n, *ty):
    return next((c for c in n.named_children if c.type in ty), None) if n is not None else None


def ktype(s):
    """'com.x.Owner?' -> 'com.x.Owner'; function types and projections keep only what a lookup can use."""
    s = re.sub(r"\s+", " ", s or "").replace("?", "").strip()
    s = re.sub(r"\b(out|in|suspend) ", "", s)
    return "" if "->" in s else re.sub(r"\bMutable(?=List|Set|Map|Collection|Iterable)", "", s)


def text(n):
    """A string literal, with $name and ${expr} as {name} and {expr}."""
    s = _t(n)
    s = s[3:-3] if s.startswith('"""') else s[1:-1]
    s = s.replace("\\$", "\0")
    s = re.sub(r"\$\{([^{}]*)\}", r"{\1}", s)
    return re.sub(r"\$([A-Za-z_]\w*)", r"{\1}", s).replace("\0", "$").replace('\\"', '"')


def value(n):
    if n is None:
        return None
    if n.type in ("string_literal", "multiline_string_literal"):
        return text(n)
    if n.type == "collection_literal" or n.type == "call_expression" and _t(n.named_children[0]) == "arrayOf":
        ks = n.named_children if n.type == "collection_literal" else _k(_k1(n, "value_arguments"), "value_argument") if _k1(n, "value_arguments") else []
        return [v for v in (value(k.named_children[-1] if k.type == "value_argument" else k) for k in ks) if v is not None]
    if n.type == "binary_expression" and any(c.type == "+" for c in n.children):
        return "".join(v if isinstance(v, str) and k.type.endswith("literal") or k.type == "binary_expression" and isinstance(v, str) else "{" + _t(k) + "}"
                       for k in n.named_children for v in [value(k)])
    return _t(n)


def annotations(*mods):
    out = []
    for m in mods:
        for a in (_k(m, "annotation") if m is not None else ()):
            c = _k1(a, "constructor_invocation")
            name = _t(_k1(c if c is not None else a, "user_type")).split(".")[-1]
            args = {}
            va = _k1(c, "value_arguments") if c is not None else None
            for x in _k(va, "value_argument") if va is not None else ():
                ks = x.named_children
                if ks:
                    args[_t(ks[0]) if len(ks) > 1 else "value"] = value(ks[-1])
            out.append([name, args])
    return out


def words(m):
    ws = [_t(c) for c in m.named_children if c.type.endswith("modifier")] if m is not None else []
    return [w for w in ws if w in ("private", "protected", "internal", "abstract", "open", "override", "suspend", "inline", "lateinit", "const", "data", "sealed", "enum")]


def ty_node(n):
    return _k1(n, "user_type", "nullable_type", "function_type", "parenthesized_type", "non_nullable_type")


class _Body:
    def __init__(self, ext, name, route=()):
        self.x, self.name = ext, name
        self.calls, self.locals, self.throws, self.facc, self.mounts, self.nroute = [], {}, [], [], [], 0
        self.scope = {}   # the types of names in scope around this code: a route block sees its function's parameters
        self.route = list(route)   # path pieces of the route blocks around this code

    def rx(self, n, env, d=0):
        if n is None:
            return ["none"]
        if d > MAX_CHAIN:
            return ["other"]
        ty = n.type
        if ty in DROP and n.named_children:
            return self.rx(n.named_children[-1], env, d + 1)
        if ty == "identifier":
            nm = _t(n).strip("`")
            return env.get(nm) or ["name", nm]
        if ty == "this_expression":
            return ["this"]
        if ty == "super_expression":
            return ["super"]
        if ty == "navigation_expression":
            k = n.named_children
            return ["field", self.rx(k[0], env, d + 1), _t(k[-1]).strip("`")] if len(k) > 1 else ["other"]
        if ty == "call_expression":
            f, args = self.split(n)
            if f is None:
                return ["other"]
            targ = ty_node(_k1(_k1(n, "type_arguments"), "type_projection")) if _k1(n, "type_arguments") is not None else None
            r, nm = self.callee(f, env, d)
            return ["call", r, nm, len(args)] + ([ktype(_t(targ))] if targ is not None else []) if nm else ["other"]
        if ty == "as_expression":
            r = n.child_by_field_name("right")
            return ["cast", ktype(_t(r))]
        if ty == "unary_expression":
            return self.rx(n.child_by_field_name("argument"), env, d + 1) if _t(n).endswith("!!") else ["other"]
        if ty == "binary_expression":
            if any(c.type == "?:" for c in n.children):
                return ["or", self.rx(n.child_by_field_name("left"), env, d + 1), self.rx(n.child_by_field_name("right"), env, d + 1)]
            return ["other"]
        if ty in ("string_literal", "multiline_string_literal"):
            return ["lit", "String"]
        if ty == "number_literal":
            return ["lit", "int"]
        if ty == "index_expression":
            return ["elem", self.rx(n.named_children[0], env, d + 1)]
        if ty in ("if_expression", "try_expression") and n.named_children:
            b = [c for c in n.named_children if c != n.child_by_field_name("condition")]
            b = [c.named_children[-1] if c.type == "block" and c.named_children else c for c in b]
            return ["or", self.rx(b[0], env, d + 1), self.rx(b[1], env, d + 1)] if len(b) > 1 else ["other"]
        if ty == "object_literal":
            u = _k1(_k1(_k1(n, "delegation_specifiers"), "delegation_specifier"), "user_type", "constructor_invocation")
            return ["cast", ktype(_t(_k1(u, "user_type") if u.type == "constructor_invocation" else u))] if u is not None else ["other"]
        return ["other"]

    @staticmethod
    def split(n):
        """(callee, [arguments, a trailing lambda last]) of a call; f(a)(b) and f(a) { } are nested calls to the grammar."""
        args, f = [], n
        while f is not None and f.type == "call_expression":
            here = [x for v in _k(f, "value_arguments") for x in _k(v, "value_argument")] + _k(f, "annotated_lambda", "lambda_literal")
            args = here + args
            g = f.named_children[0] if f.named_children else None
            if g is None or g.type != "call_expression" or _k1(f, "value_arguments") is not None and _k1(g, "value_arguments") is not None:
                return g, args
            f = g
        return f, args

    def callee(self, f, env, d=0):
        if f.type == "identifier":
            return ["none"], _t(f).strip("`")
        if f.type == "navigation_expression" and len(f.named_children) > 1:
            return self.rx(f.named_children[0], env, d + 1), _t(f.named_children[-1]).strip("`")
        return ["none"], None

    @staticmethod
    def first(args):
        a = args[0] if args else None
        if a is None or a.type != "value_argument" or not a.named_children:
            return None
        v = a.named_children[-1]
        if v.type in ("string_literal", "multiline_string_literal", "binary_expression"):
            s = value(v)
            return ["str", s] if isinstance(s, str) else None
        return ["name", _t(v).split(".")[-1]] if v.type in ("identifier", "navigation_expression") else None

    def walk(self, body, env=None, imp=()):
        stack = [(body, 0, env or {}, tuple(imp), None, None)]
        while stack:
            n, cond, env, imp, up, how = stack.pop()
            ty = n.type
            if ty in ("line_comment", "block_comment", "string_literal") and not _k1(n, "interpolation"):
                continue
            ln = n.start_point[0] + 1
            if ty == "call_expression" and not (up is not None and up.type == "call_expression" and how == "callee" and
                                                self.split(up)[0] == self.split(n)[0]):
                f, args = self.split(n)
                r, nm = self.callee(f, env) if f is not None else (None, None)
                if nm:
                    a0 = self.first(args)
                    lams = [x for x in args if x.type != "value_argument"]
                    if nm in VERBS and r == ["none"] and lams and self.x.web and (a0 is None or a0[0] == "str" or len(args) == 2):
                        self.routed(nm, a0, lams[0], ln, n)
                        stack += [(x, cond, env, imp, n, "") for x in args[:-1]]
                        continue
                    at = f.named_children[-1] if f.type == "navigation_expression" else f
                    self.calls.append([nm, r, len(args), at.start_point[0] + 1, cond, a0,
                                       [self.rx(x, env) if x.type == "value_argument" else ["other"] for x in args[:6]], None,
                                       {"imp": [list(x) for x in imp], "route": list(self.route)}])
                    if up is not None and up.type == "throw_expression":
                        self.throws.append(nm)
                    pop = 0
                    for i, x in enumerate(args):
                        lam = x.named_children[0] if x.type == "annotated_lambda" and x.named_children else x.named_children[-1] if x.type == "value_argument" and x.named_children else x
                        if lam.type != "lambda_literal":
                            stack.append((x, cond, env, imp, n, ""))
                            continue
                        recv = self.rx(args[0], env) if nm == "with" and len(args) > 1 else r
                        e2 = dict(env)
                        ps = _k1(lam, "lambda_parameters")
                        if ps is None:
                            e2["it"] = ["lam", recv, nm, 0]
                        else:
                            for j, p in enumerate(ps.named_children):
                                vs = _k(p, "variable_declaration") if p.type == "multi_variable_declaration" else [p]
                                for q, v in enumerate(vs):
                                    t = ty_node(v)
                                    e2[_t(_k1(v, "identifier")).strip("`")] = ["cast", ktype(_t(t))] if t is not None else ["lam", recv, nm, j + q]
                        i2 = imp + ((["lam", recv, nm, 0],) if nm in SCOPE_THIS else ())
                        if nm == "route" and r == ["none"] and self.x.web and a0 and a0[0] == "str":
                            stack.append((None, a0[1], None, None, None, "pop"))
                            pop = 1
                        for c in reversed([c for c in lam.named_children if c.type != "lambda_parameters"]):
                            stack.append((c, cond, e2, i2, lam, ""))
                    if pop:  # the route's own prefix holds for its block only: walk that block on its own
                        at_ = max(i for i, s in enumerate(stack) if s[5] == "pop")
                        inner = stack[at_ + 1:]
                        del stack[at_:]
                        self.route.append(a0[1])
                        keep, stack2 = stack, inner
                        self._sub(stack2)
                        self.route.pop()
                        stack = keep
                    if f.type == "navigation_expression":
                        stack.append((f.named_children[0], cond, env, imp, n, "callee"))
                    elif f.type not in ("identifier",):
                        stack.append((f, cond, env, imp, n, "callee"))
                    continue
            if ty == "property_declaration":
                v, mv = _k1(n, "variable_declaration"), _k1(n, "multi_variable_declaration")
                ini = n.named_children[-1] if n.named_children and n.named_children[-1].type not in ("variable_declaration", "multi_variable_declaration") else None
                if v is not None:
                    t, nm = ty_node(v), _t(_k1(v, "identifier")).strip("`")
                    if ini is not None and ini.type == "property_delegate":
                        lam = next((x for x in _walk(ini, "lambda_literal")), None)
                        ini = lam.named_children[-1] if lam is not None and lam.named_children else None
                    self.locals[nm] = ktype(_t(t)) if t is not None else self.rx(ini, env)
                    env.pop(nm, None)
                elif mv is not None and ini is not None:
                    for i, x in enumerate(_k(mv, "variable_declaration")):
                        self.locals[_t(_k1(x, "identifier")).strip("`")] = ["comp", self.rx(ini, env), i]
            elif ty == "for_statement":
                v = _k1(n, "variable_declaration")
                ks = n.named_children
                if v is not None and len(ks) > 1:
                    self.locals[_t(_k1(v, "identifier")).strip("`")] = ["elem", self.rx(ks[1], env)]
            elif ty == "callable_reference":
                ks = n.named_children
                if ks and _t(ks[-1]) != "class":
                    self.calls.append([_t(ks[-1]), self.rx(ks[0], env) if len(ks) > 1 else ["none"], -1, ln, cond, None, [], None, {"imp": [], "ref": 1}])
            elif ty == "navigation_expression" and len(n.named_children) > 1:
                self.facc.append([self.rx(n.named_children[0], env), _t(n.named_children[-1]).strip("`"), n.end_point[0] + 1,
                                  "w" if how == "target" else "r"])
            elif ty == "catch_block":
                i, t = _k1(n, "identifier"), ty_node(n)
                if i is not None and t is not None:
                    self.locals[_t(i)] = ktype(_t(t))
            elif ty == "when_expression":
                s = _k1(n, "when_subject")
                v = _k1(s, "variable_declaration") if s is not None else None
                if v is not None:
                    self.locals[_t(_k1(v, "identifier"))] = self.rx(s.named_children[-1], env)
            elif ty == "object_literal":
                continue_ = _k1(n, "class_body")
                if continue_ is not None:  # an anonymous class: its calls count for the function around it
                    for fn in _k(continue_, "function_declaration"):
                        b = _k1(fn, "function_body")
                        if b is not None:
                            e2 = {k: x for k, x in env.items()}
                            for p in params(fn)[0]:
                                e2[p[1]] = ["cast", p[0]]
                            stack.append((b, cond, e2, imp, n, ""))
                    continue
            kids = []
            c0 = n.child_by_field_name("condition") if ty == "if_expression" else None
            for i, c in enumerate(n.children):
                if not c.is_named:
                    continue
                guard = ty == "if_expression" and c != c0 or ty == "when_entry" or ty == "catch_block" or \
                    ty == "binary_expression" and c == n.child_by_field_name("right") and any(x.type in ("&&", "||", "?:") for x in n.children)
                e2, h = env, "target" if ty == "assignment" and i == 0 else ""
                if ty == "if_expression" and c != c0 and c0 is not None:  # if (x is Dog) x.bark()
                    for q in _walk(c0, "is_expression", "type_test"):
                        l, t = q.named_children[0], ty_node(q)
                        if l.type == "identifier" and t is not None and "!is" not in _t(q):
                            e2 = dict(e2)
                            e2[_t(l)] = ["cast", ktype(_t(t))]
                elif ty == "when_entry":
                    s = _k1(up, "when_subject") if up is not None and up.type == "when_expression" else None
                    t = ty_node(n.child_by_field_name("condition")) if n.child_by_field_name("condition") is not None else None
                    if s is not None and t is not None and s.named_children and s.named_children[0].type == "identifier":
                        e2 = dict(e2)
                        e2[_t(s.named_children[0])] = ["cast", ktype(_t(t))]
                kids.append((c, 1 if guard else cond, e2, imp, n, h))
            stack.extend(reversed(kids))

    def _sub(self, items):
        for it in items[::-1]:
            c, cond, env, imp, up, how = it
            before = len(self.calls)
            self.walk(c, env, imp)
            if cond:
                for x in self.calls[before:]:
                    x[4] = 1

    def routed(self, verb, a0, lam, ln, n):
        """get("/x") { .. } in a Ktor route block: the block is a handler of its own."""
        self.nroute += 1
        name = f"{self.name}.{verb}{self.nroute}"
        path = self.route + ([a0[1]] if a0 and a0[0] == "str" else [])
        lam = lam.named_children[0] if lam.type == "annotated_lambda" else lam
        b = _Body(self.x, name)
        b.locals = {**self.scope, **self.locals}
        b.scope = b.locals
        for c in lam.named_children:
            b.walk(c, {"call": ["cast", "ApplicationCall"]})
        m = blank(name, n)
        m.update(calls=b.calls, locals=b.locals, throws=sorted(set(b.throws)), facc=b.facc, ktroute=[verb, path, self.name])
        self.x.extra.append(m)


def _walk(n, *ty):
    st = [n]
    while st:
        x = st.pop()
        if x.type in ty:
            yield x
        st.extend(reversed(x.named_children))


def blank(name, n):
    return {"name": name, "ret": "", "raw": None, "params": [], "annots": [], "mods": [], "sk": name + "()", "line": n.start_point[0] + 1,
            "end": n.end_point[0] + 1, "doc": "", "calls": [], "locals": {}, "throws": [], "abstract": False, "acc": False,
            "hash": hashlib.sha1(n.text).hexdigest()[:10], "loc": n.end_point[0] - n.start_point[0] + 1, "ext": "", "retx": None, "facc": []}


def params(n):
    """([[type, name, annotations]], [raw type]) of a function or primary constructor."""
    out, raws, mods = [], [], None
    ps = _k1(n, "function_value_parameters", "class_parameters")
    for c in ps.named_children if ps is not None else ():
        if c.type == "parameter_modifiers":
            mods = c
        elif c.type in ("parameter", "class_parameter"):
            t = _t(ty_node(c))
            m = _k1(c, "modifiers") if c.type == "class_parameter" else mods
            va = m is not None and "vararg" in _t(m).split()
            out.append([ktype(t) + ("..." if va else ""), _t(_k1(c, "identifier")).strip("`"), [a[0] for a in annotations(m)]])
            raws.append(("vararg " if va else "", re.sub(r"\s+", " ", t)))
            mods = None
    return out, raws


class Ext:
    def __init__(self, path, data):
        self.path, self.extra, self.data = path, [], data
        self.web = b"io.ktor" in data
        self.out = {"path": path, "kt": True, "package": "", "imports": [], "static_imports": [], "types": [], "aliases": {}}
        stem = re.sub(r"\W", "_", re.sub(r"\.kts?$", "", path.replace("\\", "/").rsplit("/", 1)[-1]))
        self.file = self.new_type(stem[:1].upper() + stem[1:] + "Kt", "file", 1, 1)

    @staticmethod
    def new_type(name, kind, line, end):
        return {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [], "implements": [],
                "fields": {}, "methods": [], "consts": {}, "flines": {}, "fcols": {}, "fvals": {}, "kt": True}

    def run(self, root):
        self.file["end"] = root.end_point[0] + 1
        for c in root.named_children:
            if c.type == "package_header":
                self.out["package"] = re.sub(r"\s", "", _t(_k1(c, "qualified_identifier", "identifier")))
            elif c.type == "import":
                q = re.sub(r"\s", "", _t(_k1(c, "qualified_identifier"))) + (".*" if _t(c).rstrip().endswith("*") else "")
                self.out["imports"].append(q)
                a = _k1(c, "identifier")
                if a is not None:
                    self.out["aliases"][_t(a)] = q
        self.members(root, self.file)
        self.file["methods"] += self.extra
        if self.file["methods"] or self.file["fields"]:
            self.out["types"].append(self.file)
        return self.out

    def members(self, body, t):
        inits = []
        for c in body.named_children:
            if c.type == "function_declaration":
                self.function(c, t)
            elif c.type == "property_declaration":
                self.prop(c, t, inits)
            elif c.type in ("class_declaration", "object_declaration"):
                self.cls(c, "" if t is self.file else t["name"])
            elif c.type == "companion_object":
                b = _k1(c, "class_body")
                if b is not None:  # Owner.make(): called on the class, as if declared in it
                    self.members(b, t)
            elif c.type == "secondary_constructor":
                m = blank("<init>", c)
                m["params"], m["raw"] = params(c)
                self.body(m, _k1(c, "block"))
                self.add(t, m)
            elif c.type == "anonymous_initializer":
                inits.append(c)
            elif c.type == "enum_entry":
                nm = _t(_k1(c, "identifier"))
                t["fields"].setdefault(nm, t["name"])
                t["flines"][nm] = c.start_point[0] + 1
            elif c.type == "ERROR":  # one line the grammar doesn't know: keep what is readable inside
                mm = re.search(r"(?:^|\s)(?:class|object|interface)\s+(\w+)", _t(c))
                if mm and mm.group(1) in [_t(x) for x in _k(c, "identifier")]:
                    self.cls(c, "" if t is self.file else t["name"], mm.group(1))
                else:
                    self.members(c, t)
        return inits

    @staticmethod
    def add(t, m):
        m["sk"] = m["name"] + "(" + ",".join(base_type(p[0]) for p in m["params"]) + ")" + ("@" + base_type(m["ext"]) if m["ext"] else "")
        while any(x["sk"] == m["sk"] for x in t["methods"]):
            m["sk"] += "~"
        t["methods"].append(m)

    def body(self, m, *bodies, name=None):
        b = _Body(self, name or m["name"])
        b.scope = {p[1]: p[0] for p in m["params"] if p[0]}
        for x in bodies:
            if x is not None:
                b.walk(x)
        m["calls"] += b.calls
        m["locals"].update(b.locals)
        m["throws"] = sorted(set(m["throws"]) | set(b.throws))
        m["facc"] += b.facc

    def function(self, n, t):
        mods = _k1(n, "modifiers")
        # the grammar loses the name of an extension function: read it from the header
        head = _t(n)[:max(0, (_k1(n, "function_value_parameters").start_byte if _k1(n, "function_value_parameters") is not None else n.end_byte) - n.start_byte)]
        h = re.search(r"\bfun\s+(?:<.*?>\s+)?(?:(.+?)\s*\??\s*\.\s*)?(`[^`]+`|\w+)\s*$", head, re.S)
        name = h.group(2).strip("`") if h else _t(n.child_by_field_name("name")).strip("`")
        if not name:
            return
        m = blank(name, n)
        ms = [c.start_point[0] + 1 for c in n.named_children if c.type == "identifier"]
        m["ext"] = ktype(h.group(1)) if h and h.group(1) else ""
        m["params"], raw = params(n)
        ps = _k1(n, "function_value_parameters")
        after = [c for c in n.named_children if ps is not None and c.start_byte >= ps.end_byte]
        rt = next((c for c in after if c.type in ("user_type", "nullable_type", "function_type")), None)
        m["ret"] = ktype(_t(rt)) if rt is not None else ""
        m["raw"] = [raw, re.sub(r"\s+", " ", _t(rt)) if rt is not None else "", h.group(1) if h and h.group(1) else ""]
        m["annots"], m["mods"] = annotations(mods), words(mods) + (["static"] if t is self.file else [])
        m["doc"] = _doc(n)
        fb = _k1(n, "function_body")
        m["abstract"] = fb is None
        if fb is not None:
            self.body(m, fb)
            k = fb.named_children[0] if fb.named_children else None
            if k is not None and k.type != "block" and rt is None:
                m["retx"] = _Body(self, name).rx(k, {})
        if name == "main" and t is self.file and not m["params"]:
            m["params"], m["ktmain"] = [["Array<String>", "args", []]], True
        self.add(t, m)

    def prop(self, n, t, inits):
        v = _k1(n, "variable_declaration")
        if v is None:
            return
        mods = _k1(n, "modifiers")
        name, ty = _t(_k1(v, "identifier")).strip("`"), ty_node(v)
        recv = ty_node(n)
        if recv is not None and recv.end_byte <= v.start_byte:
            name = name or _t(recv).split(".")[-1]
        rest = [c for c in n.named_children if c.start_byte >= v.end_byte and c.type not in ("getter", "setter", "line_comment", "block_comment")]
        ini = rest[0] if rest else None
        t["fields"][name] = ktype(_t(ty)) if ty is not None else ""
        t["flines"][name] = v.start_point[0] + 1
        ans = annotations(mods)
        self.column(t, name, ans)
        val = next((a[1].get("value") for a in ans if a[0] == "Value"), None)
        if isinstance(val, str) and val.startswith("${"):
            t["consts"][name] = val
        if ini is not None:
            if ini.type in ("string_literal", "multiline_string_literal", "binary_expression") and isinstance(value(ini), str) and '"' in _t(ini):
                t["consts"][name] = value(ini)
            src = ini
            if ini.type == "property_delegate":
                lam = next(_walk(ini, "lambda_literal"), None)
                src = lam.named_children[-1] if lam is not None and lam.named_children else None
            if ty is None and src is not None:
                shape = _Body(self, name).rx(src, {})
                if shape[0] in ("cast", "lit"):
                    t["fields"][name] = shape[1]
                elif shape[0] != "other":
                    t["fvals"][name] = shape
            inits.append(ini)
        g = _k1(n, "getter")
        fb = _k1(g, "function_body") if g is not None else None
        if fb is not None:  # val total get() = sum(): a function that reads like a field
            m = blank(name, n)
            m["ret"], m["raw"], m["ktget"] = t["fields"][name], [[], _t(ty), ""], True
            m["mods"] = words(mods)
            self.body(m, fb)
            if m["calls"]:
                self.add(t, m)

    @staticmethod
    def column(t, name, ans):
        col = next((a[1].get("name") or a[1].get("value") for a in ans if a[0] in ("Column", "JoinColumn", "Field", "JsonProperty", "SerialName", "SerializedName")
                    and isinstance(a[1].get("name") or a[1].get("value"), str)), None)
        if col:
            t["fcols"][name] = col

    def cls(self, n, outer, name=None):
        mods = _k1(n, "modifiers")
        body = None
        prev = n.prev_named_sibling
        loose = prev is not None and prev.type == "annotated_expression" and mods is None and prev.end_byte <= n.start_byte
        if n.type == "ERROR" or loose:  # read the header on its own, where the grammar has nothing to trip over
            at = re.search(rb"\b(class|object|interface)\s+" + (name or _t(n.child_by_field_name("name"))).encode() + rb"\b", n.text)
            start = n.start_byte + (at.start() if at else 0)
            if loose:
                start = prev.start_byte
            else:
                start -= len(re.search(rb"((^[ \t]*@[^\n]*\n)*[ \t]*[\w \t]*)\Z", self.data[:start], re.M).group(1))
            cb = _k1(n, "class_body", "enum_class_body")
            brace = cb.start_byte if cb is not None else n.end_byte if loose else self.data.find(b"{", n.start_byte + at.end())
            pad = b"\n" * self.data[:start].count(b"\n")
            h = _PARSER.parse(pad + self.data[start:brace if brace > 0 else n.end_byte] + b"{\n}").root_node
            h = next((c for c in h.named_children if c.type in ("class_declaration", "object_declaration")), None)
            if h is not None:
                n, body = h, cb if cb is not None else n
                mods = _k1(n, "modifiers")
        name = name or _t(n.child_by_field_name("name") or _k1(n, "identifier")).strip("`")
        if not name:
            return
        w = words(mods)
        kind = "interface" if any(c.type == "interface" for c in n.children) else "enum" if "enum" in w else \
            "object" if n.type == "object_declaration" else "annotation" if "annotation" in _t(mods).split() else "class"
        t = self.new_type((outer + "." if outer else "") + name, kind, n.start_point[0] + 1, n.end_point[0] + 1)
        t["annots"], t["mods"], t["doc"] = annotations(mods), w, _doc(n)
        pc = _k1(n, "primary_constructor")
        spec = None
        ps, raws = params(pc) if pc is not None else ([], [])
        if pc is not None:
            for c, p in zip(_k(_k1(pc, "class_parameters"), "class_parameter") if _k1(pc, "class_parameters") is not None else [], ps):
                if any(x.type in ("val", "var") for x in c.children):
                    t["fields"][p[1]] = p[0]
                    t["flines"][p[1]] = c.start_point[0] + 1
                    self.column(t, p[1], annotations(_k1(c, "modifiers")))
        ds = _k1(n, "delegation_specifiers")
        for d in _k(ds, "delegation_specifier") if ds is not None else ():
            ci = _k1(d, "constructor_invocation")
            u = _k1(ci if ci is not None else _k1(d, "explicit_delegation") or d, "user_type")
            if u is None:
                continue
            t["extends" if ci is not None else "implements"].append(ktype(_t(u)))
            if ci is not None:
                spec = _k1(ci, "value_arguments") or spec
        if kind == "interface":
            t["extends"], t["implements"] = t["extends"] + t["implements"], []
        b = _k1(n, "class_body", "enum_class_body")
        self.out["types"].append(t)
        if body is not None:
            b, t["end"] = body, body.end_point[0] + 1
        elif b is None and n.type == "ERROR":
            b = n
        inits = self.members(b, t) if b is not None else []
        m = blank("<init>", pc if pc is not None else n)
        m["params"], m["raw"] = ps, raws
        m["end"] = m["line"]
        test = bool(t["extends"]) and re.search(r"(Spec|Spek)$", base_type(t["extends"][0]))
        self.body(m, *inits, *([spec] if spec is not None else []), name=name)
        if test and m["calls"]:  # Kotest: the tests are blocks in the constructor
            m.update(name="spec", sk="spec()", params=[], annots=[["Test", {}]], end=n.end_point[0] + 1, raw=[[], "", ""])
            t["methods"].append(m)
        elif m["calls"] and any(c[0][:1].islower() or c[1][0] != "none" for c in m["calls"]):
            self.add(t, m)


def extract(path, data):
    return Ext(path, data).run(_PARSER.parse(data).root_node)


def signature(shown, m):
    if m["name"] == "<init>":
        raws, ret, ext = m["raw"] or [], "", ""
    else:
        raws, ret, ext = m["raw"] or [[], "", ""]
    if m.get("ktget"):
        return f"val {shown}" + (f": {ret}" if ret else "")
    ps = ", ".join(f"{r[0]}{p[1]}: {r[1]}" for p, r in zip(m["params"], raws))
    return ("suspend " if "suspend" in m["mods"] else "") + (ext + "." if ext else "") + f"{shown}({ps})" + (f": {ret}" if ret else "")
