"""PHP extractor. Same shapes as the Kotlin and C# ones; PhpMixin adds Laravel, Symfony, Eloquent and Doctrine.

Extra expressions: ["var",name] ["cls",Name] ["each",rx] (the item of a foreach)
"""
import re

from .grammar import Lazy
from .java import _t, base_type
from .kotlin import blank

_PARSER = Lazy("tree_sitter_php", "language_php")
MAX_CHAIN = 150
TYPES = {"class_declaration": "class", "interface_declaration": "interface", "trait_declaration": "class", "enum_declaration": "enum"}
VERBS = {"get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE", "options": "OPTIONS", "any": "ANY", "match": "ANY", "map": "ANY"}
STRINGS = ("string", "encapsed_string", "heredoc", "nowdoc")
CALLS = ("function_call_expression", "member_call_expression", "nullsafe_member_call_expression", "scoped_call_expression")
MEMBERS = ("member_access_expression", "nullsafe_member_access_expression")
LAMBDAS = ("anonymous_function", "arrow_function", "anonymous_function_creation_expression")
MAKERS = {"app", "resolve", "make", "get", "makeWith", "getRepository", "createMock", "mock", "getMock", "partialMock", "createStub", "spy", "instance", "build", "create"}
RELS = {"hasMany": "many", "belongsToMany": "many", "morphMany": "many", "morphToMany": "many", "morphedByMany": "many", "hasManyThrough": "many",
        "hasOne": "one", "belongsTo": "one", "morphOne": "one", "hasOneThrough": "one"}


def is_source(p):
    return p.endswith(".php") and not re.search(r"(\.blade\.php$|_ide_helper|\.phpstorm\.meta|[/\\]bootstrap[/\\]cache[/\\]|[/\\]storage[/\\])", p)


def is_test_path(p):
    return re.search(r"(^|/)([Tt]ests?|spec)/", p.replace("\\", "/")) is not None


def ptype(s):
    """'?\\\\App\\\\Order' -> 'App.Order'; 'Collection<int, Song>|Song[]|null' -> 'Collection<Song>'."""
    s = re.sub(r"\s+", " ", s or "").strip().lstrip("?").strip("()")
    depth, part, parts = 0, "", []
    for ch in s + "|":
        depth += (ch in "<{(") - (ch in ">})")
        if ch in "|&" and depth <= 0:
            parts.append(part.strip())
            part = ""
        else:
            part += ch
    parts = [p for p in parts if p and p.lower() not in ("null", "false", "true", "mixed", "void", "never", "callable", "object")]
    arr = next((p for p in parts if p.endswith("[]") or "<" in p), None)
    p = arr or next((p for p in parts if p[:1].isupper() or p[:1] == "\\" or p in ("static", "self", "$this")), parts[0] if parts else "")
    while p.endswith("[]"):
        p = "array<" + p[:-2] + ">"
    m = re.match(r"([\\\w-]+)<(.*)>$", p)
    if m:
        a, d, cur = [], 0, ""
        for ch in m.group(2) + ",":
            d += (ch == "<") - (ch == ">")
            if ch == "," and d == 0:
                a.append(cur)
                cur = ""
            else:
                cur += ch
        p = ("array" if m.group(1) in ("list", "non-empty-list", "non-empty-array", "iterable") else m.group(1)) + "<" + ptype(a[-1]) + ">"
        if re.match(r"(class-string|Closure|callable|HasMany|BelongsTo|HasOne|BelongsToMany|Morph)", m.group(1).split("\\")[-1]):
            p = m.group(1)
    return "" if re.search(r"[{(]", p) else p.replace("\\", ".").lstrip(".")


def value(n):
    """A constant string, with variables as {name}; None when it is not one."""
    if n is None:
        return None
    if n.type == "string":
        return _t(n)[1:-1]
    if n.type in ("encapsed_string", "heredoc"):
        s = re.sub(r"\{\$([^{}]*)\}", r"{\1}", _t(n).strip('"'))
        return re.sub(r"(?<!\{)\$(\w+)", r"{\1}", s).replace("->", ".")
    if n.type == "nowdoc":
        return _t(n)
    if n.type == "binary_expression" and any(c.type == "." for c in n.children):
        ks = [(k, value(k)) for k in n.named_children]
        return "".join(v if v is not None else "{" + _t(k).lstrip("$").replace("->", ".") + "}" for k, v in ks)
    return None


