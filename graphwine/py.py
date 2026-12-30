"""Python extractor: one source file in, the same plain dict shape java.py and ts.py make.

Classes become types; each file also gets one "module" type that holds its functions, constants and top-level names.
`__init__` is stored as "<init>", like constructors in the other languages.

Receiver expressions use java.py's small lists, with a few Python ones:
  ["none"] ["this"] ["cls"] ["super"] ["name",x] ["field",rx,name] ["elem",rx] ["enter",rx] ["or",rx,rx] ["list",rx]
  ["call",rx,name,argc,arg0 text,{string keyword arguments},arg0 rx] ["lit",T] ["dep",rx] ["other"]
"""
import hashlib
import os
import re

import tree_sitter_python as tsp
from tree_sitter import Language, Parser

from .java import MAX_CHAIN

_PY = Parser(Language(tsp.language()))

VERBS = {"get", "post", "put", "delete", "patch", "head", "options", "trace"}
MOUNTS = {"include_router", "register_blueprint", "mount", "add_resource", "add_url_rule", "add_api_route", "add_route",
          "register", "add_namespace", "add_router", "add_middleware", "add_job", "connect", "listen"}
URL_CALLS = {"path", "re_path", "url"}
DEPENDS = {"Depends", "Security"}
DEFS = {"function_definition", "class_definition", "decorated_definition"}
STR_KW = 80


def is_source(path):
    return path.endswith(".py")


def is_test_path(path):
    p = "/" + path.replace("\\", "/")
    b = os.path.basename(p)
    return bool(re.match(r"(test_.*|.*_tests?|conftest|tests?)\.py$", b)) or "/tests/" in p or "/test/" in p


def _t(n):
    return n.text.decode("utf8", "replace") if n is not None else ""


def _f(n, name):
    return n.child_by_field_name(name)


def _flat(s, k=200):
    return re.sub(r"\s+", " ", s).strip()[:k]


def _str(n):
    """String literal -> text, with f-string holes written {expr}. None for anything else."""
    if n is None:
        return None
    if n.type == "string":
        out = []
        for c in n.children:
            if c.type == "string_content":
                out.append(_t(c))
            elif c.type == "interpolation":
                out.append("{" + _t(_f(c, "expression") or (c.named_children[0] if c.named_children else None)) + "}")
        return "".join(out)
    if n.type == "concatenated_string":
        return "".join(_str(c) or "" for c in n.named_children if c.type == "string")
    if n.type == "parenthesized_expression" and len(n.named_children) == 1:
        return _str(n.named_children[0])
    if n.type == "binary_operator":
        op = _t(_f(n, "operator"))
        if op == "%":
            return _str(_f(n, "left"))
        if op == "+":
            parts = [(p, _str(p) if p.type != "binary_operator" else None) for p in _plus(n)]
            if any(s is not None for _, s in parts):
                return "".join(s if s is not None else "{" + _flat(_t(p), 60) + "}" for p, s in parts)
    if n.type == "call" and _f(n, "function").type == "attribute" and _t(_f(_f(n, "function"), "attribute")) == "format":
        return _str(_f(_f(n, "function"), "object"))
    return None


def _plus(n):
    out = []
    while n is not None and n.type == "binary_operator" and _t(_f(n, "operator")) == "+":
        out.append(_f(n, "right"))
        n = _f(n, "left")
    out.append(n)
    return out[::-1]


def _value(n):
    s = _str(n)
    if s is not None:
        return s
    if n.type in ("list", "tuple", "set"):
        return [_value(c) for c in n.named_children if c.type != "comment"]
    return "{" + _flat(_t(n), 80) + "}"


def _args_of(call):
    """(positional nodes, {keyword: node}) of a call."""
    al = _f(call, "arguments")
    pos, kw = [], {}
    if al is None:
        return pos, kw
    if al.type != "argument_list":  # f(x for x in y)
        return [al], kw
    for a in al.named_children:
        if a.type == "keyword_argument":
            kw[_t(_f(a, "name"))] = _f(a, "value")
        elif a.type not in ("comment", "dictionary_splat"):
            pos.append(a)
    return pos, kw


