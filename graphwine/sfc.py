"""Vue and Svelte single-file components, read as TypeScript with every line where it was.

Script blocks stay as they are. The markup around them becomes the body of a function named after the component: child
components are calls, handlers are calls, and the expressions in it are kept. Code at the top of the script runs for each
component, so it belongs to that function too. An options component (export default { methods: {..} }) becomes a class."""
import os
import re

EXTS = (".vue", ".svelte")
NOT_CHILDREN = {"RouterLink", "RouterView", "KeepAlive", "Transition", "TransitionGroup", "Teleport", "Suspense", "Component", "Slot",
                "Template", "NuxtPage", "NuxtLink", "NuxtLayout", "ClientOnly"}
NOT_CODE = {"v-for", "v-slot", "v-pre", "v-once", "v-cloak", "v-else", "v-memo"}


def pascal(s):
    return "".join(w[:1].upper() + w[1:] for w in re.split(r"[^A-Za-z0-9$]+", s) if w)


def component_name(path):
    """FollowButton.vue -> FollowButton; users/index.vue -> UsersIndex; login/+page.svelte -> LoginPage; [id].vue -> UsersId"""
    p = path.replace("\\", "/").split("/")
    stem, up = p[-1].rsplit(".", 1)[0], p[-2] if len(p) > 1 else ""
    if stem == "index" or stem[:1] in "+[":
        up = "" if up in ("routes", "pages", "src", "app") else up
        nm = pascal(up) + pascal(stem)
    else:
        nm = pascal(stem)
    return nm if nm and not nm[0].isdigit() else "C" + nm


def _balanced(s, i, end):
    """The index after the bracket that closes the one at i; strings and templates are skipped."""
    stack, j = [], i
    while j < end:
        c = s[j]
        if c in "([{":
            stack.append(c)
        elif c in ")]}":
            stack.pop() if stack else None
            if not stack:
                return j + 1
        elif c in "\"'`":
            k = j + 1
            while k < end and s[k] != c:
                if c != "`" and s[k] == "\n":  # an apostrophe in text, not a string
                    k = j
                    break
                k += 2 if s[k] == "\\" else 1
            j = k
        j += 1
    return end


def _whole(x):
    """An expression whose brackets and quotes close, so it can't swallow what follows it."""
    x = "(" + x + ")"
    return "//" not in re.sub(r"(['\"`])(?:\\.|(?!\1).)*\1", "", x) and _balanced(x, 0, len(x)) == len(x) and x.count("(") == x.count(")") and x.count("{") == x.count("}")