def cls_const(n):
    """Foo::class -> 'Foo'"""
    if n is not None and n.type == "class_constant_access_expression" and _t(n).endswith("::class"):
        return _t(n)[:-7].replace("\\", ".").lstrip(".")
    return None


def items(n):
    """[(key node, value node)] of an array literal."""
    out = []
    for e in n.named_children if n is not None and n.type == "array_creation_expression" else ():
        k = e.named_children
        if e.type == "array_element_initializer" and k:
            out.append((k[0], k[1]) if len(k) > 1 else (None, k[0]))
    return out


def plain(n):
    """Strings, class names and arrays of them, for attributes and route options."""
    if n is None:
        return None
    if n.type == "array_creation_expression":
        return [plain(v) for _, v in items(n)]
    v = value(n)
    return v if v is not None else cls_const(n) or _t(n)


def args_of(n):
    """[(name or None, node)]"""
    a = n.child_by_field_name("arguments") or n.child_by_field_name("parameters") or next((c for c in n.named_children if c.type == "arguments"), None)
    out = []
    for x in a.named_children if a is not None else ():
        if x.type == "argument" and x.named_children:
            nm = x.child_by_field_name("name")
            out.append((_t(nm) if nm is not None else None, x.named_children[-1]))
        elif x.type == "variadic_placeholder":
            out.append((None, x))
    return out


def attributes(n):
    out, st = [], [n.child_by_field_name("attributes")] if n.child_by_field_name("attributes") is not None else []
    while st:
        x = st.pop(0)
        if x.type == "attribute":
            args = {}
            for nm, v in args_of(x):
                args[nm or ("value" if "value" not in args else str(len(args)))] = plain(v)
            out.append([_t(x.named_children[0]).split("\\")[-1], args])
        else:
            st += x.named_children
    return out


def doc_of(n):
    p = n.prev_named_sibling
    s = _t(p) if p is not None and p.type == "comment" and _t(p).startswith("/**") else ""
    return [re.sub(r"^\s*(/\*\*|\*/|\*)\s?|\*/\s*$", "", l).strip() for l in s.split("\n")]


def summary(lines):
    return next((l for l in lines if l and not l.startswith("@")), "")[:200]


def words(n):
    return [w for w in (_t(c) for c in n.named_children if c.type.endswith("_modifier")) if w in ("public", "private", "protected", "static", "abstract", "final")]


def params(n):
    out, raws = [], []
    ps = n.child_by_field_name("parameters")
    for c in ps.named_children if ps is not None else ():
        if c.type not in ("simple_parameter", "property_promotion_parameter", "variadic_parameter"):
            continue
        t, nm = _t(c.child_by_field_name("type")), _t(c.child_by_field_name("name")).lstrip("&$")
        va = c.type == "variadic_parameter"
        out.append([ptype(t) + ("..." if va else ""), nm, [a[0] for a in attributes(c)]])
        raws.append((t + " " if t else "") + ("..." if va else "") + "$" + nm)
    return out, raws


