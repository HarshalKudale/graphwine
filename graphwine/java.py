"""Java extractor: one source file in, plain dict out (JSON-safe, cached per file).

Receiver expressions are kept as small lists so the resolver can type them later:
  ["none"] ["this"] ["super"] ["name",x] ["field",rx,name] ["call",rx,name,argc]
  ["new",T] ["cast",T] ["lit",T] ["other"]
"""
import functools
import hashlib
import re

import tree_sitter_java as tsj
from tree_sitter import Language, Parser

_LANG = Language(tsj.language())
_PARSER = Parser(_LANG)

TYPE_DECLS = {"class_declaration", "interface_declaration", "enum_declaration",
              "record_declaration", "annotation_type_declaration"}
COND = {"if_statement", "ternary_expression", "switch_expression", "switch_block_statement_group",
        "catch_clause", "lambda_expression", "while_statement"}
MAX_CHAIN = 120  # links of a call chain kept in a receiver expression; generated code can chain thousands


def is_guard(p, child, logic=("&&", "||")):
    """True when `child` of the branching node `p` may not run: the branches of an if, not its condition; the right side
    of &&, not the left."""
    if p.type == "binary_expression":
        return p.child_by_field_name("operator").type in logic and p.child_by_field_name("left") != child
    return p.child_by_field_name("condition") != child and p.child_by_field_name("value") != child


def concat_parts(n):
    """The operands of a left-nested a + b + c, left to right, without recursing (generated files hold thousands)."""
    out = []
    while n is not None and n.type == "binary_expression" and _t(n.child_by_field_name("operator")) == "+":
        out.append(n.child_by_field_name("right"))
        n = n.child_by_field_name("left")
    out.append(n)
    return out[::-1]


def _t(n):
    return n.text.decode("utf8", "replace") if n is not None else ""


@functools.lru_cache(maxsize=65536)
def base_type(t):
    """'java.util.List<Owner>[]' -> 'List'; keeps it simple for keys and lookups."""
    t = re.sub(r"<.*>", "", t or "").replace("[]", "").replace("...", "").strip()
    if t.startswith("@"):
        t = t.split()[-1]
    return t.split(".")[-1] if t else t


@functools.lru_cache(maxsize=65536)
def _type_args(t):
    return tuple(_type_args_raw(t))


def type_args(t):
    return list(_type_args(t))


def _type_args_raw(t):
    m = re.search(r"<(.*)>", t or "")
    if not m:
        return []
    out, depth, cur = [], 0, ""
    for ch in m.group(1):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _str_value(n):
    if n is None:
        return None
    if n.type == "string_literal":
        return "".join(_t(c) for c in n.children if c.type in ("string_fragment", "escape_sequence"))
    if n.type == "element_value_array_initializer" or n.type == "array_initializer":
        vals = [_str_value(c) for c in n.named_children]
        return [v for v in vals if v is not None]
    if n.type == "binary_expression" and _t(n.child_by_field_name("operator")) == "+":  # "a" + x + "b"
        parts = []
        for side in concat_parts(n):
            if side.type in ("string_literal", "binary_expression"):
                v = _str_value(side)
                parts.append(v if isinstance(v, str) else "{" + _t(side) + "}")
            else:
                parts.append("{" + _t(side) + "}")
        return "".join(parts)
    return _t(n)


def _annotations(mods):
    out = []
    if mods is None:
        return out
    for a in mods.named_children:
        if a.type not in ("annotation", "marker_annotation"):
            continue
        name = _t(a.child_by_field_name("name")).split(".")[-1]
        args = {}
        al = a.child_by_field_name("arguments")
        if al is not None:
            for c in al.named_children:
                if c.type == "element_value_pair":
                    args[_t(c.child_by_field_name("key"))] = _str_value(c.child_by_field_name("value"))
                else:
                    args["value"] = _str_value(c)
        out.append([name, args])
    return out


def _modifiers(n):
    for c in n.children:
        if c.type == "modifiers":
            return c
    return None


def _mod_words(mods):
    if mods is None:
        return []
    return [_t(c) for c in mods.children if c.type in ("public", "private", "protected", "static",
                                                       "abstract", "final", "default", "synchronized")]


