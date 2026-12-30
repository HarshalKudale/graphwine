"""Python side of the graph: imports, a small type evaluator, externals (SQLAlchemy, Django ORM, raw SQL, Mongo, Redis and
Django's cache, requests/httpx/aiohttp, Celery, Kafka, RabbitMQ, boto3, model SDKs) and entry points (FastAPI, Flask,
Django and DRF routes with their mount prefixes, Celery tasks, CLI commands, signals, middleware, `__main__`).

An expression evaluates to a small tuple, or None when graphwine can't tell:
  ("inst", class) ("cls", class) ("fn", module or class, name) ("mod", file) ("ext", dotted name of a library thing)
  ("xinst", dotted) what calling a library thing gives   ("list", of) ("gen", of)
  ("qs", class) rows of a model: a Django queryset, a SQLAlchemy query or statement   ("super", class)
"""
import os
import re
from collections import defaultdict

from . import node, py
from .paths import relpath

EMPTY_M = {"locals": {}, "params": [], "calls": [], "name": "", "annots": []}
WRAP = {"Optional", "Annotated", "Mapped", "Final", "ClassVar", "Required", "NotRequired", "ReadOnly", "Awaitable", "WriteOnlyMapped"}
LISTS = {"list", "List", "set", "Set", "frozenset", "tuple", "Tuple", "Sequence", "Iterable", "Collection", "deque", "DynamicMapped",
         "QuerySet", "Page", "ScalarResult", "Result"}
GENS = {"Generator", "AsyncGenerator", "Iterator", "AsyncIterator", "AsyncIterable", "ContextManager", "AbstractContextManager", "AbstractAsyncContextManager"}
BUILTIN = {"str", "int", "float", "bool", "bytes", "dict", "Dict", "object", "Any", "None", "Callable", "Mapping", "MutableMapping",
           "len", "print", "range", "isinstance", "getattr", "setattr", "hasattr", "open", "sorted", "min", "max", "sum", "any", "all",
           "enumerate", "zip", "map", "filter", "repr", "iter", "next", "type", "id", "abs", "round", "vars", "dir", "hash", "format",
           "reversed", "callable", "issubclass", "super", "property", "staticmethod", "classmethod", "input", "ord", "chr", "hex", "Exception",
           "ValueError", "TypeError", "KeyError", "RuntimeError", "NotImplementedError", "AttributeError", "list", "set", "tuple", "frozenset"}
# method names every library uses: never guessed by name alone
COMMON = {"get", "set", "add", "all", "any", "append", "close", "commit", "copy", "count", "create", "decode", "delete", "encode", "end",
          "execute", "exists", "extend", "fetch", "filter", "find", "first", "flush", "format", "group", "index", "info", "init", "insert",
          "items", "join", "json", "keys", "last", "load", "loads", "dump", "dumps", "lower", "upper", "strip", "split", "match", "search",
          "open", "parse", "pop", "post", "put", "patch", "query", "read", "write", "remove", "replace", "run", "save", "send", "sort",
          "start", "stop", "update", "validate", "values", "warning", "error", "debug", "exception", "critical", "connect", "disconnect",
          "render", "handle", "process", "call", "clear", "next", "result", "submit", "refresh", "rollback", "scalar", "scalars", "one",
          "dict", "model_dump", "capitalize", "title", "main", "setup", "test", "wait", "acquire", "release", "register", "clean", "name", "url", "path", "text", "data", "check"}
APPS = {"FastAPI", "APIRouter", "Flask", "Blueprint", "APIBlueprint", "OpenAPI", "Starlette", "Sanic", "Quart", "Router", "NinjaAPI", "Bottle",
        "Litestar", "Api", "Namespace", "Bottle", "Blacksheep", "Application", "SimpleRouter", "DefaultRouter", "ExtendedSimpleRouter"}
APPISH = re.compile(r"(^|_)(app|router|bp|blueprint|api|ns|routes)$|(router|blueprint|_bp|_app|_api)$", re.I)
CELERYISH = re.compile(r"(^|_)(celery|celery_app|app|huey|worker|broker)$", re.I)
SESSION = re.compile(r"(^|\.)(\w*[Ss]ession|SQLAlchemy|scoped_session|sessionmaker|async_sessionmaker|Connection|AsyncConnection|Engine)$")
DRF_ACTIONS = {"list": ("GET", ""), "create": ("POST", ""), "retrieve": ("GET", "{pk}/"), "update": ("PUT", "{pk}/"),
               "partial_update": ("PATCH", "{pk}/"), "destroy": ("DELETE", "{pk}/")}
VIEW_HOOKS = re.compile(r"^(get_queryset|get_object|get_context_data|get_serializer\w*|get_form\w*|form_valid|form_invalid|dispatch|setup|"
                        r"perform_\w+|get_template_names|get_success_url|get_redirect_url|get_initial|test_func|render_to_response|has_\w*permission|"
                        r"items|get_permissions|get_feed|get_items?|link|item_\w+|filter_queryset|paginate_queryset|handle_exception|initial)$")
MODEL_READ = {"get", "first", "last", "latest", "earliest", "get_or_404", "first_or_404", "one", "one_or_none", "get_or_none", "get_object_or_404",
              "scalar_one", "scalar_one_or_none", "aget", "afirst"}
MODEL_MAKE = {"create", "acreate", "get_or_create", "update_or_create"}
LISTING = {"all", "filter", "exclude", "order_by", "filter_by", "where", "join", "outerjoin", "options", "limit", "offset", "distinct", "select_related",
           "prefetch_related", "annotate", "only", "defer", "using", "none", "union", "reverse", "scalars", "unique", "yield_per", "partitions",
           "with_for_update", "select_for_update", "execution_options", "having", "group_by", "select_from", "values", "returning", "iterator", "mappings", "tuples"}
QS_OPS = MODEL_READ | MODEL_MAKE | LISTING | {"count", "exists", "update", "delete", "bulk_create", "bulk_update", "aggregate", "values_list", "in_bulk",
                                               "select", "insert", "raw", "contains", "paginate", "scalar", "acount", "aexists", "aupdate", "adelete", "abulk_create", "aget_or_create", "aupdate_or_create"}
AMBIENT = re.compile(r"(^|\.)(current_user|user|g|request|current_app|app|state)(\.|$)")  # library objects that hold the project's own
MONGO = {"find_one", "insert_one", "insert_many", "update_one", "update_many", "delete_one", "delete_many", "replace_one", "find_one_and_update",
         "find_one_and_delete", "find_one_and_replace", "count_documents", "bulk_write", "estimated_document_count"}
HTTP_LIBS = {"requests", "httpx", "aiohttp", "urllib3", "niquests", "curl_cffi"}
LLM_LIBS = re.compile(r"^(openai|anthropic|cohere|mistralai|google\.genai|google\.generativeai|langchain\w*|litellm|ollama|groq)(\.|$)")
LLM_CALLS = {"create", "acreate", "stream", "parse", "generate_content", "generate_content_async", "invoke", "ainvoke", "astream", "completion", "acompletion",
             "chat", "generate", "embed", "embedding", "aembedding"}
FLASK_HOOKS = {"before_request", "after_request", "teardown_request", "before_app_request", "after_app_request", "teardown_appcontext",
               "before_first_request", "context_processor", "app_context_processor", "url_value_preprocessor"}
HOOK_BASES = {  # (method, what) the framework calls on a subclass of a library class
    "handle": ("BaseCommand", "NoArgsCommand", "LabelCommand", "AppCommand", "BaseRequestHandler"), "ready": ("AppConfig",), "run": ("Thread", "Process", "Task"),
    "dispatch": ("BaseHTTPMiddleware",), "has_permission": ("BasePermission",), "has_object_permission": ("BasePermission",),
    "authenticate": ("BaseAuthentication", "BaseBackend", "ModelBackend", "TokenAuthentication", "AuthenticationBackend"),
    "process_request": ("MiddlewareMixin",), "process_response": ("MiddlewareMixin",), "process_view": ("MiddlewareMixin",),
    "allow_request": ("BaseThrottle", "SimpleRateThrottle"), "on_failure": ("Task",)}


def join_path(*parts):
    """'/api', '/items', '/' -> '/api/items/': one slash between parts, a trailing one kept as written."""
    out = ""
    for p in parts:
        if p:
            out = out.rstrip("/") + "/" + p.lstrip("/")
    return out or "/"


def clean_path(p, regex=False):
    if regex:  # ^year/(?P<year>\d{4})/$ -> year/{year}/
        p = re.sub(r"^\^|\\A|\\Z|\$$", "", p)
        p = re.sub(r"\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)", r"{\1}", p)
        p = re.sub(r"\((?!\?)(?:[^()]|\([^()]*\))*\)", "{arg}", p)
        return p.replace("\\", "").replace("/?", "/")
    p = re.sub(r"<(?:[^<>:]*:)?(\w+)>", r"{\1}", p)       # Flask, Django: <int:pk>
    return re.sub(r"\{(\w+):[^{}]*\}", r"{\1}", p)          # Starlette: {path:path}


def django_rx(p, regex=False):
    """A urls.py pattern as the regular expression Django matches with."""
    if regex:
        return re.sub(r"^\^|\\A|\\Z|\$$", "", p)
    conv = {"int": "[0-9]+", "slug": "[-a-zA-Z0-9_]+", "path": ".+", "uuid": "[0-9a-f-]{36}"}
    return "".join(conv.get((re.match(r"<(\w+):", x) or [0, ""])[1], "[^/]+") if x.startswith("<") else re.escape(x) for x in re.split(r"(<[^<>]+>)", p))


