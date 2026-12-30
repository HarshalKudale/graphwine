"""Rust extractor. Same shapes as the Kotlin, C# and PHP ones; RsMixin adds modules, impls and web frameworks.

Expressions: ["var",x] ["path",[segments]] ["pcall",[segments],argc,[args]] ["call",receiver,name,argc,type?] ["field",r,x] ["cast",T] ["lam",r,fn,i]
             ["elem",r] ["pathv",[segments]] (a constant or enum value) ["variant",[segments],i] (what an enum variant holds) ["tup",[shapes]] ["comp",r,i]
Types are kept without what wraps them: Arc<Mutex<Option<T>>>, Result<Json<T>, E> and &mut T all read as T.
"""
import re

from .grammar import Lazy
from .java import _t, base_type
from .kotlin import blank

_PARSER = Lazy("tree_sitter_rust")
MAX_CHAIN = 120
WRAP = {"Arc", "Rc", "Box", "RefCell", "Cell", "Mutex", "RwLock", "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard", "Cow", "Pin", "Ref", "RefMut", "Weak", "Option", "Result",
        "Json", "State", "Extension", "Path", "Query", "Form", "Data", "OnceCell", "OnceLock", "LazyLock", "Lazy", "Request", "Response", "ReqData", "ManuallyDrop", "Reverse",
        "JoinHandle", "Poll", "IoResult", "Valid", "Validated", "Self_"}
MAKE = {"new", "from", "clone", "pin", "some"}
VERBS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD", "options": "OPTIONS", "any": "ANY", "on": "ANY", "trace": "TRACE"}


def is_source(p):
    return p.endswith(".rs")


def is_test_path(p):
    return re.search(r"(^|/)(tests|benches)/", p.replace("\\", "/")) is not None


def split_args(s):
    out, d, cur = [], 0, ""
    for ch in s:
        d += (ch in "<([") - (ch in ">)]")
        if ch == "," and d == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [x.strip() for x in out + [cur] if x.strip()]


def rtype(s, keep=False):
    s = re.sub(r"\s+", " ", (s or "").replace("->", "\1")).strip()
    for _ in range(12):
        s0 = s
        s = re.sub(r"^(&|\*const |\*mut |mut |dyn |impl |'\w+ ?|for<[^>]*> )+", "", s).strip()
        if s.startswith("(") and s.endswith(")") and len(split_args(s[1:-1])) == 1 and "\1" not in s:
            s = s[1:-1].strip()
        if s.startswith("[") and s.endswith("]"):
            s = "Vec<" + re.sub(r";[^;\]]*$", "", s[1:-1]).strip() + ">"
        m = re.match(r"([\w:]+?)(?:::)?<(.*)>$", s)
        if m:
            args = [a for a in split_args(m.group(2)) if not a.startswith("'")]
            if m.group(1).split("::")[-1] in WRAP and args and not keep:
                s = args[0]
            m2 = re.match(r"(?:Item|Output)\s*=\s*(.*)", args[0]) if args else None
            if m2 and m.group(1).split("::")[-1] in ("Iterator", "IntoIterator", "Stream", "DoubleEndedIterator", "ExactSizeIterator"):
                s = "Vec<" + m2.group(1) + ">"
            elif m2:
                s = m2.group(1)
        if "+" in s and "<" not in s.split("+")[0]:
            s = s.split("+")[0].strip()
        if s == s0:
            break
    if s.startswith("(") and s.endswith(")") and "\1" not in s and len(split_args(s[1:-1])) > 1:  # (Client, State): each part keeps its type
        return "Tup<" + ", ".join(rtype(a) or "_" for a in split_args(s[1:-1])) + ">"
    if s.startswith("(") or "\1" in s or s in ("_", "!", ""):
        return ""
    m = re.match(r"([\w:]+?)(?:::)?<(.*)>$", s)
    if m:
        return m.group(1).replace("::", ".") + "<" + ", ".join(rtype(a) or "_" for a in split_args(m.group(2)) if not a.startswith("'")) + ">"
    return re.sub(r"<.*", "", s).replace("::", ".")


def segs(n):
    """a::b::<T>::c -> ['a','b','c']"""
    s = re.sub(r"\s+", "", _t(n))
    s = re.sub(r"^<(.+?)as.*?>", r"\1", s)
    while "<" in s:
        s2 = re.sub(r"(::)?<[^<>]*>", "", s)
        if s2 == s:
            break
        s = s2
    return [x for x in s.split("::") if x]