def rx(n, d=0):
    if n is None:
        return ["none"]
    if d > MAX_CHAIN:
        return ["other"]
    ty = n.type
    if ty == "identifier":
        x = _t(n)
        return ["this"] if x == "self" else ["cls"] if x == "cls" else ["name", x]
    if ty == "attribute":
        return ["field", rx(_f(n, "object"), d + 1), _t(_f(n, "attribute"))]
    if ty == "call":
        fn = _f(n, "function")
        pos, kw = _args_of(n)
        if fn.type == "identifier" and _t(fn) == "super":
            return ["super"]
        if fn.type not in ("identifier", "attribute"):
            return ["other"]
        a0 = _raw1(pos[0]) if pos else None
        kws = {k: _raw1(v) for k, v in list(kw.items())[:12]}
        a0r = rx(pos[0], d + 1) if pos and d < 12 else ["other"]
        if fn.type == "identifier":
            return ["call", ["none"], _t(fn), len(pos) + len(kw), a0, kws, a0r]
        return ["call", rx(_f(fn, "object"), d + 1), _t(_f(fn, "attribute")), len(pos) + len(kw), a0, kws, a0r]
    if ty in ("await", "parenthesized_expression") and n.named_children:
        return rx(n.named_children[0], d + 1)
    if ty == "named_expression":
        return rx(_f(n, "value"), d + 1)
    if ty == "subscript":
        return ["elem", rx(_f(n, "value"), d + 1)]
    if ty == "boolean_operator":
        return ["or", rx(_f(n, "left"), d + 1), rx(_f(n, "right"), d + 1)]
    if ty == "conditional_expression" and len(n.named_children) == 3:
        return ["or", rx(n.named_children[0], d + 1), rx(n.named_children[2], d + 1)]
    if ty in ("list", "tuple", "set") and n.named_children:
        return ["list", rx(n.named_children[0], d + 1)]
    if ty in ("list_comprehension", "generator_expression", "set_comprehension"):
        return ["list", rx(_f(n, "body"), d + 1)]
    if ty in ("string", "concatenated_string"):
        return ["lit", "str"]
    return ["other"]


def _raw1(n):
    s = _str(n)
    return s[:400] if s is not None else "{" + _flat(_t(n), STR_KW) + "}"


def _root_name(r):
    while r and r[0] in ("field", "call", "elem", "enter"):
        r = r[1]
    return r[1] if r and r[0] == "name" else None


def last_name(r):
    """The last word of a receiver: signals.post_save -> post_save."""
    return r[1] if r and r[0] == "name" else r[2] if r and r[0] in ("field", "call") else ""


def _decorator(d):
    e = d.named_children[0] if d.named_children else None
    if e is None:
        return None
    call = e if e.type == "call" else None
    fn = _f(e, "function") if call is not None else e
    pos, kw = _args_of(call) if call is not None else ([], {})
    args = {k: _value(v) for k, v in kw.items()}
    if pos:
        args.setdefault("value", _value(pos[0]))
    deps = _depends(call) if call is not None else []
    return {"name": _t(fn)[:60], "rx": rx(fn), "called": call is not None, "args": args, "line": d.start_point[0] + 1,
            "deps": deps, "a0": rx(pos[0]) if pos else None}


def _depends(n):
    """What Depends(x) / Security(x) anywhere under n points at."""
    out, st = [], [n]
    while st:
        c = st.pop()
        if c.type == "call" and _t(_f(c, "function")).split(".")[-1] in DEPENDS:
            pos, kw = _args_of(c)
            tgt = pos[0] if pos else kw.get("dependency")
            out.append(rx(tgt) if tgt is not None else ["class"])
            continue
        st.extend(reversed(c.named_children))
    return out


def _docstring(body):
    first = next((c for c in body.named_children if c.type != "comment"), None) if body is not None else None
    if first is not None and first.type == "expression_statement" and first.named_children:
        first = first.named_children[0]
    if first is None or first.type != "string":
        return ""
    txt = _flat(_str(first) or "", 400)
    m = re.match(r"(.+?[.!?])(\s|$)", txt)
    return (m.group(1) if m else txt)[:160]