class PyMixin:
    # ---------- modules ----------
    def prep_py(self, files, roots):
        self.pyfiles = {p: f for p, _, f in files if f.get("lang") == "py"}
        self.py_entries, self.py_labels = {}, defaultdict(list)
        if not self.pyfiles:
            return
        self._pymod, self._pytgt, self._pyvar = {}, {}, {}
        libs = [r.rstrip("/\\") for r, lib in roots if lib]
        lib_of = {p: lib for p, lib, _ in files}
        self._pytop = {}      # file -> the folder its root search starts from
        self._pysuffix = defaultdict(list)   # last two dotted parts -> files
        for p, f in self.pyfiles.items():
            base, prefix = self.root, []
            if lib_of[p]:
                for lr in libs:
                    if p.startswith(lr + os.sep):
                        base, prefix = lr, [os.path.basename(lr)]
                        break
            self._pytop[p] = base
            d = p[:-3]
            if os.path.basename(d) == "__init__":
                d = os.path.dirname(d)
            rel = relpath(d, base)
            parts = prefix + [x.replace(".", "_") for x in rel.split("/") if x not in (".", "")]
            mod = next(t for t in f["types"] if t["kind"] == "module")
            f["package"] = ".".join(parts) or mod["name"]
            f["modfqn"] = f["package"] + "." + mod["name"]
            self._pysuffix[".".join(d.split(os.sep)[-2:])].append(p)
            f["byname"] = {t["name"]: t for t in f["types"]}
            f["fns"] = {m["name"] for m in mod["methods"]}
            f["imp"] = {}
            for local, module, name, level in f["rawimports"]:
                f["imp"][local] = (module, name, level)
            f["tsctx"] = {"lang": "py", "modfqn": f["modfqn"], "srcfile": p}
            # top-level code runs when the file is started: a script, or the module a server or manage.py loads
            made = [v for k, v in mod["vals"].items() if k in ("app", "application") and v[0] == "call" and v[1] == ["none"]]
            local = any(v[2] in f["fns"] or v[2] in f["imp"] and f["imp"][v[2]][1] and not v[2][:1].isupper() for v in made)  # app = create_app()
            if not (f["main"] or local or os.path.basename(p) in ("wsgi.py", "asgi.py", "manage.py")):
                mod["methods"] = [m for m in mod["methods"] if m["name"] != "<module>"]

    def py_file(self, path):
        for c in (path + ".py", os.path.join(path, "__init__.py")):
            if c in self.pyfiles:
                return c
        return None

    def py_module(self, frm, dotted, level=0):
        """The project file a module name means in file frm, else None."""
        ck = (os.path.dirname(frm), dotted, level)
        if ck in self._pymod:
            return self._pymod[ck]
        parts = [x for x in dotted.split(".") if x]
        hit = None
        if level:
            d = os.path.dirname(frm)
            for _ in range(level - 1):
                d = os.path.dirname(d)
            hit = self.py_file(os.path.join(d, *parts)) if parts else (os.path.join(d, "__init__.py") if os.path.join(d, "__init__.py") in self.pyfiles else None)
        elif parts:
            top = self._pytop[frm]
            ups, d = [], os.path.dirname(frm)
            while len(d) >= len(top):
                if os.path.join(d, "__init__.py") not in self.pyfiles:  # inside a package is never on sys.path
                    ups.append(d)
                if d == top or os.path.dirname(d) == d:
                    break
                d = os.path.dirname(d)
            roots = ups[::-1] + [os.path.join(u, "src") for u in ups[::-1]] + [r for r, _ in self._roots] + \
                [os.path.dirname(r.rstrip("/\\")) for r, lib in self._roots if lib]
            for r in roots:
                hit = self.py_file(os.path.join(r, *parts))
                if hit and hit != frm:
                    break
                hit = None
            if hit is None and len(parts) > 1:  # a package elsewhere in the repo, when only one fits
                c = [p for p in self._pysuffix.get(".".join(parts[-2:]), ()) if
                     (p[:-12] if p.endswith("__init__.py") else p[:-3]).endswith(os.sep + os.sep.join(parts))]
                hit = c[0] if len(c) == 1 else None
        self._pymod[ck] = hit
        return hit

    def py_member(self, p, name, depth=0):
        """What `name` means at the top level of file p."""
        ck = (p, name)
        if ck in self._pytgt:
            return self._pytgt[ck]
        self._pytgt[ck] = None
        if depth > 12:
            return None
        f = self.pyfiles[p]
        res = None
        t = f["byname"].get(name)
        mod = self.types.get(f["modfqn"])
        if t is not None and t["kind"] == "class":
            res = ("cls", f["package"] + "." + name)
        elif name in f["fns"]:
            res = ("fn", f["modfqn"], name)
        elif name in f["imp"]:
            res = self.py_import(p, *f["imp"][name], depth=depth)
        elif mod is not None and mod["fields"].get(name):
            res = self.py_ann(mod["fields"][name], mod)
        if res is None and mod is not None and name in mod["vals"]:
            v = mod["vals"][name]
            res = self.py_ann(v[1], mod, depth + 1) if v[0] == "alias" else self.py_eval(v, mod, EMPTY_M, depth + 1)
        if res is None and os.path.basename(p) == "__init__.py":
            sub = self.py_file(os.path.join(os.path.dirname(p), name))
            res = ("mod", sub) if sub else None
        if res is None and name not in f["fns"]:
            for m, level in f["stars"]:
                src = self.py_module(p, m, level)
                res = self.py_member(src, name, depth + 1) if src else None
                if res:
                    break
        self._pytgt[ck] = res
        return res

    def py_import(self, p, module, name, level, depth=0):
        src = self.py_module(p, module, level)
        if name is None:
            if src:
                return ("mod", src)
            d = self.py_pkgdir(p, module)
            return ("dir", d) if d else ("ext", module)
        if src:
            r = self.py_member(src, name, depth + 1)
            if r is None and os.path.basename(src) == "__init__.py":
                s = self.py_file(os.path.join(os.path.dirname(src), name))
                r = ("mod", s) if s else None
            return r
        if module == "flask_login" and name == "current_user":  # the project's own user class
            us = [q for q, t in self.types.items() if t.get("lang") == "py" and any(b.split(".")[-1] == "UserMixin" for b in t["extends"])]
            if len(us) == 1:
                return ("inst", us[0])
        sub = self.py_module(p, (module + "." if module else "") + name, level)
        if sub:
            return ("mod", sub)
        return None if level else ("ext", module + "." + name)

    def py_pkgdir(self, p, name):
        """`import app` where app/ has no __init__.py: the folder, when it holds project files."""
        d = os.path.dirname(p)
        while len(d) >= len(self._pytop[p]):
            c = os.path.join(d, name)
            if any(x.startswith(c + os.sep) for x in self.pyfiles):
                return c
            if os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)
        return None

    def py_file_imports(self, p, f):
        """(file, imported file, name) for each project import, re-exports followed to where the name is made."""
        for _, module, name, level in f["rawimports"]:
            src = self.py_module(p, module, level)
            r = self.py_import(p, module, name, level) if name else None
            made = r[1] if r and r[0] == "mod" else self.types[r[1]]["srcfile"] if r and r[0] in ("cls", "fn") and r[1] in self.types else None
            if src and not (r and r[0] == "mod"):
                yield p, src, name or module
            if made and made != src:
                yield p, made, name
        for module, level in f["stars"]:
            src = self.py_module(p, module, level)
            if src:
                yield p, src, "*"

    # ---------- types ----------
    def py_ann(self, text, ctx, depth=0):
        """An annotation: 'Optional[User]', 'list["Item"]', 'SessionDep', 'User | None'."""
        s = (text or "").strip()
        if depth > 8 or not s:
            return None
        if s[0] in "\"'" and s[-1] == s[0]:
            s = s[1:-1].strip()
        parts = [x for x in _split(s, "|") if x not in ("None", "")]
        if len(parts) > 1:
            return next((r for r in (self.py_ann(x, ctx, depth + 1) for x in parts) if r), None)
        s = parts[0] if parts else ""
        m = re.match(r"^([\w.]+)\s*\[(.*)\]$", s, re.S)
        if m:
            head, args = m.group(1).split(".")[-1], _split(m.group(2), ",")
            if head == "Union":
                return next((r for r in (self.py_ann(x, ctx, depth + 1) for x in args if x != "None") if r), None)
            if head == "Coroutine" and len(args) == 3:
                return self.py_ann(args[2], ctx, depth + 1)
            if head in WRAP:
                return self.py_ann(args[0], ctx, depth + 1) if args else None
            if head in ("Type", "type"):
                r = self.py_ann(args[0], ctx, depth + 1) if args else None
                return ("cls", r[1]) if r and r[0] == "inst" else None
            if head in LISTS or head in GENS:
                return ("gen" if head in GENS else "list", self.py_ann(args[0], ctx, depth + 1) if args else None)
            if head in ("dict", "Dict", "Mapping", "defaultdict", "Literal", "Callable"):
                return ("ext", "builtins." + head)
            s = m.group(1)
        if not re.match(r"^[A-Za-z_][\w.]*$", s) or s in BUILTIN:
            return ("ext", "builtins." + s) if s in BUILTIN else None
        first, *rest = s.split(".")
        if first == "Self" and not rest:
            return ("inst", ctx["fqn"])
        r = self.py_name(first, ctx)
        if r is None and not rest and "." in ctx.get("name", ""):
            r = None
        for x in rest:
            r = self.py_attr(r, x, depth + 1)
        if r is None:
            return None
        if r[0] == "cls":
            return ("inst", r[1])
        if r[0] == "ext":
            return ("xinst", r[1])
        return r

    def py_name(self, x, ctx):
        """A bare name in ctx's module (a nested class too)."""
        if ctx["kind"] == "class":
            q = ctx["fqn"]
            while q != ctx["pkg"] and "." in q:  # nested classes of this class and the ones around it
                if q + "." + x in self.types and self.types[q + "." + x].get("lang") == "py":
                    return ("cls", q + "." + x)
                q = q.rpartition(".")[0]
        r = self.py_member(ctx["srcfile"], x)
        return r if r is not None else (("ext", "builtins." + x) if x in BUILTIN else None)

    def py_type(self, name, ctx):
        """Class fqn for resolve_type: a base class, an annotation, or a name."""
        r = self.py_ann(name, ctx)
        while r and r[0] in ("list", "gen"):
            r = r[1]
        return r[1] if r and r[0] in ("inst", "cls") and r[1] in self.types else None

    def py_field(self, fqn, name, depth):
        """The value of attribute `name` on class fqn or its supers."""
        for c in [fqn] + self.supers(fqn):
            t = self.types[c]
            if name in t["vals"]:
                v = t["vals"][name]
                r = self.py_ann(t["fields"].get(name), t, depth + 1) if v[0] == "alias" else None
                if r is None and v[0] == "call":
                    last = v[2]
                    if last in ("ForeignKey", "OneToOneField", "relationship", "Relationship", "ManyToManyField") and v[4]:
                        tgt = v[4].strip("{}").strip("'\"").split(".")[-1]
                        r = ("inst", self.types[c]["fqn"]) if tgt == "self" else self.py_ann(tgt, t, depth + 1)
                        if r is None and len(self.simple.get(tgt, ())) == 1:
                            r = ("inst", self.simple[tgt][0])
                        if last == "ManyToManyField" and r:
                            r = ("qs", r[1])
                        return r
                if r is None and v[0] != "alias":
                    r = self.py_ann(t["fields"].get(name), t, depth + 1) if not (v[0] == "call" and t["fields"].get(name, "").endswith(")")) else None
                    r = r or self.py_eval(v, t, EMPTY_M, depth + 1)
                if r:
                    return r
            if t["fields"].get(name):
                r = self.py_ann(t["fields"][name], t, depth + 1)
                if r:
                    return r
        return None

    def py_attr(self, b, name, depth=0):
        """b.name"""
        if b is None or depth > 10:
            return None
        k = b[0]
        if k == "mod":
            return self.py_member(b[1], name)
        if k == "dir":
            s = self.py_file(os.path.join(b[1], name))
            return ("mod", s) if s else ("dir", os.path.join(b[1], name))
        if k in ("ext", "xinst"):
            return (k, b[1] + "." + name)
        if k in ("inst", "cls", "super"):
            f = b[1]
            if f not in self.types:
                return None
            if k == "cls" and f + "." + name in self.types:
                return ("cls", f + "." + name)
            hits = self.lookup(f, name, -1) if k != "super" else [h for s in self.sup.get(f, ()) for h in self.lookup(s, name, -1)]
            if hits:
                m, key = hits[0]
                return self.py_ret(m, key, depth + 1) if "property" in m["mods"] else ("fn", key.split("#")[0], name)
            if name in ("objects", "_default_manager", "_base_manager") or (k == "cls" and name == "query"):
                mgr = self.py_field(f, name, depth)
                return ("mgr", f, mgr[1]) if mgr and mgr[0] == "inst" else ("qs", f)
            r = self.py_field(f, name, depth)
            if r is None and k == "cls" and any(s.split(".")[-1].endswith(("Enum", "Flag", "Choices")) for s in self.all_ext_supers(f)):
                return ("inst", f)
            if r and r[0] == "xinst" and "Manager" in r[1]:
                return ("qs", f)
            return r
        return None

    def py_ret(self, m, key, depth):
        """What calling a project function gives."""
        t = self.types.get(key.split("#")[0])
        if t is None or depth > 10:
            return None
        if m["ret"]:
            r = self.py_ann(m["ret"], t, depth + 1)
            return ("gen", r) if r and r[0] != "gen" and m.get("yieldrx") else r
        if m.get("yieldrx"):
            return ("gen", self.py_eval(m["yieldrx"], t, m, depth + 2))
        if m.get("retrx"):
            return self.py_eval(m["retrx"], t, m, depth + 2)
        return None

    def py_eval(self, r, ctx, m, depth=0):
        if depth > 10 or not r:
            return None
        k = r[0]
        if k == "this":
            return ("inst", ctx["fqn"]) if ctx["kind"] == "class" else None
        if k == "cls":
            return ("cls", ctx["fqn"]) if ctx["kind"] == "class" else None
        if k == "super":
            return ("super", ctx["fqn"])
        if k == "lit":
            return ("ext", "builtins." + r[1])
        if k == "imp":  # imported inside the function
            return self.py_import(ctx["srcfile"], r[1], r[2], r[3])
        if k == "name":
            x = r[1]
            loc = m["locals"].get(x)
            if loc is not None:
                return self.py_ann(loc, ctx, depth + 1) if isinstance(loc, str) else self.py_eval(loc, ctx, m, depth + 1)
            for p in m["params"]:
                if p[1] == x:
                    if not p[0] and ctx.get("test"):  # what the fixture of that name returns or yields
                        k = self.py_fixture(ctx, x)
                        if k and self.nodes[k]["m"] is not m:
                            d = self.py_ret(self.nodes[k]["m"], k, depth + 1)
                            return d[1] if d and d[0] == "gen" else d
                    return self.py_ann(p[0], ctx, depth + 1)
            return self.py_name(x, ctx)
        if k == "field":
            return self.py_attr(self.py_eval(r[1], ctx, m, depth + 1), r[2], depth + 1)
        if k == "or":
            a = self.py_eval(r[1], ctx, m, depth + 1)
            return a or self.py_eval(r[2], ctx, m, depth + 1)
        if k == "list":
            return ("list", self.py_eval(r[1], ctx, m, depth + 1))
        if k in ("elem", "enter"):
            b = self.py_eval(r[1], ctx, m, depth + 1)
            if b is None:
                return None
            if b[0] in ("list", "gen"):
                return b[1]
            if b[0] in ("qs", "mgr"):
                return ("inst", b[1])
            return b if k == "enter" else None
        if k == "dep":
            b = self.py_call(self.py_eval(r[1], ctx, m, depth + 1), [None, None, "", 0, None, {}, ["other"]], ctx, m, depth + 1)
            return b[1] if b and b[0] == "gen" else b
        if k == "call":
            if r[1][0] == "none":
                if r[2] == "cast" and r[4]:
                    return self.py_ann(r[4].strip("{}"), ctx, depth + 1)
                f = self.py_eval(["name", r[2]], ctx, m, depth + 1)
            else:
                b = self.py_eval(r[1], ctx, m, depth + 1)
                if r[2] == "as_manager" and b and b[0] == "cls":  # objects = EntryQuerySet.as_manager()
                    return ("inst", b[1])
                if r[2] == "from_queryset" and r[6][0] in ("name", "field"):  # Manager.from_queryset(EntryQuerySet)()
                    return self.py_eval(r[6], ctx, m, depth + 1)
                got = self.py_dbcall(b, r, ctx, m, depth)
                if got:
                    return got
                f = self.py_attr(b, r[2], depth + 1)
            return self.py_call(f, r, ctx, m, depth)
        return None

    def py_call(self, f, r, ctx, m, depth):
        """What calling value f gives."""
        if f is None:
            return None
        if f[0] == "cls":
            return ("inst", f[1])
        if f[0] == "fn":
            hits = self.lookup(f[1], f[2], -1)
            return self.py_ret(*hits[0], depth + 1) if hits else None
        if f[0] == "ext":
            last = f[1].split(".")[-1]
            if last in ("select", "insert", "update", "delete", "get_object_or_404", "get_list_or_404", "aget_object_or_404"):
                e = self.py_eval(r[6], ctx, m, depth + 1)
                if e and e[0] in ("cls", "qs", "mgr"):
                    return ("inst", e[1]) if last.endswith("object_or_404") else ("qs", e[1])
            return ("xinst", f[1])
        if f[0] == "xinst":
            return f
        return None

    def py_dbcall(self, b, r, ctx, m, depth):
        """The type of a database call's result: session.get(User, id) -> User, User.objects.filter(..) -> rows of User."""
        if b is None:
            return None
        name = r[2]
        if b[0] == "mgr":
            hits = self.lookup(b[2], name, -1)
            if hits:
                got = self.py_ret(*hits[0], depth + 1)
                rows = not got or got[0] in ("xinst", "qs", "mgr") or got[0] == "inst" and (got[1] == b[2] or got[1] in self.supers(b[2]) or b[2] in self.supers(got[1]))
                return b if rows else got  # a queryset method gives rows with the same methods, unless it says otherwise
        if b[0] in ("mgr", "qs"):
            if name in MODEL_READ or name in MODEL_MAKE or name in ("scalar",):
                return ("inst", b[1])
            return b if name in LISTING else ("ext", "builtins.value")
        if b[0] == "inst" and name in QS_OPS and not self.lookup(b[1], name, -1):  # self.filter(..) inside a queryset class
            mdl = self.py_model_of(b[1])
            if mdl:
                return ("inst", mdl) if name in MODEL_READ | MODEL_MAKE else ("mgr", mdl, b[1]) if name in LISTING else None
        if b[0] == "list" and name in ("pop", "first", "one", "one_or_none"):
            return b[1]
        if b[0] == "xinst" and SESSION.search(b[1]) or b[0] == "xinst" and b[1].endswith(".session"):
            e = self.py_eval(r[6], ctx, m, depth + 1)
            if e and e[0] == "cls" and name in ("get", "query", "get_one", "get_or_404"):
                return ("inst" if name.startswith("get") else "qs", e[1])
            if e and e[0] == "qs" and name in ("exec", "execute", "scalars", "scalar", "query", "first_or_404", "one_or_404"):
                return ("inst", e[1]) if name in ("scalar", "first_or_404", "one_or_404") else e
        return None

    # ---------- constants ----------
    def py_const(self, expr, ctx, m, depth=0):
        """The string a dotted name holds: PREFIX, settings.API_V1_STR, config.BASE_URL."""
        if depth > 5 or not re.match(r"^[A-Za-z_][\w.]*$", expr):
            return None
        parts = expr.split(".")
        if len(parts) == 1:
            p = ctx["srcfile"]
            for _ in range(6):
                f = self.pyfiles[p]
                mod = self.types[f["modfqn"]]
                if parts[0] in mod["consts"]:
                    return self.py_render(mod["consts"][parts[0]], mod, EMPTY_M, depth + 1)
                imp = f["imp"].get(parts[0])
                p = self.py_module(p, imp[0], imp[2]) if imp and imp[1] else None
                if p is None:
                    return None
                parts = [imp[1]]
            return None
        r = ["this"] if parts[0] == "self" else ["name", parts[0]]
        for x in parts[1:-1]:
            r = ["field", r, x]
        b = self.py_eval(r, ctx, m)
        if b and b[0] in ("inst", "cls"):
            for c in [b[1]] + self.supers(b[1]):
                if parts[-1] in self.types.get(c, {}).get("consts", {}):
                    return self.py_render(self.types[c]["consts"][parts[-1]], self.types[c], EMPTY_M, depth + 1)
        if b and b[0] == "mod":
            return self.py_const(parts[-1], self.types[self.pyfiles[b[1]]["modfqn"]], EMPTY_M, depth + 1)
        return None

    def py_render(self, s, ctx, m=EMPTY_M, depth=0):
        if not isinstance(s, str) or "{" not in s:
            return s if isinstance(s, str) else ""
        return re.sub(r"\{([A-Za-z_][\w.]*)\}", lambda mm: self.py_const(mm.group(1), ctx, m, depth) or mm.group(0), s)

    # ---------- entries ----------
    def py_ext_names(self, fqn):
        return {s.split(".")[-1] for s in self.all_ext_supers(fqn)}

    def py_var(self, p, r, ctx=None):
        """Which router, app or blueprint an expression names: (file, variable) where it is made."""
        for _ in range(8):
            if r[0] == "name":
                f = self.pyfiles[p]
                imp = f["imp"].get(r[1])
                if not imp or r[1] in self.types[f["modfqn"]]["vals"]:
                    return (p, r[1])
                src = self.py_module(p, imp[0], imp[2])
                if src is None or imp[1] is None:
                    return (p, r[1])
                if imp[1] not in self.pyfiles[src]["imp"] and imp[1] not in self.types[self.pyfiles[src]["modfqn"]]["vals"]:
                    st = next((s for s in (self.py_module(src, a, b) for a, b in self.pyfiles[src]["stars"]) if s and
                               imp[1] in self.types[self.pyfiles[s]["modfqn"]]["vals"]), None)
                    return (st or src, imp[1])
                p, r = src, ["name", imp[1]]
                continue
            if r[0] == "field":
                b = self.py_eval(r[1], self.types[self.pyfiles[p]["modfqn"]], EMPTY_M)
                if b and b[0] == "mod":
                    p, r = b[1], ["name", r[2]]
                    continue
                return (p, "." + r[2])
            break
        return (p, "?")

    def py_ctor(self, vid):
        """The call that made a router: ["call", .., "APIRouter", .., keyword strings, ..], also when a function builds it."""
        p, x = vid
        if p not in self.pyfiles:
            return None
        v = self.types[self.pyfiles[p]["modfqn"]]["vals"].get(x)
        if v is None:
            for t in self.pyfiles[p]["types"]:
                for m in t["methods"]:
                    v = v or (m["locals"].get(x) if isinstance(m["locals"].get(x), list) else None)
        return v if v and v[0] == "call" else None

    def py_find_entries(self):
        """Framework entry points, before calls are resolved (tests reach routes by URL)."""
        if not self.pyfiles:
            return
        self.py_extra = []       # edges found from decorators, dependencies and class-based views
        self.py_names = defaultdict(list)
        self.py_urls = []        # Django: (urls.py it starts from, regular expression, route name, [(label, key)]), in order
        self._pyrec = None
        self._pyr = None
        self.py_fnby = defaultdict(list)
        mounts = defaultdict(list)
        for p, f in self.pyfiles.items():
            ctx = self.types[f["modfqn"]]
            for mt in f["mounts"]:
                if mt["how"] in ("include_router", "register_blueprint", "mount", "add_namespace", "add_router") and (mt["args"] or mt["kwrx"]):
                    i = 1 if mt["args"] and mt["args"][0] == ["lit", "str"] and len(mt["args"]) > 1 else 0
                    child = mt["args"][i] if len(mt["args"]) > i else next((mt["kwrx"][k] for k in ("router", "app", "blueprint") if k in mt["kwrx"]), None)
                    if child is None:
                        continue
                    pre = mt["kw"].get("prefix") or mt["kw"].get("url_prefix") or mt["kw"].get("path") or (mt["raw"][0] if i else "")
                    mounts[self.py_var(p, child)].append((self.py_var(p, mt["recv"]), self.py_render(pre, ctx), mt["deps"], ctx, "url_prefix" in mt["kw"]))
        memo = {}

        def prefix(vid, depth=0):
            if vid in memo or depth > 10:
                return memo.get(vid, "")
            memo[vid] = ""
            c = self.py_ctor(vid)
            kw = c[5] if c else {}
            ctx = self.types[self.pyfiles[vid[0]]["modfqn"]]
            own = self.py_render(kw.get("prefix") or kw.get("url_prefix") or kw.get("path") or "", ctx)
            if own.startswith("{"):
                own = ""
            if c and c[2] in ("Api",) and c[6][0] in ("name", "field"):  # flask-restful: Api(bp)
                own = join_path(prefix(self.py_var(vid[0], c[6]), depth + 1), own)
            ups = mounts.get(vid)
            if ups:
                parent, pre, _, _, override = ups[0]
                if override:  # Flask: the prefix given at registration replaces the blueprint's own
                    own = ""
                own = join_path(prefix(parent, depth + 1), pre, own)
            memo[vid] = own.rstrip("/") if own != "/" else ""
            return memo[vid]
        self._pyprefix = prefix

        for key, n in list(self.nodes.items()):
            t, m = n["t"], n["m"]
            if m is None or t.get("lang") != "py" or n["kind"] != "fn":
                continue
            self.py_fnby[m["name"].split("~")[0]].append(key)
            if t["test"]:
                continue
            e = self.py_entry(key, t, m, prefix, mounts)
            if e:
                self.py_add(key, *e)
        for p, f in self.pyfiles.items():
            ctx = self.types[f["modfqn"]]
            if ctx["test"]:
                continue
            for mt in f["mounts"]:
                self.py_late_route(p, ctx, mt, prefix)
        self.py_django()
        self.py_scripts()

    def py_scripts(self):
        """Console commands a package installs: [project.scripts] gw = "graphwine.cli:main"."""
        for r, lib in self._roots:
            if lib:
                continue
            for name in ("pyproject.toml", "setup.cfg", "setup.py"):
                try:
                    with open(os.path.join(r, name), encoding="utf8", errors="replace") as fh:
                        txt = fh.read()
                except OSError:
                    continue
                if name == "pyproject.toml":
                    txt = "\n".join(re.findall(r"^\[(?:project\.(?:gui-)?scripts|tool\.poetry\.scripts)\]([^\[]*)", txt, re.M))
                elif "console_scripts" not in txt:
                    continue
                for cmd, mod, fn in re.findall(r"^[\s\"']*([\w.-]+)[\"']?\s*=\s*[\"']?([\w.]+):([\w]+)", txt, re.M):
                    p = next((p for d in (r, os.path.join(r, "src")) for p in [self.py_file(os.path.join(d, *mod.split(".")))] if p), None)
                    d = self.py_member(p, fn) if p else None
                    hits = self.lookup(d[1], d[2], -1) if d and d[0] == "fn" else []
                    if hits and hits[0][1] in self.nodes:
                        self.py_add(hits[0][1], "cli", f"CLI {cmd}")

    def py_add(self, key, kind, label):
        """Record an entry; a handler with several routes keeps every one of them in its label."""
        have = self.py_entries.get(key)
        if self._pyrec is not None:
            self._pyrec.append((label, key))
        self.py_labels[key].append(label)
        if have and have[0] == kind == "http":
            v0, _, p0 = have[1].partition(" ")
            v1, _, p1 = label.partition(" ")
            paths = p0.split(", ")
            verbs = v0.split("|") + [v for v in v1.split("|") if v not in v0.split("|")]
            label = "|".join(verbs) + " " + ", ".join(paths + ([p1] if p1 not in paths else []))
        elif have:
            return
        self.py_entries[key] = (kind, label)

    def py_is_app(self, r, ctx, m, pat=APPISH, names=APPS):
        """Is this expression an app, router or blueprint? By its type, else by its name when the type is unknown."""
        d = self.py_eval(r, ctx, m)
        if d and d[0] in ("xinst", "ext"):
            return d[1].split(".")[-1] in names
        if d and d[0] == "inst":
            return bool(self.py_ext_names(d[1]) & names)
        last = r[1] if r[0] == "name" else r[2] if r[0] == "field" else ""
        return d is None and bool(pat.search(last or ""))

    def py_entry(self, key, t, m, prefix, mounts):
        if m["name"] == "<module>":
            return ("main", f"MAIN {os.path.basename(t['file'])}")
        found = None
        for d in m["decs"]:
            dn = d["name"].split(".")
            last, args = dn[-1], d["args"]
            recv = d["rx"][1] if d["rx"][0] == "field" else None
            if recv is not None and last in py.VERBS | {"route", "api_route", "websocket", "websocket_route", "api_operation"} and d["called"]:
                raw = args.get("value", args.get("path", args.get("rule", args.get("path_or_operation"))))
                if not isinstance(raw, str) or not self.py_is_app(recv, t, m):
                    continue
                vid = self.py_var(t["srcfile"], recv)
                path = clean_path(join_path(prefix(vid), self.py_render(raw, t, m)) if raw or prefix(vid) else "/")
                ms = args.get("methods")
                verbs = [str(x).upper().strip("{}'\"") for x in ms] if isinstance(ms, list) and ms else [last.upper()] if last in py.VERBS else ["GET"]
                self.py_guards(key, t, m, d, vid, mounts)
                if last.startswith("websocket"):
                    found = found or ("ws", f"WS {path}")
                else:
                    self.py_add(key, "http", f"{'|'.join(verbs)} {path}")
                continue
            if last == "api_view":  # DRF function view: its verbs, joined to the path in urls.py
                m["dverbs"] = [str(x).upper() for x in args.get("value") or ["GET"]] if isinstance(args.get("value"), list) else ["GET"]
            full = self.py_eval(d["rx"], t, m)
            src = full[1] if full and full[0] in ("ext", "xinst") else ""
            if last in ("shared_task", "periodic_task", "actor", "db_task", "job") and (src or last != "job") or \
                    last == "task" and recv is not None and ("celery" in src.lower() or not src and CELERYISH.search(dn[-2])) or \
                    last == "task" and re.match(r"(huey|taskiq|invoke|procrastinate|celery)", src):
                nm = args.get("name")
                m["task"] = True
                found = ("queue", f"{'DRAMATIQ' if last == 'actor' else 'RQ' if last == 'job' else 'CELERY'} {nm if isinstance(nm, str) else m['name']}")
            elif last in ("command", "group") and (re.match(r"(click|typer|flask)", src) or not src and recv is not None):
                nm = args.get("name", args.get("value"))
                found = ("cli", f"CLI {nm if isinstance(nm, str) and not nm.startswith('{') else m['name'].replace('_', '-')}")
            elif last in ("scheduled_job", "repeat_every", "crontab", "scheduled"):
                when = ", ".join(f"{k}={v}".replace("{", "").replace("}", "") for k, v in args.items() if k != "id")
                found = ("sched", f"SCHED {when}".strip())
            elif last == "receiver" or last in ("listens_for", "on_after_configure") or last == "connect" and recv is not None and not d["called"]:
                ev = args.get("value", dn[-2] if len(dn) > 1 else "signal")
                snd = args.get("sender")
                found = ("event", f"EVENT {str(ev).strip('{}[]')}" + (f" from {snd.strip('{}')}" if isinstance(snd, str) else ""))
            elif src.startswith("slack_bolt") and last in ("action", "event", "view", "command", "shortcut", "message", "options", "function"):
                what = args.get("value")
                found = ("event", f"SLACK {last} {what.strip('{}') if isinstance(what, str) else m['name']}")
            elif last == "tool" and recv is not None or last == "tool" and src:
                nm = args.get("name", args.get("value"))
                found = ("tool", f"TOOL {nm if isinstance(nm, str) and not nm.startswith('{') else m['name']}")
            elif last == "on_event":
                found = ("init", f"INIT {args.get('value', '')}".strip())
            elif last in ("middleware", "exception_handler", "errorhandler", "app_errorhandler", "user_loader", "request_loader") and recv is not None:
                what = {"middleware": "MIDDLEWARE", "user_loader": "CALLBACK user_loader", "request_loader": "CALLBACK request_loader"}.get(last, "ERROR HANDLER")
                arg = args.get("value")
                found = ("callback", f"{what} {arg.strip('{}') if isinstance(arg, str) and last != 'middleware' else m['name']}" + (" (every request)" if last == "middleware" else ""))
            elif last in FLASK_HOOKS and recv is not None:
                found = ("callback", f"HOOK {last} {m['name']} (every request)")
        if found and key not in self.py_entries:
            return found
        if t["kind"] == "class":
            ext = self.py_ext_names(t["fqn"])
            nm = m["name"]
            if ext & set(HOOK_BASES.get(nm, ())):
                if nm == "handle" and "/management/commands/" in t["file"].replace("\\", "/"):
                    return ("cli", f"CLI {os.path.basename(t['file'])[:-3]}")
                if nm == "ready":
                    return ("init", f"INIT {t['name']}")
                every = " (every request)" if nm in ("dispatch", "process_request", "process_response", "process_view") else ""
                return ("callback", f"CALLBACK {t['name']}.{nm}{every}")
            if nm == "__call__" and t["name"].endswith("Middleware"):
                return ("callback", f"MIDDLEWARE {t['name']} (every request)")
            if ext & {"Resource", "MethodView"} and nm in py.VERBS:
                m["cbv"] = True
        return None

    def py_guards(self, key, t, m, d, vid, mounts):
        """Dependencies given in the route's decorator, on its router, or where the router is included."""
        for x in d["deps"]:
            self.py_extra.append((key, x, t, m, d["line"]))
        seen = set()
        while vid and vid not in seen:
            seen.add(vid)
            c = self.py_ctor(vid)
            ctx = self.types[self.pyfiles[vid[0]]["modfqn"]] if vid[0] in self.pyfiles else None
            for x in re.findall(r"(?:Depends|Security)\(\s*([\w.]+)", (c[5].get("dependencies") or "") if c else ""):
                r = None
                for part in x.split("."):
                    r = ["name", part] if r is None else ["field", r, part]
                self.py_extra.append((key, r, ctx, EMPTY_M, d["line"]))
            ups = mounts.get(vid)
            if not ups:
                break
            for x in ups[0][2]:
                self.py_extra.append((key, x, ups[0][3], EMPTY_M, d["line"]))
            vid = ups[0][0]

    def py_target(self, r, ctx, m=EMPTY_M):
        """The project function an expression names, as a node key; a class gives its constructor."""
        d = self.py_eval(r, ctx, m)
        if d and d[0] == "fn":
            hits = self.lookup(d[1], d[2], -1)
            return hits[0][1] if hits else None
        if d and d[0] == "cls":
            hits = self.lookup(d[1], "<init>", -1)
            return hits[0][1] if hits else None
        if d and d[0] == "inst":
            hits = self.lookup(d[1], "__call__", -1)
            return hits[0][1] if hits else None
        return None

    def py_late_route(self, p, ctx, mt, prefix):
        """Routes registered by a call: add_url_rule, add_api_route, api.add_resource(Users, '/users'), scheduler.add_job(fn)."""
        how, args, raw, kw = mt["how"], mt["args"], mt["raw"], mt["kw"]
        if how == "add_job" and args:
            k = self.py_target(args[0], ctx)
            if k in self.nodes:
                self.py_add(k, "sched", "SCHED " + " ".join(str(x).strip("{}") for x in raw[1:2]) +
                            "".join(f" {a}={str(b).strip('{}')}" for a, b in kw.items() if a in ("hours", "minutes", "seconds", "hour", "minute", "day_of_week", "trigger")))
            return
        if how == "add_middleware":
            return
        if how in ("connect", "listen"):  # post_save.connect(on_saved, sender=Order), event.listen(target, "after_insert", fn)
            r = mt["kwrx"].get("receiver") or (args[2] if how == "listen" and len(args) > 2 else args[0] if args and how == "connect" else None)
            k = self.py_target(r, ctx) if r and r[0] in ("name", "field") else None
            if k in self.nodes and self.nodes[k]["m"]["name"] != "<init>":
                ev = raw[1] if how == "listen" else py.last_name(mt["recv"])
                snd = kw.get("sender")
                self.py_add(k, "event", f"EVENT {str(ev).strip('{}')}" + (f" from {snd.strip('{}')}" if isinstance(snd, str) else ""))
            return
        if how == "add_resource" and args:
            d = self.py_eval(args[0], ctx, EMPTY_M)
            paths = [x for x in raw[1:] if isinstance(x, str) and x.startswith("/")]
            if d and d[0] == "cls":
                for path in paths:
                    self.py_view_class(d[1], clean_path(join_path(prefix(self.py_var(p, mt["recv"])), path)))
            return
        if how in ("add_url_rule", "add_api_route", "add_route") and raw and isinstance(raw[0], str) and raw[0].startswith("/"):
            path = clean_path(join_path(prefix(self.py_var(p, mt["recv"])), self.py_render(raw[0], ctx)))
            r = mt["kwrx"].get("view_func") or mt["kwrx"].get("endpoint") or (args[2] if how == "add_url_rule" and len(args) > 2 else args[1] if len(args) > 1 else None)
            if r and r[0] == "call" and r[2] == "as_view":
                d = self.py_eval(r[1], ctx, EMPTY_M)
                if d and d[0] == "cls":
                    self.py_view_class(d[1], path)
                return
            k = self.py_target(r, ctx) if r else None
            if k in self.nodes:
                ms = kw.get("methods")
                self.py_add(k, "http", f"{'|'.join(str(x).upper() for x in ms) if isinstance(ms, list) and ms else 'GET'} {path}")

    def py_django(self):
        """urls.py files from the root ones down, with include() prefixes and DRF routers."""
        withurls = {p: f for p, f in self.pyfiles.items() if any(u["var"] == "urlpatterns" for u in f["urls"])}
        if not withurls:
            return
        included = set()

        def inc_file(p, u):
            if not u["include"]:
                return None
            if u["include"][0] == "str":
                return self.py_module(p, u["include"][1])
            d = self.py_eval(u["include"], self.types[self.pyfiles[p]["modfqn"]], EMPTY_M)
            return d[1] if d and d[0] == "mod" else None

        def scan(p, us):
            for u in us:
                x = inc_file(p, u)
                if x:
                    included.add(x)
                scan(p, u["sub"] or [])
        for p, f in withurls.items():
            scan(p, f["urls"])
        done = set()

        def record(root, rx, name, fn, *a):
            self._pyrec = []
            fn(*a)
            self.py_urls.append((root, rx, name, self._pyrec))
            self._pyrec = None

        def walk(p, us, pre, depth, var="urlpatterns", root=None, rx="", ns=""):
            ctx = self.types[self.pyfiles[p]["modfqn"]]
            for u in us:
                if u["var"] != var:
                    continue
                path = pre + clean_path(self.py_render(u["path"], ctx), u["regex"])
                r = rx + django_rx(self.py_render(u["path"], ctx), u["regex"])
                if u["sub"] is not None:
                    walk(p, u["sub"], path, depth + 1, var, root, r, ns)
                elif u["include"]:
                    x = inc_file(p, u)
                    if x and x in self.pyfiles and depth < 8 and (x, path) not in done:
                        done.add((x, path))
                        app = self.types[self.pyfiles[x]["modfqn"]]["consts"].get("app_name")
                        walk(x, self.pyfiles[x]["urls"], path, depth + 1, "urlpatterns", root, r, ns + (app + ":" if app else ""))
                    elif u["include"][0] == "name":
                        walk(p, self.pyfiles[p]["urls"], path, depth + 1, u["include"][1], root, r, ns)
                    elif u["include"][0] == "field" and u["include"][2] == "urls":
                        record(root, r, None, self.py_drf, p, u["include"][1], path)
                elif u["view"]:
                    record(root, r, ns + u["name"] if u["name"] else None, self.py_view, u["view"], ctx, "/" + path.lstrip("/"))
        for p, f in withurls.items():
            if p not in included and not self.types[f["modfqn"]]["test"]:
                walk(p, f["urls"], "", 0, root=p)
                for name, v in self.types[f["modfqn"]]["vals"].items():  # urlpatterns = router.urls
                    if v[0] == "call" and v[2] in ("DefaultRouter", "SimpleRouter") and not any(u["include"] for u in f["urls"]):
                        record(p, "", None, self.py_drf, p, ["name", name], "")

    def py_drf(self, p, r, pre):
        vid = self.py_var(p, r)
        for q, f in self.pyfiles.items():
            for mt in f["mounts"]:
                if mt["how"] != "register" or len(mt["args"]) < 2 or not isinstance(mt["raw"][0], str) or self.py_var(q, mt["recv"]) != vid:
                    continue
                d = self.py_eval(mt["args"][1], self.types[f["modfqn"]], EMPTY_M)
                if not d or d[0] != "cls":
                    continue
                base = "/" + (pre + clean_path(mt["raw"][0], True)).strip("/") + "/"
                have = set()
                for c in [d[1]] + self.supers(d[1]):
                    for m, k in self.methods.get(c, []):
                        if k not in self.nodes or m["name"] in have:
                            continue
                        act = next((x for x in m["decs"] if x["name"].split(".")[-1] == "action"), None)
                        if m["name"] in DRF_ACTIONS:
                            have.add(m["name"])
                            v, tail = DRF_ACTIONS[m["name"]]
                            self.py_add(k, "http", f"{v} {base}{tail}")
                        elif act:
                            ms = act["args"].get("methods")
                            up = act["args"].get("url_path")
                            verbs = "|".join(str(x).upper() for x in ms) if isinstance(ms, list) and ms else "GET"
                            det = "{pk}/" if "True" in str(act["args"].get("detail", "")) else ""
                            self.py_add(k, "http", f"{verbs} {base}{det}{clean_path(up, True) if isinstance(up, str) else m['name']}/")
                ext = self.py_ext_names(d[1])
                std = {"ModelViewSet": set(DRF_ACTIONS), "ReadOnlyModelViewSet": {"list", "retrieve"}}
                auto = set().union(*[std.get(x, set()) for x in ext]) | {a for a in DRF_ACTIONS if a.capitalize() + "ModelMixin" in ext}
                rest = [a for a in DRF_ACTIONS if a in auto - have]
                if rest:  # actions the library itself implements
                    self.py_synth(d[1], "|".join(dict.fromkeys(DRF_ACTIONS[a][0] for a in rest)), base, "serves " + ", ".join(rest) + " (from the library)")

    def py_view(self, v, ctx, path):
        if v[0] == "view":
            d = self.py_eval(v[1], ctx, EMPTY_M)
            if d and d[0] == "cls":
                self.py_view_class(d[1], path)
            return
        k = self.py_target(v, ctx)
        d = self.py_eval(v, ctx, EMPTY_M)
        if d and d[0] == "inst" and k is None:  # a Feed() instance
            self.py_view_class(d[1], path)
        elif k in self.nodes and self.nodes[k]["m"]:
            verbs = self.nodes[k]["m"].get("dverbs") or ["ANY"]
            self.py_add(k, "http", f"{'|'.join(verbs)} {path}")

    def py_view_class(self, fqn, path):
        """A class-based view: one entry per verb method, or one for the class when the library handles the verbs."""
        verbs = {}
        for c in [fqn] + self.supers(fqn):
            for m, k in self.methods.get(c, []):
                if m["name"] in py.VERBS and k in self.nodes:
                    verbs.setdefault(m["name"], k)
        for v, k in verbs.items():
            self.py_add(k, "http", f"{v.upper()} {path}")
        hooks = [k for c in [fqn] + self.supers(fqn) for m, k in self.methods.get(c, []) if VIEW_HOOKS.match(m["name"]) and k in self.nodes]
        if not verbs:
            self.py_synth(fqn, "ANY", path, "class-based view; the library handles the request")
        for k in verbs.values():
            for h in hooks:
                if h != k:
                    self.py_extra.append((k, h, None, None, self.nodes[h]["line"]))

    def py_synth(self, fqn, verbs, path, note):
        """An entry for a view whose verbs live in the library: the class itself, calling the hooks it overrides."""
        t = self.types[fqn]
        key = fqn + "#<view>()"
        if key not in self.nodes:
            m = dict(EMPTY_M, name="<view>", ret="", params=[], annots=[], mods=[], doc="", decs=[], deps=[], attrs=[], throws=[], hash="", loc=0)
            self.nodes[key] = {
                "key": key, "name": t["name"], "short": t["name"].split(".")[-1], "kind": "fn", "sub": "", "sig": f"class {t['name']}({', '.join(t['extends'])})",
                "ret": "", "params": [], "file": t["file"], "line": t["line"], "end": t["end"], "owner": fqn, "pkg": t["pkg"],
                "doc": t["doc"] or note, "label": "", "hash": "", "loc": t["end"] - t["line"] + 1, "throws": [], "lib": t["lib"], "m": m, "t": t,
                "facts": [], "tags": []}
            for c in [fqn] + self.supers(fqn):
                for mm, k in self.methods.get(c, []):
                    if VIEW_HOOKS.match(mm["name"]) and k in self.nodes:
                        self.py_extra.append((key, k, None, None, mm["line"]))
            v = t["vals"].get("model") or t["vals"].get("queryset")
            d = self.py_eval(v, t, EMPTY_M) if v else None
            if d and d[0] in ("cls", "qs", "mgr"):
                self.py_extra.append((key, ("db", d[1]), None, None, t["flines"].get("model") or t["flines"].get("queryset") or t["line"]))
        self.py_add(key, "http", f"{verbs} {path}")

    def py_extra_edges(self):
        """Edges that no call expression shows: dependencies, decorators, hooks of class-based views, properties."""
        if not self.pyfiles:
            return
        for key, tgt, ctx, m, line in self.py_extra:
            if key not in self.nodes:
                continue
            if isinstance(tgt, tuple):
                nm = self.types[tgt[1]]["name"]
                self.add_edge(key, self.ext_node(f"db:{nm}#select", "db", f"DB {nm}.select", short="select"), "db", line, "likely", 0)
                continue
            k = tgt if isinstance(tgt, str) else self.py_target(tgt, ctx, m)
            if k in self.nodes and k != key:
                self.add_edge(key, k, "call", line, "exact", 0)
        for key, n in list(self.nodes.items()):
            t, m = n["t"], n["m"]
            if m is None or t.get("lang") != "py" or n["kind"] == "ext":
                continue
            deps = list(m["deps"])
            for p in m["params"]:  # session: SessionDep, where SessionDep = Annotated[Session, Depends(get_db)]
                a = p[0].strip("\"'")
                if re.match(r"^[A-Za-z_]\w*$", a):
                    src, x = self.py_var(t["srcfile"], ["name", a])
                    md = self.types.get(self.pyfiles[src]["modfqn"]) if src in self.pyfiles else None
                    if (md or {}).get("adeps", {}).get(x) and "Depends" not in p[2]:
                        p[2] = p[2] + ["Depends"]
                    for r in (md or {}).get("adeps", {}).get(x, ()):
                        k = self.py_target(r, md)
                        if k in self.nodes and k != key:
                            self.add_edge(key, k, "call", m["line"] + sum(1 for q in m["decs"]), "exact", 0)
            if n["kind"] == "test":  # pytest: a parameter is the fixture of that name, here or in a conftest.py above
                for p in m["params"]:
                    k = self.py_fixture(t, p[1])
                    if k and k != key:
                        self.add_edge(key, k, "call", m["line"], "exact", 0)
            for r, line in deps:
                k = self.py_target(r, t, m)
                if k in self.nodes and k != key:
                    self.add_edge(key, k, "call", line, "exact", 0)
            for d in m["decs"]:  # a project decorator wraps every call
                k = self.py_target(d["rx"], t, EMPTY_M)
                if k in self.nodes and k != key and self.nodes[k]["m"]["name"] != "<init>":
                    self.add_edge(key, k, "call", d["line"], "exact", 0)
            for r, name, mode, line, cond in m["attrs"]:
                b = self.py_eval(r, t, m)
                if not b or b[0] not in ("inst", "cls", "super") or b[1] not in self.types:
                    continue
                hits = self.lookup(b[1], name, -1)
                if hits:
                    if "property" in hits[0][0]["mods"] and hits[0][1] in self.nodes:
                        self.add_edge(key, hits[0][1], "call", line, "exact", cond)
                    continue
                ow = next((c for c in [b[1]] + self.supers(b[1]) if name in self.types[c]["fields"]), None)
                if ow:
                    self.facc.add((key, ow, name, mode, line))

    def py_fixture(self, t, name):
        d = os.path.dirname(t["file"])
        files = [t["file"]]
        while len(d) >= len(self._pytop[t["file"]]):
            files.append(os.path.join(d, "conftest.py"))
            if os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)
        for p in files:
            f = self.pyfiles.get(p)
            for m, k in (self.lookup(f["modfqn"], name, -1) if f else ()):
                if k in self.nodes and any(x["name"].split(".")[-1] == "fixture" for x in m["decs"]):
                    return k
        return None

    # ---------- calls ----------
    def py_typeof(self, r, ctx, m):
        """typeof() for shared code: a class fqn, or some text when the receiver is known not to be the project's."""
        d = self.py_eval(r, ctx, m)
        if d is None or d[0] in ("qs", "mgr"):  # rows: a call that got here is no queryset method we know
            return None, None
        return (d[1] if d[0] in ("inst", "cls") else "library"), None

    def py_resolve(self, key, t, m, name, r, argc, line, cond, a0, args, raw, opts):
        test = self.nodes[key]["kind"] == "test"
        kw, kwrx = opts.get("kw", {}), opts.get("kwrx", {})
        raw = raw or []
        u0 = self.py_render(raw[0], t, m) if raw else None
        self.py_refs(key, t, m, name, r, args, kwrx, line, cond)
        if name == "<refs>":
            return True
        base = self.py_eval(r, t, m) if r[0] != "none" else None
        loc = m["locals"].get(r[1]) if r[0] == "name" else None
        if isinstance(loc, list) and loc[0] == "or" and base and base[0] == "inst" and not self.lookup(base[1], name, -1):
            todo = [loc]
            while todo:  # b = Reader(); ...; b = Writer(): the one that has this method
                x = todo.pop()
                if x[0] == "or":
                    todo += [x[2], x[1]]
                    continue
                d = self.py_eval(x, t, m)
                if d and d[0] == "inst" and self.lookup(d[1], name, -1):
                    base = d
                    break

        def link(k, kind="call", conf="exact"):
            if k not in self.nodes:
                return False
            if self._tgt is None:
                self._tgt = k
            self.add_edge(key, k, kind, line, conf, cond)
            return True

        def ext(k, sub, label, kind, short=None):
            if test:
                return True
            self._tgt = k
            self.add_edge(key, self.ext_node(k, sub, label, short=short), kind, line, "exact", cond)
            return True

        def db(fqn, op):
            nm = self.types[fqn]["name"] if fqn in self.types else fqn
            return ext(f"db:{nm}#{op}", "db", f"DB {nm}.{op}", "db", short=op)

        if test and name in py.VERBS | {"open", "request"} and u0:
            i = 1 if name == "request" and len(raw) > 1 else 0
            verb = name.upper() if name in py.VERBS else u0.upper() if i else None
            u = self.py_url(raw[i], args[i] if len(args) > i else ["none"], t, m)
            if self.py_urls:
                hit = self.py_django_match(verb, u, str(kw))
            else:
                hit = self.match_route(verb, u) if u.startswith("/") else None
            if hit:
                return link(hit, conf="likely")
        # --- a background job: task.delay(..), task.apply_async(..), actor.send(..), queue.enqueue(fn, ..) ---
        if name in ("delay", "apply_async", "send", "send_with_options", "s", "si", "enqueue", "enqueue_in", "enqueue_at", "schedule", "kiq") and (r[0] != "none"):
            d = self.py_eval(args[0], t, m) if name.startswith("enqueue") and args else base
            if name.startswith("enqueue") and not d and u0 and u0 != raw[0].strip("{}"):  # rq: enqueue('app.tasks.export', ..)
                mod, _, fn = (u0 or "").rpartition(".")
                p = self.py_module(t["srcfile"], mod) if mod else None
                d = self.py_member(p, fn) if p else None
            k = None
            if d and d[0] == "fn":
                hits = self.lookup(d[1], d[2], -1)
                k = hits[0][1] if hits else None
            if k in self.nodes and (name not in ("send", "s", "si") or self.nodes[k]["m"].get("task")):
                lab = self.py_entries.get(k, ("", f"JOB {self.nodes[k]['short']}"))[1]
                ext(f"queue:{lab}", "queue", lab, "queue")
                return link(k, "async")
        if name in ("send_task", "enqueue") and u0 and r[0] != "none":
            mod, _, fn = u0.rpartition(".")
            k = next((k for k, e in self.py_entries.items() if e[0] == "queue" and e[1].split(" ", 1)[-1] in (u0, fn)), None)
            p = self.py_module(t["srcfile"], mod) if mod and not k else None
            d = self.py_member(p, fn) if p else None
            if d and d[0] == "fn":
                k = next((x for _, x in self.lookup(d[1], d[2], -1)), None)
            ext(f"queue:job:{u0}", "queue", f"JOB {u0}", "queue")
            if "{" in fn and p:  # enqueue(f"app.tasks.{name}"): one of that module's public functions
                f = self.pyfiles[p]
                c = [x for n2 in sorted(f["fns"]) if not n2.startswith(("_", "<")) and "~" not in n2 for _, x in self.lookup(f["modfqn"], n2, -1) if x in self.nodes]
                for x in c if len(c) <= 8 else []:
                    link(x, "async", "likely" if len(c) == 1 else "ambiguous")
                return True
            return link(k, "async") if k in self.nodes else True
        if base and base[0] == "inst" and name in QS_OPS and not self.lookup(base[1], name, -1):
            mdl = self.py_model_of(base[1])  # self.filter(..) inside a model's own manager or queryset class
            if mdl:
                return db(mdl, name)
        if base and base[0] in ("mgr", "qs") or base and base[0] == "inst" and name in ("save", "delete", "refresh_from_db", "asave", "adelete") \
                and not self.lookup(base[1], name, -1):
            if base[0] == "mgr":
                hits = self.lookup(base[2], name, -1)
                if hits:
                    return link(hits[0][1])
            if base[0] == "inst":
                if self.py_is_model(base[1]):
                    return db(base[1], name)
                return False
            if name not in QS_OPS:  # a method of the project's own queryset class
                c = [k for k in self.py_fnby.get(name, ()) if k in self.nodes and self.nodes[k]["t"]["kind"] == "class"]
                return link(c[0], conf="likely") if len(c) == 1 and base[0] == "qs" else False
            if name in ("select", "insert", "update", "delete") or name not in LISTING - {"filter", "all", "exclude", "filter_by"} or \
                    r[0] == "field":  # User.objects.values(..): the first call on the manager
                chained = r[0] == "call" and name in ("filter", "all", "exclude", "filter_by")
                stmt = r[0] in ("call", "name") and name in MODEL_READ | {"values", "scalar"}  # the read is on the query's first call
                if not chained and not stmt:
                    return db(base[1], {"filter_by": "filter"}.get(name, name))
            return True
        if base and base[0] == "super":
            for s in self.sup.get(base[1], ()):
                hits = self.lookup(s, name, argc)
                if hits:
                    done = link(hits[0][1])
                    if done:
                        self.edges[(key, hits[0][1], "call")].setdefault("sup", True)
                    return done
            if name in ("save", "delete") and self.py_is_model(base[1]):
                return db(base[1], name)
            return False
        f = self.py_eval(["name", name], t, m) if r[0] == "none" else self.py_attr(base, name)
        dotted = f[1] if f and f[0] in ("ext", "xinst") else ""
        if dotted and not dotted.startswith("builtins."):
            if self.py_library(key, t, m, name, dotted, r, base, args, raw, u0, kw, a0, ext, db):
                return True
            c = [k for k in self.py_fnby.get(name, ()) if k in self.nodes and self.nodes[k]["t"]["kind"] == "class"]
            if len(c) == 1 and name not in COMMON and AMBIENT.search(dotted.rpartition(".")[0]):  # g.user.launch_task(..)
                return link(c[0], conf="likely")
            return False
        if name in MONGO:
            coll = r[2] if r[0] == "field" else (raw and r[0] == "elem" and "") or (r[1] if r[0] == "name" else "mongo")
            return ext(f"db:{coll or 'mongo'}#{name}", "db", f"DB {coll or 'mongo'}.{name}", "db", short=name)
        if base is None and r[0] != "none":
            last = r[2] if r[0] in ("field", "call") else r[1] if r[0] == "name" else ""
            if re.search(r"(^|_)(session|db)$", last or "") and self.py_session(name, t, m, args, u0, db, ext):
                return True
            if name in ("execute", "fetch", "fetchrow", "fetchval", "executemany", "fetch_all", "fetch_one", "raw") and u0 and node.SQL_START.match(u0):
                return self.py_sql(u0, ext)
        if f and f[0] == "fn":
            hits = self.lookup(f[1], f[2], argc)
            return link(hits[0][1]) if hits else False
        if f and f[0] == "cls":
            for fk, v in kwrx.items():
                self.py_kwfield(key, f[1], fk, line)
            for fk in kw:
                self.py_kwfield(key, f[1], fk, line)
            hits = self.lookup(f[1], "<init>", argc)
            return link(hits[0][1]) if hits else True
        if f and f[0] == "inst":
            hits = self.lookup(f[1], "__call__", -1)
            return link(hits[0][1]) if hits else False
        # --- receiver unknown: a name only one or two functions have ---
        if base is None and r[0] != "none" and name not in COMMON and len(name) > 3 and not name.startswith("__"):
            root = py._root_name(r)
            d = self.py_eval(["name", root], t, m) if root else None
            if d and d[0] in ("ext", "xinst"):
                return False
            c = [k for k in self.py_fnby.get(name, ()) if k != key and k in self.nodes and self.nodes[k]["t"]["kind"] == "class"]
            if 1 <= len(c) <= 2:
                for k in c:
                    link(k, conf="likely" if len(c) == 1 else "ambiguous")
                return True
        return False

    def py_kwfield(self, key, fqn, f, line):
        ow = next((c for c in [fqn] + self.supers(fqn) if f in self.types[c]["fields"]), None)
        if ow:
            self.facc.add((key, ow, f, "w", line))

    def py_model_of(self, fqn):
        """The model whose `objects` is this manager or queryset class, when there is one."""
        if not hasattr(self, "_pymgr"):
            self._pymgr = {}
            for q, t in self.types.items():
                if t.get("lang") == "py" and "objects" in t["vals"]:
                    d = self.py_field(q, "objects", 0)
                    if d and d[0] == "inst":
                        for c in [d[1]] + self.supers(d[1]):
                            self._pymgr[c] = q if self._pymgr.get(c, q) == q else None
        return self._pymgr.get(fqn)

    def py_is_model(self, fqn):
        for c in [fqn] + self.supers(fqn):
            t = self.types[c]
            if any(b.split(".")[-1] in ("Model", "AbstractUser", "AbstractBaseUser", "MPTTModel", "TimeStampedModel", "Document") for b in t["extends"]):
                return True
        return False

    def py_url(self, s, r, t, m):
        """The URL a test asks for: '/items/1', or '@shop:detail' for reverse('shop:detail'), also through a variable or self.url."""
        for _ in range(4):
            if r[0] == "name" and isinstance(m["locals"].get(r[1]), list):
                r = m["locals"][r[1]]
            elif r[0] == "field" and r[1] == ["this"]:
                r = next((self.types[c]["vals"][r[2]] for c in [t["fqn"]] + self.supers(t["fqn"]) if r[2] in self.types[c]["vals"]), ["none"])
            else:
                break
        if r[0] == "call" and r[2] in ("reverse", "reverse_lazy", "url_for") and r[4] and not r[4].startswith("{"):
            return "@" + r[4]
        mm = re.match(r"^\{?(?:\w+\.)?(?:reverse(?:_lazy)?|url_for)\(\s*['\"]([^'\"]+)", s)
        if mm:
            return "@" + mm.group(1)
        return re.sub(r"\{[^{}]*\}", "1", self.py_render(s, t, m))

    def py_django_match(self, verb, u, kw):
        """The view a test request reaches, found the way Django does: by route name, else the first pattern that fits."""
        def pick(recs):
            fit = [k for lab, k in recs if verb is None or {verb, "ANY"} & set(lab.partition(" ")[0].split("|"))]
            return fit[0] if fit else None
        if u.startswith("@"):
            full = [x for x in self.py_urls if x[2] == u[1:]]
            if not full:  # a namespace given at include(): only when the name itself is unique
                full = [x for x in self.py_urls if x[2] and x[2].split(":")[-1] == u[1:].split(":")[-1]]
                full = full if len({k for x in full for _, k in x[3]}) == 1 else []
            return next((k for k in (pick(x[3]) for x in full) if k), None)
        if not u.startswith("/"):
            return None
        path = u.split("?")[0].split("#")[0][1:]
        if not hasattr(self, "_pyroots"):
            conf = next((t["consts"]["ROOT_URLCONF"] for t in self.types.values() if t.get("lang") == "py" and not t["test"] and "ROOT_URLCONF" in t["consts"]), None)
            main = next((f for f, x in self.pyfiles.items() if x["package"] == conf), None)
            self._pyroots = sorted(dict.fromkeys(x[0] for x in self.py_urls), key=lambda r: r != main)
        roots = self._pyroots
        if len(roots) > 1 and "host" in kw.lower():  # another site's host is asked for: the urls.py named like it
            words = lambda r: set(re.split(r"[^a-z]+", relpath(r, self.root).lower()[:-3])) - {"urls", ""}
            named = [r for r in roots[1:] if (words(r) - words(roots[0])) & set(re.split(r"[^a-z]+", kw.lower()))]
            roots = named or roots
        for root in roots[:1] if len(roots) > 1 else roots:
            for r, rx, name, recs in self.py_urls:
                if r != root:
                    continue
                if name is None and len(recs) > 1:  # a REST router: many paths under one pattern
                    for lab, k in recs:
                        for p in lab.partition(" ")[2].split(", "):
                            if re.fullmatch(re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(p[1:])), path) and pick([(lab, k)]):
                                return k
                    continue
                try:
                    if re.fullmatch(rx, path):
                        return pick(recs)
                except re.error:
                    continue
        return None

    def py_refs(self, key, t, m, name, r, args, kwrx, line, cond):
        """Functions passed as values: Thread(target=work), add_task(send_mail, ..), pool.submit(fn), map(fn, xs)."""
        if name in ("isinstance", "issubclass", "getattr", "hasattr", "super", "register", "add_job") or name in py.MOUNTS:
            return
        for a in args + list(kwrx.values()):
            if a[0] not in ("name", "field"):
                continue
            d = self.py_eval(a, t, m)
            if d and d[0] == "fn" and not (name.startswith("enqueue")):
                hits = self.lookup(d[1], d[2], -1)
                if hits and hits[0][1] in self.nodes and hits[0][1] != key:
                    later = name in ("add_task", "submit", "create_task", "Thread", "Process", "run_in_executor", "Timer", "on_commit", "connect", "call_later")
                    self.add_edge(key, hits[0][1], "async" if later else "call", line, "likely", cond)

    def py_session(self, name, t, m, args, u0, db, ext):
        """SQLAlchemy session work on a model: get, add, delete, merge, query; raw SQL text."""
        if u0 and node.SQL_START.match(u0) and name in ("execute", "exec", "scalar", "scalars", "exec_driver_sql"):
            return self.py_sql(u0, ext)
        if name in ("get", "get_one", "get_or_404", "query", "add", "delete", "merge", "add_all", "refresh", "bulk_save_objects") and args:
            d = self.py_eval(args[0], t, m)
            d = d[1] if d and d[0] == "list" else d
            if d and d[0] in ("cls", "inst") and d[1] in self.types:
                return db(d[1], {"add_all": "add", "bulk_save_objects": "add", "get_one": "get", "get_or_404": "get"}.get(name, name))
        return False

    @staticmethod
    def py_sql(sql, ext):
        tbl, v = node.sql_table(sql), sql.split()[0].lower()
        return ext(f"db:{tbl}#{v}", "db", f"DB {tbl}.{v}", "db", v)

    def py_library(self, key, t, m, name, dotted, r, base, args, raw, u0, kw, a0, ext, db):
        """A call into a library: does it leave the service?"""
        top = dotted.split(".")[0]
        # --- SQL ---
        if top in ("sqlalchemy", "sqlmodel") or SESSION.search(dotted.rpartition(".")[0]) or dotted.split(".")[-2:-1] == ["session"]:
            if name in ("select", "insert", "update", "delete", "select_from") and args and (r[0] in ("none", "name") or name == "select_from"):
                for a in args:
                    a = a[1] if a[0] == "field" else a
                    d = self.py_eval(a, t, m)
                    if d and d[0] == "cls" and d[1] in self.types:
                        return db(d[1], "select" if name == "select_from" else name)
            if name == "text" and u0 and node.SQL_START.match(u0):
                return self.py_sql(u0, ext)
            return self.py_session(name, t, m, args, u0, db, ext)
        if name in ("get_object_or_404", "get_list_or_404", "aget_object_or_404") and args:
            d = self.py_eval(args[0], t, m)
            return db(d[1], "get" if "object" in name else "filter") if d and d[0] in ("cls", "qs", "mgr") else False
        if name in ("execute", "executemany", "fetch", "fetchrow", "fetchval", "fetch_all", "fetch_one") and u0 and node.SQL_START.match(u0):
            return self.py_sql(u0, ext)
        if name in MONGO:
            coll = r[2] if r[0] == "field" else (r[1][1] if r[0] == "elem" and r[1][0] == "name" else "mongo")
            return ext(f"db:{coll}#{name}", "db", f"DB {coll}.{name}", "db", short=name)
        # --- caches ---
        if (top in ("redis", "aioredis", "valkey", "fakeredis") or dotted.startswith("django.core.cache") or top in ("flask_caching", "cachelib")) and \
                (name in node.REDIS_OPS or name in ("delete", "get_or_set", "set_many", "get_many", "delete_many", "touch", "add")) and r[0] != "none":
            return ext(f"cache:redis:{name}", "cache", f"{'REDIS' if 'redis' in top or top == 'valkey' else 'CACHE'} {name}", "db", short=name)
        # --- HTTP ---
        verb = node.HTTP_METHODS.get(name)
        if top in HTTP_LIBS and (verb or name == "stream") or dotted in ("urllib.request.urlopen", "urllib.request.Request"):
            i = 0
            if name in ("request", "stream"):
                verb, i = (u0 or "ANY").upper().strip("{}"), 1
                verb = verb if re.match(r"^[A-Z]+$", verb) and "." not in verb else "ANY"
            url = self.py_render(raw[i] if len(raw) > i else kw.get("url", "?"), t, m)
            if url.startswith("/") or url == "?":
                url = self.py_base_url(r, t, m) + url
            return ext(f"http:{verb or 'GET'}:{url}", "http", f"HTTP {verb or 'GET'} {url}", "http")
        # --- language models ---
        if LLM_LIBS.match(dotted) and name in LLM_CALLS:
            what = LLM_LIBS.match(dotted).group(1)
            return ext(f"llm:{what}:{name}", "llm", f"LLM {what}", "http")
        # --- queues ---
        if top in ("kafka", "aiokafka", "confluent_kafka") and name in ("send", "send_and_wait", "produce"):
            return ext(f"queue:kafka:{u0}", "queue", f"KAFKA {u0}", "queue")
        if top in ("pika", "aio_pika") and name in ("basic_publish", "publish"):
            q = self.py_render(kw.get("routing_key", u0 or "?"), t, m)
            return ext(f"queue:rabbit:{q}", "queue", f"RABBIT {q}", "queue")
        if top in ("boto3", "aioboto3") and name not in ("client", "resource", "Session", "Table", "Bucket", "Queue", "session"):
            svc = self.py_boto(r, m)
            if svc in ("sqs", "sns") and name.startswith(("send", "publish")):
                return ext(f"queue:{svc}:{name}", "queue", f"{svc.upper()} {self.py_render(kw.get('QueueUrl') or kw.get('TopicArn') or name, t, m)}", "queue")
            if svc == "dynamodb":
                return ext(f"db:dynamodb#{name}", "db", f"DB dynamodb.{name}", "db", short=name)
            return ext(f"http:AWS:{svc}.{name}", "http", f"HTTP AWS {svc}.{name}", "http")
        if dotted.startswith("django.core.mail.") and name in ("send_mail", "send_mass_mail", "mail_admins", "mail_managers"):
            return ext("queue:mail", "queue", "MAIL send", "queue")
        return False

    def py_base_url(self, r, t, m):
        """base_url of the client a relative request goes through: httpx.Client(base_url=..)."""
        for _ in range(4):
            if r[0] == "name":
                nx = m["locals"].get(r[1])
                if not isinstance(nx, list):
                    nx = self.types[t["modfqn"]]["vals"].get(r[1])
            elif r[0] == "field" and r[1] == ["this"]:
                nx = next((self.types[c]["vals"][r[2]] for c in [t["fqn"]] + self.supers(t["fqn"]) if r[2] in self.types[c]["vals"]), None)
            else:
                nx = r[1] if r[0] == "enter" else None
            if not isinstance(nx, list):
                return ""
            if nx[0] == "call":
                return self.py_render(nx[5].get("base_url", ""), t, m).rstrip("/")
            r = nx
        return ""

    def py_boto(self, r, m, depth=0):
        while r and depth < 8:
            if r[0] == "call" and r[2] in ("client", "resource") and r[4]:
                return r[4]
            if r[0] == "name" and isinstance(m["locals"].get(r[1]), list):
                r = m["locals"][r[1]]
            elif r[0] in ("call", "field", "elem", "enter"):
                r = r[1]
            else:
                break
            depth += 1
        return "aws"


def _split(s, sep):
    """Split at sep outside brackets and quotes."""
    out, d, cur, q = [], 0, "", None
    for ch in s:
        if q:
            q = None if ch == q else q
        elif ch in "\"'":
            q = ch
        elif ch in "[({":
            d += 1
        elif ch in "])}":
            d -= 1
        if ch == sep and d == 0 and not q:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out
