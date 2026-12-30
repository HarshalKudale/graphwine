"""Links between services in one repo. An HTTP call one service makes (Feign client, RestTemplate, WebClient, fetch,
axios) is matched to the route that serves it in a sibling service's index, by the host it names (a Feign client name,
a load-balanced host such as http://customers-service, or localhost:PORT) and the path, with the other service's
context path taken off. So a trace can go on into the service that answers, and a route's callers include the services
that call it."""
import json
import os
import re

from .build import SKIP_DIRS
from .paths import relpath

CONFIG_RX = re.compile(r"^(application|bootstrap)([-.][\w-]+)?\.(ya?ml|properties)$")
CTX_KEYS = ("server.servlet.context-path", "server.context-path", "spring.webflux.base-path", "server.servlet.contextPath")


def repo_top(root):
    d = os.path.abspath(root)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        p = os.path.dirname(d)
        if p == d:
            return os.path.dirname(os.path.abspath(root))
        d = p


def _indexes(top, depth=6):
    found = []
    for base, subdirs, _ in os.walk(top):
        if os.path.exists(os.path.join(base, ".graphwine", "graph.db")):
            found.append(base)
        if relpath(base, top).count("/") >= depth - 1:
            subdirs[:] = []
        subdirs[:] = sorted(s for s in subdirs if s not in SKIP_DIRS and not s.startswith("."))
    return found


def flat_config(path):
    """A YAML or .properties file as {dotted.key: value} (first value wins)."""
    return {k: v for k, (v, _) in flat_config_lines(path).items()}


def flat_config_lines(path):
    """{dotted.key: (value, line)}. Enough YAML for Spring config: nested maps by indentation, comments, quotes;
    list items are skipped. No dependency on a YAML library."""
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return out
    if path.endswith(".properties"):
        for no, ln in enumerate(text.splitlines(), 1):
            ln = ln.strip()
            if not ln or ln.startswith(("#", "!")):
                continue
            m = re.match(r"([^=:\s]+)\s*[=:]\s*(.*)$", ln)
            if m:
                out.setdefault(m.group(1), (m.group(2).strip(), no))
        return out
    stack = []  # [(indent, key)]
    for no, raw in enumerate(text.splitlines(), 1):
        if raw.strip() == "---":
            stack = []
            continue
        ln = re.sub(r"\s+#.*$", "", raw.rstrip())
        if not ln.strip() or ln.lstrip().startswith(("#", "- ")) or ln.strip() == "-":
            continue
        ind = len(ln) - len(ln.lstrip())
        m = re.match(r"\s*([^:]+?)\s*:(\s+(.*))?$", ln)
        if not m:
            continue
        while stack and stack[-1][0] >= ind:
            stack.pop()
        key = ".".join([k for _, k in stack] + [m.group(1).strip().strip("'\"")])
        val = (m.group(3) or "").strip()
        if val and val not in ("|", ">", "|-", ">-"):
            out.setdefault(key, (val.strip("'\""), no))
        else:
            stack.append((ind, m.group(1).strip().strip("'\"")))
    return out


def config_files(root, top=None):
    """The service's own Spring config files, then config-server files named after it."""
    files = _config_files(root)
    conf = {}
    for f in files:
        for k, v in flat_config(f).items():
            conf.setdefault(k, v)
    app = conf.get("spring.application.name")
    if app and "${" not in app:
        files += [f for f in _named_config(top or repo_top(root), app) if f not in files]
    return files


def _config_files(root):
    out = []
    for sub in ("src/main/resources", "src/main/resources/config", "config", "."):
        d = os.path.join(root, sub)
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if CONFIG_RX.match(f):
                    out.append(os.path.join(d, f))
    return out


def _named_config(top, name, cache={}):
    """Config-server style files named after the service (shared/statistics-service.yml) anywhere in the repo."""
    key = (top, name)
    if key not in cache:
        hits = []
        for base, subdirs, files in os.walk(top):
            subdirs[:] = [s for s in subdirs if s not in SKIP_DIRS and not s.startswith(".")]
            for f in files:
                if re.fullmatch(re.escape(name) + r"(-[\w]+)?\.(ya?ml|properties)", f):
                    hits.append(os.path.join(base, f))
        cache[key] = sorted(hits, key=len)
    return cache[key]


def service_info(root, top=None):
    """{"names": [...], "ctx": "/statistics", "port": "7000"} for an index root."""
    top = top or repo_top(root)
    conf = {}
    for f in _config_files(root):
        for k, v in flat_config(f).items():
            conf.setdefault(k, v)
    names = []
    app = conf.get("spring.application.name")
    if app and "${" not in app:
        names.append(app)
    base = os.path.basename(os.path.abspath(root))
    names.append(base)
    pj = os.path.join(root, "package.json")
    if os.path.exists(pj):
        try:
            with open(pj, encoding="utf-8") as fh:
                n = json.load(fh).get("name")
            if n:
                names.append(n.split("/")[-1])
        except (OSError, ValueError):
            pass
    try:
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as fh:
            m = re.search(r'^\[(?:project|tool\.poetry)\][^\[]*?^name\s*=\s*["\']([^"\']+)', fh.read(), re.M | re.S)
        if m:
            names.append(m.group(1))
    except OSError:
        pass
    ctx = next((conf[k] for k in CTX_KEYS if conf.get(k)), "")
    port = conf.get("server.port", "")
    if app and (not ctx or not port):
        for f in _named_config(top, app):
            fc = flat_config(f)
            ctx = ctx or next((fc[k] for k in CTX_KEYS if fc.get(k)), "")
            port = port or fc.get("server.port", "")
    return {"names": names, "ctx": "/" + ctx.strip("/") if ctx.strip("/") else "", "port": re.sub(r"\$\{[^:}]*:?([^}]*)\}", r"\1", port)}