class _Body:
    def __init__(self, ext, name):
        self.x, self.name = ext, name
        self.calls, self.locals, self.throws, self.facc, self.routes = [], {}, [], [], []

    def callee(self, n, env, d=0):
        """(receiver, name)"""
        if n.type == "function_call_expression":
            f = n.child_by_field_name("function")
            return ["none"], _t(f).split("\\")[-1] if f is not None and f.type in ("name", "qualified_name") else None
        nm = n.child_by_field_name("name")
        nm = _t(nm) if nm is not None and nm.type == "name" else None
        if n.type == "scoped_call_expression":
            return self.scope(n.child_by_field_name("scope"), env, d), nm
        return self.rx(n.child_by_field_name("object"), env, d + 1), nm

    def scope(self, s, env, d):
        x = _t(s)
        return ["super"] if x == "parent" else ["this"] if x in ("self", "static") else self.rx(s, env, d + 1) if s is not None and s.type not in ("name", "qualified_name") \
            else ["cls", x.replace("\\", ".").lstrip(".")]

    def rx(self, n, env, d=0):
        if n is None:
            return ["none"]
        if d > MAX_CHAIN:
            return ["other"]
        ty = n.type
        if ty == "variable_name":
            v = _t(n).lstrip("$")
            return ["this"] if v == "this" else env.get(v) or ["var", v]
        if ty in ("parenthesized_expression", "clone_expression", "by_ref", "reference_modifier") and n.named_children:
            return self.rx(n.named_children[0], env, d + 1)
        if ty in ("name", "qualified_name"):
            return ["cls", _t(n).replace("\\", ".").lstrip(".")]
        if ty in MEMBERS:
            nm = n.child_by_field_name("name")
            return ["field", self.rx(n.child_by_field_name("object"), env, d + 1), _t(nm)] if nm is not None and nm.type == "name" else ["other"]
        if ty == "scoped_property_access_expression":
            return ["field", self.scope(n.child_by_field_name("scope"), env, d), _t(n.child_by_field_name("name")).lstrip("$")]
        if ty == "class_constant_access_expression":
            c = cls_const(n)
            return ["cconst", c] if c else ["field", self.scope(n.named_children[0], env, d), _t(n.named_children[-1])]
        if ty in CALLS:
            r, nm = self.callee(n, env, d)
            if not nm:
                return ["other"]
            args = args_of(n)
            c = cls_const(args[0][1]) if args else None
            if c and nm in MAKERS:
                return ["call", r, nm, len(args), c]
            if nm == "tap" and args:
                return self.rx(args[0][1], env, d + 1)
            return ["call", r, nm, len(args)]
        if ty == "object_creation_expression":
            c = next((c for c in n.named_children if c.type in ("name", "qualified_name")), None)
            return ["new", _t(c).replace("\\", ".").lstrip(".")] if c is not None else ["this"] if re.match(r"new\s+(self|static)\b", _t(n)) else ["other"]
        if ty == "assignment_expression":
            return self.rx(n.child_by_field_name("right"), env, d + 1)
        if ty == "subscript_expression":
            return ["elem", self.rx(n.named_children[0], env, d + 1)]
        if ty == "binary_expression" and any(c.type == "??" for c in n.children):
            return ["or", self.rx(n.child_by_field_name("left"), env, d + 1), self.rx(n.child_by_field_name("right"), env, d + 1)]
        if ty == "conditional_expression":
            return ["or", self.rx(n.child_by_field_name("body"), env, d + 1), self.rx(n.child_by_field_name("alternative"), env, d + 1)]
        if ty in STRINGS:
            return ["lit", "string"]
        if ty == "array_creation_expression":
            v = items(n)
            return ["arr", self.rx(v[0][1], env, d + 1)] if v else ["other"]
        return ["other"]

    def lam(self, n, recv, nm, env):
        e2 = dict(env)
        for i, p in enumerate(params(n)[0]):
            e2[p[1]] = ["cast", p[0]] if p[0] else ["lam", recv, nm, i]
        return e2

    def walk(self, body, env=None):
        stack = [(body, 0, env or {}, None, "")]
        while stack:
            n, cond, env, up, how = stack.pop()
            ty = n.type
            ln = n.start_point[0] + 1
            if ty == "comment":
                m = re.search(r"@var\s+(\S+(?:<[^>]*>)?)\s+\$(\w+)", _t(n))
                if m:
                    self.locals[m.group(2)] = ptype(m.group(1))
                continue
            if ty in TYPES or ty == "function_definition" and up is not None:
                continue
            if ty in CALLS:
                if self.x.route(n, self, env):
                    continue
                r, nm = self.callee(n, env)
                args = args_of(n)
                if nm:
                    self.call(nm, r, n, args, cond, env)
                for i, (_, x) in enumerate(args):
                    if x.type in LAMBDAS:
                        rc = r
                        if nm in ("array_map", "array_filter", "usort", "array_walk", "array_any", "array_all", "array_find") and len(args) > 1:
                            rc = self.rx(args[1 - min(i, 1)][1], env)
                        stack.append((x.child_by_field_name("body"), cond, self.lam(x, rc, nm or "", env), x, ""))
                    else:
                        stack.append((x, cond, env, n, ""))
                ob = n.child_by_field_name("object")
                if nm is None and n.child_by_field_name("name") is not None:  # $query->{$this->method()}(..)
                    stack.append((n.child_by_field_name("name"), cond, env, n, ""))
                if ob is None and ty == "function_call_expression" and nm is None:
                    ob = n.child_by_field_name("function")
                if ob is not None:
                    stack.append((ob, cond, env, n, ""))
                continue
            if ty == "object_creation_expression":
                r = self.rx(n, env)
                args = args_of(n)
                if r[0] in ("new", "this"):
                    self.call("<init>", r if r[0] == "new" else ["this"], n, args, cond, env)
                    if up is not None and up.type in ("throw_expression", "throw_statement") and r[0] == "new":
                        self.throws.append(base_type(r[1]))
                dl = next((c for c in n.named_children if c.type in ("declaration_list", "anonymous_class")), None)
                if dl is not None:  # new class { .. }: its calls count for the code around it
                    st = [dl]
                    while st:
                        q = st.pop()
                        if q.type == "method_declaration" and q.child_by_field_name("body") is not None:
                            e2 = dict(env)
                            for p in params(q)[0]:
                                e2[p[1]] = ["cast", p[0]] if p[0] else ["other"]
                            stack.append((q.child_by_field_name("body"), cond, e2, n, ""))
                        elif q.type != "method_declaration":
                            st += q.named_children
                    args = args or args_of(dl)
                stack += [(x, cond, env, n, "") for _, x in args]
                continue
            if ty in LAMBDAS:
                stack.append((n.child_by_field_name("body"), cond, self.lam(n, ["other"], "", env), n, ""))
                continue
            if ty == "assignment_expression":
                l, rt = n.child_by_field_name("left"), n.child_by_field_name("right")
                if l is not None and l.type == "variable_name":
                    v = _t(l).lstrip("$")
                    s = self.rx(rt, env)
                    if s != ["other"] and not (v in self.locals and s[0] in ("lit", "arr") and isinstance(self.locals[v], str)):
                        self.locals.setdefault(v, s) if s == ["var", v] else self.locals.__setitem__(v, ["or", s, self.locals[v]] if isinstance(self.locals.get(v), list)
                                                                                                      and len(str(self.locals[v])) < 400 and _uses(s, v) else s)
            elif ty == "foreach_statement":
                k = n.named_children
                it = k[1].named_children[-1] if len(k) > 1 and k[1].type == "pair" else k[1] if len(k) > 1 else None
                if it is not None and it.type == "variable_name":
                    self.locals[_t(it).lstrip("$")] = ["each", self.rx(k[0], env)]
            elif ty == "catch_clause":
                nm = n.child_by_field_name("name")
                if nm is not None:
                    self.locals[_t(nm).lstrip("$")] = ptype(_t(n.child_by_field_name("type")))
            elif ty in MEMBERS:
                nm = n.child_by_field_name("name")
                if nm is not None and nm.type == "name":
                    self.facc.append([self.rx(n.child_by_field_name("object"), env), _t(nm), n.end_point[0] + 1, "w" if how == "target" else "r"])
            elif ty in ("scoped_property_access_expression", "class_constant_access_expression"):
                r = self.rx(n, env)
                if r[0] == "field":
                    self.facc.append([r[1], r[2], ln, "w" if how == "target" else "r"])
            elif ty == "array_creation_expression":
                v = items(n)
                if len(v) == 2 and v[0][0] is None and v[1][1].type == "string" and re.fullmatch(r"\w+", value(v[1][1])):
                    r = self.rx(v[0][1], env)  # [$this, 'method'], [Foo::class, 'method']
                    r = ["cls", r[1]] if r[0] == "cconst" else r
                    if r[0] in ("this", "cls", "var", "field"):
                        self.calls.append([value(v[1][1]), r, -1, ln, cond, None, [], None, {"imp": [], "ref": 1}])
            c0 = n.child_by_field_name("condition") if ty in ("if_statement", "conditional_expression", "while_statement") else None
            kids = []
            for c in n.named_children:
                guard = c0 is not None and c != c0 or ty in ("catch_clause", "case_statement", "default_statement", "match_conditional_expression", "match_default_expression") or \
                    ty == "binary_expression" and c == n.child_by_field_name("right") and any(x.type in ("&&", "||", "??", "and", "or") for x in n.children)
                e2 = env
                if ty == "if_statement" and c != c0:
                    for v, t in re.findall(r"(?<!!)\$(\w+) instanceof ([\\\w]+)", _t(c0)):
                        if v != "this" and not re.search(r"!\s*\(?\s*\$" + v + " instanceof", _t(c0)):
                            e2 = dict(e2)
                            e2[v] = ["cast", ptype(t)]
                kids.append((c, 1 if guard else cond, e2, n, "target" if ty == "assignment_expression" and c == n.child_by_field_name("left") else ""))
            stack.extend(reversed(kids))

    def call(self, nm, r, n, args, cond, env):
        a = args[0][1] if args else None
        s = value(a)
        a0 = ["str", s] if s is not None else ["name", _t(a).split("::")[-1].split("->")[-1].lstrip("$")] if a is not None and a.type in (
            "variable_name", "class_constant_access_expression") + MEMBERS else None
        o = {"imp": []}
        if s is None and a is not None and a.type == "function_call_expression" and _t(a).startswith("route("):
            o["route"] = value(args_of(a)[0][1]) if args_of(a) else None
        if len(args) > 1:
            o["a1"] = value(args[1][1])
        argc = -1 if a is not None and a.type == "variadic_placeholder" else len(args)
        at = n.child_by_field_name("name")
        self.calls.append([nm, r, argc, (at if at is not None else n).start_point[0] + 1, cond, a0, [self.rx(x, env) for _, x in args[:6]], s, o])