def _markup(s, i, end, svelte, put):
    """Reads s[i:end] and calls put(position, code) for what runs in it."""
    def expr(at, x):
        x = x.strip()
        if x and _whole(x):
            put(at, f";({x});")

    def handler(at, x):
        x = x.strip().rstrip(";")
        if not x or not _whole(x):
            return
        if re.fullmatch(r"[\w$]+(\??\.[\w$]+)*", x):
            put(at, f";(() => {{ {x}() }});")
        elif re.match(r"(async\s+)?(\([^)]*\)|[\w$]+)\s*(:\s*\w+\s*)?=>|(async\s+)?function\b", x):
            put(at, f";({x});")
        else:
            put(at, f";(() => {{ {x} }});")

    while i < end:
        c = s[i]
        if c == "<" and s.startswith("<!--", i):
            j = s.find("-->", i)
            i = end if j < 0 else j + 3
        elif c == "<" and i + 1 < end and s[i + 1].isalpha():
            m = re.compile(r"[\w.:-]+").match(s, i + 1)
            tag, at, i = m.group(0), i, m.end()
            nm = tag if tag[0].isupper() else pascal(tag) if "-" in tag and not svelte else ""
            if nm and nm.split(".")[0] not in NOT_CHILDREN and re.fullmatch(r"[\w$]+(\.[\w$]+)*", nm):
                put(at, f";{nm}(1);")
            while i < end and s[i] != ">":
                if s[i].isspace() or s[i] == "/":
                    i += 1
                elif s[i] == "{":  # {...props}, {name}
                    j = _balanced(s, i, end)
                    expr(i, re.sub(r"^\s*\.\.\.", "", s[i + 1:j - 1]))
                    i = j
                else:
                    m = re.compile(r"[^\s=>]+").match(s, i)
                    if not m:
                        i += 1
                        continue
                    a, i = m.group(0), m.end()
                    m = re.compile(r"\s*=\s*").match(s, i)
                    v, vat = "", i
                    if m:
                        i = vat = m.end()
                        if i < end and s[i] in "\"'":
                            j = s.find(s[i], i + 1)
                            j = end if j < 0 or j > end else j
                            v, i, vat = s[i + 1:j], j + 1, i + 1
                            if svelte:
                                for mm in re.finditer(r"\{([^{}]+)\}", v):
                                    expr(vat + mm.start(), mm.group(1))
                                v = ""
                        elif i < end and s[i] == "{":
                            j = _balanced(s, i, end)
                            v, i = s[i + 1:j - 1], j
                        else:
                            m = re.compile(r"[^\s>]*").match(s, i)
                            i = m.end()
                    if svelte:
                        if re.match(r"on:?[a-z]", a):
                            handler(vat, v)
                        elif a.startswith("use:"):
                            fn = a[4:].split("|")[0]
                            put(vat, f";{fn}({v.strip() if v.strip() and _whole(v) else 0});")
                        else:
                            expr(vat, v)
                    elif a[0] == "@" or a.startswith("v-on:"):
                        handler(vat, v)
                    elif a.startswith("v-for"):
                        expr(vat, re.split(r"\s(?:in|of)\s", v, maxsplit=1)[-1])
                    elif a[0] == ":" or a.startswith("v-") and re.split(r"[:.]", a)[0] not in NOT_CODE:
                        expr(vat, v)
            i += 1
        elif not svelte and s.startswith("{{", i):
            j = s.find("}}", i)
            j = end if j < 0 else j
            expr(i + 2, s[i + 2:j])
            i = j + 2
        elif svelte and c == "{":
            j = _balanced(s, i, end)
            x = s[i + 1:j - 1].strip()
            m = re.match(r"[#:@](if|else if|each|await|key|render|html)\s+(.*)", x, re.S)
            if m:
                x = m.group(2)
                x = re.split(r"\sas\s", x)[0] if m.group(1) == "each" else re.split(r"\sthen\s", x)[0] if m.group(1) == "await" else x
            elif x.startswith("@const"):
                x = x.partition("=")[2]
            elif x[:1] in "#:@/":
                x = ""
            expr(i, x)
            i = j
        else:
            i += 1


def to_ts(path, data):
    """(TypeScript source, component name, whether the script is a setup script)"""
    s = data.decode("utf8", "replace").replace("\r\n", "\n")
    svelte = path.endswith(".svelte")
    blocks = [(m.start(), m.start(2), m.end(2), m.end(), m.group(1).lower(), m.group(0)[:m.start(2) - m.start()])
              for m in re.finditer(r"^<(script|style|i18n|docs)\b(?:\"[^\"]*\"|'[^']*'|[^>\"'])*>(.*?)</\1\s*>", s, re.S | re.M | re.I)]
    setup = svelte or any(k == "script" and re.search(r"\bsetup\b", tag) for *_, k, tag in blocks)
    name = component_name(path)
    code = "\n".join(s[a:b] for _, a, b, _, k, _ in blocks if k == "script")
    if re.search(r"\b(?:function|class|const|let|var|type|interface|enum|import)\s+(?:type\s+)?" + re.escape(name) + r"\b|\bimport\b[^;'\"]*[{,\s]" + re.escape(name) + r"\s*[,}]", code):
        name += "View"
    out, line = [], [0]  # pieces of text, and the line the next one starts on

    def upto(ln):
        if ln > line[0]:
            out.append("\n" * (ln - line[0]))
            line[0] = ln
    starts = [0] + [m.end() for m in re.finditer("\n", s)]
    import bisect
    at_line = lambda i: bisect.bisect_right(starts, i) - 1

    def put(i, code_):
        upto(at_line(i))
        out.append(code_)
        line[0] += code_.count("\n")
    pos, n = 0, 0
    for a, ca, cb, b, kind, _ in blocks + [(len(s), 0, 0, len(s), "", "")]:
        if s[pos:a].strip():
            n += 1
            put(pos, f"function {name}__{n}() {{")
            _markup(s, pos, a, svelte, put)
            out.append("}")
        if kind == "script":
            put(ca, ";" + s[ca:cb] + ("\n" if "//" in s[ca:cb].rsplit("\n", 1)[-1] else ""))
        pos = b
    return "".join(out).encode("utf8"), name, setup