def _params(ps, skip_first):
    """[[type, name, [], [], default]] and what each parameter without a type gets it from."""
    out, deps, hints, only = [], [], {}, False
    for p in (ps.named_children if ps is not None else []):
        ty, name, dflt = "", "", None
        if p.type == "identifier":
            name = _t(p)
        elif p.type in ("default_parameter", "typed_default_parameter"):
            name, dflt = _t(_f(p, "name")), _f(p, "value")
            ty = _t(_f(p, "type"))
        elif p.type == "typed_parameter":
            name, ty = _t(p.named_children[0]), _t(_f(p, "type"))
        elif p.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            name = _t(p)
        else:
            only = only or p.type == "keyword_separator"
            continue
        ty = _flat(ty, 300)
        ds = (_depends(dflt) if dflt is not None else []) + (_depends(_f(p, "type")) if ty and "(" in ty else [])
        for x in ds:
            deps.append([["name", re.split(r"[\[\],\s]", re.sub(r"^.*?Annotated\[", "", ty))[0]] if x == ["class"] else x, p.start_point[0] + 1])
        if not ty and ds:
            hints[name] = ["dep", deps[-1][0]]
        out.append([ty, name, (["Depends"] if ds else []) + (["kwonly"] if only else []), [], _flat(_t(dflt), 60) if dflt is not None else None])
    if skip_first and out and not out[0][1].startswith("*"):
        out = out[1:]
    return out, deps, hints


def signature(shown, params, ret):
    ps = [p[1] + (f": {p[0]}" if p[0] else "") + ((" = " if p[0] else "=") + p[4] if len(p) > 4 and p[4] is not None else "") for p in params]
    k = next((i for i, p in enumerate(params) if "kwonly" in p[2]), None)
    if k is not None and not any(p[1].startswith("*") for p in params):
        ps.insert(k, "*")  # the ones after it are passed by name
    s = f"{shown}({', '.join(ps)})" + (f" -> {ret}" if ret else "")
    return s if len(s) <= 400 else s[:397] + "…"


def _alts(r):
    return _alts(r[1]) + _alts(r[2]) if r[0] == "or" else 1