def string(n):
    if n is None:
        return None
    if n.type == "reference_expression" and n.named_children:
        return string(n.named_children[-1])
    if n.type == "string_literal":
        return _t(n)[_t(n).find('"') + 1:-1].replace("\\\n", " ").replace('\\"', '"')
    if n.type == "raw_string_literal":
        return re.sub(r'^b?r#*"|"#*$', "", _t(n))
    if n.type == "macro_invocation" and segs(n.child_by_field_name("macro"))[-1:] in (["format"], ["concat"]):
        m = re.search(r'"((?:[^"\\]|\\.)*)"(.*)\)$', _t(n), re.S)
        if m:
            args = [a.strip().lstrip("&") for a in split_args(m.group(2).lstrip(", ").rstrip(")")) if a.strip()]
            it = iter(args)
            return re.sub(r"\{(:[^{}]*)?\}", lambda x: "{" + re.sub(r"\(.*", "", next(it, "")).split(" = ")[-1] + "}", m.group(1))
    return None


def attrs(n):
    """The attributes written above an item: [[path, text of its arguments]]."""
    out, p = [], n.prev_named_sibling
    while p is not None and p.type in ("attribute_item", "line_comment", "block_comment"):
        if p.type == "attribute_item":
            a = p.named_children[0] if p.named_children else None
            if a is not None and a.named_children:
                out.insert(0, [_t(a.named_children[0]), _t(a.child_by_field_name("arguments"))])
        p = p.prev_named_sibling
    return out


def doc_of(n):
    out, p = [], n.prev_named_sibling
    while p is not None and p.type in ("attribute_item", "line_comment"):
        if p.type == "line_comment":
            if not _t(p).startswith("///"):
                break
            out.insert(0, _t(p)[3:].strip())
        p = p.prev_named_sibling
    s = " ".join(out)
    return (re.match(r"(.+?[.!?])(\s|$)", s) or re.match(r"(.*)", s)).group(1)[:200] if s else ""


def annots(at):
    out = []
    for p, a in at:
        s = re.search(r'"([^"]*)"', a or "")
        out.append([p.split("::")[-1], {"value": s.group(1)} if s else {}])
        if re.search(r"(^|::)(test|rstest|test_case|quickcheck|proptest)$", p):
            out.append(["Test", {}])
    return out