def _doc(n):
    p = n.prev_sibling
    while p is not None and p.type == "line_comment":
        p = p.prev_sibling
    if p is None or p.type != "block_comment":
        return ""
    txt = _t(p)
    if not txt.startswith("/**"):
        return ""
    txt = re.sub(r"^/\*\*|\*/$", "", txt)
    lines = [re.sub(r"^\s*\*\s?", "", l) for l in txt.splitlines()]
    body = " ".join(l.strip() for l in lines if l.strip() and not l.strip().startswith("@"))
    body = re.sub(r"<[^>]+>|\{@\w+\s+([^}]*)\}", r"\1", body)
    m = re.match(r"(.+?[.!?])(\s|$)", body)
    return (m.group(1) if m else body)[:160]


def rx(n, d=0):
    if n is None:
        return ["none"]
    if d > MAX_CHAIN:
        return ["other"]
    ty = n.type
    if ty == "identifier":
        return ["name", _t(n)]
    if ty == "this":
        return ["this"]
    if ty == "super":
        return ["super"]
    if ty == "field_access":
        return ["field", rx(n.child_by_field_name("object"), d + 1), _t(n.child_by_field_name("field"))]
    if ty == "method_invocation":
        args = n.child_by_field_name("arguments")
        nm, obj = _t(n.child_by_field_name("name")), n.child_by_field_name("object")
        first = args.named_children[0] if args is not None and args.named_children else None
        # Mockito: verify(mock).set(..), verify(mock, never()).set(..), doReturn(x).when(mock).set(..) call the mock's own type
        if first is not None and ((nm in ("verify", "spy") and (obj is None or _t(obj) in ("Mockito", "BDDMockito"))) or
                                  (nm == "when" and obj is not None and obj.type == "method_invocation" and
                                   _t(obj.child_by_field_name("name")) in ("doReturn", "doThrow", "doNothing", "doAnswer", "doCallRealMethod"))):
            return rx(first, d + 1)
        return ["call", rx(n.child_by_field_name("object"), d + 1), _t(n.child_by_field_name("name")),
                len(args.named_children) if args is not None else 0]
    if ty == "object_creation_expression":
        return ["new", _t(n.child_by_field_name("type"))]
    if ty == "cast_expression":
        return ["cast", _t(n.child_by_field_name("type"))]
    if ty == "parenthesized_expression" and n.named_children:
        return rx(n.named_children[0], d + 1)
    if ty == "string_literal":
        return ["lit", "String"]
    if ty == "scoped_identifier":
        return ["name", _t(n)]
    return ["other"]


def _arg0(args):
    if args is None or not args.named_children:
        return None
    a = args.named_children[0]
    if a.type in ("string_literal", "binary_expression"):
        v = _str_value(a)
        if isinstance(v, str):
            return ["str", v]
    if a.type == "identifier":
        return ["name", _t(a)]
    if a.type == "field_access":
        return ["name", _t(a.child_by_field_name("field"))]
    return None


def _args(args):
    """Every argument's expression shape (capped), for overloads and reflection helpers."""
    if args is None:
        return []
    out = []
    for a in args.named_children[:6]:
        if a.type == "class_literal":
            out.append(["cls", _t(a.named_children[0]) if a.named_children else ""])
        elif a.type in ("decimal_integer_literal", "hex_integer_literal"):
            out.append(["lit", "int"])
        elif a.type in ("true", "false"):
            out.append(["lit", "boolean"])
        else:
            out.append(rx(a))
    return out