class _Body:
    """The calls, attribute reads and writes, local types, raises and returns of one function."""

    def __init__(self, ext):
        self.ext = ext
        self.calls, self.attrs, self.locals, self.throws = [], [], {}, []
        self.returns, self.yields, self.selfs = [], [], []

    @staticmethod
    def branch(p, x):
        """Child x of p runs only sometimes."""
        ty = p.type
        if ty in ("if_statement", "elif_clause", "while_statement"):
            return _f(p, "condition") != x
        if ty == "boolean_operator":
            return _f(p, "left") != x
        if ty == "conditional_expression":
            return len(p.named_children) < 2 or p.named_children[1] != x
        return ty in ("except_clause", "except_group_clause", "case_clause", "lambda")

    def bind(self, name, r):
        if r[0] in ("other", "lit") and name in self.locals:
            return
        if _root_name(r) == name and name in self.locals:  # query = query.filter(..): still what it was
            return
        if _root_name(r) == name and r[0] != "name":
            r = ["other"]
        old = self.locals.get(name)
        if isinstance(old, list) and old != r and old[0] in ("call", "or") and r[0] == "call" and _alts(old) < 4:
            r = ["or", r, old]  # one name, several objects in turn: the call that follows tells them apart
        self.locals[name] = r

    def target(self, left, r, ann=None):
        if left is None:
            return
        if left.type == "identifier":
            if ann:
                self.locals[_t(left)] = ann
            else:
                self.bind(_t(left), r)
        elif left.type in ("pattern_list", "tuple_pattern", "list_pattern"):  # a, b = f(): known names of an unknown type
            for x in left.named_children:
                if x.type == "identifier":
                    self.bind(_t(x), ["other"])
        elif left.type == "attribute" and _t(_f(left, "object")) == "self":
            self.selfs.append([_t(_f(left, "attribute")), ann, r, left.start_point[0] + 1])

    def loop(self, left, right):
        r = rx(right)
        if left.type != "identifier":
            self.target(left, ["other"])
        if left.type == "identifier":
            self.bind(_t(left), ["elem", r])
        elif left.type in ("pattern_list", "tuple_pattern") and r[0] == "call" and r[2] == "enumerate" and left.named_children:
            last = left.named_children[-1]
            if last.type == "identifier":
                self.bind(_t(last), ["elem", r[6]])

    def walk(self, n, module=False):
        stack = [(n, 0, "", False)]  # node, conditional, role given by the parent, inside a nested function
        while stack:
            c, cond, role, nested = stack.pop()
            ty = c.type
            if c is not n:
                if ty in DEFS:
                    if module or self.nested_def(c):
                        continue
                    if ty == "class_definition":
                        continue
            kids = None
            if ty == "call":
                self.call(c, cond)
                fn = _f(c, "function")
                kids = [(x, "callee" if x == fn else "") for x in c.named_children]
            elif ty == "attribute":
                if role != "callee":
                    line = _f(c, "attribute").start_point[0] + 1
                    r = rx(_f(c, "object"))
                    if r[0] != "other":
                        for mode in {"w": "w", "rw": "rw"}.get(role, "r"):
                            self.attrs.append([r, _t(_f(c, "attribute")), mode, line, cond])
            elif ty in ("assignment", "augmented_assignment"):
                left, right = _f(c, "left"), _f(c, "right")
                ann = _f(c, "type")
                if ty == "assignment" and not nested:
                    self.target(left, rx(right) if right is not None else ["other"], _flat(_t(ann), 300) if ann is not None else None)
                elif ty == "assignment" and left.type == "identifier" and right is not None and _t(left) not in self.locals:
                    self.bind(_t(left), rx(right))  # a nested helper's own variable
                kids = [(x, ("w" if ty == "assignment" else "rw") if x == left else "") for x in c.named_children if x != ann]
            elif ty in ("list", "tuple", "set") and not module:
                self.refs(c, c.named_children, cond)
            elif ty == "dictionary" and not module:
                self.refs(c, [_f(x, "value") for x in c.named_children if x.type == "pair"], cond)
            elif ty == "named_expression":
                self.target(_f(c, "name"), rx(_f(c, "value")))
            elif ty == "as_pattern" and len(c.named_children) >= 2:
                tgt = c.named_children[-1]
                tgt = tgt.named_children[0] if tgt.type == "as_pattern_target" and tgt.named_children else tgt
                if tgt.type == "identifier" and role != "except":
                    self.bind(_t(tgt), ["enter", rx(c.named_children[0])])
            elif ty == "for_statement" or ty == "for_in_clause":
                if _f(c, "left") is not None and _f(c, "right") is not None:
                    self.loop(_f(c, "left"), _f(c, "right"))
            elif ty == "raise_statement" and c.named_children:
                e = c.named_children[0]
                e = _f(e, "function") if e.type == "call" else e
                if e.type in ("identifier", "attribute") and _t(e)[:1].isupper() or "." in _t(e)[:80] and e.type == "attribute":
                    self.throws.append(_t(e).split(".")[-1])
            elif ty == "return_statement" and c.named_children and not nested:
                self.returns.append(rx(c.named_children[0]))
            elif ty == "yield" and c.named_children and not nested:
                self.yields.append(rx(c.named_children[0]))
            elif ty == "except_clause":
                kids = [(x, "except") for x in c.named_children]
            elif ty == "import_from_statement" and not module:
                m = _f(c, "module_name")
                txt = _t(m).replace(" ", "")
                for x in c.named_children:
                    if x != m and x.type in ("dotted_name", "aliased_import"):
                        real = _t(_f(x, "name")) if x.type == "aliased_import" else _t(x)
                        self.locals[_t(_f(x, "alias")) if x.type == "aliased_import" else real] = ["imp", txt.lstrip("."), real, len(txt) - len(txt.lstrip("."))]
                continue
            elif ty in ("import_statement", "import_from_statement", "type", "string") and not (ty == "string" and len(c.named_children) > 2):
                continue
            inner = nested or (c is not n and ty in ("function_definition", "lambda"))
            for x, ro in reversed(kids if kids is not None else [(x, "") for x in c.named_children]):
                stack.append((x, cond or (1 if c is not n and self.branch(c, x) else 0), ro, inner))

    def nested_def(self, c):
        """A function defined inside another: a route or task registered on a local app is a function of its own;
        a plain helper or a decorator's wrapper is part of the function around it."""
        if c.type != "decorated_definition":
            return False
        decs = [x for x in (_decorator(d) for d in c.named_children if d.type == "decorator") if x]
        if not any(d["rx"][0] == "field" and _root_name(d["rx"]) not in ("functools", "contextlib") for d in decs):
            return False
        d = _f(c, "definition")
        if d.type == "function_definition":
            self.ext.function(c, self.ext.mod, inherit=self.locals)
        return True

    def refs(self, c, values, cond):
        """Names used as values, some of which may be functions: [check, log], {"a": on_a}."""
        rs = [rx(v) for v in values if v is not None and v.type in ("identifier", "attribute")]
        if rs:
            self.calls.append(["<refs>", ["none"], 0, c.start_point[0] + 1, cond, None, rs[:60], [], {}])

    def call(self, c, cond):
        fn = _f(c, "function")
        pos, kw = _args_of(c)
        if fn.type == "attribute":
            name, r, at = _t(_f(fn, "attribute")), rx(_f(fn, "object")), _f(fn, "attribute")
        elif fn.type == "identifier":
            name, r, at = _t(fn), ["none"], fn
        else:
            if fn.type == "call":  # app.command("/x")(handler)
                self.refs(c, pos, cond)
            return
        if name == "super" and r == ["none"]:
            return
        a0 = None
        if pos:
            s = _str(pos[0])
            a0 = ["str", s] if s is not None else (["name", _t(pos[0])] if pos[0].type in ("identifier", "attribute") else None)
        self.calls.append(["<init>" if name == "__init__" else name, r, len(pos) + len(kw), at.start_point[0] + 1, cond, a0,
                           [rx(a) for a in pos[:6]], [_raw1(a) for a in pos[:3]],
                           {"kw": {k: _raw1(v) for k, v in list(kw.items())[:30]},
                            "kwrx": {k: rx(v) for k, v in list(kw.items())[:30] if v.type in ("identifier", "attribute", "call")}}])
        if name in MOUNTS and r != ["none"]:
            self.ext.out["mounts"].append({"recv": r, "how": name, "args": [rx(a) for a in pos[:4]], "raw": [_value(a) for a in pos[:4]],
                                           "kw": {k: _value(v) for k, v in kw.items()}, "kwrx": {k: rx(v) for k, v in kw.items()},
                                           "line": c.start_point[0] + 1, "deps": _depends(c)})


