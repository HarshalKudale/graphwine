"""Plain-Python text search over a service's source files: the line-by-line grep that gw grep, gw uses
and the callers cross-check need, with no outside tool to install.

Skips what ripgrep would skip in a repo: build output, dependency folders, the index itself, and
whatever the repo's .gitignore files (and .git/info/exclude) ignore. Reads files as UTF-8 (bad bytes
replaced), drops a BOM and the \\r of CRLF line ends, and skips binary files."""
import fnmatch
import os
import re
import sys

# folder names never searched, wherever they sit
SKIP_DIRS = {".git", ".graphwine", "target", "node_modules", "dist", "coverage", ".hg", ".svn"}
# file names never searched: generated or minified code, lockfiles, and .env files (they hold secrets,
# and gw output goes into the agent's context)
SKIP_FILES = ["*.min.js", "*.d.ts", "package-lock.json", ".env*"]
MAX_BYTES = 8 << 20  # a bigger file is data, not code
MAX_COLS = 300  # a longer line is cut to this many characters in the output
CACHE_BYTES = 256 << 20  # text kept in memory between searches in one gw call


class _Ignore:
    """The patterns of one .gitignore file, matched against paths relative to the folder it sits in."""

    def __init__(self, base, lines):
        self.base = base
        self.rules = []
        for raw in lines:
            ln = raw.rstrip("\r\n")
            if not ln.strip() or ln.startswith("#"):
                continue
            ln = ln.rstrip() if not ln.endswith("\\ ") else ln
            neg = ln.startswith("!")
            if neg:
                ln = ln[1:]
            if ln.startswith("\\"):
                ln = ln[1:]
            dir_only = ln.endswith("/")
            ln = ln.strip("/") if dir_only else ln
            anchored = "/" in ln.lstrip("/") if not ln.startswith("/") else True
            ln = ln.lstrip("/")
            if not ln:
                continue
            self.rules.append((self._regex(ln, anchored), neg, dir_only))
        # runs of rules with the same sign, each joined into one regex, checked last run first:
        # the first run that matches holds the last matching rule, which decides
        self.groups = {}
        for is_dir in (False, True):
            gs = []
            for rx, neg, dir_only in self.rules:
                if dir_only and not is_dir:
                    continue
                if gs and gs[-1][1] == neg:
                    gs[-1][0].append(rx.pattern)
                else:
                    gs.append(([rx.pattern], neg))
            # git on Windows and macOS ignores case in these patterns by default (core.ignorecase)
            fl = re.IGNORECASE if os.name == "nt" or sys.platform == "darwin" else 0
            self.groups[is_dir] = [(re.compile("|".join(ps), fl), neg) for ps, neg in reversed(gs)]

    @staticmethod
    def _regex(pat, anchored):
        out, i = [], 0
        while i < len(pat):
            c = pat[i]
            if pat.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
                continue
            if pat.startswith("/**", i) and i + 3 == len(pat):
                out.append("/.*")
                i += 3
                continue
            if pat.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            if c == "*":
                out.append("[^/]*")
            elif c == "?":
                out.append("[^/]")
            elif c == "[":
                j = pat.find("]", i + 1)
                if j < 0:
                    out.append(re.escape(c))
                else:
                    body = pat[i + 1:j]
                    if body.startswith("!"):
                        body = "^" + body[1:]
                    out.append("[" + body.replace("\\", "\\\\") + "]")
                    i = j
            else:
                out.append(re.escape(c))
            i += 1
        body = "".join(out)
        return re.compile(("" if anchored else "(?:.*/)?") + body + "$")

    def match(self, rel, is_dir):
        """True ignored, False re-included by a ! rule, None no opinion."""
        for rx, neg in self.groups[is_dir]:
            if rx.match(rel):
                return not neg
        return None


def _git_top(start):
    d = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def _read_ignore(d):
    try:
        with open(os.path.join(d, ".gitignore"), encoding="utf-8", errors="replace") as fh:
            return _Ignore(d, fh.readlines())
    except OSError:
        return None


