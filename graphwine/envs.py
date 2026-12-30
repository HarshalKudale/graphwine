"""Settings outside Spring for gw config: environment variables in every language, pydantic settings, django.conf.settings,
Laravel's config() and .NET's IConfiguration. Read from the source when asked, so none of it is kept in the index.

A real .env holds real secrets: its keys are shown and its values never, and neither is any value whose key reads like a secret."""
import bisect
import json
import os
import re
from collections import defaultdict

from .paths import relpath

Q = r"""["'`]([A-Za-z_][\w.:-]*)["'`]"""
DFLT = r"""(?:\s*,\s*(?:default\s*=\s*)?([^,()\n]{1,60}(?:\(\))?))?"""
ENV = {
    "py": [r"os\.environ\[\s*" + Q, r"(?:os\.environ\.(?:get|pop|setdefault)|(?:os\.)?getenv)\(\s*" + Q + DFLT,
           r"(?<![\w.])env[a-z_]*(?:\.\w+)?\(\s*" + Q + DFLT],
    "js": [r"(?:process|import\.meta)\.env\.([A-Za-z_]\w*)(?:\s*(?:\|\||\?\?)\s*([^;,)\n]{1,60}))?", r"process\.env\[\s*" + Q],
    "rb": [r"\bENV\[\s*" + Q + r"\s*\](?:\s*\|\|=?\s*([^;,)\n]{1,60}))?", r"\bENV\.(?:fetch|key\?|has_key\?)\(?\s*" + Q + DFLT],
    "php": [r"(?<![\w>$:])env\(\s*" + Q + DFLT, r"(?<![\w>$:])getenv\(\s*" + Q, r"\$_(?:ENV|SERVER)\[\s*" + Q],
    "rs": [r"\benv::var(?:_os)?\(\s*" + Q, r"\b(?:option_)?env!\(\s*" + Q, r"#\[(?:arg|clap|structopt)\([^\]]*\benv\s*=\s*" + Q],
    "go": [r"\bos\.(?:Getenv|LookupEnv)\(\s*" + Q, r"`[^`]*\b(?:env|envconfig)" + r':"([A-Za-z_]\w*)'],
    "java": [r"\bSystem\.getenv\(\s*" + Q],
    "cs": [r"\bEnvironment\.GetEnvironmentVariable\(\s*" + Q],
}
CS_CONF = [r"(?:[cC]onfiguration|[cC]onfig|_config)\w*\[\s*" + Q, r"\.(?:GetSection|GetConnectionString)\(\s*" + Q,
           r"\.GetValue<[^>]*>\(\s*" + Q + DFLT]
EXT = {".py": "py", ".ts": "js", ".tsx": "js", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".mts": "js", ".cts": "js", ".vue": "js", ".svelte": "js",
       ".rb": "rb", ".rake": "rb", ".php": "php", ".rs": "rs", ".go": "go", ".java": "java", ".kt": "java", ".kts": "java", ".cs": "cs"}
HINT = {"py": ("env", "settings.", "decouple", "starlette.config"), "js": (".env",), "rb": ("ENV",), "php": ("env(", "_ENV", "_SERVER", "config("), "rs": ("env",),
        "go": ("env",), "java": ("getenv",), "cs": ("onfig", "GetEnvironmentVariable", "GetSection", "GetConnectionString", "GetValue")}
SECRET = re.compile(r"secret|passw|passphrase|token|credential|private|api_?key|access_?key|_key$|^key$|salt|dsn|connection_?strings?|_url$|_uri$", re.I)
HARMLESS = re.compile(r"(expir\w*|ttl|lifetime|length|minutes|hours|days|seconds|enabled|algorithm)$", re.I)
SAMPLE = re.compile(r"example|sample|template|dist|defaults?$", re.I)
SKIP = {"node_modules", "vendor", "target", "build", "dist", "bin", "obj", "venv", "__pycache__"}
COMMENT = re.compile(r"\s*(#(?!\[)|//|\*|/\*)")


def _show(key, val, real=False):
    val = val.strip()
    if real or re.search(r"://[^/\s:@]*:[^/\s@]+@", val):
        return "(value hidden)"
    if SECRET.search(key) and not HARMLESS.search(key) and val.strip("\"'"):
        m = re.match(r"(?:\w+\.)*(?:env\w*|environ|config|getenv)(?:\.\w+)?[(\[]\s*[\"'][\w.]+[\"']", val)
        if m:  # where it comes from, not the fallback written beside it
            return m.group(0) + (")" if val[m.end():].strip()[:1] in (")", "]", "") else ", (value hidden))")
        if not re.match(r"(\$\{\w+\}|true|false|null|None|nil|[\"']{2})$", val):
            return "(value hidden)"
    val = val.strip("\"'")
    return val[:60] + ("…" if len(val) > 60 else "")


