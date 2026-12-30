"""TypeScript and JavaScript extractor: one source file in, the same plain dict shape java.py makes.

Classes, interfaces and enums become types. Each file also gets one "module" type that holds its top-level
functions, arrow functions assigned to consts, object-literal methods, inline route handlers and test cases,
so `export const createUser = catchAsync(async (req, res) => ...)` is a function like any class method.

Receiver expressions use java.py's small lists, plus a 5th element on "call" (the first string argument):
  ["none"] ["this"] ["super"] ["name",x] ["field",rx,name] ["call",rx,name,argc,arg0] ["new",T] ["cast",T]
  ["lit",T] ["other"]
"""
import hashlib
import os
import re

from . import sfc
from .grammar import Lazy
from .java import MAX_CHAIN, concat_parts, is_guard

_TS = Lazy("tree_sitter_typescript", "language_typescript")
_TSX = Lazy("tree_sitter_typescript", "language_tsx")

EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
HTTP_VERBS = {"get", "post", "put", "delete", "patch", "all", "options", "head", "del"}
FUNCS = {"arrow_function", "function_expression", "function", "generator_function"}
COND = {"if_statement", "ternary_expression", "switch_case", "switch_default", "catch_clause", "arrow_function",
        "function_expression", "while_statement"}
CLIENTISH = re.compile(r"(axios|http|client|api|request|fetch|got|agent|supertest|ky)$", re.I)
TEST_CALLS = {"it", "test", "fit", "xit"}
SUITE_CALLS = {"describe", "fdescribe", "xdescribe", "context", "suite"}


def is_source(path):
    return path.endswith(EXTS + sfc.EXTS) and not path.endswith((".d.ts", ".min.js", ".bundle.js"))


def is_test_path(path):
    p = path.replace("\\", "/")
    b = os.path.basename(p)
    return bool(re.search(r"[.-](spec|test|e2e-spec|e2e|test-utils?|test-helpers?|mock|mocks|fixtures?)\.[cm]?[jt]sx?$", b)) or "/__mocks__/" in p or "/__tests__/" in p or "/test/" in p or "/tests/" in p


def modname(path):
    """account.service.ts -> account-service; users/index.ts -> users-index."""
    b = os.path.basename(path)
    stem = re.sub(r"\.[cm]?[jt]sx?$", "", b)
    if stem == "index":
        stem = os.path.basename(os.path.dirname(path)) + "-index"
    return stem.replace(".", "-") or "module"  # Foo.vue is Foo-vue: Foo.ts may sit beside it


def _t(n):
    return n.text.decode("utf8", "replace") if n is not None else ""


PRISMA_RET = {"findFirst": "{} | null", "findUnique": "{} | null", "findFirstOrThrow": "{}", "findUniqueOrThrow": "{}",
              "findMany": "{}[]", "create": "{}", "update": "{}", "upsert": "{}", "delete": "{}", "count": "number",
              "createMany": "Prisma.BatchPayload", "updateMany": "Prisma.BatchPayload", "deleteMany": "Prisma.BatchPayload"}


def infer_ret(vals, is_async):
    """Return type of an unannotated function, from its return statements, only when it is plain:
    no value -> void, all boolean expressions -> boolean, all string/number literals, or one Prisma model call."""
    def one(v):
        while v is not None and v.type in ("await_expression", "parenthesized_expression", "as_expression", "non_null_expression"):
            v = v.named_children[0] if v.named_children else None
        if v is None:
            return None
        t = v.type
        if t in ("true", "false") or t == "unary_expression" and _t(v).startswith("!") or \
                t == "binary_expression" and re.search(r"^(===|!==|==|!=|<=|>=|<|>|&&|\|\||instanceof|in)$",
                                                        _t(v.child_by_field_name("operator") or v)):
            return "boolean"
        if t == "call_expression":
            fn = v.child_by_field_name("function")
            ft = _t(fn) if fn is not None else ""
            if re.search(r"\.(some|every|includes|startsWith|endsWith|has|test|isArray)$", ft) or re.fullmatch(r"(isNil|isEmpty|isNumber|isString|isBoolean)", ft):
                return "boolean"
            pm = re.fullmatch(r"this\.\w*prisma\w*\.(\w+)\.(\w+)", ft, re.I)
            if pm and pm.group(2) in PRISMA_RET:
                return PRISMA_RET[pm.group(2)].format(pm.group(1)[:1].upper() + pm.group(1)[1:])
        if t in ("string", "template_string"):
            return "string"
        if t == "number":
            return "number"
        return None
    if not vals:
        r = "void"
    else:
        ts_ = {one(v) for v in vals}
        if len(ts_) != 1 or None in ts_:
            return None
        r = ts_.pop()
    return f"Promise<{r}>" if is_async else r


def norm_type(n):
    """Type annotation node or text -> a plain type string: 'User | null' -> 'User', 'readonly X[]' -> 'X[]'."""
    s = _t(n) if not isinstance(n, str) else n
    s = s.strip()
    if s.startswith(":"):
        s = s[1:].strip()
    s = re.sub(r"^readonly\s+", "", s)
    if "|" in s and "<" not in s.split("|")[0]:
        parts = [p.strip() for p in s.split("|") if p.strip() and p.strip() not in ("null", "undefined", "void")]
        s = parts[0] if len(parts) == 1 else s
    if re.fullmatch(r"[\w$.]+(\[[^\[\]]+\])+", s) and re.search(r"\[['\"\d]", s):  # indexed access: Cache['stores'][0] -> Cache
        return re.split(r"\[", s)[0].strip()
    return re.sub(r"\s+", " ", s)[:400]


def _strs(n):
    """A string, or every string a ternary can give, as 'a | b'. None when any branch isn't a string."""
    while n is not None and n.type == "parenthesized_expression" and n.named_children:
        n = n.named_children[0]
    if n is not None and n.type == "ternary_expression":
        a, b = _strs(n.child_by_field_name("consequence")), _strs(n.child_by_field_name("alternative"))
        if a is None or b is None:
            return None
        out = []
        for x in (a + " | " + b).split(" | "):
            if x not in out:
                out.append(x)
        return " | ".join(out)
    return _str(n)


def _every(n, types):
    """Every node of these types under n, functions and classes included."""
    out, st = [], [n]
    while st:
        x = st.pop()
        if x.type in types:
            out.append(x)
        st.extend(reversed(x.named_children))
    return out


def _descend(n, typ):
    """Every node of a type under n, not entering nested functions or classes."""
    if n is None:
        return
    st = list(reversed(n.named_children))
    while st:
        x = st.pop()
        if x.type == typ:
            yield x
        if x.type not in ("arrow_function", "function_expression", "function_declaration", "class", "class_declaration"):
            st.extend(reversed(x.named_children))


def _str(n):
    """String or template literal -> text, with ${x} written {x}. None for anything else."""
    if n is None:
        return None
    if n.type == "string":
        return "".join(_t(c) for c in n.named_children if c.type in ("string_fragment", "escape_sequence"))
    if n.type == "template_string":
        out = []
        for c in n.named_children:
            if c.type == "template_substitution":
                inner = c.named_children[0] if c.named_children else None
                out.append("{" + (_t(inner) if inner is not None else "") + "}")
            elif c.type in ("string_fragment", "escape_sequence"):
                out.append(_t(c))
        if not n.named_children:
            return _t(n)[1:-1]
        # tree-sitter keeps literal text between substitutions only as unnamed pieces: rebuild from source
        raw = _t(n)[1:-1]
        return re.sub(r"\$\{([^}]*)\}", lambda m: "{" + re.sub(r"\s+", " ", m.group(1)).strip() + "}", raw)
    if n.type == "binary_expression" and _t(n.child_by_field_name("operator")) == "+":
        parts = []
        for side in concat_parts(n):
            v = _str(side)
            parts.append(v if v is not None else "{" + _t(side) + "}")
        return "".join(parts)
    return None


def _value(n):
    """Decorator argument -> str, list, dict of simple values, or raw text."""
    if n is None:
        return None
    s = _str(n)
    if s is not None:
        return s
    if n.type == "array":
        return [_value(c) for c in n.named_children if c.type != "comment"]
    if n.type == "object":
        d = {}
        for p in n.named_children:
            if p.type == "pair":
                d[_t(p.child_by_field_name("key")).strip("'\"")] = _value(p.child_by_field_name("value"))
        return d
    return _t(n)[:80]