def _info_exclude(top):
    p = os.path.join(top, ".git", "info", "exclude")
    if os.path.isfile(os.path.join(top, ".git")):  # a worktree or submodule: .git is a file pointing at the real git dir
        try:
            with open(os.path.join(top, ".git"), encoding="utf-8") as fh:
                m = re.match(r"gitdir:\s*(.+)", fh.read().strip())
            if m:
                g = m.group(1).strip()
                g = g if os.path.isabs(g) else os.path.join(top, g)
                p = os.path.join(g, "info", "exclude")
                common = os.path.join(g, "commondir")
                if os.path.exists(common):
                    with open(common, encoding="utf-8") as fh:
                        p = os.path.join(g, fh.read().strip(), "info", "exclude")
        except OSError:
            return None
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return _Ignore(top, fh.readlines())
    except OSError:
        return None


def _ignored(stack, name, is_dir):
    """stack holds (rules, path of the current folder relative to the rules' folder).
    Later (deeper) .gitignore files win over earlier ones, and later lines over earlier lines."""
    for ig, pre in reversed(stack):
        r = ig.match(pre + name, is_dir)
        if r is not None:
            return r
    return False


def _rel(path, base):
    r = os.path.relpath(path, base).replace(os.sep, "/")
    return "" if r == "." else r + "/"


def files(root):
    """Every file under root that a search may read, as absolute paths."""
    root = os.path.abspath(root)
    top = _git_top(root)
    stack = []
    if top:
        ex = _info_exclude(top)
        if ex:
            stack.append((ex, _rel(root, top)))
        # .gitignore files in the folders between the repo top and root apply too
        chain, d = [], root
        while True:
            chain.append(d)
            if d == top:
                break
            d = os.path.dirname(d)
        for d in reversed(chain[1:]):
            ig = _read_ignore(d)
            if ig:
                stack.append((ig, _rel(root, d)))
    out = []

    def walk(d, stack):
        if top:
            ig = _read_ignore(d)
            if ig and ig.rules:
                stack = stack + [(ig, "")]
        try:
            it = list(os.scandir(d))
        except OSError:
            return
        it.sort(key=lambda e: e.name)
        for e in it:
            try:
                is_dir = e.is_dir()
            except OSError:
                continue
            if is_dir:
                if e.name in SKIP_DIRS or e.is_symlink():
                    continue
                if stack and _ignored(stack, e.name, True):
                    continue
                walk(e.path, [(ig, pre + e.name + "/") for ig, pre in stack])
            else:
                if any(fnmatch.fnmatchcase(e.name, p) for p in SKIP_FILES):
                    continue
                if stack and _ignored(stack, e.name, False):
                    continue
                out.append(e.path)

    walk(root, stack)
    return out


_listing = {}
_text = {}
_text_bytes = [0]


def _files(root):
    if root not in _listing:
        _listing[root] = files(root)
    return _listing[root]