class _Body:
    def __init__(self):
        self.calls, self.locals, self.throws = [], {}, []

    def walk(self, n):
        # each node comes with its parent's type and whether it is conditional: tree-sitter finds a parent by searching
        # from the root, so asking for it per call is far too slow on deeply nested (generated) code
        stack = [(n, 0, "")]
        while stack:
            c, cond, up = stack.pop()
            ty = c.type
            if ty == "method_invocation":
                args = c.child_by_field_name("arguments")
                self.calls.append([_t(c.child_by_field_name("name")), rx(c.child_by_field_name("object")),
                                   len(args.named_children) if args is not None else 0,
                                   c.start_point[0] + 1, cond, _arg0(args), _args(args)])
            elif ty == "object_creation_expression":
                args = c.child_by_field_name("arguments")
                tn = _t(c.child_by_field_name("type"))
                self.calls.append(["<init>", ["new", tn], len(args.named_children) if args is not None else 0,
                                   c.start_point[0] + 1, cond, None, _args(args)])
                if up == "throw_statement":
                    self.throws.append(base_type(tn))
            elif ty == "method_reference":
                kids = c.named_children
                if len(kids) >= 2:
                    left, right = kids[0], kids[-1]
                    nm = _t(right) if right.type == "identifier" else "<init>"
                    lrx = ["name", _t(left)] if left.type in ("identifier", "type_identifier", "scoped_type_identifier") else rx(left)
                    self.calls.append([nm, lrx, -1, c.start_point[0] + 1, cond, None])
            elif ty == "explicit_constructor_invocation":
                args = c.child_by_field_name("arguments")
                first = c.children[0] if c.children else None
                self.calls.append(["<init>", ["this" if first is not None and first.type == "this" else "super"],
                                   len(args.named_children) if args is not None else 0,
                                   c.start_point[0] + 1, 0, None])
            elif ty == "local_variable_declaration":
                t = _t(c.child_by_field_name("type"))
                for d in c.named_children:
                    if d.type == "variable_declarator":
                        nm = _t(d.child_by_field_name("name"))
                        if t == "var":
                            self.locals[nm] = rx(d.child_by_field_name("value"))
                        else:
                            self.locals[nm] = t
            elif ty == "enhanced_for_statement":
                t = _t(c.child_by_field_name("type"))
                nm = _t(c.child_by_field_name("name"))
                self.locals[nm] = ["elem", rx(c.child_by_field_name("value"))] if t == "var" else t
            elif ty == "catch_formal_parameter":
                tys = [x for x in c.named_children if x.type == "catch_type"]
                nm = c.child_by_field_name("name")
                if tys and nm is not None:
                    self.locals[_t(nm)] = _t(tys[0]).split("|")[0].strip()
            elif ty in ("instanceof_expression",):
                nm = c.child_by_field_name("name")
                if nm is not None:
                    self.locals[_t(nm)] = _t(c.child_by_field_name("right"))
            elif ty == "lambda_expression":
                ps = c.child_by_field_name("parameters")
                if ps is not None and ps.type == "formal_parameters":
                    for fp in ps.named_children:
                        if fp.type == "formal_parameter":
                            self.locals[_t(fp.child_by_field_name("name"))] = _t(fp.child_by_field_name("type"))
            # anonymous class bodies are walked too: their calls count for the enclosing method
            guard = not cond and c is not n and (ty in COND or ty == "binary_expression")
            stack.extend((x, 1 if guard and is_guard(c, x) else cond, ty) for x in reversed(c.children))


def _params(fps):
    out = []
    if fps is None:
        return out
    for p in fps.named_children:
        if p.type == "formal_parameter":
            out.append([_t(p.child_by_field_name("type")), _t(p.child_by_field_name("name")),
                        [a[0] for a in _annotations(_modifiers(p))]])
        elif p.type == "spread_parameter":
            ty = next((_t(x) for x in p.named_children if x.type not in ("modifiers", "variable_declarator")), "")
            vd = next((x for x in p.named_children if x.type == "variable_declarator"), None)
            out.append([ty + "...", _t(vd.child_by_field_name("name")) if vd is not None else "", []])
    return out


def _is_accessor(name, params, body_node, fields):
    if body_node is None:
        return False
    stmts = [s for s in body_node.named_children if s.type not in ("line_comment", "block_comment")]
    if len(stmts) != 1:
        return False
    s = _t(stmts[0])
    if re.match(r"^(get|is)[A-Z]", name) and not params:
        return bool(re.match(r"^return\s+(this\.)?\w+\s*;$", s))
    if re.match(r"^set[A-Z]", name) and len(params) == 1:
        return bool(re.match(r"^(this\.)?\w+\s*=\s*\w+\s*;$", s))
    return False