class Ext:
    """One file's walk."""

    def __init__(self, path):
        self.path = path
        self.stem = os.path.basename(path)[:-3] or "module"
        if self.stem == "__init__":
            self.stem = os.path.basename(os.path.dirname(path)) or "module"
        self.stem = self.stem.replace(".", "-")
        self.mod = self.new_type(self.stem, "module", 1, 1)
        self.types = []
        self.test = is_test_path(path)  # a guess from the whole path; the graph settles it from the path inside the service
        self.out = {"path": path, "lang": "py", "package": "", "imports": [], "static_imports": [], "rawimports": [], "stars": [],
                    "mounts": [], "urls": [], "main": False, "types": self.types}
        self._names = {}

    @staticmethod
    def new_type(name, kind, line, end):
        return {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [],
                "implements": [], "fields": {}, "methods": [], "consts": {}, "flines": {}, "fcols": {}, "vals": {}, "adeps": {}}

    def run(self, root):
        self.mod["end"] = root.end_point[0] + 1
        self.mod["doc"] = _docstring(root)
        self.imports(root)
        b = _Body(self)
        b.walk(root, module=True)
        self.block(root, self.mod)
        for nm, r in b.locals.items():
            if isinstance(r, list) and r[0] != "other":
                self.mod["vals"].setdefault(nm, r)
        calls = [c for c in b.calls]
        if calls:
            self.mod["methods"].append({
                "name": "<module>", "ret": "", "params": [], "annots": [], "mods": [], "sk": "<module>()", "line": 1,
                "end": self.mod["end"], "doc": "", "calls": calls, "attrs": [], "locals": {}, "throws": [], "abstract": False,
                "acc": False, "hash": "", "loc": 0, "decs": [], "deps": []})
        if any(t["name"] == self.mod["name"] for t in self.types):
            self.mod["name"] += "-module"
        self.types.append(self.mod)
        return self.out

    def imports(self, root):
        """Every import in the file, those inside functions too (they break import cycles, and name the same things).
        A top-level import comes last in the list, so its name wins; a function's own are among its locals."""
        inner = []
        for c in root.named_children:
            (self.importing([c]) if c.type not in DEFS else inner.append(c))
        top = self.out["rawimports"]
        self.out["rawimports"] = []
        self.importing(inner)
        self.out["rawimports"] += top

    def importing(self, st):
        while st:
            c = st.pop()
            if c.type == "import_statement":
                for x in c.named_children:
                    if x.type == "aliased_import":
                        self.out["rawimports"].append([_t(_f(x, "alias")), _t(_f(x, "name")), None, 0])
                    else:  # import a.b.c binds a
                        self.out["rawimports"].append([_t(x).split(".")[0], _t(x).split(".")[0], None, 0])
            elif c.type == "import_from_statement":
                m = _f(c, "module_name")
                txt = _t(m).replace(" ", "")
                level = len(txt) - len(txt.lstrip("."))
                txt = txt.lstrip(".")
                for x in c.named_children:
                    if x == m:
                        continue
                    if x.type == "wildcard_import":
                        self.out["stars"].append([txt, level])
                    elif x.type == "aliased_import":
                        self.out["rawimports"].append([_t(_f(x, "alias")), txt, _t(_f(x, "name")), level])
                    elif x.type == "dotted_name":
                        self.out["rawimports"].append([_t(x), txt, _t(x), level])
            elif c.type not in ("expression_statement", "call", "string"):
                st.extend(reversed(c.named_children))

    def block(self, n, owner):
        for c in n.named_children:
            ty = c.type
            if ty in DEFS:
                d = _f(c, "definition") if ty == "decorated_definition" else c
                if d.type == "class_definition":
                    self.cls(c, owner)
                else:
                    self.function(c, owner)
            elif ty == "expression_statement" and c.named_children:
                self.assign(c.named_children[0], owner)
            elif ty == "if_statement":
                if owner is self.mod and "__main__" in _t(_f(c, "condition")):
                    self.out["main"] = True
                self.block(c, owner)
            elif ty in ("block", "try_statement", "except_clause", "finally_clause", "else_clause", "elif_clause", "with_statement"):
                self.block(c, owner)

    def assign(self, a, owner):
        if a.type == "augmented_assignment" and owner is self.mod and _t(_f(a, "left")) == "urlpatterns":
            self.urls(_f(a, "right"), "urlpatterns", self.out["urls"])
            return
        if a.type != "assignment":
            return
        left, right, ann = _f(a, "left"), _f(a, "right"), _f(a, "type")
        if left is None or left.type != "identifier":
            return
        while right is not None and right.type == "assignment":  # a = b = value
            right = _f(right, "right")
        nm = _t(left)
        is_mod = owner is self.mod
        s = _str(right)
        if s is not None:
            owner["consts"][nm] = s[:400]
        if nm == "__tablename__" and s:
            owner["annots"].append(["__tablename__", {"name": s}])
            return
        r = rx(right) if right is not None else ["other"]
        if ann is not None:
            owner["fields"][nm] = _flat(_t(ann), 300)
        elif not is_mod and not nm.startswith("__"):
            owner["fields"][nm] = "" if right is None else {"string": "str", "integer": "int", "float": "float", "true": "bool", "false": "bool"}.get(
                right.type, _flat(_t(right), 60) if right.type in ("call", "identifier", "attribute") else "")
        if not is_mod:
            owner["flines"][nm] = a.start_point[0] + 1
            if right is not None and right.type == "call":
                pos, kw = _args_of(right)
                col = _str(kw["db_column"]) if "db_column" in kw else _str(pos[0]) if pos and re.search(r"(^|\.)(mapped_c|C)olumn$", _t(_f(right, "function"))) else None
                if col:
                    owner["fcols"][nm] = col
        if right is None:
            return
        if r[0] != "other":
            owner["vals"][nm] = r
        if right.type in ("subscript", "binary_operator", "generic_type"):  # SessionDep = Annotated[Session, Depends(get_db)]
            owner["vals"][nm] = ["alias", _flat(_t(right), 300)]
            deps = _depends(right)
            if deps:
                owner["adeps"][nm] = deps
        if is_mod and right.type in ("list", "binary_operator", "call"):
            got = []
            self.urls(right, nm, got)
            if got:
                self.out["urls"] += got

    def urls(self, n, var, out):
        """Django URL rules under n: path('x/', view), path('api/', include('app.urls'))."""
        st = [n]
        while st:
            c = st.pop()
            if c.type == "call" and _t(_f(c, "function")).split(".")[-1] in URL_CALLS:
                pos, kw = _args_of(c)
                p = _str(pos[0]) if pos else _str(kw.get("route"))
                if p is None and pos and pos[0].type == "call":  # path(_("about/"), ...): translated
                    ip, _ = _args_of(pos[0])
                    p = _str(ip[0]) if ip else None
                v = pos[1] if len(pos) > 1 else kw.get("view")
                if p is None or v is None:
                    continue
                rec = {"var": var, "path": p, "regex": _t(_f(c, "function")).split(".")[-1] != "path", "line": c.start_point[0] + 1,
                       "name": _str(kw.get("name")), "view": None, "include": None, "sub": None}
                if v.type == "call" and _t(_f(v, "function")).split(".")[-1] == "include":
                    ip, _ = _args_of(v)
                    inc = ip[0] if ip else None
                    if inc is not None and inc.type == "tuple" and inc.named_children:
                        inc = inc.named_children[0]
                    if inc is not None and inc.type == "list":
                        rec["sub"] = []
                        self.urls(inc, var, rec["sub"])
                    elif inc is not None:
                        s = _str(inc)
                        rec["include"] = ["str", s] if s is not None else rx(inc)
                else:
                    rec["view"] = self.view_of(v)
                out.append(rec)
                continue
            st.extend(reversed(c.named_children))

    @staticmethod
    def view_of(v):
        """The view under wrappers: cache_page(60)(view), login_required(View.as_view())."""
        for _ in range(6):
            if v.type != "call":
                break
            fn = _f(v, "function")
            if fn.type == "attribute" and _t(_f(fn, "attribute")) == "as_view":
                return ["view", rx(_f(fn, "object"))]
            pos, _ = _args_of(v)
            if not pos:
                break
            v = pos[0]
        return rx(v)

    def cls(self, node, owner):
        d = _f(node, "definition") if node.type == "decorated_definition" else node
        name = _t(_f(d, "name"))
        full = name if owner is self.mod else owner["name"] + "." + name
        t = self.new_type(full, "class", node.start_point[0] + 1, node.end_point[0] + 1)
        body = _f(d, "body")
        t["doc"] = _docstring(body)
        decs = [x for x in (_decorator(x) for x in node.named_children if x.type == "decorator") if x]
        t["decs"] = decs
        t["annots"] = [[x["name"], x["args"]] for x in decs]
        t["kwbases"] = {}
        sup = _f(d, "superclasses")
        for b in (sup.named_children if sup is not None else []):
            if b.type == "keyword_argument":
                t["kwbases"][_t(_f(b, "name"))] = _flat(_t(_f(b, "value")), 60)
            elif b.type == "subscript":  # Repository[User]
                t["extends"].append(_t(_f(b, "value")))
                t["kwbases"].setdefault("[]", _flat(_t(b), 120))
            elif b.type in ("identifier", "attribute"):
                t["extends"].append(_t(b))
            elif b.type == "call":
                t["extends"].append(_t(_f(b, "function")))
        self.types.append(t)
        if body is not None:
            self.block(body, t)

    def uniq(self, owner, name):
        k = (owner["name"], name)
        self._names[k] = self._names.get(k, 0) + 1
        return name if self._names[k] == 1 else f"{name}~{self._names[k]}"

    def function(self, node, owner, inherit=None):
        d = _f(node, "definition") if node.type == "decorated_definition" else node
        decs = [x for x in (_decorator(x) for x in node.named_children if x.type == "decorator") if x]
        name = _t(_f(d, "name"))
        in_cls = owner is not self.mod
        dn = {x["name"].split(".")[-1] for x in decs}
        prop = bool(dn & {"property", "cached_property", "hybrid_property", "declared_attr", "directive"})
        if in_cls and dn & {"setter", "deleter", "getter", "overload"} or "overload" in dn:
            return
        params, deps, hints = _params(_f(d, "parameters"), in_cls and "staticmethod" not in dn)
        body = _f(d, "body")
        b = _Body(self)
        if inherit:
            b.locals.update(inherit)
        for p in params:
            b.locals.pop(p[1].lstrip("*"), None)
        b.locals.update(hints)
        if body is not None:
            b.walk(body)
        for p in params:  # a parameter keeps its type when it is reassigned from itself
            if p[0] and isinstance(b.locals.get(p[1]), list) and b.locals[p[1]][0] in ("other", "or", "lit"):
                del b.locals[p[1]]
        stmts = [s for s in body.named_children if s.type != "comment"] if body is not None else []
        if stmts and stmts[0].type == "expression_statement" and stmts[0].named_children and stmts[0].named_children[0].type == "string":
            stmts = stmts[1:]
        abstract = "abstractmethod" in dn or (in_cls and len(stmts) == 1 and stmts[0].type == "raise_statement" and "NotImplementedError" in _t(stmts[0]))
        ret = _flat(_t(_f(d, "return_type")), 300)
        mods = [x for x in ("staticmethod", "classmethod") if x in dn] + (["property"] if prop else []) + \
               (["async"] if d.children and d.children[0].type == "async" else [])
        nm = "<init>" if in_cls and name == "__init__" else self.uniq(owner, name)
        annots = [[x["name"], x["args"]] for x in decs]
        bases = " ".join(owner["extends"])
        if self.test and name.startswith("test") and (not in_cls or re.search(r"^Test|Tests?$|TestCase$", owner["name"]) or "Test" in bases):
            annots.append(["Test", {}])
        elif self.test and (name == "__init__" or not name.startswith("__")):
            annots.append(["TestHelper", {}])
        m = {"name": nm, "ret": ret, "params": params, "annots": annots, "mods": mods,
             "sk": nm + "(" + ",".join(p[1] for p in params) + ")", "line": node.start_point[0] + 1, "end": node.end_point[0] + 1,
             "doc": _docstring(body), "calls": b.calls, "attrs": b.attrs, "locals": b.locals, "throws": sorted(set(b.throws)),
             "abstract": abstract, "acc": False, "hash": hashlib.sha1(node.text).hexdigest()[:10],
             "loc": node.end_point[0] - node.start_point[0] + 1, "decs": decs, "deps": deps}
        if not ret:
            r = next((x for x in b.returns if x[0] not in ("other", "lit")), None)
            y = next((x for x in b.yields if x[0] not in ("other", "lit")), None)
            if y:
                m["yieldrx"] = y
            elif r:
                m["retrx"] = r
        owner["methods"].append(m)
        if in_cls:
            types = {p[1]: p[0] for p in params if p[0]}
            for f, ann, r, line in b.selfs:
                if f not in owner["flines"]:
                    owner["flines"][f] = line
                    owner["fields"].setdefault(f, "")
                if ann:
                    owner["fields"][f] = ann
                elif r[0] == "name" and r[1] in types:
                    owner["fields"][f] = owner["fields"][f] or types[r[1]]
                elif r[0] not in ("other", "lit") and _root_name(r) not in {p[1] for p in params}:
                    owner["vals"].setdefault(f, r)


def extract(path, data):
    if re.search(rb"^down_revision\b", data, re.M) and re.search(rb"^revision\b", data, re.M):
        data = b""  # an Alembic migration, in whatever folder: generated history, not the app
    return Ext(path).run(_PY.parse(data).root_node)