class _Body:
    def __init__(self, ext, name):
        self.x, self.name = ext, name
        self.calls, self.locals, self.facc, self.routes, self.nests = [], {}, [], [], []
        self.params = set()

    def rx(self, n, env, d=0):
        if n is None or d > MAX_CHAIN:
            return ["other"]
        ty = n.type
        if ty in ("identifier", "self"):
            return ["this"] if ty == "self" else env.get(_t(n)) or ["var", _t(n)]
        if ty in ("try_expression", "await_expression", "parenthesized_expression", "unary_expression", "reference_expression") and n.named_children:
            return self.rx(n.child_by_field_name("value") or n.named_children[-1], env, d + 1)
        if ty == "field_expression":
            f = _t(n.child_by_field_name("field"))
            return (["comp", self.rx(n.child_by_field_name("value"), env, d + 1), int(f)] if f.isdigit() else ["field", self.rx(n.child_by_field_name("value"), env, d + 1), f])
        if ty == "scoped_identifier":
            return ["pathv", segs(n)]
        if ty == "call_expression":
            f, args = n.child_by_field_name("function"), n.child_by_field_name("arguments")
            args = [a for a in args.named_children if a.type not in ("line_comment", "block_comment")] if args is not None else []
            targ = ""
            if f.type == "generic_function":
                a = f.child_by_field_name("type_arguments")
                targ = rtype(_t(a.named_children[0])) if a is not None and a.named_children else ""
                f = f.child_by_field_name("function")
            if f.type == "field_expression":
                nm = _t(f.child_by_field_name("field"))
                if nm in ("block_on", "spawn", "spawn_blocking") and args:
                    return self.rx(args[0], env, d + 1)
                if nm in ("map", "and_then", "then") and args and args[0].type == "closure_expression":
                    r = self.rx(f.child_by_field_name("value"), env, d + 1)
                    b = args[0].child_by_field_name("body")
                    return ["mapped", r, self.rx(b, self.closure(args[0], r, nm, env), d + 1) if b is not None and b.type != "block" else ["other"]]
                return ["call", self.rx(f.child_by_field_name("value"), env, d + 1), nm, len(args)] + ([targ] if targ else [])
            if f.type in ("identifier", "scoped_identifier"):
                s = segs(f)
                if s and args and (s[-1] in ("Some", "Ok", "Json", "State", "Extension", "Reverse") or len(s) > 1 and s[-2] in WRAP and s[-1] in MAKE):
                    return self.rx(args[0], env, d + 1)
                return ["pcall", s, len(args)] + ([targ] if targ else [])
            return ["other"]
        if ty == "struct_expression":
            return ["cast", rtype(_t(n.child_by_field_name("name")))]
        if ty == "type_cast_expression":
            return ["cast", rtype(_t(n.child_by_field_name("type")))]
        if ty == "index_expression":
            return ["elem", self.rx(n.named_children[0], env, d + 1)]
        if ty in ("string_literal", "raw_string_literal"):
            return ["cast", "str"]
        if ty == "tuple_expression":
            return ["tup", [self.rx(c, env, d + 1) for c in n.named_children]]
        if ty == "array_expression" and n.named_children:
            return ["arr", self.rx(n.named_children[0], env, d + 1)]
        if ty == "macro_invocation":
            nm = segs(n.child_by_field_name("macro"))[-1:]
            if nm == ["vec"]:
                a = self.x.macro_args(n)
                return ["arr", self.rx(a[0], env, d + 1)] if a else ["other"]
            if nm in (["query_as"], ["query_as_unchecked"]):
                a = self.x.macro_args(n)
                return ["cast", "Vec<" + _t(a[0]).replace("::", ".") + ">"] if a else ["other"]
            return ["cast", "str"] if nm == ["format"] else ["other"]
        if ty in ("if_expression", "match_expression", "block", "unsafe_block", "async_block") and n.named_children:
            b = n.child_by_field_name("consequence") or n.child_by_field_name("body") or n.named_children[-1]
            if ty == "match_expression":
                outs = [self.rx(a.child_by_field_name("value"), env, d + 1) for a in b.named_children[:4] if a.type == "match_arm"]
                outs = [o for o in outs if o != ["other"]]
                r = outs[0] if outs else ["other"]
                for o in outs[1:]:
                    r = ["or", r, o]
                return r
            while b.type in ("block", "unsafe_block") and b.named_children:
                b = b.named_children[-1]
            return self.rx(b, env, d + 1) if b != n and b.type not in ("expression_statement", "let_declaration") else ["other"]
        return ["other"]

    def bind(self, p, s, env=None):
        """Names a pattern introduces, with what they hold."""
        if p is None:
            return
        ty = p.type
        put = self.locals.__setitem__ if env is None else env.__setitem__
        if ty == "identifier":
            put(_t(p), s if s[0] != "cast" else s[1])
            if env is not None:
                env[_t(p)] = s
        elif ty in ("ref_pattern", "mut_pattern", "reference_pattern", "match_pattern", "captured_pattern", "or_pattern", "slice_pattern"):
            for c in p.named_children[:1 if ty != "slice_pattern" else 9]:
                if c.type != "mutable_specifier":
                    self.bind(c, s if ty != "slice_pattern" else ["elem", s], env)
            if ty in ("mut_pattern", "reference_pattern") and len(p.named_children) > 1:
                self.bind(p.named_children[-1], s, env)
        elif ty == "tuple_struct_pattern":
            t = segs(p.child_by_field_name("type"))
            for i, c in enumerate(p.named_children[1:]):
                self.bind(c, s if t[-1:] and t[-1] in ("Some", "Ok") else ["other"] if t[-1:] == ["Err"] else ["variant", t, i, s], env)
        elif ty == "tuple_pattern":
            for i, c in enumerate(p.named_children):
                self.bind(c, s[1][i] if s[0] == "tup" and i < len(s[1]) else ["comp", s, i], env)
        elif ty == "struct_pattern":
            t = segs(p.child_by_field_name("type"))
            for f in p.named_children[1:]:
                if f.type == "field_pattern":
                    nm = _t(f.child_by_field_name("name"))
                    self.bind(f.child_by_field_name("pattern") or f.child_by_field_name("name"), ["vfield", t, nm], env)
        elif ty == "shorthand_field_identifier":
            put(_t(p), s)

    def closure(self, c, recv, nm, env):
        e2 = dict(env)
        ps = c.child_by_field_name("parameters")
        for i, p in enumerate(ps.named_children if ps is not None else ()):
            if p.type == "parameter":
                self.bind(p.child_by_field_name("pattern"), ["cast", rtype(_t(p.child_by_field_name("type")))], e2)
            else:
                self.bind(p, ["lam", recv, nm, i], e2)
        return e2

    def walk(self, body, env=None, var=""):
        stack = [(body, 0, env or {}, None, "")]
        while stack:
            n, cond, env, up, how = stack.pop()
            ty, ln = n.type, n.start_point[0] + 1
            if ty in ("line_comment", "block_comment", "attribute_item", "type_arguments", "use_declaration"):
                continue
            if ty in ("function_item", "impl_item", "struct_item", "enum_item", "trait_item", "mod_item"):
                self.x.scan_one(n)
                continue
            if ty == "call_expression":
                f = n.child_by_field_name("function")
                a = n.child_by_field_name("arguments")
                args = [c for c in a.named_children if c.type not in ("line_comment", "block_comment")] if a is not None else []
                if self.route(f, args, env, n, var, cond):
                    continue
                g = f.child_by_field_name("function") if f.type == "generic_function" else f
                if g.type == "field_expression":
                    r, nm = self.rx(g.child_by_field_name("value"), env), _t(g.child_by_field_name("field"))
                    at = g.child_by_field_name("field").start_point[0] + 1
                    stack.append((g.child_by_field_name("value"), cond, env, n, ""))
                elif g.type in ("identifier", "scoped_identifier"):
                    s = segs(g)
                    r, nm, at = (["path", s[:-1]] if len(s) > 1 else ["none"]), s[-1] if s else None, ln
                else:
                    r, nm, at = ["other"], None, ln
                    stack.append((g, cond, env, n, ""))
                if nm:
                    self.call(nm, r, args, at, cond, env)
                for x in args:
                    if x.type == "closure_expression":
                        stack.append((x.child_by_field_name("body"), cond, self.closure(x, r, nm or "", env), x, ""))
                        continue
                    if x.type == "scoped_identifier" or x.type == "identifier" and _t(x) not in env and _t(x) not in self.locals and _t(x) not in self.params:
                        s = segs(x)  # .map(Order::price), get(show): a function handed over by name, if it is one
                        self.calls.append([s[-1], ["path", s[:-1]] if len(s) > 1 else ["none"], -1, x.start_point[0] + 1, cond, None, [], None, {"ref": 1}])
                    stack.append((x, cond, env, n, ""))
                continue
            if ty == "macro_invocation":
                nm = segs(n.child_by_field_name("macro"))
                xs = self.x.macro_args(n)
                if nm and re.match(r"query(_as|_scalar|_file)?(_unchecked)?$", nm[-1]):
                    q = next((string(x) for x in xs if string(x) is not None), None)
                    if q:
                        self.calls.append([nm[-1], ["path", ["sqlx"]], len(xs), ln, cond, ["str", q], [], q, {"macro": 1}])
                elif nm:
                    self.calls.append([nm[-1], ["none"], -1, ln, cond, None, [], None, {"macro": 1}])
                if nm[-1:] == ["select"]:
                    xs = [x for x in xs]
                stack += [(x, cond, env, n, "") for x in reversed(xs)]
                continue
            if ty == "closure_expression":
                stack.append((n.child_by_field_name("body"), cond, self.closure(n, ["other"], "", env), n, ""))
                continue
            if ty == "let_declaration":
                v, t, p = n.child_by_field_name("value"), n.child_by_field_name("type"), n.child_by_field_name("pattern")
                tt = rtype(_t(t)) if t is not None else ""
                s = ["cast", tt] if tt and "_" not in re.findall(r"\w+", tt) else self.rx(v, env)
                self.bind(p, s)
                if v is not None and p is not None and p.type in ("identifier", "mut_pattern") and re.search(r"Router\s*::|\bscope\(|ServiceConfig", _t(v)):
                    nm = _t(p).replace("mut ", "")
                    keep = self.calls
                    self.walk(v, env, nm)
                    self.calls = keep
                    continue
            elif ty in ("let_condition", "for_expression"):
                v = self.rx(n.child_by_field_name("value"), env)
                self.bind(n.child_by_field_name("pattern"), ["elem", v] if ty[0] == "f" else v)
            elif ty == "match_expression":
                v = self.rx(n.child_by_field_name("value"), env)
                b = n.child_by_field_name("body")
                stack.append((n.child_by_field_name("value"), cond, env, n, ""))
                for a in b.named_children if b is not None else ():
                    if a.type == "match_arm":
                        e2 = dict(env)
                        p = a.child_by_field_name("pattern")
                        self.bind(p, v, e2)
                        g = p.child_by_field_name("condition") if p is not None else None
                        if g is not None:
                            stack.append((g, 1, e2, a, ""))
                        stack.append((a.child_by_field_name("value"), 1, e2, a, ""))
                continue
            elif ty == "field_expression":
                f = _t(n.child_by_field_name("field"))
                if not f.isdigit():
                    self.facc.append([self.rx(n.child_by_field_name("value"), env), f, n.end_point[0] + 1, "w" if how == "target" else "r"])
            elif ty == "struct_expression":
                t = rtype(_t(n.child_by_field_name("name")))
                b = n.child_by_field_name("body")
                for f in b.named_children if b is not None else ():
                    if f.type in ("field_initializer", "shorthand_field_initializer"):
                        self.facc.append([["cast", t], _t(f.child_by_field_name("field") or f.named_children[0]), f.start_point[0] + 1, "w"])
            c0 = n.child_by_field_name("condition") if ty in ("if_expression", "while_expression") else None
            kids = []
            for c in n.named_children:
                guard = c0 is not None and c != c0 or ty == "binary_expression" and c == n.child_by_field_name("right") and any(x.type in ("&&", "||") for x in n.children)
                kids.append((c, 1 if guard else cond, env, n, "target" if ty in ("assignment_expression", "compound_assignment_expr") and c == n.child_by_field_name("left") else ""))
            stack.extend(reversed(kids))

    def call(self, nm, r, args, line, cond, env):
        s = string(args[0]) if args else None
        a0 = ["str", s] if s is not None else ["name", segs(args[0])[-1]] if args and args[0].type in ("identifier", "scoped_identifier") and segs(args[0]) else None
        o = {}
        if len(args) > 1:
            o["a1"] = string(args[1])
        self.calls.append([nm, r, len(args), line, cond, a0, [self.rx(x, env) for x in args[:5]], s, o])

    # ---------- routes ----------
    def handler(self, h, verb, n, env):
        if h.type == "closure_expression":
            self.x.nroute += 1
            m = blank(f"{self.name}.{verb.lower()}{self.x.nroute}", n)
            m["mods"] = ["static"]
            b = _Body(self.x, m["name"])
            b.locals, b.params = dict(self.locals), self.params
            b.walk(h.child_by_field_name("body"), b.closure(h, ["other"], "", env))
            m.update(calls=b.calls, locals=b.locals, facc=b.facc)
            self.x.file["methods"].append(m)
            return ["fn", m["name"]]
        if h.type == "call_expression":  # get(limit(show)), handler.layer(..)
            f = h.child_by_field_name("function")
            f = f.child_by_field_name("value") if f.type == "field_expression" else f
            return self.handler(f, verb, n, env)
        return segs(h) if h.type in ("identifier", "scoped_identifier", "generic_function") else None

    def methods(self, n, env):
        """get(show).post(create), web::get().to(show) -> [(verb, handler)]"""
        out, bare = [], None
        while n is not None and n.type == "call_expression":
            f, a = n.child_by_field_name("function"), n.child_by_field_name("arguments").named_children
            if f.type == "field_expression":
                nm = _t(f.child_by_field_name("field"))
                nxt = f.child_by_field_name("value")
            else:
                nm, nxt = segs(f)[-1] if segs(f) else "", None
            v = VERBS.get(re.sub(r"_service$|_with$", "", nm))
            if nm in ("to", "to_async") and a:
                bare = a[0]
            elif v and (a or bare is not None):
                h = self.handler(bare if bare is not None else a[-1], v, n, env)
                bare = None
                if h:
                    out.append([v, h])
            n = nxt
        return out[::-1]

    def route(self, f, args, env, n, var, cond):
        """One call of a router chain: true when it was all about routes."""
        if f.type != "field_expression":
            return False
        nm, v = _t(f.child_by_field_name("field")), f.child_by_field_name("value")
        if nm not in ("route", "nest", "merge", "nest_service", "service", "configure", "mount", "scope") or not args:
            return False
        s = string(args[0])
        ln = f.child_by_field_name("field").start_point[0] + 1
        pre = self.scope_of(v)
        if nm == "route" and len(args) > 1:
            ms = self.methods(args[1], env)
            if not ms:
                return False
            path = s if s is not None else "{" + _t(args[0]) + "}"
            self.routes += [[vb, pre + "/" + path.lstrip("/") if pre else path, h, ln, var] for vb, h in ms]
        elif nm == "route" and pre:  # web::resource("/x").route(web::get().to(h))
            self.routes += [[vb, pre, h, ln, var] for vb, h in self.methods(args[0], env)]
        elif nm in ("nest", "merge", "service", "configure", "mount", "scope"):
            tgt, p = args[-1], s if nm in ("nest", "mount", "scope") and s is not None else pre
            if nm == "mount" and tgt.type == "macro_invocation":
                self.nests += [[p, "fn", segs(x), var] for x in self.x.macro_args(tgt)]
            elif tgt.type == "identifier" and _t(tgt) in self.locals:
                self.nests.append([p, "var", _t(tgt), var])
            elif tgt.type in ("identifier", "scoped_identifier"):
                self.nests.append([p, "fn", segs(tgt), var])
            else:
                x = tgt
                while x.type == "call_expression" and x.child_by_field_name("function").type == "field_expression" and \
                        _t(x.child_by_field_name("function").child_by_field_name("field")) not in ("route", "nest", "merge", "service", "configure"):
                    x = x.child_by_field_name("function").child_by_field_name("value")
                if x.type == "call_expression" and x.child_by_field_name("function").type in ("identifier", "scoped_identifier") and segs(x.child_by_field_name("function"))[-1] not in ("new", "scope"):
                    self.nests.append([p, "fn", segs(x.child_by_field_name("function")), var])
                    self.walk(tgt, env, var)
                elif x.type == "call_expression" and x.child_by_field_name("function").type == "field_expression" and _t(x.child_by_field_name("function").child_by_field_name("field")) == "handler":
                    pass
                else:  # a router written in place
                    self.x.nvar += 1
                    v2 = f"#{self.x.nvar}"
                    self.nests.append([p, "var", v2, var])
                    self.walk(tgt, env, v2)
        else:
            return False
        self.walk(v, env, var)
        return True

    def scope_of(self, v):
        """The path of the web::scope(..) or web::resource(..) a chain starts from."""
        while v is not None and v.type == "call_expression":
            f = v.child_by_field_name("function")
            if f.type != "field_expression":
                a = v.child_by_field_name("arguments").named_children
                return string(a[0]) or "" if segs(f)[-1:] and segs(f)[-1] in ("scope", "resource") and a else ""
            v = f.child_by_field_name("value")
        return ""