def extract(path, data):
    tree = _PARSER.parse(data)
    root = tree.root_node
    out = {"path": path, "package": "", "imports": [], "static_imports": [], "types": []}
    for c in root.named_children:
        if c.type == "package_declaration":
            out["package"] = _t(next((x for x in c.named_children if x.type in ("scoped_identifier", "identifier")), None))
        elif c.type == "import_declaration":
            txt = _t(c).replace("import", "", 1).rstrip(";").strip()
            if txt.startswith("static "):
                out["static_imports"].append(txt[7:].strip())
            else:
                out["imports"].append(txt)

    def do_type(n, outer):
        kind = n.type.replace("_declaration", "").replace("annotation_type", "annotation")
        name = _t(n.child_by_field_name("name"))
        full = (outer + "." + name) if outer else name
        mods = _modifiers(n)
        t = {"name": full, "kind": kind, "line": n.start_point[0] + 1, "end": n.end_point[0] + 1,
             "annots": _annotations(mods), "mods": _mod_words(mods), "doc": _doc(n),
             "extends": [], "implements": [], "fields": {}, "methods": [], "consts": {}, "flines": {}, "fcols": {}}
        sc = n.child_by_field_name("superclass")
        if sc is not None:
            t["extends"] = [_t(x) for x in sc.named_children]
        si = n.child_by_field_name("interfaces")
        if si is not None:
            for tl in si.named_children:
                t["implements"] += [_t(x) for x in tl.named_children] if tl.type == "type_list" else [_t(tl)]
        for c in n.named_children:
            if c.type == "extends_interfaces":
                for tl in c.named_children:
                    t["extends"] += [_t(x) for x in tl.named_children] if tl.type == "type_list" else [_t(tl)]
        if n.type == "record_declaration":
            for p in _params(n.child_by_field_name("parameters")):
                t["fields"][p[1]] = p[0]
                t["flines"][p[1]] = n.start_point[0] + 1
        body = n.child_by_field_name("body")
        members = []
        if body is not None:
            for c in body.named_children:
                if c.type == "enum_body_declarations":
                    members += c.named_children
                else:
                    members.append(c)
        for m in members:
            if m.type == "field_declaration" or m.type == "constant_declaration":
                ft = _t(m.child_by_field_name("type"))
                mw = _mod_words(_modifiers(m))
                # @Value("${svc.base-url}") String baseUrl: a URL or topic built from it reads as ${svc.base-url}
                fan = _annotations(_modifiers(m))
                val = next((a[1].get("value") for a in fan if a[0] == "Value"), None)
                # the column (or JSON / document key) a field is stored under, when an annotation renames it
                col = next((a[1].get("name") or a[1].get("value") for a in fan
                            if a[0] in ("Column", "TableField", "TableId", "JoinColumn", "Field", "JsonProperty", "SerializedName")
                            and isinstance(a[1].get("name") or a[1].get("value"), str)), None)
                for d in m.named_children:
                    if d.type == "variable_declarator":
                        fn = _t(d.child_by_field_name("name"))
                        t["fields"][fn] = ft
                        t["flines"][fn] = d.start_point[0] + 1
                        if col:
                            t["fcols"][fn] = col
                        if isinstance(val, str) and val.startswith("${"):
                            t["consts"][fn] = val
                        v = d.child_by_field_name("value")
                        if v is not None and ("final" in mw or m.type == "constant_declaration"):
                            sv = _str_value(v)
                            if isinstance(sv, str) and v.type in ("string_literal", "binary_expression"):
                                t["consts"][fn] = sv
                        elif v is not None and v.type == "string_literal":
                            # private String hostname = "http://visits-service/": a base URL with a setter for tests
                            sv = _str_value(v)
                            if isinstance(sv, str) and re.match(r"(\w+://|/)", sv):
                                t["consts"][fn] = sv
            elif m.type in ("method_declaration", "constructor_declaration", "compact_constructor_declaration"):
                is_ctor = m.type != "method_declaration"
                mods = _modifiers(m)
                params = _params(m.child_by_field_name("parameters"))
                bodyn = m.child_by_field_name("body")
                b = _Body()
                if bodyn is not None:
                    b.walk(bodyn)
                thr = []
                for c in m.children:
                    if c.type == "throws":
                        thr = [_t(x) for x in c.named_children]
                mname = "<init>" if is_ctor else _t(m.child_by_field_name("name"))
                text = m.text
                t["methods"].append({
                    "name": mname, "ret": "" if is_ctor else _t(m.child_by_field_name("type")),
                    "params": params, "annots": _annotations(mods), "mods": _mod_words(mods),
                    "sk": mname + "(" + ",".join(base_type(p[0]) for p in params) + ")",
                    "line": m.start_point[0] + 1, "end": m.end_point[0] + 1,
                    "doc": _doc(m), "calls": b.calls, "locals": b.locals,
                    "throws": sorted(set(thr) | set(b.throws)), "abstract": bodyn is None,
                    "acc": (not is_ctor) and _is_accessor(mname, params, bodyn, t["fields"]),
                    "hash": hashlib.sha1(text).hexdigest()[:10],
                    "loc": m.end_point[0] - m.start_point[0] + 1,
                })
            elif m.type in TYPE_DECLS:
                do_type(m, full)
        out["types"].append(t)

    for c in root.named_children:
        if c.type in TYPE_DECLS:
            do_type(c, "")
    return out