def _decorator(d):
    """@Get(':id') -> ['Get', {'value': ':id'}]; @Controller({path: 'x'}) -> ['Controller', {'path': 'x'}]."""
    e = d.named_children[0] if d.named_children else None
    if e is None:
        return None
    if e.type == "call_expression":
        fn = e.child_by_field_name("function")
        name = _t(fn).split(".")[-1]
        args = {}
        al = e.child_by_field_name("arguments")
        vals = [c for c in al.named_children if c.type != "comment"] if al is not None else []
        for i, c in enumerate(vals):
            v = _value(c)
            if isinstance(v, dict) and i == 0:
                args.update(v)
            elif i == 0:
                args["value"] = v
            else:
                args[f"arg{i}"] = v
        return [name, args]
    return [_t(e).split(".")[-1], {}]


def _doc(n):
    p = n.prev_sibling
    while p is not None and p.type == "decorator":
        p = p.prev_sibling
    if p is None or p.type != "comment":
        if n.parent is not None and n.parent.type == "export_statement":
            return _doc(n.parent)
        return ""
    txt = _t(p)
    if not txt.startswith("/**"):
        return ""
    txt = re.sub(r"^/\*\*|\*/$", "", txt)
    lines = [re.sub(r"^\s*\*\s?", "", l) for l in txt.splitlines()]
    body = " ".join(l.strip() for l in lines if l.strip() and not l.strip().startswith("@"))
    m = re.match(r"(.+?[.!?])(\s|$)", body)
    return (m.group(1) if m else body)[:160]


def rx(n, d=0):
    if n is None:
        return ["none"]
    if d > MAX_CHAIN:
        return ["other"]
    ty = n.type
    if ty in ("identifier", "shorthand_property_identifier"):
        return ["name", _t(n)]
    if ty == "this":
        return ["this"]
    if ty == "super":
        return ["super"]
    if ty == "member_expression":
        return ["field", rx(n.child_by_field_name("object"), d + 1), _t(n.child_by_field_name("property"))]
    if ty == "call_expression":
        fn = n.child_by_field_name("function")
        args = n.child_by_field_name("arguments")
        argc = len(args.named_children) if args is not None and args.type == "arguments" else 0
        a0 = _str(args.named_children[0]) if args is not None and args.type == "arguments" and args.named_children else None
        if fn is not None and fn.type == "member_expression":
            return ["call", rx(fn.child_by_field_name("object"), d + 1), _t(fn.child_by_field_name("property")), argc, a0]
        if fn is not None and fn.type == "identifier":
            return ["call", ["none"], _t(fn), argc, a0]
        return ["other"]
    if ty == "new_expression":
        return ["new", _t(n.child_by_field_name("constructor"))]
    if ty in ("await_expression", "non_null_expression", "parenthesized_expression") and n.named_children:
        return rx(n.named_children[0], d + 1)
    if ty in ("as_expression", "satisfies_expression") and len(n.named_children) >= 2:
        t = norm_type(n.named_children[1])
        return ["cast", t] if t and t not in ("any", "unknown") else rx(n.named_children[0], d + 1)
    if ty in ("string", "template_string"):
        return ["lit", "String"]
    return ["other"]


def _arg0(args):
    if args is None or not args.named_children:
        return None
    a = args.named_children[0]
    s = _str(a)
    if s is not None:
        return ["str", s]
    if a.type == "identifier":
        return ["name", _t(a)]
    if a.type == "member_expression":
        return ["name", _t(a.child_by_field_name("property")), _t(a)]
    return None


def _args(args):
    if args is None:
        return []
    out = []
    for a in args.named_children[:6]:
        if a.type in ("number",):
            out.append(["lit", "number"])
        elif a.type in ("true", "false"):
            out.append(["lit", "boolean"])
        elif a.type in FUNCS:
            out.append(["fn"])
        elif a.type == "object":
            out.append(["obj", {k: v for k, v in (_value(a) or {}).items() if isinstance(v, str)}])
        else:
            out.append(rx(a))
    return out


def _params(fps):
    out = []
    if fps is None:
        return out
    if fps.type == "identifier":  # x => ...
        return [["", _t(fps), []]]
    for p in fps.named_children:
        if p.type in ("required_parameter", "optional_parameter"):
            pat = p.child_by_field_name("pattern")
            ty = p.child_by_field_name("type")
            name = _t(pat) if pat is not None else ""
            if pat is not None and pat.type in ("object_pattern", "array_pattern"):
                name = re.sub(r"\s+", " ", name)[:200]
            elif pat is not None and pat.type == "rest_pattern":
                name = "..." + _t(pat.named_children[0]) if pat.named_children else name
            decs = [x for x in (_decorator(d) for d in p.children if d.type == "decorator") if x]
            raw = re.sub(r"\s+", " ", _t(ty)).lstrip(": ").strip() if ty is not None else ""
            out.append([norm_type(ty) if ty is not None else "", name + ("?" if p.type == "optional_parameter" else ""),
                        [d[0] for d in decs], [d for d in decs if d[1]], raw])
        elif p.type in ("identifier",):
            out.append(["", _t(p), []])
        elif p.type == "assignment_pattern":
            out.append(["", _t(p.child_by_field_name("left")) + "?", []])
        elif p.type in ("object_pattern", "array_pattern"):
            out.append(["", re.sub(r"\s+", " ", _t(p))[:200], []])
        elif p.type == "rest_pattern":
            out.append(["", "..." + (_t(p.named_children[0]) if p.named_children else ""), []])
    return out


def _fn_parts(f):
    """A function-ish node -> (params node, return type node, body node)."""
    params = f.child_by_field_name("parameters") or f.child_by_field_name("parameter")
    return params, f.child_by_field_name("return_type"), f.child_by_field_name("body")