def _dirs(root):
    """The service folder two levels down, and its parents up to the repository."""
    for base, ds, fs in os.walk(root):
        ds[:] = sorted(d for d in ds if d not in SKIP and not d.startswith(".")) if relpath(base, root).count("/") < 1 else []
        yield base, fs
    up = root
    for _ in range(3):
        if os.path.exists(os.path.join(up, ".git")) or os.path.dirname(up) == up:
            return
        up = os.path.dirname(up)
        yield up, sorted(os.listdir(up)) if os.path.isdir(up) else []


def _read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.read(2_000_000)
    except OSError:
        return ""


def _appsettings(p, vals):
    """{"A": {"B": 1}} as A:B, with the line of each key."""
    from .tsgraph import _strip_json
    txt = _read(p).lstrip("\ufeff")
    try:
        data = json.loads(_strip_json(txt))
    except ValueError:
        return

    def walk(d, pre, at):
        for k, v in d.items():
            i = txt.find(json.dumps(k), at)
            i = i if i >= 0 else at
            key = pre + k
            if isinstance(v, dict):
                vals[key.lower()].append((p, txt.count("\n", 0, i) + 1, "{…}"))
                walk(v, key + ":", i)
            else:
                vals[key.lower()].append((p, txt.count("\n", 0, i) + 1, _show(key.replace(":", "_"), json.dumps(v))))
            at = i + 1
    if isinstance(data, dict):
        walk(data, "", 0)


def set_where(root, langs):
    """What sets each key: ({ENV name: [(file, line, value)]}, the same for .NET keys in lower case)."""
    env, net = defaultdict(list), defaultdict(list)
    for base, fs in _dirs(root):
        for f in fs:
            p = os.path.join(base, f)
            if re.search(r"(^|\.)env(\.|$)", f) and not f.endswith((".py", ".ts", ".js", ".rb", ".php", ".go", ".rs", ".cs")):
                real = not SAMPLE.search(f)
                for i, ln in enumerate(_read(p).splitlines(), 1):
                    m = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*)", ln)
                    if m:
                        env[m.group(1)].append((p, i, _show(m.group(1), m.group(2), real)))
            elif re.match(r"(docker-)?compose[\w.-]*\.ya?ml$|Dockerfile", f):
                for i, ln in enumerate(_read(p).splitlines(), 1):
                    m = re.match(r"\s*(?:-\s*[\"']?|ENV\s+)?([A-Z][A-Z0-9_]{2,})\s*[:=]\s*(.*)", ln)
                    if m:
                        env[m.group(1)].append((p, i, _show(m.group(1), m.group(2))))
            elif "cs" in langs and re.match(r"appsettings[\w.-]*\.json$", f):
                _appsettings(p, net)
    return env, net


def _laravel(root, key, memo):
    """config('app.name') is the 'name' entry of config/app.php."""
    f, _, rest = key.partition(".")
    p = os.path.join(root, "config", f + ".php")
    if p not in memo:
        memo[p] = _read(p).splitlines() if os.path.exists(p) else None
    if memo[p] is None:
        return None
    at = 0
    for part in rest.split(".") if rest else ():
        at = next((i for i in range(at, len(memo[p])) if re.match(r"\s*['\"]" + re.escape(part) + r"['\"]\s*=>", memo[p][i])), -1)
        if at < 0:
            return []
    val = memo[p][at].partition("=>")[2].strip().rstrip(",") if rest else ""
    return [(p, at + 1, "[…]" if val == "[" else _show(rest.replace(".", "_"), val))]