def parse_target(label):
    """'HTTP PUT statistics-service/statistics/{x}' -> ('PUT', 'statistics-service', '/statistics/{x}', port)."""
    m = re.match(r"HTTP (\w+) (.+)$", label or "")
    if not m:
        return None
    verb, t = m.group(1), m.group(2).strip()
    t = t.split("?", 1)[0]
    u = re.match(r"(?:\w+:)?//([^/]+)(/.*)?$", t) or re.match(r"(?:lb|http|https)://([^/]+)(/.*)?$", t)
    if u:
        host, path = u.group(1), u.group(2) or "/"
    elif t.startswith("/") or t.startswith("{") or t.startswith("$"):
        return None
    else:
        host, _, path = t.partition("/")
        path = "/" + path
    host = host.split("@")[-1]
    port = ""
    if ":" in host:
        host, port = host.rsplit(":", 1)
    return verb.upper(), host.lower(), path, port


def label_routes(label):
    """'GET|POST /login, /signin, PUT /x' -> [({'GET', 'POST'}, '/login'), ({'GET', 'POST'}, '/signin'), ({'PUT'}, '/x')].
    A handler can serve several verbs and paths; most labels have one of each."""
    out, verbs = [], set()
    for part in (label or "").split(", "):
        v, _, path = part.rpartition(" ")
        verbs = set(v.split("|")) if v else verbs
        if path:
            out.append((verbs, path))
    return out


def serves(label, verb, path):
    """Does the route `label` answer `verb path`? Placeholders match any segment."""
    return any((verb in ("ANY", "HTTP") or verbs & {"ANY", verb}) and route_match(p, path) for verbs, p in label_routes(label))


def _segs(p):
    return [s for s in p.strip("/").split("/") if s]


def route_match(route_path, path):
    a, b = _segs(route_path), _segs(path)
    var = re.compile(r"^(\{[^}]*\}|\*|:\w+|\$\{[^}]*\})$")
    for i, s in enumerate(a):
        if s == "**":
            return True
        if i >= len(b):
            return False
        if var.match(s) or var.match(b[i]) or s == b[i]:
            continue
        return False
    return len(a) == len(b)


def host_is(info, host, port):
    if host in ("localhost", "127.0.0.1", "0.0.0.0"):
        return bool(port) and port == info["port"]
    for n in info["names"]:
        n = n.lower()
        if host == n or n.endswith("-" + host) or n.endswith("_" + host):
            return True
    return False


class Siblings:
    """The other indexes in the repo, opened lazily."""

    def __init__(self, root, opener):
        self.root = os.path.abspath(root)
        self.top = repo_top(root)
        self.opener = opener
        self.roots = [r for r in _indexes(self.top) if os.path.abspath(r) != self.root]
        self._info, self._g = {}, {}

    def info(self, r):
        if r not in self._info:
            self._info[r] = service_info(r, self.top)
        return self._info[r]

    def g(self, r):
        if r not in self._g:
            self._g[r] = self.opener(r)
        return self._g[r]

    def name(self, r):
        return relpath(r).replace("\\", "/")

    def serve(self, label):
        """Routes in sibling services that answer an outgoing HTTP call: [(root, G, entry id)]."""
        t = parse_target(label)
        if not t:
            return []
        verb, host, path, port = t
        out = []
        for r in self.roots:
            info = self.info(r)
            if not host_is(info, host, port):
                continue
            p = path
            if info["ctx"] and (p == info["ctx"] or p.startswith(info["ctx"] + "/")):
                p = p[len(info["ctx"]):] or "/"
            g2 = self.g(r)
            hits = []
            for eid, e in g2.ent.items():
                if e["kind"] != "http" or eid not in g2.n:
                    continue
                if serves(e["label"], verb, p):
                    hits.append(eid)
            if len(hits) > 1:  # the most literal route wins (/owners/new over /owners/{id})
                score = lambda eid: sum(1 for s in _segs(g2.ent[eid]["label"].partition(" ")[2]) if not s.startswith(("{", "*", ":")))
                best = max(score(h) for h in hits)
                hits = [h for h in hits if score(h) == best]
            out += [(r, g2, h) for h in hits]
        return out

    def callers_of_route(self, g, eid):
        """Outgoing HTTP calls in sibling services that land on entry eid of this service: [(root, G, ext id)]."""
        info = service_info(self.root, self.top)
        lab = g.ent.get(eid, {}).get("label", "")
        out = []
        for r in self.roots:
            g2 = self.g(r)
            for i, v in g2.n.items():
                if v["kind"] != "ext" or v["sub"] != "http":
                    continue
                t = parse_target(v["label"])
                if not t or not host_is(info, t[1], t[3]):
                    continue
                p = t[2]
                if info["ctx"] and (p == info["ctx"] or p.startswith(info["ctx"] + "/")):
                    p = p[len(info["ctx"]):] or "/"
                if serves(lab, t[0], p):
                    out.append((r, g2, i))
        return out