class Ext:
    """One file's walk."""

    def __init__(self, path, data):
        self.path = path
        self.data = data
        self.mod = {"name": modname(path), "kind": "module", "line": 1, "end": 1, "annots": [], "mods": [], "doc": "",
                    "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}, "vals": {}}
        self.types = []
        self.out = {"path": path, "lang": "ts", "package": "", "imports": [], "static_imports": [], "rawimports": [],
                    "exports": {}, "reexports": [], "default": None, "routes": [], "mounts": [], "appconf": {},
                    "models": {}, "objmembers": {}, "pages": [], "types": self.types}
        self.test = is_test_path(path)
        self._names = {}
        self.sfc = None   # (component name, setup script) of a .vue or .svelte file

    # ---------- functions ----------
    def uniq(self, name):
        k = self._names.get(name, 0)
        self._names[name] = k + 1
        return name if not k else f"{name}~{k + 1}"

    def method(self, name, node, fnode, annots=(), mods=(), owner_fields=None, inherit_locals=None, extra=None):
        """fnode: a function-like node (method_definition, arrow_function, function_declaration ...)."""
        params_n, ret_n, body = _fn_parts(fnode) if fnode is not None else (None, None, None)
        params = _params(params_n)
        b = _Body(self)
        if inherit_locals:
            b.locals.update(inherit_locals)
        for p in params:
            if p[0]:
                b.locals.setdefault(p[1].rstrip("?").lstrip("."), p[0])
        if body is not None:
            if body.type == "statement_block":
                b.walk(body, body)
            else:  # expression body: x => foo(x)
                b.walk(body, body)
        mods = list(mods)
        for c in (fnode.children if fnode is not None else []):
            if c.type in ("async", "static", "get", "set", "abstract", "readonly", "override"):
                mods.append(c.type)
            elif c.type == "accessibility_modifier":
                mods.append(_t(c))
        ret = norm_type(ret_n) if ret_n is not None else ""
        if not ret and body is not None and body.type != "statement_block" and fnode.type == "arrow_function":
            ret = ""
        text = node.text
        acc = False
        if ("get" in mods or "set" in mods) and body is not None and body.type == "statement_block":
            stmts = [s for s in body.named_children if s.type != "comment"]
            acc = len(stmts) == 1 and bool(re.match(r"^(return\s+this\.[\w$#]+\s*;?|this\.[\w$#]+\s*=\s*\w+\s*;?)$", _t(stmts[0]).strip()))
        m = {"name": name, "ret": ret, "params": params, "annots": list(annots), "mods": mods,
             "sk": name + "(" + ",".join(p[1].rstrip("?") for p in params) + ")",
             "line": node.start_point[0] + 1, "end": node.end_point[0] + 1, "doc": _doc(node),
             "calls": b.calls, "refs": [r for r in b.refs if r[0] not in b.locals], "locals": b.locals, "throws": sorted(set(b.throws)), "abstract": body is None,
             "acc": acc, "hash": hashlib.sha1(text).hexdigest()[:10], "loc": node.end_point[0] - node.start_point[0] + 1}
        if not ret and body is not None and fnode is not None and fnode.type != "arrow_function":
            it = infer_ret(b.rvals if body.type == "statement_block" else [body], "async" in mods)
            if it:
                m["iret"] = it
        if not ret and body is not None:
            rr = b.returns[:1] if body.type == "statement_block" else [rx(body)]
            if rr and rr[0][0] not in ("other", "lit"):
                m["retrx"] = rr[0]
        if body is not None:  # a function that just returns a constant string: event names, queue names
            st = [x for x in body.named_children if x.type != "comment"] if body.type == "statement_block" else []
            rv = (st[0].named_children[0] if len(st) == 1 and st[0].type == "return_statement" and st[0].named_children
                  else body if body.type in ("string", "template_string") else None)
            if rv is not None and rv.type in ("string", "template_string", "identifier", "member_expression"):
                m["retstr"] = _str(rv) if rv.type in ("string", "template_string") else "{" + _t(rv) + "}"
            elif body.type == "statement_block":  # every return is a string: the first, with local string constants filled in
                rets = [r.named_children[0] if r.named_children else None for r in _descend(body, "return_statement")]
                if rets and all(r is not None and r.type in ("string", "template_string") for r in rets):
                    loc = {}
                    for d in _descend(body, "variable_declarator"):
                        v = _strs(d.child_by_field_name("value"))
                        if v is not None and " | " not in v:
                            loc[_t(d.child_by_field_name("name"))] = v
                    m["retstr"] = re.sub(r"\{([\w$]+)\}", lambda mm: loc.get(mm.group(1), mm.group(0)), _str(rets[0]))
        if extra:
            m.update(extra)
        return m

    def inner_fn(self, v):
        """value of `const x = ...`: the function it defines, unwrapping wrappers like catchAsync(async (req, res) => ...)."""
        if v is None:
            return None
        if v.type in FUNCS:
            return v
        if v.type in ("call_expression",):
            args = v.child_by_field_name("arguments")
            fns = [a for a in (args.named_children if args is not None else []) if a.type in FUNCS]
            fn = v.child_by_field_name("function")
            if len(fns) == 1 and not (fn is not None and _t(fn).split(".")[-1] in ("model", "define", "Router", "Schema")):
                return fns[0]
        if v.type in ("as_expression", "satisfies_expression", "parenthesized_expression") and v.named_children:
            return self.inner_fn(v.named_children[0])
        return None

    # ---------- top level ----------
    def run(self, root):
        top = _Body(self)  # code that runs when the module loads
        self.top = top
        for c in root.named_children:
            self.stmt(c, top, exported=False)
        if top.calls or top.refs:
            self.mod["methods"].append({"name": "<module>", "ret": "", "params": [], "annots": [], "mods": [],
                                        "sk": "<module>()", "line": 1, "end": root.end_point[0] + 1, "doc": "",
                                        "calls": top.calls, "refs": [r for r in top.refs if r[0] not in top.locals], "locals": top.locals, "throws": [], "abstract": False,
                                        "acc": False, "hash": "", "loc": 0, "toplevel": True})
        if b"component" in self.data or b"element" in self.data:
            self.pages(root)
        self.mod["end"] = root.end_point[0] + 1
        self.mod["vals"].update({k: v for k, v in top.locals.items() if k not in self.mod["vals"]})
        self.types.append(self.mod)
        return self.out

    def pages(self, root):
        """{ path: '/login', component: Login | () => import('./Login.vue') } and <Route path="/login" element={<Login/>}/>:
        the component a client-side router shows at a path, with the paths of the routes it is nested in."""
        def of(n):
            """(path, component) of a route object or a <Route> element"""
            if n.type == "object":
                kv = {_t(p.child_by_field_name("key")).strip("'\""): p.child_by_field_name("value") for p in n.named_children if p.type == "pair"}
            else:
                kv = {}
                for a in n.named_children:
                    if a.type == "jsx_attribute" and len(a.named_children) > 1:
                        v = a.named_children[-1]
                        kv[_t(a.named_children[0])] = v.named_children[0] if v.type == "jsx_expression" and v.named_children else v
            return kv.get("path"), next((kv[k] for k in ("component", "element", "Component") if k in kv), None), kv

        for n in _every(root, ("object", "jsx_self_closing_element", "jsx_opening_element")):
            if n.type != "object" and _t(n.child_by_field_name("name")) != "Route":
                continue
            path, comp, kv = of(n)
            if comp is None or (path is None or _str(path) is None) and not (n.type != "object" and "index" in _t(n)):
                continue
            imp = next((_str(c.child_by_field_name("arguments").named_children[0]) for c in _every(comp, ("call_expression",))
                        if _t(c.child_by_field_name("function")) == "import" and c.child_by_field_name("arguments").named_children), None)
            if imp:
                ref = ["imp", imp]
            elif comp.type == "identifier":
                ref = ["name", _t(comp)]
            elif comp.type in ("jsx_self_closing_element", "jsx_element"):
                e = comp if comp.type == "jsx_self_closing_element" else comp.named_children[0]
                ref = ["name", _t(e.child_by_field_name("name"))]
            else:
                continue
            full, up = _str(path) if path is not None else "", n.parent.parent if n.type == "jsx_opening_element" else n.parent
            while up is not None and not full.startswith("/"):
                o = up if up.type == "object" else up.named_children[0] if up.type == "jsx_element" and up.named_children else None
                if o is not None and (o.type == "object" or _t(o.child_by_field_name("name")) == "Route"):
                    above = _str(of(o)[0]) if of(o)[0] is not None else None
                    if above:
                        full = above.rstrip("/") + "/" + full
                up = up.parent
            self.out["pages"].append(["/" + full.strip("/"), ref])

    def stmt(self, c, top, exported, decorators=()):
        ty = c.type
        if ty == "import_statement":
            self.imp(c)
        elif ty == "export_statement":
            self.export(c, top)
        elif ty in ("class_declaration", "abstract_class_declaration", "class"):
            self.cls(c, decorators)
        elif ty in ("interface_declaration",):
            self.iface(c)
        elif ty == "enum_declaration":
            self.enum(c)
        elif ty in ("function_declaration", "generator_function_declaration", "function_signature"):
            if ty == "function_signature":
                return
            name = _t(c.child_by_field_name("name"))
            self.mod["methods"].append(self.method(self.uniq(name), c, c))
        elif ty in ("lexical_declaration", "variable_declaration"):
            for d in c.named_children:
                if d.type == "variable_declarator":
                    self.var(d, c, top)
        elif ty == "expression_statement":
            e = c.named_children[0] if c.named_children else None
            if e is not None and e.type == "assignment_expression":
                if self.assign(e, top):
                    return
            top.walk(c, c)
        elif ty in ("ambient_declaration", "module", "internal_module", "type_alias_declaration", "comment",
                    "empty_statement"):
            return
        else:
            top.walk(c, c)

    def imp(self, c):
        src = _str(c.child_by_field_name("source"))
        if src is None:
            return
        clause = next((x for x in c.named_children if x.type == "import_clause"), None)
        if clause is None:
            return
        for x in clause.named_children:
            if x.type == "identifier":
                self.out["rawimports"].append([_t(x), "default", src])
            elif x.type == "namespace_import":
                ids = [y for y in x.named_children if y.type == "identifier"]
                if ids:
                    self.out["rawimports"].append([_t(ids[0]), "*", src])
            elif x.type == "named_imports":
                for s in x.named_children:
                    if s.type == "import_specifier":
                        nm = _t(s.child_by_field_name("name"))
                        al = s.child_by_field_name("alias")
                        self.out["rawimports"].append([_t(al) if al is not None else nm, nm, src])

    def export(self, c, top):
        decs = [x for x in (_decorator(d) for d in c.children if d.type == "decorator") if x]
        d = c.child_by_field_name("declaration")
        src = _str(c.child_by_field_name("source"))
        if d is not None:
            names = []
            if d.type in ("class_declaration", "abstract_class_declaration", "function_declaration", "interface_declaration",
                          "enum_declaration", "generator_function_declaration"):
                names = [_t(d.child_by_field_name("name"))]
            elif d.type in ("lexical_declaration", "variable_declaration"):
                names = [_t(v.child_by_field_name("name")) for v in d.named_children if v.type == "variable_declarator"]
            for n in names:
                self.out["exports"][n] = n
            is_default = any(ch.type == "default" for ch in c.children)
            if is_default and names:
                self.out["default"] = ["name", names[0]]
            self.stmt(d, top, True, decs)
            return
        clause = next((x for x in c.named_children if x.type == "export_clause"), None)
        if clause is not None:
            for s in clause.named_children:
                if s.type == "export_specifier":
                    nm = _t(s.child_by_field_name("name"))
                    al = s.child_by_field_name("alias")
                    ex = _t(al) if al is not None else nm
                    if src is not None:
                        self.out["reexports"].append([ex, nm, src])
                    else:
                        self.out["exports"][ex] = nm
            return
        if src is not None:  # export * from './x'  /  export * as ns from './x'
            ns = next((x for x in c.named_children if x.type == "namespace_export"), None)
            self.out["reexports"].append([_t(ns.named_children[0]) if ns is not None and ns.named_children else "*", "*", src])
            return
        v = c.child_by_field_name("value")
        if v is not None:  # export default <expr>
            self.out["default"] = self.default_of(v, "default", top)

    def options_class(self, name, node, obj, sections):
        """An object whose functions share a `this` (a Vue options component, a Pinia store) as a class."""
        t = {"name": name, "kind": "class", "line": node.start_point[0] + 1, "end": node.end_point[0] + 1, "annots": [], "mods": [],
             "doc": _doc(node), "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}, "fannots": {}}

        def take(o, deep):
            for p in o.named_children:
                key = _t(p.child_by_field_name("key") or p.child_by_field_name("name")).strip("'\"")
                val = p.child_by_field_name("value")
                if p.type == "method_definition" or p.type == "pair" and self.inner_fn(val) is not None:
                    if not any(m["name"] == key for m in t["methods"]):
                        t["methods"].append(self.method(key, p, p if p.type == "method_definition" else self.inner_fn(val)))
                elif deep and p.type == "pair" and key in sections and val.type == "object":
                    take(val, False)
        take(obj, True)
        self.types.append(t)
        return name

    def store(self, name, v, decl):
        """const useCart = defineStore('cart', { actions } or () => { .. }): a function that returns the class CartStore."""
        args = v.child_by_field_name("arguments")
        a = args.named_children[-1] if args is not None and args.named_children else None
        if a is None or a.type not in FUNCS and a.type != "object":
            return False
        cname = sfc.pascal(re.sub(r"^use(?=[A-Z])|Store$", "", name)) + "Store"
        m = self.method(self.uniq(name), decl, a if a.type in FUNCS else None)
        m.update(ret=cname, abstract=False)
        if a.type == "object":
            self.options_class(cname, v, a, ("actions", "getters"))
        else:
            body = a.child_by_field_name("body")
            self.options_class(cname, v, args, ())
            t = self.types[-1]
            t["methods"] = []
            for c in body.named_children if body is not None and body.type == "statement_block" else ():
                ds = [(c, c, c.child_by_field_name("name"))] if c.type == "function_declaration" else \
                    [(d, self.inner_fn(d.child_by_field_name("value")), d.child_by_field_name("name")) for d in c.named_children if d.type == "variable_declarator"]
                for d, fn, nm in ds:
                    if fn is not None:
                        t["methods"].append(self.method(_t(nm), d, fn, inherit_locals=m["locals"]))
            own = {x["name"] for x in t["methods"]}
            m["calls"] = [c for c in m["calls"] if not any(x["line"] <= c[3] <= x["end"] for x in t["methods"])]
            for c in (c for x in t["methods"] for c in x["calls"]):
                if c[1] == ["none"] and c[0] in own:
                    c[1] = ["this"]
        self.mod["methods"].append(m)
        return True

    def default_of(self, v, name, top):
        if self.sfc:
            o = v if v.type == "object" else next((a for a in v.child_by_field_name("arguments").named_children if a.type == "object"), None) \
                if v.type == "call_expression" else None
            if o is not None and not self.sfc[1]:
                return ["name", self.options_class(self.sfc[0], v, o, ("methods", "computed", "watch", "filters"))]
            if self.sfc[1]:  # beside a setup script it only holds options such as inheritAttrs
                return None
        if v.type == "identifier":
            return ["name", _t(v)]
        if v.type in ("class", "class_declaration"):
            cname = _t(v.child_by_field_name("name")) or modname(self.path).title().replace("-", "")
            self.cls(v, (), cname)
            return ["name", cname]
        if v.type == "new_expression":
            return ["new", _t(v.child_by_field_name("constructor"))]
        fn = self.inner_fn(v)
        if fn is not None:
            nm = self.uniq(name if name != "default" else "default")
            self.mod["methods"].append(self.method(nm, v, fn))
            return ["fn", nm]
        if v.type == "object":
            return ["obj", self.obj(v, None)]
        model = self.model_of(v)
        if model:
            return ["model", model]
        top.walk(v, v)
        r = rx(v)
        return ["rx", r]

    def obj(self, v, var):
        """Object literal of functions -> methods of the module, named by key. Returns {key: method name}."""
        members = {}
        for p in v.named_children:
            if p.type == "pair":
                key = _t(p.child_by_field_name("key")).strip("'\"")
                val = p.child_by_field_name("value")
                fn = self.inner_fn(val)
                if fn is not None:
                    nm = self.uniq(key)
                    self.mod["methods"].append(self.method(nm, p, fn))
                    members[key] = nm
                elif val is not None and val.type == "call_expression" and _t(val.child_by_field_name("function")) == "require":
                    a = val.child_by_field_name("arguments")
                    src = _str(a.named_children[0]) if a is not None and a.named_children else None
                    if src:
                        self.out["reexports"].append([key, "default", src])
                elif val is not None and val.type == "identifier":
                    members[key] = _t(val)
                elif val is not None and val.type == "member_expression":
                    members[key] = _t(val)
            elif p.type == "method_definition":
                key = _t(p.child_by_field_name("name"))
                nm = self.uniq(key)
                self.mod["methods"].append(self.method(nm, p, p))
                members[key] = nm
            elif p.type == "shorthand_property_identifier":
                members[_t(p)] = _t(p)
        if var:
            self.out["objmembers"][var] = members
        return members

    def model_of(self, v):
        """mongoose.model('User', schema) / model<IUser>('User', s) / sequelize.define('user', ...) -> 'User'."""
        if v is None or v.type != "call_expression":
            return None
        fn = v.child_by_field_name("function")
        nm = _t(fn).split(".")[-1].split("<")[0]
        if nm in ("model", "define"):
            args = v.child_by_field_name("arguments")
            if args is not None and args.named_children:
                s = _str(args.named_children[0])
                if s:
                    return s
        return None

    def var(self, d, decl, top):
        name_n = d.child_by_field_name("name")
        v = d.child_by_field_name("value")
        ty = d.child_by_field_name("type")
        if name_n is None:
            return
        if name_n.type == "object_pattern" and v is not None:  # const { a, b } = require('./x')
            if v.type == "call_expression" and _t(v.child_by_field_name("function")) == "require":
                args = v.child_by_field_name("arguments")
                src = _str(args.named_children[0]) if args is not None and args.named_children else None
                if src:
                    for p in name_n.named_children:
                        if p.type == "shorthand_property_identifier_pattern":
                            self.out["rawimports"].append([_t(p), _t(p), src])
                        elif p.type == "pair_pattern":
                            self.out["rawimports"].append([_t(p.child_by_field_name("value")), _t(p.child_by_field_name("key")), src])
                    return
            top.walk(v, v)
            return
        name = _t(name_n)
        if v is not None and v.type == "call_expression" and _t(v.child_by_field_name("function")) == "require":
            args = v.child_by_field_name("arguments")
            src = _str(args.named_children[0]) if args is not None and args.named_children else None
            if src:
                self.out["rawimports"].append([name, "default", src])
                return
        if v is not None and v.type == "member_expression":
            o = v.child_by_field_name("object")
            if o is not None and o.type == "call_expression" and _t(o.child_by_field_name("function")) == "require":
                args = o.child_by_field_name("arguments")
                src = _str(args.named_children[0]) if args is not None and args.named_children else None
                if src:
                    self.out["rawimports"].append([name, _t(v.child_by_field_name("property")), src])
                    return
        if v is not None and v.type == "call_expression" and _t(v.child_by_field_name("function")) == "defineStore" and self.store(name, v, decl):
            return
        m = re.match(r"(?:defineAsyncComponent|(?:React\.)?lazy)\b.*?\bimport\(\s*(?:/\*.*?\*/\s*)?[\"']([^\"']+)[\"']", _t(v), re.S) if v is not None and v.type == "call_expression" else None
        if m:
            self.out["rawimports"].append([name, "default", m.group(1)])
            return
        fn = self.inner_fn(v)
        if fn is not None:
            self.mod["methods"].append(self.method(self.uniq(name), decl if decl.parent is None or decl.parent.type != "export_statement" else decl.parent, fn))
            return
        if v is not None and v.type == "object" and any(
                (p.type == "pair" and self.inner_fn(p.child_by_field_name("value")) is not None) or p.type == "method_definition"
                for p in v.named_children):
            self.obj(v, name)
            return
        model = self.model_of(v)
        if model:
            self.out["models"][name] = model
        if v is not None and v.type in ("class",):
            self.cls(v, (), name)
            return
        if ty is not None:
            self.mod["fields"][name] = norm_type(ty)
        elif v is not None and v.type == "new_expression":
            self.mod["fields"][name] = _t(v.child_by_field_name("constructor"))
        elif v is not None:
            self.mod["vals"][name] = rx(v)
        if v is not None:
            s = _str(v)
            if s is not None and decl.children and _t(decl.children[0]) == "const":
                self.mod["consts"][name] = s
            top.walk(v, v)

    def assign(self, e, top):
        """module.exports = ..., exports.x = ..., schema.statics.x = function, Model.prototype.x = function."""
        left, right = e.child_by_field_name("left"), e.child_by_field_name("right")
        lt = _t(left)
        if lt in ("module.exports", "exports"):
            self.out["default"] = self.default_of(right, "default", top)
            if self.out["default"] and self.out["default"][0] == "obj":
                for k, v in self.out["default"][1].items():
                    self.out["exports"].setdefault(k, v)
            return True
        m = re.match(r"^(?:module\.)?exports\.([\w$]+)$", lt)
        if m:
            fn = self.inner_fn(right)
            if fn is not None:
                self.mod["methods"].append(self.method(self.uniq(m.group(1)), e, fn))
                self.out["exports"][m.group(1)] = m.group(1)
            elif right is not None and right.type == "identifier":
                self.out["exports"][m.group(1)] = _t(right)
            elif right is not None and right.type == "call_expression" and _t(right.child_by_field_name("function")) == "require":
                a = right.child_by_field_name("arguments")
                src = _str(a.named_children[0]) if a is not None and a.named_children else None
                if src:
                    self.out["reexports"].append([m.group(1), "default", src])
            else:
                top.walk(right, right)
            return True
        m = re.match(r"^[\w$]+\.(statics|methods|prototype|query)\.([\w$]+)$", lt)
        if m:
            fn = self.inner_fn(right)
            if fn is not None:
                self.mod["methods"].append(self.method(self.uniq(m.group(2)), e, fn, extra={"schema": m.group(1)}))
                return True
        return False

    # ---------- types ----------
    def heritage(self, c, t):
        for h in c.named_children:
            if h.type == "class_heritage":
                for x in h.named_children:
                    if x.type == "extends_clause":
                        v = x.child_by_field_name("value")
                        if v is not None:
                            t["extends"].append(_t(v) if v.type != "call_expression" else _t(v.child_by_field_name("function")) + "(" +
                                                ",".join(_t(a) for a in v.child_by_field_name("arguments").named_children) + ")")
                    elif x.type == "implements_clause":
                        t["implements"] += [_t(y) for y in x.named_children]
            elif h.type == "extends_type_clause":
                t["extends"] += [_t(y) for y in h.named_children]

    def cls(self, c, decorators=(), name=None):
        name = name or _t(c.child_by_field_name("name")) or "Anonymous"
        decs = list(decorators) + [x for x in (_decorator(d) for d in c.children if d.type == "decorator") if x]
        t = {"name": name, "kind": "class", "line": c.start_point[0] + 1, "end": c.end_point[0] + 1, "annots": decs,
             "mods": ["abstract"] if c.type == "abstract_class_declaration" else [], "doc": _doc(c),
             "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}, "fannots": {}}
        self.heritage(c, t)
        # Nest @Module({ providers: [{ provide: X, useFactory: (a: A) => ... }] }): the factory runs at startup
        dnodes = [d for d in c.children if d.type == "decorator"]
        if c.parent is not None and c.parent.type == "export_statement":
            dnodes += [d for d in c.parent.children if d.type == "decorator"]
        for d in dnodes:
            for pr in _descend(d, "pair"):
                if _t(pr.child_by_field_name("key")) != "useFactory":
                    continue
                fn = self.inner_fn(pr.child_by_field_name("value"))
                if fn is None:
                    continue
                sib = {_t(q.child_by_field_name("key")): q.child_by_field_name("value") for q in pr.parent.named_children if q.type == "pair"}
                prov = sib.get("provide")
                pname = (_str(prov) if prov is not None and prov.type in ("string", "template_string") else _t(prov)) if prov is not None else "provider"
                t["methods"].append(self.method(f"useFactory[{pname}]", pr, fn, extra={"factory": pname}))
        body = c.child_by_field_name("body")
        pending = []
        sigs = set()
        impl_names = set()
        if body is not None:
            for m in body.named_children:
                if m.type == "method_definition" and m.child_by_field_name("body") is not None:
                    impl_names.add(_t(m.child_by_field_name("name")))
        for m in (body.named_children if body is not None else []):
            if m.type == "decorator":
                d = _decorator(m)
                if d:
                    pending.append(d)
                continue
            decs_here = pending + [x for x in (_decorator(d) for d in m.children if d.type == "decorator") if x]
            pending = []
            if m.type in ("method_definition", "abstract_method_signature", "method_signature"):
                mname = _t(m.child_by_field_name("name"))
                if m.child_by_field_name("body") is None and mname in impl_names:
                    continue  # overload signature
                if mname == "constructor":
                    params_n = m.child_by_field_name("parameters")
                    for p in (params_n.named_children if params_n is not None else []):
                        if p.type in ("required_parameter", "optional_parameter") and any(
                                x.type in ("accessibility_modifier", "readonly") for x in p.children):
                            pn = _t(p.child_by_field_name("pattern"))
                            ty = p.child_by_field_name("type")
                            t["fields"][pn] = norm_type(ty) if ty is not None else ""
                            pd = [x for x in (_decorator(d) for d in p.children if d.type == "decorator") if x]
                            if pd:
                                t["fannots"][pn] = pd
                        elif p.type in ("required_parameter",):  # plain param with an injection decorator
                            pd = [x for x in (_decorator(d) for d in p.children if d.type == "decorator") if x]
                            if pd:
                                t["fannots"][_t(p.child_by_field_name("pattern"))] = pd
                    meth = self.method("<init>", m, m, decs_here)

                    # this.x = new Y() / this.x = param: field types from the constructor body
                    for k, v in meth["locals"].items():
                        if k.startswith("this.") and k[5:] not in t["fields"]:
                            t["fields"][k[5:]] = v if isinstance(v, str) else ""
                            if not isinstance(v, str):
                                t.setdefault("fvals", {})[k[5:]] = v
                    t["methods"].append(meth)
                else:
                    if mname in sigs:
                        continue
                    sigs.add(mname)
                    t["methods"].append(self.method(mname, m, m, decs_here))
            elif m.type in ("public_field_definition", "field_definition"):
                fname = _t(m.child_by_field_name("name") or m.child_by_field_name("property"))
                v = m.child_by_field_name("value")
                fn = self.inner_fn(v)
                mods = [x.type if x.type != "accessibility_modifier" else _t(x) for x in m.children
                        if x.type in ("static", "readonly", "accessibility_modifier")]
                if fn is not None:
                    t["methods"].append(self.method(fname, m, fn, decs_here, mods))
                    continue
                ty = m.child_by_field_name("type")
                if decs_here:
                    t["fannots"][fname] = decs_here
                if any(x.type == "?" for x in m.children):
                    t.setdefault("fopt", []).append(fname)
                if ty is not None:
                    t.setdefault("fraw", {})[fname] = re.sub(r"\s+", " ", _t(ty)).lstrip(": ").strip()[:60]
                    t["fields"][fname] = norm_type(ty)
                elif v is not None and v.type == "new_expression":
                    t["fields"][fname] = _t(v.child_by_field_name("constructor"))
                else:
                    t["fields"][fname] = ""
                    if v is not None:
                        t.setdefault("fvals", {})[fname] = rx(v)
                s = _strs(v) if v is not None else None
                if s is not None and ("readonly" in mods or "static" in mods):
                    t["consts"][fname] = s
            elif m.type in ("property_signature", "index_signature"):
                pn = m.child_by_field_name("name")
                if pn is not None:
                    ty = m.child_by_field_name("type")
                    t["fields"][_t(pn)] = norm_type(ty) if ty is not None else ""
            elif m.type == "class_static_block":
                pass
        # a field only ever set to strings (this.apiUrl = '...' in a constructor or init hook): its values
        assigned = {}
        for a in _descend(body, "assignment_expression"):
            lft = a.child_by_field_name("left")
            if lft is not None and lft.type == "member_expression" and _t(lft.child_by_field_name("object")) == "this":
                assigned.setdefault(_t(lft.child_by_field_name("property")), []).append(_strs(a.child_by_field_name("right")))
        for fk, vs in assigned.items():
            if None not in vs and fk not in t["consts"] and fk not in t.get("fvals", {}):
                t["consts"][fk] = " | ".join(dict.fromkeys(" | ".join(vs).split(" | ")))
        self.types.append(t)
        return t

    def iface(self, c):
        name = _t(c.child_by_field_name("name"))
        t = {"name": name, "kind": "interface", "line": c.start_point[0] + 1, "end": c.end_point[0] + 1, "annots": [],
             "mods": [], "doc": _doc(c), "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}}
        self.heritage(c, t)
        body = c.child_by_field_name("body")
        for m in (body.named_children if body is not None else []):
            if m.type == "method_signature":
                t["methods"].append(self.method(_t(m.child_by_field_name("name")), m, m))
            elif m.type == "property_signature":
                pn = m.child_by_field_name("name")
                ty = m.child_by_field_name("type")
                if ty is not None and ty.named_children and ty.named_children[0].type == "function_type":
                    ft = ty.named_children[0]
                    params = _params(ft.child_by_field_name("parameters"))
                    rt = ft.child_by_field_name("return_type")
                    t["methods"].append({"name": _t(pn), "ret": norm_type(rt) if rt is not None else "", "params": params,
                                         "annots": [], "mods": [], "sk": _t(pn) + "(" + ",".join(p[1] for p in params) + ")",
                                         "line": m.start_point[0] + 1, "end": m.end_point[0] + 1, "doc": _doc(m), "calls": [],
                                         "locals": {}, "throws": [], "abstract": True, "acc": False, "hash": "", "loc": 1})
                elif pn is not None:
                    t["fields"][_t(pn)] = norm_type(ty) if ty is not None else ""
                    if any(x.type == "?" for x in m.children):
                        t.setdefault("fopt", []).append(_t(pn))
                    if ty is not None:
                        t.setdefault("fraw", {})[_t(pn)] = re.sub(r"\s+", " ", _t(ty)).lstrip(": ").strip()[:60]
        self.types.append(t)

    def enum(self, c):
        name = _t(c.child_by_field_name("name"))
        t = {"name": name, "kind": "enum", "line": c.start_point[0] + 1, "end": c.end_point[0] + 1, "annots": [],
             "mods": [], "doc": _doc(c), "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}}
        body = c.child_by_field_name("body")
        for m in (body.named_children if body is not None else []):
            if m.type in ("property_identifier", "enum_assignment"):
                n = m.child_by_field_name("name") if m.type == "enum_assignment" else m
                t["fields"][_t(n)] = name
                if m.type == "enum_assignment":
                    s = _str(m.child_by_field_name("value"))
                    if s is not None:
                        t["consts"][_t(n)] = s
        self.types.append(t)


class _Body:
    def __init__(self, ext):
        self.ext = ext
        self.calls, self.locals, self.throws, self.returns, self.rvals = [], {}, [], [], []
        self.refs = []  # names handed over as values: addEventListener("x", onDragEnd), { handler: save }

    @staticmethod
    def step(p, x, cond, req):
        """(conditional, names that must be truthy) for child x of p, given p's own: if (a && b === true) {...},
        for (x of list), a && call(). Carried down the walk: asking tree-sitter for parents is slow on deep trees."""
        ty = p.type
        if ty in COND or ty == "binary_expression":
            cond = cond or (1 if is_guard(p, x, ("&&", "||", "??")) else 0)
        if ty == "if_statement" and _within(x, p.child_by_field_name("consequence")):
            req = req + tuple(_truthy(p.child_by_field_name("condition")))
        elif ty == "for_in_statement" and _within(x, p.child_by_field_name("body")) and any(y.type == "of" for y in p.children):
            req = req + tuple(_truthy(p.child_by_field_name("right")))
        elif ty == "binary_expression" and p.child_by_field_name("operator").type == "&&" and _within(x, p.child_by_field_name("right")):
            req = req + tuple(_truthy(p.child_by_field_name("left")))
        elif ty in FUNCS:
            req = ()
        return cond, req

    def route(self, c, fn, stop):
        """X.get('/path', mw, handler) / X.route('/p').get(h) / fastify.route({method, url, handler}) -> a route.
        Returns True when the call was recorded as a route (its inline handler becomes its own function)."""
        if fn is None or fn.type != "member_expression":
            return False
        prop = _t(fn.child_by_field_name("property"))
        obj = fn.child_by_field_name("object")
        args = c.child_by_field_name("arguments")
        al = [a for a in (args.named_children if args is not None else []) if a.type != "comment"]
        verb, path, hargs, recv = None, None, [], obj
        def route_call(o):  # router.route('/x').get(h).post(h2): the .route(...) call under a chain of verbs
            while o is not None and o.type == "call_expression":
                f2 = o.child_by_field_name("function")
                if f2 is None or f2.type != "member_expression":
                    return None
                p2 = _t(f2.child_by_field_name("property"))
                if p2 == "route":
                    return o
                if p2 not in HTTP_VERBS:
                    return None
                o = f2.child_by_field_name("object")
            return None

        rc = route_call(obj) if prop in HTTP_VERBS else None
        if rc is not None and al:
            a2 = rc.child_by_field_name("arguments")
            path = _str(a2.named_children[0]) if a2 is not None and a2.named_children else None
            hargs, verb = al, prop
            recv = rc.child_by_field_name("function").child_by_field_name("object")
        elif prop in HTTP_VERBS and len(al) >= 2:
            path = _str(al[0])
            hargs = al[1:]
            verb = prop
        elif prop == "route" and len(al) == 1 and al[0].type == "object":  # fastify.route({ method, url, handler })
            d = {}
            for p in al[0].named_children:
                if p.type == "pair":
                    d[_t(p.child_by_field_name("key"))] = p.child_by_field_name("value")
            if "url" in d and "handler" in d:
                verb = (_value(d.get("method")) or "ANY")
                verb = verb[0] if isinstance(verb, list) and verb else verb
                path = _str(d["url"])
                hargs = [d["handler"]]
        if verb is None or path is None or not (path.startswith("/") or path in ("", "*")):
            return False
        while recv is not None and recv.type == "call_expression":  # app.route('/a').get(...).post(...)
            f3 = recv.child_by_field_name("function")
            recv = f3.child_by_field_name("object") if f3 is not None and f3.type == "member_expression" else None
        rname = _t(recv) if recv is not None else ""
        if CLIENTISH.search(rname.split(".")[-1]) or self.ext.test:
            return False
        handler = hargs[-1] if hargs else None
        if handler is None or handler.type not in FUNCS | {"identifier", "member_expression", "call_expression"}:
            return False
        hf = handler.child_by_field_name("function") if handler.type == "call_expression" else None
        if hf is not None and hf.type == "member_expression" and _t(hf.child_by_field_name("property")) == "bind":
            handler = hf.child_by_field_name("object")  # ctrl.create.bind(ctrl)
        elif handler.type == "call_expression" and handler.child_by_field_name("function") is not None:
            # asyncHandler(ctrl.create) or catchAsync(async (req,res) => ...): the wrapped function is the handler
            inner = [a for a in (handler.child_by_field_name("arguments").named_children or []) if a.type in FUNCS | {"identifier", "member_expression"}]
            if len(inner) == 1:
                handler = inner[0]
            elif not inner:
                return False
        verb = str(verb).upper() if str(verb).lower() != "del" else "DELETE"
        if verb == "ALL":
            verb = "ANY"
        line = c.start_point[0] + 1
        entry = {"recv": rx(recv) if recv is not None else ["none"], "verb": verb, "path": path, "line": line,
                 "mw": [_t(a)[:40] for a in hargs[:-1] if a.type != "object"]}
        if handler.type in FUNCS:
            nm = self.ext.uniq(f"<{verb} {path}>")
            self.ext.mod["methods"].append(self.ext.method(nm, c, handler, inherit_locals=dict(self.locals)))
            entry["handler"] = ["fn", nm]
        else:
            entry["handler"] = rx(handler)
        self.ext.out["routes"].append(entry)
        for a in hargs[:-1]:  # middleware: still code that runs for the route
            if a.type in FUNCS:
                self.walk(a, stop)
            elif a.type == "call_expression":
                self.walk(a, stop)
        return True

    def test_case(self, c, fn, stop):
        """it('does x', async () => ...) in a test file -> its own test function."""
        name = _t(fn)
        if name not in TEST_CALLS and name not in SUITE_CALLS and name not in ("beforeEach", "beforeAll"):
            return False
        args = c.child_by_field_name("arguments")
        al = args.named_children if args is not None else []
        body = next((a for a in al if a.type in FUNCS), None)
        if body is None:
            return False
        title = _str(al[0]) if al and _str(al[0]) is not None else name
        if name in SUITE_CALLS or name in ("beforeEach", "beforeAll"):
            # describe bodies: their `let svc: X` declarations type the tests inside
            sub = _Body(self.ext)
            sub.locals = dict(self.locals)
            sub.suite = getattr(self, "suite", []) + ([title] if name in SUITE_CALLS else [])
            b = body.child_by_field_name("body")
            if b is not None:
                sub.walk(b, b)
            self.locals.update({k: v for k, v in sub.locals.items() if k not in self.locals})
            if name in ("beforeEach", "beforeAll"):
                self.calls += sub.calls
            return True
        suite = " > ".join(getattr(self, "suite", [])[-1:] + [title])
        nm = self.ext.uniq(suite[:70])
        self.ext.mod["methods"].append(self.ext.method(nm, c, body, [["Test", {}]], inherit_locals=dict(self.locals)))
        return True

    def walk(self, n, stop):
        stack = [(n, 0, (), "", False)]  # node, conditional, needed names, parent type, inside a nested function
        while stack:
            c, cond, req, up, nested = stack.pop()
            ty = c.type
            if ty in ("arguments", "array"):
                self.refs += [(_t(x), x.start_point[0] + 1) for x in c.named_children if x.type == "identifier"]
            elif ty in ("pair", "assignment_expression"):
                x = c.child_by_field_name("value" if ty == "pair" else "right")
                if x is not None and x.type == "identifier":
                    self.refs.append((_t(x), x.start_point[0] + 1))
            if ty == "call_expression":
                fn = c.child_by_field_name("function")
                if self.route(c, fn, stop):
                    o = fn.child_by_field_name("object")
                    if o is not None and o.type == "call_expression":
                        stack.append((o, cond, req, "", nested))  # .route('/').post(a).get(b): the earlier verbs in the chain
                    continue
                if self.ext.test and fn is not None and fn.type == "identifier" and self.test_case(c, fn, stop):
                    continue
                args = c.child_by_field_name("arguments")
                if args is not None and args.type != "arguments":
                    args = None  # tagged template
                argc = len(args.named_children) if args is not None else 0
                a0t = _raw(args)
                if fn is not None and fn.type == "member_expression":
                    name = _t(fn.child_by_field_name("property"))
                    r = rx(fn.child_by_field_name("object"))
                    if name in ("use", "register") and args is not None:
                        self.mount(c, fn, args)
                    elif name in ("setGlobalPrefix",) and args is not None and args.named_children:
                        s = _str(args.named_children[0])
                        if s is not None:
                            self.ext.out["appconf"]["prefix"] = s
                    elif name == "enableVersioning" and args is not None and args.named_children:
                        v = _value(args.named_children[0])
                        if isinstance(v, dict) and "URI" in str(v.get("type", "URI")):
                            dv = v.get("defaultVersion")
                            self.ext.out["appconf"]["version"] = dv[0] if isinstance(dv, list) and dv else (dv or "")
                elif fn is not None and fn.type == "identifier":
                    name = _t(fn)
                    r = ["none"]
                elif fn is not None and fn.type == "super":
                    name, r = "<init>", ["super"]
                else:
                    name, r = "", ["other"]
                if name:
                    at = fn.child_by_field_name("property") if fn is not None and fn.type == "member_expression" else None
                    op = _opts(args)
                    if req:
                        op["_req"] = sorted(set(req))
                    self.calls.append([name, r, argc, (at or c).start_point[0] + 1, cond, _arg0(args), _args(args), a0t,
                                       op])
                    if name in ("createApp", "createSSRApp") and argc and args.named_children[0].type == "identifier":  # Vue starts at this component
                        self.calls.append([_t(args.named_children[0]), ["none"], 1, c.start_point[0] + 1, cond, None, [], None, {}])
            elif ty in ("jsx_opening_element", "jsx_self_closing_element"):  # <Avatar size={1}/> runs Avatar
                e = c.child_by_field_name("name")
                ln = c.start_point[0] + 1
                if e is not None and e.type == "member_expression":
                    self.calls.append([_t(e.child_by_field_name("property")), rx(e.child_by_field_name("object")), 1, ln, cond, None, [], None, {}])
                elif e is not None and _t(e)[:1].isupper():
                    self.calls.append([_t(e), ["none"], 1, ln, cond, None, [], None, {}])
                for a in c.named_children:
                    v = a.named_children[-1] if a.type == "jsx_attribute" and len(a.named_children) > 1 else None
                    v = v.named_children[0] if v is not None and v.type == "jsx_expression" and v.named_children else None
                    if v is not None and re.match(r"on[A-Z]", _t(a)):  # onClick={save}, onClick={this.save}
                        if v.type == "identifier" and _t(v) not in self.locals:
                            self.calls.append([_t(v), ["none"], 0, v.start_point[0] + 1, 1, None, [], None, {}])
                        elif v.type == "member_expression" and v.child_by_field_name("object").type == "this":
                            self.calls.append([_t(v.child_by_field_name("property")), ["this"], 0, v.start_point[0] + 1, 1, None, [], None, {}])
            elif ty == "new_expression":
                args = c.child_by_field_name("arguments")
                tn = _t(c.child_by_field_name("constructor"))
                self.calls.append(["<init>", ["new", tn], len(args.named_children) if args is not None else 0,
                                   c.start_point[0] + 1, cond, _arg0(args), _args(args),
                                   _raw(args), _opts(args)])
                if up == "throw_statement":
                    self.throws.append(tn.split(".")[-1])
            elif ty == "variable_declarator":
                nm = c.child_by_field_name("name")
                tyn = c.child_by_field_name("type")
                v = c.child_by_field_name("value")
                if nm is not None and nm.type == "identifier":
                    if tyn is not None:
                        self.locals[_t(nm)] = norm_type(tyn)
                    elif v is not None:
                        r = rx(v)
                        if r[0] in ("new", "cast"):
                            self.locals[_t(nm)] = r[1]
                        elif r[0] != "other":
                            self.locals[_t(nm)] = r
            elif ty == "assignment_expression":
                left, v = c.child_by_field_name("left"), c.child_by_field_name("right")
                if left is not None and left.type == "member_expression" and _t(left.child_by_field_name("object")) == "this" and v is not None:
                    r = rx(v)
                    key = "this." + _t(left.child_by_field_name("property"))
                    if r[0] in ("new", "cast"):
                        self.locals.setdefault(key, r[1])
                    elif r[0] == "name" and r[1] in self.locals and isinstance(self.locals[r[1]], str):
                        self.locals.setdefault(key, self.locals[r[1]])
                    elif r[0] != "other":
                        self.locals.setdefault(key, r)
            elif ty == "for_in_statement":
                left, right = c.child_by_field_name("left"), c.child_by_field_name("right")
                if left is not None and left.type == "identifier" and _t(c.child_by_field_name("operator")) == "of":
                    self.locals[_t(left)] = ["elem", rx(right)]
            elif ty in ("arrow_function", "function_expression"):
                for p in _params(c.child_by_field_name("parameters") or c.child_by_field_name("parameter")):
                    if p[0]:
                        self.locals.setdefault(p[1].rstrip("?"), p[0])
            elif ty == "return_statement" and c.named_children:
                if not nested:
                    self.rvals.append(c.named_children[0])
                    r = rx(c.named_children[0])
                    if r[0] not in ("other", "lit"):
                        self.returns.append(r)
            elif ty in ("class_declaration", "class") and c is not n:
                continue
            inner = nested or (c is not n and ty in FUNCS)
            for x in reversed(c.children):
                stack.append((x, *(self.step(c, x, cond, req) if c is not n else (0, ())), ty, inner))

    def mount(self, c, fn, args):
        al = [a for a in args.named_children if a.type != "comment"]
        if not al:
            return
        path = _str(al[0])
        refs = al[1:] if path is not None else al
        prop = _t(fn.child_by_field_name("property"))
        if prop == "register" and len(al) >= 2 and al[1].type == "object":  # fastify.register(plugin, { prefix })
            d = _value(al[1]) or {}
            path = d.get("prefix") if isinstance(d.get("prefix"), str) else None
            refs = al[:1]
        recv = fn.child_by_field_name("object")
        if path is None and len(al) == 2 and all(a.type == "member_expression" for a in al):
            exp = self.foreach_rows(c, al)  # [{path, route}].forEach((r) => router.use(r.path, r.route))
            if exp:
                for pth, ref in exp:
                    self.ext.out["mounts"].append({"recv": rx(recv), "path": pth, "ref": rx(ref), "line": c.start_point[0] + 1,
                                                   "text": _t(ref)[:60], "kind": prop})
                return
        for a in refs:
            if a.type in ("identifier", "member_expression", "call_expression") or a.type in FUNCS:
                self.ext.out["mounts"].append({"recv": rx(recv), "path": path, "ref": rx(a) if a.type not in FUNCS else ["fn"],
                                               "line": c.start_point[0] + 1, "text": _t(a)[:60], "kind": prop})


    def foreach_rows(self, c, al):
        """Rows of a module-level array literal iterated by the enclosing arr.forEach((row) => ...): [(path, ref node)]."""
        objs = [a.child_by_field_name("object") for a in al]
        keys = [_t(a.child_by_field_name("property")) for a in al]
        if any(o is None or o.type != "identifier" for o in objs) or _t(objs[0]) != _t(objs[1]):
            return None
        pn = _t(objs[0])
        f = c.parent
        while f is not None and f.type not in FUNCS:
            f = f.parent
        if f is None:
            return None
        ps = f.child_by_field_name("parameters") or f.child_by_field_name("parameter")
        if ps is None or pn not in re.findall(r"[\w$]+", _t(ps)):
            return None
        call = f.parent.parent if f.parent is not None and f.parent.type == "arguments" else None
        cf = call.child_by_field_name("function") if call is not None and call.type == "call_expression" else None
        if cf is None or cf.type != "member_expression" or _t(cf.child_by_field_name("property")) != "forEach":
            return None
        arr = _t(cf.child_by_field_name("object"))
        root = c
        while root.parent is not None:
            root = root.parent
        rows = []
        for d in root.named_children:
            for v in (d.named_children if d.type in ("lexical_declaration", "variable_declaration") else []):
                if v.type == "variable_declarator" and _t(v.child_by_field_name("name")) == arr:
                    val = v.child_by_field_name("value")
                    for o in (val.named_children if val is not None and val.type == "array" else []):
                        if o.type != "object":
                            continue
                        kv = {_t(p.child_by_field_name("key")): p.child_by_field_name("value") for p in o.named_children if p.type == "pair"}
                        if keys[0] in kv and keys[1] in kv and _str(kv[keys[0]]) is not None:
                            rows.append((_str(kv[keys[0]]), kv[keys[1]]))
        return rows


def handler_name(h):
    if h.type == "member_expression":
        return _t(h.child_by_field_name("property"))
    return _t(h)


def _raw(args):
    """First three arguments as text: strings and templates rendered ('/users/{id}'), anything else as {its source}."""
    out = []
    for a in (args.named_children[:3] if args is not None else []):
        if a.type == "comment":
            continue
        s = _str(a)
        out.append(s if s is not None else "{" + re.sub(r"\s+", " ", _t(a))[:80] + "}")
    return out


def _within(n, outer):
    return outer is not None and outer.start_byte <= n.start_byte and n.end_byte <= outer.end_byte


def _truthy(c):
    """a && b.length && c === true && (d?.length > 0) -> ['a', 'b', 'c', 'd']."""
    while c is not None and c.type == "parenthesized_expression" and c.named_children:
        c = c.named_children[0]
    if c is None:
        return []
    if c.type == "identifier":
        return [_t(c)]
    if c.type == "member_expression" and _t(c.child_by_field_name("property")) == "length":
        o = c.child_by_field_name("object")
        return [_t(o)] if o is not None and o.type == "identifier" else []
    if c.type == "binary_expression":
        op = _t(c.child_by_field_name("operator"))
        l, r = c.child_by_field_name("left"), c.child_by_field_name("right")
        if op == "&&":
            return _truthy(l) + _truthy(r)
        if op in ("===", "==") and _t(r) == "true":
            return _truthy(l)
        if op in (">", "!==", "!=") and _t(r) == "0":
            return _truthy(l)
    return []


def _opts(args):
    """String values of object-literal arguments: { method: 'POST', topic: 'orders' } -> dict."""
    if args is None:
        return {}
    out = {}
    for a in args.named_children[:3]:
        if a.type == "object":
            for p in a.named_children:
                if p.type == "pair":
                    k = _t(p.child_by_field_name("key")).strip("'\"")
                    if k in ("method", "url", "uri", "endpoint", "href", "input", "resource", "topic", "queue", "baseURL", "baseUrl", "path", "name", "exchange", "routingKey",
                             "QueueUrl", "TopicArn", "subject", "channel", "pattern", "cmd", "event"):
                        v = p.child_by_field_name("value")
                        s = _str(v)
                        out[k] = s if s is not None else "{" + re.sub(r"\s+", " ", _t(v))[:60] + "}"
                elif p.type == "shorthand_property_identifier" and _t(p) in ("method", "url", "uri", "endpoint", "href", "topic", "queue", "path"):
                    out[_t(p)] = "{" + _t(p) + "}"
    if args.named_children and args.named_children[0].type == "object":  # keys passed as false, null or []
        off = [k for k, v in _pairs(args.named_children[0]).items()
               if v is not None and (v.type in ("false", "null", "undefined") or _t(v) in ("0", "''", '""') or
                                     (v.type == "array" and not v.named_children))]
        if off:
            out["_off"] = sorted(off)
    nested = _nested(args.named_children[0]) if args.named_children else []
    if nested:
        out["_nested"] = nested
    return out


NESTED_WRITES = ("create", "createMany", "upsert", "update", "updateMany", "delete", "deleteMany", "connectOrCreate")


def _pairs(o):
    return {_t(p.child_by_field_name("key")).strip("'\""): p.child_by_field_name("value") for p in o.named_children if p.type == "pair"} \
        if o is not None and o.type == "object" else {}


def _nested(a, depth=0):
    """Prisma nested writes in { data: { accounts: { create: {...} } } } -> ['accounts:create']; two levels deep."""
    out = []
    top = _pairs(a)
    for k in ("data", "create", "update"):
        for field, v in _pairs(top.get(k)).items():
            for op, inner in _pairs(v).items():
                if op in NESTED_WRITES:
                    out.append(f"{field}:{op}")
                    if depth < 1 and op in ("create", "upsert", "update", "connectOrCreate"):
                        out += [f"{field}.{x}" for x in _nested_obj(inner, depth + 1)]
    return out


def _nested_obj(inner, depth):
    """The record inside a nested create: its own nested writes."""
    rec = inner if inner is not None and inner.type == "object" else None
    out = []
    for field, v in _pairs(rec).items():
        for op in _pairs(v):
            if op in NESTED_WRITES:
                out.append(f"{field}:{op}")
    return out


def extract(path, data):
    if path.endswith(sfc.EXTS):
        src, name, setup = sfc.to_ts(path, data)
        e = Ext(path, src)
        e.sfc, e.hash = (name, setup), hashlib.sha1(data).hexdigest()[:10]
        return sfc.finish(e, _TS.parse(src).root_node, name, setup)
    parser = _TS if path.endswith((".ts", ".mts", ".cts")) else _TSX
    tree = parser.parse(data)
    return Ext(path, data).run(tree.root_node)