def collect(g, acc):
    """[{key, kind, default, values: [(file, line, value)], reads: [(file, line, node id or None)]}]"""
    files = [os.path.join(g.root, r[0]) for r in g.con.execute("select path from files where lib = 0")]
    langs = {EXT.get(os.path.splitext(p)[1]) for p in files}
    env, net = set_where(g.root, langs)
    spans = defaultdict(list)
    for v in g.n.values():
        if v["file"] and v["kind"] != "ext":
            spans[v["file"]].append((v["line"], v["end"], v["id"]))
    for s in spans.values():
        s.sort()

    def owner(rel, ln):
        s = spans.get(rel, [])
        best = None
        for a, b, i in s[:bisect.bisect_right(s, (ln, 1 << 40, ""))]:
            if a <= ln <= b and (best is None or a >= best[0]):
                best = (a, i)
        return best[1] if best else None
    got, memo, dj_reads, dj_defs = {}, {}, defaultdict(list), defaultdict(list)

    def add(key, kind, dflt, p, ln, values):
        r = got.setdefault((kind, key), {"key": key, "kind": kind, "default": "", "values": values, "reads": []})
        if dflt and not r["default"]:
            r["default"] = _show(key, dflt)
        rel = relpath(p, g.root)
        if (rel, ln) not in [(a, b) for a, b, _ in r["reads"]]:
            r["reads"].append((rel, ln, owner(rel, ln)))
    laravel = os.path.isdir(os.path.join(g.root, "config")) and os.path.exists(os.path.join(g.root, "artisan"))
    for p in sorted(files):
        lang = EXT.get(os.path.splitext(p)[1])
        if lang is None:
            continue
        txt = _read(p)
        if not any(h in txt for h in HINT[lang]) and not (lang == "py" and "settings" in p):
            continue
        rxs = ENV[lang]
        if lang == "py" and re.search(r"^\s*from (?:decouple|starlette\.config) import|^\s*import decouple", txt, re.M):
            rxs = rxs + [r"(?<![\w.])config\(\s*" + Q + DFLT]
        django = lang == "py" and re.search(r"from django\.conf import .*\bsettings\b", txt)
        for i, ln in enumerate(txt.splitlines(), 1):
            if len(ln) > 1000 or COMMENT.match(ln):
                continue
            for rx in rxs:
                for m in re.finditer(rx, ln):
                    k = m.group(1)
                    if lang == "php" and "$_SERVER" in m.group(0) and re.match(r"HTTP_|REQUEST_|REMOTE_|SERVER_|SCRIPT_|QUERY_|DOCUMENT_|PHP_|argv|argc", k):
                        continue
                    add(k, "env", (m.group(2) or "") if m.re.groups > 1 else "", p, i, env.get(k, []))
            if lang == "js":
                m = re.search(r"\{([^{}]+)\}\s*=\s*process\.env\b", ln)
                for k in re.findall(r"(?:^|,)\s*([A-Za-z_]\w*)", m.group(1)) if m else ():
                    add(k, "env", "", p, i, env.get(k, []))
            elif lang == "cs":
                for rx in CS_CONF:
                    for m in re.finditer(rx, ln):
                        k = ("ConnectionStrings:" if "GetConnectionString" in m.group(0) else "") + m.group(1)
                        vs = net.get(k.lower(), [])
                        if vs or ":" in k or "GetSection" in m.group(0) or "GetValue" in m.group(0):
                            add(k, "appsettings", (m.group(2) or "") if m.re.groups > 1 else "", p, i, vs)
            elif lang == "php" and laravel:
                for m in re.finditer(r"(?<![\w>$:])config\(\s*" + Q + DFLT, ln):
                    vs = _laravel(g.root, m.group(1), memo)
                    if vs is not None:
                        add(m.group(1), "config", m.group(2) or "", p, i, vs)
            elif lang == "py":
                if django:
                    for m in re.finditer(r"(?<![\w.])settings\.([A-Z][A-Z0-9_]+)\b", ln):
                        dj_reads[m.group(1)].append((p, i))
                if "settings" in p[len(g.root):]:
                    m = re.match(r"([A-Z][A-Z0-9_]+)\s*(?::[^=]+)?=\s*(.+)", ln)
                    if m:
                        dj_defs[m.group(1)].append((p, i, _show(m.group(1), m.group(2)) if m.group(2).strip() not in ("[", "{", "(") else m.group(2) + "…"))
    for k, rs in dj_reads.items():
        for p, i in rs:
            add(k, "django", "", p, i, dj_defs.get(k, []))
    for cid, c in g.c.items():  # class Settings(BaseSettings): database_url: str  ->  DATABASE_URL
        ext = json.loads(c["ext"] or "[]")
        if not (c["file"] or "").endswith(".py") or not any(re.sub(r"\[.*", "", str(e)).split(".")[-1] == "BaseSettings" for e in ext):
            continue
        src = _read(os.path.join(g.root, c["file"])).splitlines()
        body = src[c["line"] - 1:c["end"]]
        m = re.search(r"env_prefix[\"']?\s*[=:]\s*[\"'](\w*)[\"']", "\n".join(body))
        pre = m.group(1) if m else ""
        for i, ln in enumerate(body, c["line"]):
            m = re.match(r"    ([a-zA-Z]\w*)\s*:\s*[^=]+?(?:=\s*(.+))?$", ln)
            if not m or m.group(1) == "model_config":
                continue
            k = (pre + m.group(1)).upper()
            add(k, "env", m.group(2) or "", os.path.join(g.root, c["file"]), i, env.get(k, []) or env.get(k.lower(), []))
            for fn, mode, at in acc.get((cid, m.group(1)), []):
                if mode == "r" and fn in g.n:
                    r = got[("env", k)]["reads"]
                    if (g.n[fn]["file"], fn) not in [(a, x) for a, _, x in r]:
                        r.append((g.n[fn]["file"], at, fn))
    return [got[k] for k in sorted(got)]