def _uses(s, v):
    return s == ["var", v] or any(isinstance(x, list) and _uses(x, v) for x in s)


class Ext:
    def __init__(self, path):
        self.path = path.replace("\\", "/")
        self.extra, self.n, self.rctx = [], 0, [{}]
        self.out = {"path": path, "kt": True, "php": True, "package": "", "imports": [], "static_imports": [], "types": [], "aliases": {}, "refs": []}

    @staticmethod
    def new_type(name, kind, line, end):
        return {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [], "implements": [], "fields": {},
                "methods": [], "consts": {}, "flines": {}, "fcols": {}, "fvals": {}, "pmeth": {}, "kt": True, "php": True}

    def run(self, root):
        stem = re.sub(r"\W", "_", self.path.rsplit("/", 1)[-1][:-4])
        self.file = self.new_type(stem, "file", 1, root.end_point[0] + 1)
        top = []
        self.scan(root, top)
        if top and not re.search(r"/(config|lang|translations|resources|migrations)/", self.path):
            m = blank("main", top[0])
            m["end"], m["phpmain"], m["mods"] = top[-1].end_point[0] + 1, True, ["static"]
            b = _Body(self, "main")
            for c in top:
                b.walk(c)
            self.fill(m, b)
            if m["calls"] or b.routes:
                self.file["methods"].append(m)
        self.file["methods"] += self.extra
        if self.file["methods"]:
            self.out["types"].append(self.file)
        return self.out

    def scan(self, n, top):
        for c in n.named_children:
            if c.type == "namespace_definition":
                self.out["package"] = self.out["package"] or _t(c.child_by_field_name("name")).replace("\\", ".")
                if c.child_by_field_name("body") is not None:
                    self.scan(c.child_by_field_name("body"), top)
            elif c.type == "namespace_use_declaration":
                self.use(re.sub(r"\s+", " ", _t(c)))
            elif c.type in TYPES:
                self.cls(c)
            elif c.type == "function_definition":
                self.function(c, self.file)
            elif c.type == "if_statement" and "function_exists" in _t(c)[:80]:
                self.scan(c.child_by_field_name("body"), top)
            elif c.type == "compound_statement":
                self.scan(c, top)
            elif c.type not in ("php_tag", "comment", "text", "text_interpolation", "declare_statement"):
                top.append(c)

    def use(self, s):
        s = re.sub(r"^use (function |const )?", "", s).rstrip("; ")
        m = re.match(r"(.*?)\\?\{(.*)\}", s)
        for x in ([m.group(1) + "\\" + y.strip() for y in m.group(2).split(",") if y.strip()] if m else s.split(",")):
            x = re.sub(r"\\(function|const) ", r"\\", x)
            q, _, a = x.strip().partition(" as ")
            q = q.strip().replace("\\", ".").lstrip(".")
            self.out["imports"].append(q)
            if a:
                self.out["aliases"][a.strip()] = q

    @staticmethod
    def add(t, m):
        m["sk"] = m["name"] + "(" + ",".join(base_type(p[0]) for p in m["params"]) + ")"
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
            m["phproutes"] = b.routes

    def function(self, c, t):
        nm = _t(c.child_by_field_name("name"))
        if not nm:
            return
        m = blank("<init>" if nm == "__construct" else nm, c)
        m["params"], raws = params(c)
        d = doc_of(c)
        for l in d:
            x = re.match(r"@param\s+(.+?)\s+(?:\.\.\.)?&?\$(\w+)", l)
            for p in m["params"] if x else ():
                if p[1] == x.group(2) and (not p[0] or p[0].split("<")[0].split(".")[-1] in ("array", "iterable", "Collection", "Builder")):
                    p[0] = ptype(x.group(1)) or p[0]
            x = re.match(r"@return\s+(.+?)(\s|$)(?![^<]*>)", l)
            if x:
                m["ret"] = ptype(x.group(1))
        rt = _t(c.child_by_field_name("return_type"))
        r2 = ptype(rt)
        if r2 and not (m["ret"] and r2.split(".")[-1] in ("array", "iterable", "Collection", "Builder", "LengthAwarePaginator", "self", "static")):
            m["ret"] = r2
        m["annots"], m["mods"], m["doc"] = attributes(c), words(c), summary(d)
        if t is self.file:
            m["mods"].append("static")
        if nm.startswith("test") or any(l.startswith("@test") for l in d) or any(a[0] in ("Test", "DataProvider") for a in m["annots"]):
            m["annots"].append(["Test", {}])
        m["raw"] = [raws, rt, ""]
        for x in c.child_by_field_name("parameters").named_children if nm == "__construct" and c.child_by_field_name("parameters") is not None else ():
            if x.type == "property_promotion_parameter":
                f = _t(x.child_by_field_name("name")).lstrip("&$")
                t["fields"][f] = next((p[0] for p in m["params"] if p[1] == f), "")
                t["flines"][f] = x.start_point[0] + 1
        fb = c.child_by_field_name("body")
        m["abstract"] = fb is None
        if fb is not None:
            b = _Body(self, nm)
            b.walk(fb)
            self.fill(m, b)
            for call in m["calls"]:  # return $this->hasMany(Line::class)
                if call[0] in RELS and call[1] == ["this"] and call[6] and call[6][0][0] == "cconst":
                    m["rel"] = [RELS[call[0]], call[6][0][1]]
            for x in fb.named_children:
                if x.type == "return_statement" and x.named_children and not m["ret"]:
                    m["retx"] = b.rx(x.named_children[0], {})
            if nm == "__construct":
                for a in _assigns(fb):  # $this->repo = $repo
                    f, v = _t(a.child_by_field_name("left"))[7:], a.child_by_field_name("right")
                    s = b.rx(v, {})
                    ty = next((p[0] for p in m["params"] if s == ["var", p[1]]), "") or (s[1] if s[0] == "new" else "")
                    if ty and re.fullmatch(r"\w+", f) and not t["fields"].get(f):
                        t["fields"][f] = ty
                        t["flines"].setdefault(f, a.start_point[0] + 1)
        self.add(t, m)

    def cls(self, c):
        nm = _t(c.child_by_field_name("name"))
        if not nm:
            return
        t = self.new_type(nm, TYPES[c.type], c.start_point[0] + 1, c.end_point[0] + 1)
        t["annots"], t["mods"] = attributes(c), words(c)
        d = doc_of(c)
        t["doc"] = summary(d)
        for k in c.named_children:
            if k.type in ("base_clause", "class_interface_clause"):
                names = [ptype(_t(x)) for x in k.named_children]
                t["extends" if k.type == "base_clause" else "implements"] += names
        for l in d:
            x = re.match(r"@property(?:-read|-write)?\s+(.+?)\s+\$(\w+)", l)
            if x:
                t["fields"][x.group(2)] = ptype(x.group(1))
                t["flines"][x.group(2)] = t["line"]
            x = re.match(r"@method\s+(?:static\s+)?(\S+(?:<[^>]*>)?)\s+(\w+)\(", l)
            if x:
                t["pmeth"][x.group(2)] = ptype(x.group(1))
            x = re.match(r"@(?:template-)?(?:extends|implements|use)\s+([\\\w]+<.*>)", l)
            if x:
                g = ptype(x.group(1))
                for k in ("extends", "implements"):
                    t[k] = [g if base_type(s) == base_type(g) else s for s in t[k]]
        self.out["types"].append(t)
        b = c.child_by_field_name("body")
        for k in b.named_children if b is not None else ():
            if k.type == "use_declaration":
                t["implements"] += [ptype(_t(x)) for x in k.named_children if x.type in ("name", "qualified_name")]
            elif k.type == "method_declaration":
                self.function(k, t)
            elif k.type == "const_declaration":
                for e in k.named_children:
                    if e.type == "const_element":
                        n2 = _t(e.named_children[0])
                        t["fields"][n2], t["flines"][n2] = "", e.start_point[0] + 1
                        if value(e.named_children[-1]) is not None:
                            t["consts"][n2] = value(e.named_children[-1])
            elif k.type == "enum_case":
                n2 = _t(k.child_by_field_name("name"))
                t["fields"][n2], t["flines"][n2] = nm, k.start_point[0] + 1
            elif k.type == "property_declaration":
                ty = ptype(_t(k.child_by_field_name("type")))
                dv = next((re.match(r"@var\s+(.+?)(\s|$)(?![^<]*>)", l) for l in doc_of(k) if l.startswith("@var")), None)
                if dv and (not ty or ty in ("array", "Collection")):
                    ty = ptype(dv.group(1))
                for e in k.named_children:
                    if e.type == "property_element":
                        n2 = _t(e.child_by_field_name("name") or e.named_children[0]).lstrip("$")
                        t["fields"][n2], t["flines"][n2] = ty, e.start_point[0] + 1
                        v = e.child_by_field_name("default_value")
                        if value(v) is not None:
                            t["consts"][n2] = value(v)
                        if n2 == "listen" and v is not None:
                            t["listen"] = [(cls_const(a), [cls_const(y) for _, y in items(bb)] or [cls_const(bb)]) for a, bb in items(v) if a is not None]

    # ---------- routes ----------
    def route(self, n, body, env):
        """Route::prefix('v1')->group(fn), Route::get(..)->name(..): read the whole chain at its outermost call."""
        chain, x = [], n
        while x is not None and x.type in ("member_call_expression", "nullsafe_member_call_expression"):
            chain.append((_t(x.child_by_field_name("name")), args_of(x)))
            x = x.child_by_field_name("object")
        if x is not None and x.type == "scoped_call_expression" and _t(x.child_by_field_name("scope")).split("\\")[-1] == "Route":
            chain.append((_t(x.child_by_field_name("name")), args_of(x)))
        elif not (x is not None and x.type == "variable_name" and _t(x) in ("$router", "$app", "$group", "$r", "$route") and chain
                  and (chain[-1][0] in ("group", "addRoute", "resource", "apiResource", "prefix") or chain[-1][0] in VERBS and len(chain[-1][1]) > 1)):
            return False
        chain.reverse()
        ctx = dict(self.rctx[-1])
        ctx.setdefault("prefix", [])
        nm, only, exc, route = "", None, None, None
        for f, a in chain:
            v0 = plain(a[0][1]) if a else None
            if f == "prefix" and isinstance(v0, str):
                ctx["prefix"] = ctx["prefix"] + [v0]
            elif f == "controller" and v0:
                ctx["controller"] = v0
            elif f == "namespace" and isinstance(v0, str):
                ctx["ns"] = ctx.get("ns", "") + v0.replace("\\\\", ".").replace("\\", ".") + "."
            elif f in ("name", "as") and isinstance(v0, str):
                nm = v0
            elif f == "only":
                only = v0 if isinstance(v0, list) else [plain(y) for _, y in a]
            elif f == "except":
                exc = v0 if isinstance(v0, list) else [plain(y) for _, y in a]
            elif f in ("resource", "apiResource") and len(a) > 1:
                route = [f, v0, a[1][1], n]
                for k, y in items(a[2][1]) if len(a) > 2 else ():
                    if value(k) == "only":
                        only = plain(y)
                    elif value(k) == "except":
                        exc = plain(y)
            elif f in ("match", "map") and len(a) > 2:
                vs = v0 if isinstance(v0, list) else [v0]
                route = ["|".join(str(y).upper() for y in vs), plain(a[1][1]), a[2][1], n]
            elif f in VERBS and len(a) > 1 and isinstance(v0, str):
                route = [VERBS[f], v0, a[1][1], n]
            elif f == "group":
                opts, last = a[0][1] if a else None, a[-1][1] if a else None
                for k, y in items(opts) if len(a) > 1 else ():
                    kk = value(k) if k is not None else None
                    if kk == "prefix" and value(y) is not None:
                        ctx["prefix"] = ctx["prefix"] + [value(y)]
                    elif kk == "namespace" and value(y):
                        ctx["ns"] = ctx.get("ns", "") + value(y).replace("\\\\", ".").replace("\\", ".") + "."
                    elif kk == "as" and value(y):
                        nm = value(y)
                if len(a) > 1 and value(opts) is not None:  # Slim: $app->group('/v1', fn)
                    ctx["prefix"] = ctx["prefix"] + [value(opts)]
                ctx["name"] = ctx.get("name", "") + nm
                nm = ""
                if last is not None and last.type in LAMBDAS:
                    self.rctx.append(ctx)
                    body.walk(last.child_by_field_name("body"), body.lam(last, ["other"], "", env))
                    self.rctx.pop()
                elif last is not None:
                    mm = re.search(r"([\w./-]+\.php)", _t(last))
                    if mm:
                        body.routes.append(["file", ctx["prefix"], mm.group(1).lstrip("/."), "", 0, ctx.get("name", "")])
                return True
        if route is None:
            return False
        f, path, h, node = route
        ln = node.start_point[0] + 1
        name = ctx.get("name", "") + nm
        if f in ("resource", "apiResource"):
            acts = [("index", "GET", ""), ("create", "GET", "/create"), ("store", "POST", ""), ("show", "GET", "/{}"), ("edit", "GET", "/{}/edit"),
                    ("update", "PUT|PATCH", "/{}"), ("destroy", "DELETE", "/{}")]
            segs = path.split(".")
            base = "/".join(s if i == len(segs) - 1 else s + "/{" + singular(s) + "}" for i, s in enumerate(segs))
            for act, verb, tail in acts:
                if f == "apiResource" and act in ("create", "edit") or only and act not in only or exc and act in exc:
                    continue
                body.routes.append([verb, ctx["prefix"] + [base + tail.replace("{}", "{" + singular(segs[-1].split("/")[-1]) + "}")], ["m", plain(h), act], ctx.get("ns", ""), ln,
                                    ctx.get("name", "") + path.replace("/", ".") + "." + act])
            return True
        if h.type in LAMBDAS:
            self.n += 1
            fn = f"{f.split('|')[0].lower()}{self.n}"
            m = blank(fn, node)
            m["params"], raws = params(h)
            m["raw"], m["mods"] = [raws, "", ""], ["static"]
            b = _Body(self, fn)
            b.locals = {k: v for k, v in body.locals.items() if k not in [p[1] for p in m["params"]]}
            b.walk(h.child_by_field_name("body"), {k: v for k, v in env.items() if k not in [p[1] for p in m["params"]]})
            self.fill(m, b)
            self.extra.append(m)
            tgt = ["fn", fn]
        else:
            v = [plain(y) for _, y in items(h)] if h.type == "array_creation_expression" else None
            s = value(h)
            if v and len(v) == 2:
                tgt = ["m", v[0], v[1]]
            elif s and "@" in s:
                tgt = ["m"] + s.replace("\\\\", ".").replace("\\", ".").split("@")
            elif s and ":" in s:
                tgt = ["m"] + s.replace("\\", ".").split(":")[-2:]
            elif s and ctx.get("controller"):
                tgt = ["m", ctx["controller"], s]
            else:
                tgt = ["m", cls_const(h) or s or "", "__invoke"]
        body.routes.append([f, ctx["prefix"] + [path if isinstance(path, str) else ""], tgt, ctx.get("ns", ""), ln, name])
        return True


def singular(s):
    s = re.sub(r"[{}]", "", s).replace("-", "_")
    return s[:-3] + "y" if s.endswith("ies") else s[:-2] if re.search(r"(sses|xes|ches|shes)$", s) else s[:-1] if s.endswith("s") and not s.endswith("ss") else s


def _assigns(b):
    for x in b.named_children:
        if x.type == "expression_statement" and x.named_children and x.named_children[0].type == "assignment_expression" and _t(x.named_children[0]).startswith("$this->"):
            yield x.named_children[0]


def extract(path, data):
    return Ext(path).run(_PARSER.parse(data).root_node)


def signature(shown, m):
    raws, ret = (m["raw"] or [[], ""])[:2]
    return f"{shown}({', '.join(raws)})" + (f": {ret}" if ret else "")