class Ext:
    def __init__(self, path):
        self.path, self.nroute, self.nvar, self.nmac = path, 0, 0, 0
        self.keep = []   # trees of re-parsed macros: a node dies with its tree
        self.out = {"path": path, "kt": True, "rs": True, "package": "", "imports": [], "static_imports": [], "types": [], "uses": [], "impls": [], "mods": [], "inl": []}
        self.file = self.main = self.new_type("", "file", 1, 1)

    @staticmethod
    def new_type(name, kind, line, end):
        return {"name": name, "kind": kind, "line": line, "end": end, "annots": [], "mods": [], "doc": "", "extends": [], "implements": [], "fields": {}, "methods": [],
                "consts": {}, "flines": {}, "fcols": {}, "fvals": {}, "variants": {}, "tps": {}, "kt": True, "rs": True}

    def macro_args(self, n):
        """The expressions inside a macro call, parsed as if they were arguments."""
        tt = n.named_children[-1]
        if tt.type != "token_tree":
            return []
        s = tt.text[1:-1]
        if not s.strip() or len(s) > 20000 or self.nmac > 3000:
            return []
        self.nmac += 1
        if re.match(rb"\s*(biased;|\w[\w\s]*=)", s) and _t(n.child_by_field_name("macro")).endswith("select") or b"=>" in s and _t(n.child_by_field_name("macro")).endswith("select"):
            s = re.sub(rb"=>\s*([^,{\n]+),", rb"=> { \1 }", s.replace(b"biased;", b""))
            s = b"{" + re.sub(rb"(?m)^(\s*)([^\n=]+?)\s=\s([^\n]+?)\s*=>", rb"\1if let \2 = \3 ", s) + b"}"
        s = re.sub(rb";(\s*[\w.()]+\s*)$", rb",\1", s)
        tree = _PARSER.parse(b"\n" * tt.start_point[0] + b"fn m(){f(" + s + b")}")
        self.keep.append(tree)
        st = [tree.root_node]
        while st:
            x = st.pop(0)
            if x.type == "arguments":
                return [c for c in x.named_children if c.type not in ("line_comment", "block_comment", "ERROR")]
            st += x.named_children
        return []

    def run(self, root):
        self.main["end"] = root.end_point[0] + 1
        self.items(root)
        if self.main["methods"] or self.main["fields"]:
            self.out["types"].insert(0, self.main)
        else:
            self.out["types"].insert(0, self.main)
        return self.out

    def items(self, body):
        for c in body.named_children:
            self.scan_one(c)

    def scan_one(self, c):
        ty = c.type
        if ty == "function_item":
            self.file["methods"].append(self.function(c, ["static"]))
        elif ty in ("struct_item", "enum_item", "union_item", "trait_item"):
            self.type(c)
        elif ty == "impl_item":
            self.impl(c)
        elif ty == "use_declaration":
            pub = any(x.type == "visibility_modifier" for x in c.named_children)
            self.use(c.child_by_field_name("argument"), [], pub)
        elif ty in ("const_item", "static_item"):
            nm, v = _t(c.child_by_field_name("name")), c.child_by_field_name("value")
            self.file["fields"][nm], self.file["flines"][nm] = rtype(_t(c.child_by_field_name("type"))), c.start_point[0] + 1
            if string(v) is not None:
                self.file["consts"][nm] = string(v)
        elif ty == "mod_item":
            b = c.child_by_field_name("body")
            nm = _t(c.child_by_field_name("name"))
            if b is None:
                at = next((re.search(r'"([^"]+)"', _t(p)) for p in self.path_attr(c)), None)
                if at:  # #[path = "common/ai.rs"] mod ai;
                    self.out["mods"].append([nm, at.group(1)])
                return
            test = any("test" in (a[1] or "") for a in attrs(c) if a[0] == "cfg")
            keep = self.file
            if test:
                self.file = self.new_type("." + nm, "file", c.start_point[0] + 1, c.end_point[0] + 1)
                self.file["intest"] = True
                self.out["types"].append(self.file)
            n0 = len(self.out["uses"])
            self.out["inl"].append(nm)
            self.items(b)
            for u in self.out["uses"][n0:]:  # an inline module is read as part of its file
                if u[0][:1] == ["super"]:
                    u[0] = ["self"] + u[0][1:]
            self.file = keep

    @staticmethod
    def path_attr(c):
        p = c.prev_named_sibling
        while p is not None and p.type in ("attribute_item", "line_comment"):
            if p.type == "attribute_item" and re.match(r"#\[\s*path\s*=", _t(p)):
                return [p]
            p = p.prev_named_sibling
        return []

    def use(self, n, pre, pub):
        if n is None:
            return
        ty = n.type
        if ty in ("identifier", "scoped_identifier", "crate", "self", "super", "metavariable"):
            s = pre + segs(n)
            if s[-1:] == ["self"] and len(s) > 1:
                s = s[:-1]
            self.out["uses"].append([s, s[-1], pub])
        elif ty == "use_as_clause":
            s = pre + segs(n.child_by_field_name("path"))
            self.out["uses"].append([s[:-1] if s[-1] == "self" else s, _t(n.child_by_field_name("alias")), pub])
        elif ty == "use_wildcard":
            self.out["uses"].append([pre + (segs(n.named_children[0]) if n.named_children else []), "*", pub])
        elif ty == "scoped_use_list":
            p = n.child_by_field_name("path")
            for c in n.child_by_field_name("list").named_children:
                self.use(c, pre + (segs(p) if p is not None else []), pub)
        elif ty == "use_list":
            for c in n.named_children:
                self.use(c, pre, pub)

    @staticmethod
    def bounds(n):
        """{T: Repo} of <T: Repo> and where T: Repo"""
        out = {}
        tp = n.child_by_field_name("type_parameters")
        wc = next((c for c in n.named_children if c.type == "where_clause"), None)
        for c in (tp.named_children if tp is not None else []) + (wc.named_children if wc is not None else []):
            l, b = c.child_by_field_name("name") or c.child_by_field_name("left"), c.child_by_field_name("bounds")
            if l is not None and b is not None:
                bs = [rtype(_t(x)) for x in b.named_children if x.type != "lifetime"]
                bs = [x for x in bs if x and base_type(x) not in ("Send", "Sync", "Clone", "Debug", "Sized", "Copy", "Display", "Default", "Unpin", "PartialEq", "Eq", "Hash", "Serialize")]
                if bs:
                    out.setdefault(_t(l), bs[0])
        return out

    def type(self, c):
        nm = _t(c.child_by_field_name("name"))
        t = self.new_type(nm, {"enum_item": "enum", "trait_item": "interface"}.get(c.type, "class"), c.start_point[0] + 1, c.end_point[0] + 1)
        at = attrs(c)
        t["annots"], t["doc"], t["tps"] = [a for a in annots(at) if a[0] not in ("Test",)], doc_of(c), self.bounds(c)
        if self.file.get("intest"):
            t["intest"] = True
        b = c.child_by_field_name("body")
        if c.type == "trait_item":
            bd = c.child_by_field_name("bounds")
            t["extends"] = [x for x in (rtype(_t(y)) for y in (bd.named_children if bd is not None else []) if y.type != "lifetime") if x]
            for x in b.named_children if b is not None else ():
                if x.type in ("function_item", "function_signature_item"):
                    t["methods"].append(self.function(x, []))
        elif c.type == "enum_item":
            for v in b.named_children if b is not None else ():
                if v.type == "enum_variant":
                    vn = _t(v.child_by_field_name("name"))
                    t["fields"][vn], t["flines"][vn] = nm, v.start_point[0] + 1
                    vb = v.child_by_field_name("body")
                    if vb is not None:
                        t["variants"][vn] = self.fields(vb)[0]
        elif b is not None:
            t["fields"], t["flines"], t["fcols"] = self.fields(b)
        self.out["types"].append(t)

    @staticmethod
    def fields(b):
        fs, ls, cols, i = {}, {}, {}, 0
        for x in b.named_children:
            if x.type == "field_declaration":
                n = _t(x.child_by_field_name("name"))
                fs[n], ls[n] = rtype(_t(x.child_by_field_name("type"))), x.start_point[0] + 1
                r = next((re.search(r'rename\s*=\s*"([^"]+)"', a[1] or "") for a in attrs(x) if a[0] in ("serde", "sqlx") and "rename =" in (a[1] or "")), None)
                if r:
                    cols[n] = r.group(1)
            elif b.type == "ordered_field_declaration_list" and x.type not in ("visibility_modifier", "attribute_item", "line_comment"):
                fs[str(i)], ls[str(i)] = rtype(_t(x)), x.start_point[0] + 1
                i += 1
        return fs, ls, cols

    def impl(self, c):
        tr, b = c.child_by_field_name("trait"), c.child_by_field_name("body")
        owner = rtype(_t(c.child_by_field_name("type")))
        tps = self.bounds(c)
        ms, consts = [], {}
        for x in b.named_children if b is not None else ():
            if x.type == "function_item":
                m = self.function(x, [])
                m["tps"] = {**tps, **m["tps"]}
                if tr is not None:
                    m["trait"] = rtype(_t(tr))
                ms.append(m)
            elif x.type == "const_item":
                consts[_t(x.child_by_field_name("name"))] = [rtype(_t(x.child_by_field_name("type"))), string(x.child_by_field_name("value")), x.start_point[0] + 1]
        self.out["impls"].append([owner, rtype(_t(tr)) if tr is not None else "", ms, consts, bool(self.file.get("intest")), c.start_point[0] + 1])

    def function(self, c, mods):
        nm = _t(c.child_by_field_name("name"))
        m = blank(nm, c)
        at = attrs(c)
        m["annots"], m["doc"], m["mods"], m["tps"] = annots(at), doc_of(c), list(mods), self.bounds(c)
        ps = c.child_by_field_name("parameters")
        raws, slf = [], False
        b = _Body(self, nm)
        for p in ps.named_children if ps is not None else ():
            if p.type == "self_parameter":
                slf = True
                raws.append(re.sub(r"\s+", " ", _t(p)))
            elif p.type == "parameter":
                t, pat = _t(p.child_by_field_name("type")), p.child_by_field_name("pattern")
                raws.append(re.sub(r"\s+", " ", _t(pat) + ": " + t))
                ty = rtype(t)
                if pat.type == "identifier":
                    m["params"].append([ty, _t(pat), []])
                else:
                    names = [x for x in re.findall(r"\b[a-z_]\w*", _t(pat)) if x not in ("mut", "ref")]
                    m["params"].append([ty, names[0] if names else "_", []])
                    b.bind(pat, ["cast", ty])
        if not slf and "static" not in m["mods"]:
            m["mods"].append("static")
        rt = _t(c.child_by_field_name("return_type"))
        m["ret"], m["raw"], m["slf"] = rtype(rt), [raws, re.sub(r"\s+", " ", rt), "async " if re.search(r"\basync\b", _t(next((x for x in c.named_children if x.type == "function_modifiers"), None))) else ""], slf
        m["sk"] = nm + "(" + ",".join(base_type(p[0]) for p in m["params"]) + ")"
        fb = c.child_by_field_name("body")
        m["abstract"] = fb is None
        if fb is not None:
            b.params = {p[1] for p in m["params"]}
            b.walk(fb)
            m["calls"], m["locals"], m["facc"] = b.calls, b.locals, b.facc
            if b.routes or b.nests:
                m["rsroutes"], m["rsnests"] = b.routes, b.nests
        return m


def extract(path, data):
    return Ext(path).run(_PARSER.parse(data).root_node)


def signature(shown, m):
    raws, ret, pre = m["raw"] or [[], "", ""]
    return f"{pre}{shown}({', '.join(raws)})" + (f" -> {ret}" if ret else "")