def _raw(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _read(path, data=False):
    """A file's text with \\n line ends, or None for a binary, huge or unreadable file. data: its bytes, already read."""
    if path in _text:
        return _text[path]
    if data is False:
        data = _raw(path)
    if data is None:
        return None
    if b"\0" in data[:8192]:
        txt = None  # binary
    else:
        txt = data.decode("utf-8", "replace")
        if txt.startswith("\ufeff"):
            txt = txt[1:]
        if "\r" in txt:
            txt = txt.replace("\r\n", "\n")
    if _text_bytes[0] + len(data) <= CACHE_BYTES:
        _text[path] = txt
        _text_bytes[0] += len(data)
    return txt


def compile_pattern(pat, fixed=False, icase=False, word=False):
    """ripgrep-style options on a Python regex. A pattern Python can't read is searched as plain text."""
    src = re.escape(pat) if fixed else pat
    if word:
        src = rf"(?<!\w)(?:{src})(?!\w)"
    flags = re.MULTILINE | (re.IGNORECASE if icase else 0)
    try:
        return re.compile(src, flags)
    except re.error:
        if fixed:
            raise
        return compile_pattern(pat, fixed=True, icase=icase, word=word)


try:  # the regex parser, to find text every match must contain
    import re._parser as _sp
except ImportError:  # Python before 3.11
    import sre_parse as _sp
_LIT, _SUB, _BRANCH = (getattr(_sp, n, None) for n in ("LITERAL", "SUBPATTERN", "BRANCH"))


def _needles(items):
    """Literal strings one of which every match contains, or None when there is no such text."""
    items = list(items)
    if len(items) == 1 and items[0][0] is _BRANCH:
        out = set()
        for b in items[0][1][1]:
            n = _needles(b)
            if not n:
                return None
            out |= n
        return out
    best, run = None, []

    def keep(c):
        nonlocal best
        if c and (best is None or min(map(len, c)) > min(map(len, best))):
            best = c

    for op, av in items:
        if op is _LIT:
            run.append(chr(av))
            continue
        keep({"".join(run)} if run else None)
        run = []
        if op is _SUB:
            keep(_needles(av[-1]))
    keep({"".join(run)} if run else None)
    return best if best and min(map(len, best)) >= 2 else None


def needles(rx):
    try:
        n = _needles(_sp.parse(rx.pattern, rx.flags & ~re.UNICODE))
    except Exception:
        return None
    if n and rx.flags & re.IGNORECASE:
        n = {x.lower() for x in n}
    return n


def _lines_in(txt, rx, nd, icase):
    """(line number, text) of each line of txt where rx matches."""
    out = []
    if nd and icase:
        low = txt.lower()
        if not any(x in low for x in nd):
            return out
        for no, line in enumerate(txt.split("\n"), 1):
            if any(x in line.lower() for x in nd) and rx.search(line):
                out.append((no, line))
        return out
    if nd:
        starts = set()
        for x in nd:
            i = txt.find(x)
            while i >= 0:
                starts.add(txt.rfind("\n", 0, i) + 1)
                j = txt.find("\n", i)
                if j < 0:
                    break
                i = txt.find(x, j + 1)
        starts = sorted(starts)
    else:
        starts = []
        pos = 0
        while True:
            m = rx.search(txt, pos)
            if not m:
                break
            ls = txt.rfind("\n", 0, m.start()) + 1
            starts.append(ls)
            le = txt.find("\n", m.start())
            if le < 0:
                break
            pos = le + 1
    no, at = 1, 0
    for ls in starts:
        no += txt.count("\n", at, ls)
        at = ls
        le = txt.find("\n", ls)
        line = txt[ls:] if le < 0 else txt[ls:le]
        if rx.search(line):
            out.append((no, line))
    return out


def search(roots, pat, globs, fixed=False, icase=False, word=False):
    """[(absolute path, line number, line text)] for every line under roots that matches pat,
    in files whose name matches one of globs (fnmatch, e.g. '*.java')."""
    rx = compile_pattern(pat, fixed, icase, word)
    nd = needles(rx)  # most files hold none of these and are dropped by a plain substring test
    ic = bool(rx.flags & re.IGNORECASE)
    exts = tuple(g[1:] for g in globs if g.startswith("*.") and not any(c in g[1:] for c in "*?["))
    other = [g for g in globs if not (g.startswith("*.") and not any(c in g[1:] for c in "*?["))]
    todo = []
    for root in roots:
        for p in _files(os.path.abspath(root)):
            name = os.path.basename(p)
            if name.endswith(exts) or any(fnmatch.fnmatchcase(name, g) for g in other):
                todo.append(p)
    hits = []
    for p in todo:
        txt = _read(p)
        if not txt:
            continue
        if nd and not ic and not any(x in txt for x in nd):
            continue
        for no, line in _lines_in(txt, rx, nd, ic):
            hits.append((p, no, line if len(line) <= MAX_COLS else line[:MAX_COLS] + " …"))
    return hits