def finish(e, root, name, setup):
    """Puts the pieces together: one function (or class method render) for the component, exported as default."""
    e.run(root)
    out, ms = e.out, e.mod["methods"]
    parts = [m for m in ms if re.fullmatch(re.escape(name) + r"__\d+", m["name"]) or m["name"] == "<module>"]
    e.mod["methods"] = ms = [m for m in ms if m not in parts]
    calls = sorted((c for m in parts for c in m["calls"]), key=lambda c: c[3])
    loc = {}
    for m in parts:
        loc.update(m["locals"])
    last = e.data.count(b"\n") + 1
    fn = {"name": name, "ret": "", "params": [], "annots": [], "mods": [], "sk": name + "()", "line": 1, "end": last, "doc": "",
          "calls": calls, "refs": [r for m in parts for r in m.get("refs", ()) if r[0] not in loc], "locals": {k: v for k, v in loc.items() if k not in e.mod["vals"]}, "throws": [], "abstract": False,
          "acc": False, "hash": e.hash, "loc": last}
    cls = next((t for t in e.types if t["kind"] == "class" and t["name"] == name), None)
    if cls is None:
        e.mod["name"] = name  # FollowButton.toggle, not FollowButton-vue.toggle
    if cls is None:
        ms.append(fn)
    else:
        own = {m["name"] for m in cls["methods"]}
        for c in calls:
            if c[1] == ["none"] and c[0] in own:
                c[1] = ["this"]
        tpl = [m["line"] for m in parts if m["name"] != "<module>"]
        if "render" not in own:
            cls["methods"].append(dict(fn, name="render", sk="render()", line=min(tpl or [1]), end=max([c[3] for c in calls] + tpl or [1])))
    out["default"] = ["name", name]
    out["sfc"] = name
    out["exposes"] = b"defineExpose" in e.data or re.search(rb"\bexport\s+(async\s+)?function\b", e.data) is not None
    return out


def route(rel):
    """routes/blog/[slug] -> /blog/{slug}"""
    ps = [re.sub(r"\[+(?:\.\.\.)?([\w-]+)(?:=\w+)?\]+", r"{\1}", x) for x in rel.split("/") if x and not re.fullmatch(r"\(.*\)|index", x)]
    return "/" + "/".join(ps)


def entry(path, fn, sfc_name, nuxt, actions=None):
    """(kind, label) when SvelteKit or Nuxt calls this function of the file."""
    p = path.replace("\\", "/")
    b = os.path.basename(p)
    if "/routes/" in p and b[:1] == "+":
        r = route(os.path.dirname(p).partition("/routes")[2])
        if sfc_name and fn == sfc_name:
            return ("http", f"PAGE {r}") if b == "+page.svelte" else ("callback", f"LAYOUT {r}") if b == "+layout.svelte" else None
        if fn == "load":
            return "http", f"LOAD {r}" + (" (layout)" if b.startswith("+layout") else "")
        act = next((k for k, v in (actions or {}).items() if v == fn), None) if b.startswith("+page.server.") else None
        if act:  # <form method="POST" action="?/publish">
            return "http", f"POST {r}" + ("" if act == "default" else f"?/{act}")
        if b.startswith("+server.") and fn in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "fallback"):
            return "http", f"{'ANY' if fn == 'fallback' else fn} {r}"
    if re.match(r"hooks\.server\.[jt]s$", b) and fn in ("handle", "handleFetch", "handleError"):
        return "callback", f"HOOK {fn} (every request)" if fn == "handle" else f"HOOK {fn}"
    if nuxt:
        m = re.search(r"/pages/(.+)\.vue$", p)
        if m and fn == sfc_name:
            return "http", f"PAGE {route(m.group(1))}"
        m = re.search(r"/server/(api|routes)/(.+?)(?:\.(get|post|put|patch|delete|head|options))?\.[cm]?[jt]s$", p)
        if m and fn == "default":
            return "http", f"{(m.group(3) or 'any').upper()} {route(('api/' if m.group(1) == 'api' else '') + m.group(2))}"
        if re.search(r"/server/middleware/[^/]+$", p) and fn == "default":
            return "callback", f"MIDDLEWARE {b.split('.')[0]} (every request)"
    return None
