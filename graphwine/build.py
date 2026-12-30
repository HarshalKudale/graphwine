"""Index a service: parse changed files, resolve calls, find entry points, merge per-entry maps
into one vine, lay it out in 2D and save everything to .graphwine/graph.db."""
import gc
import hashlib
import json
import marshal
import zlib
import os
import re
import sqlite3
import time
import sys
from collections import Counter, defaultdict, deque

from . import csharp, declared, golang, java, kotlin, node, php, py, recur, ruby, rust, spring, ts
from .csgraph import CsMixin
from .gograph import GoMixin
from .ktgraph import KtMixin
from .java import base_type, type_args
from .phpgraph import PhpMixin
from .pygraph import PyMixin
from .rsgraph import RsMixin
from .rbgraph import RbMixin
from .tsgraph import EMPTY_M, JS_COMMON, ARRAY_ELEM, ARRAY_SAME, TSMixin
from .paths import relpath



def code_version():
    """A fingerprint of graphwine's own code: after an upgrade every index is rebuilt, so nobody has to remember to."""
    h = hashlib.sha1()
    here = os.path.dirname(os.path.abspath(__file__))
    for f in sorted(os.listdir(here)):
        if f.endswith(".py"):
            with open(os.path.join(here, f), "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()[:12]


SKIP_DIRS = {".git", ".graphwine", "target", "build", "out", "node_modules", ".idea", ".gradle", "bin", ".mvn", "dist",
             "coverage", ".next", ".nuxt", ".turbo", ".cache", ".angular", ".nx", ".svelte-kit", ".output", "__snapshots__",
             "__pycache__", "site-packages", "venv", "virtualenv"}
SCHEMA = """
create table if not exists meta(k text primary key, v text);
create table if not exists files(path text primary key, mtime real, size int, lib int, data text);
create table if not exists nodes(id text primary key, key text unique, name text, short text, kind text, sub text,
  sig text, ret text, params text, file text, line int, end int, owner text, pkg text, summary text, label text,
  entries text, layer int, x real, y real, fan_in int, fan_out int, hash text, loc int, tags text);
create table if not exists edges(src text, dst text, kind text, line int, conf text, cond int, n int);
create table if not exists containers(id text primary key, kind text, name text, fqn text, file text, line int,
  end int, parent text, annots text, ext text, impl text, fields text, pkg text, nfn int);
create table if not exists entries(id text primary key, kind text, label text, reach int);
create table if not exists tests(test text, fn text, depth int);
create table if not exists sites(file text, line int, name text, tgt text, argc int);
create index if not exists e_src on edges(src);
create index if not exists e_dst on edges(dst);
create index if not exists n_owner on nodes(owner);
create index if not exists n_file on nodes(file);
create index if not exists t_fn on tests(fn);
create table if not exists facc(fn text, owner text, field text, mode text, line int);
create table if not exists flines(cid text primary key, lines text, cols text);
create table if not exists config(key text, dflt text, cid text, field text, kind text);
create index if not exists fa_owner on facc(owner, field);
create table if not exists imports(src text, dst text, names text);
create index if not exists im_dst on imports(dst);
"""
COMMON = {"get", "set", "map", "of", "apply", "accept", "equals", "hashCode", "toString", "size", "add", "put",
          "build", "builder", "stream", "collect", "filter", "forEach", "isEmpty", "contains", "remove", "test",
          "run", "call", "orElse", "orElseThrow", "value", "name", "values", "valueOf", "close", "info", "debug",
          "warn", "error", "format", "append", "length", "subscribe", "then", "flatMap", "just", "block"}
OPTIONALISH = {"Optional", "Mono", "Future", "CompletableFuture", "AtomicReference", "ResponseEntity", "Supplier"}
COLLECTIONISH = {"List", "Set", "Collection", "Iterable", "ArrayList", "LinkedList", "HashSet", "Flux", "Stream", "Page", "Slice",
                 "Array", "ReadonlyArray", "AsyncIterable", "IterableIterator"}


def ts_param(p, full=False):
    """TS parameter for a signature: destructured objects shown by their names, long inline types elided
    (full=True keeps the whole type, for `gw ls --public` and `gw node`)."""
    name, typ = p[1], re.sub(r"\s+", " ", (p[4] if len(p) > 4 and p[4] else p[0]) or "")
    if name.startswith("{"):
        if full:  # keep defaults: {a, b = false}
            parts = [re.sub(r"\s+", " ", x).strip() for x in re.split(r",(?![^{}()\[\]]*[}\])])", name.strip()[1:-1])]
            name = "{" + ", ".join(x for x in parts if x) + "}"
        else:
            name = "{" + ", ".join(re.findall(r"(?:^\{|,)\s*(?:\.\.\.)?([\w$]+)", name)) + "}"
    if full:
        typ = re.sub(r"/\*.*?\*/\s*", "", typ)
    elif typ.startswith("{") and len(typ) > 30:
        typ = "{…}"
    elif len(typ) > 60:
        typ = typ[:57] + "…"
    return f"{name}: {typ}" if typ else name


def short_id(key, taken):
    h = hashlib.sha1(key.encode()).hexdigest()
    n = int(h, 16)
    alpha = "abcdefghjkmnpqrstuvwxyz23456789"
    s = ""
    while n and len(s) < 12:
        s += alpha[n % len(alpha)]
        n //= len(alpha)
    for ln in range(4, 13):
        cand = s[:ln]
        if cand not in taken or taken[cand] == key:
            taken[cand] = key
            return cand
    return s


def db_path(root):
    return os.path.join(root, ".graphwine", "graph.db")


def connect(root):
    os.makedirs(os.path.join(root, ".graphwine"), exist_ok=True)
    ign = os.path.join(root, ".graphwine", ".gitignore")
    if not os.path.exists(ign):  # the index is local state: keep it out of git without touching the repo's .gitignore
        with open(ign, "w", encoding="utf8") as fh:
            fh.write("*\n")
    try:
        con = _open(root)
    except sqlite3.OperationalError:
        raise  # locked, read-only, disk full: the index itself may be fine
    except sqlite3.DatabaseError:  # truncated or overwritten: it is only a cache, so build it again
        print("(the index was damaged; rebuilding it)", file=sys.stderr)
        for ext in ("", "-journal", "-wal", "-shm"):
            if os.path.exists(db_path(root) + ext):
                os.remove(db_path(root) + ext)
        con = _open(root)
    for alt in ("alter table edges add column via text", "alter table sites add column tgt text",
                "alter table edges add column req text", "alter table edges add column off text",
                "alter table edges add column lines text", "alter table sites add column argc int"):
        try:
            con.execute(alt)
        except sqlite3.OperationalError:
            pass
    try:
        con.execute("create virtual table if not exists fts using fts5(id unindexed, name, sig, summary, file, label, tokenize='unicode61')")
    except sqlite3.OperationalError:
        pass
    return con


def _open(root):
    # another gw (the git hook's background refresh) may be writing: wait for it instead of failing
    con = sqlite3.connect(db_path(root), timeout=60)
    try:
        con.executescript(SCHEMA)
    except sqlite3.DatabaseError:
        con.close()
        raise
    return con


def src_lines(path):
    """A file's lines, numbered the way the parser numbers them: split on \\n only, a trailing \\r dropped.
    [] when the file can't be read."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return []
    return [x[:-1] if x.endswith("\r") else x for x in data.decode("utf-8", "replace").split("\n")]


FRONTEND = re.compile(rb'"(vue|react|react-dom|@angular/core|svelte|solid-js|preact)"\s*:')
OTHER_ROOTS = ("pom.xml", "build.gradle", "build.gradle.kts", "pyproject.toml", "requirements.txt", "setup.py", "manage.py", "go.mod", "composer.json", "Cargo.toml", "Gemfile")


def _frontend(base):
    """A browser app kept inside a Java or Python service: its package.json names a UI framework."""
    try:
        with open(os.path.join(base, "package.json"), "rb") as fh:
            return bool(FRONTEND.search(fh.read()))
    except OSError:
        return False


def _dotnet(d):
    try:
        return any(f.endswith((".sln", ".slnx", ".csproj")) for f in os.listdir(d))
    except OSError:
        return False


def discover(dirs):
    out = {}
    for d, lib in dirs:
        backend = any(os.path.exists(os.path.join(d, x)) for x in OTHER_ROOTS) or _dotnet(d)
        laravel = os.path.exists(os.path.join(d, "artisan"))  # its resources/js is source; public/ holds what is built from it
        for base, subdirs, files in os.walk(d):
            if backend and base != d and "package.json" in files and _frontend(base):
                subdirs[:] = []
                continue
            if "pyvenv.cfg" in files:  # a virtual environment, whatever its name
                subdirs[:] = []
                continue
            subdirs[:] = [s for s in subdirs if (s not in SKIP_DIRS or s == "bin" and os.path.basename(base) == "src") and not s.startswith(".")]
            migrations = re.search(r"[/\\](migrations|Migrations|alembic)([/\\]versions)?$", base) is not None  # generated history, not the app
            web = not (laravel and re.match(r"[/\\]resources([/\\]|$)", base[len(d):])) and re.search(r"[/\\](resources|webapp" + ("|static|assets|public" if backend else "") + r")([/\\]|$)", base[len(d):]) is not None
            if "vendor" in subdirs and (os.path.exists(os.path.join(base, "vendor", "modules.txt")) or "go.mod" in files):
                subdirs.remove("vendor")
            if "vendor" in subdirs and ("composer.json" in files or os.path.exists(os.path.join(base, "vendor", "autoload.php"))):
                subdirs.remove("vendor")
            if "vendor" in subdirs and "Gemfile" in files:
                subdirs.remove("vendor")
            for f in files:
                if f.endswith((".java", ".kt", ".rs")) or declared.is_source(f, base) or ruby.is_source(f) and not re.search(r"[/\\]db[/\\](post_)?migrate([/\\]|$)", base) or golang.is_source(f) and not re.search(r"[/\\]testdata([/\\]|$)", base) or (ts.is_source(f) and not web) or (py.is_source(f) or csharp.is_source(f) or php.is_source(os.path.join(base, f))) and not migrations:
                    p = os.path.join(base, f)
                    try:
                        st = os.stat(p)
                    except OSError:  # a dangling symlink (an Emacs lock file), or deleted while we walk
                        continue
                    out[os.path.abspath(p)] = (st.st_mtime, st.st_size, lib)
    return out


def get_roots(con, root, libs=None):
    """[[dir, is library]]: the service and its shared modules. Kept in roots.json too, relative to the service, so
    a rebuilt index still knows its libraries and a repo that was moved or copied points at its own files."""
    side = os.path.join(root, ".graphwine", "roots.json")
    here = os.path.abspath(root)
    if libs is None:
        row = con.execute("select v from meta where k='roots'").fetchone()
        old = json.loads(row[0]) if row else []
        if old and old[0][0] == here and os.path.exists(side):
            return old
        try:
            with open(side, encoding="utf8") as fh:
                libs = [os.path.normpath(os.path.join(here, l)) for l in json.load(fh)["libs"]]
        except (OSError, ValueError, KeyError, TypeError):  # an index from before roots.json
            libs = [os.path.normpath(os.path.join(here, _rel(l, old[0][0]))) for l, lib in old if lib]
    roots = [[here, 0]] + [[os.path.abspath(l), 1] for l in libs]
    con.execute("insert or replace into meta values('roots', ?)", (json.dumps(roots),))
    with open(side, "w", encoding="utf8") as fh:
        json.dump({"libs": [_rel(l, here) for l, lib in roots if lib]}, fh)
    return roots


def _rel(p, base):
    try:
        return relpath(p, base)
    except ValueError:  # another drive on Windows
        return p


def extract(path, data):
    if path.endswith((".proto", ".yml")):
        return declared.extract(path, data)
    if path.endswith(".java"):
        return java.extract(path, data)
    if path.endswith(".py"):
        return py.extract(path, data)
    if path.endswith(".kt"):
        return kotlin.extract(path, data)
    if ruby.is_source(path):
        return ruby.extract(path, data)
    if path.endswith(".rs"):
        return rust.extract(path, data)
    if path.endswith(".php"):
        return php.extract(path, data)
    if path.endswith(".cs"):
        return csharp.extract(path, data)
    if path.endswith(".go"):
        return golang.extract(path, data)
    return ts.extract(path, data)


EMPTY = {"package": "", "imports": [], "static_imports": [], "types": []}


def _where(e):
    """The file an exception came from."""
    tb = e.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    return tb.tb_frame.f_code.co_filename


def _parse(path):
    """(path, packed data, why it could not be parsed) of one file."""
    try:
        with open(path, "rb") as fh:
            src = fh.read()
    except OSError as e:  # try again next time: fixing permissions doesn't change a file's time
        return path, None, e.strerror or "can't be read"
    why = None
    try:
        data = extract(path, src)
    except Exception as e:  # one odd file must not take the whole index down
        if isinstance(e, ImportError) or os.path.basename(_where(e)) == "grammar.py":
            why = f"no usable grammar for {os.path.splitext(path)[1]} files ({e}); reinstall graphwine with pip"
        else:
            why = f"parser failed: {type(e).__name__}"
        data = EMPTY
    return path, zlib.compress(marshal.dumps(data), 1), why


def _parse_all(paths, size):
    """Parse files, on several cores when there is enough to do to pay for starting them."""
    n = min(8, os.cpu_count() or 1)
    if n > 1 and size > 3_000_000 and not os.environ.get("GW_ONE_CORE"):
        done = set()
        try:
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(n) as ex:
                for r in ex.map(_parse, paths, chunksize=max(1, min(40, len(paths) // (n * 4)))):
                    done.add(r[0])
                    yield r
            return
        except (OSError, ImportError, RuntimeError):  # no semaphores or no processes here (some sandboxes), or a worker died
            paths = [p for p in paths if p not in done]
    for p in paths:
        yield _parse(p)


class Superseded(Exception):
    """A background refresh gave way: the files changed again after it had looked at them."""


class BuildLock:
    """One rebuild at a time. Whoever comes second waits and usually finds the work done. A background refresh that
    started before the newest edit is told to stop, since its result would be out of date. The operating system drops
    the lock when its process ends, however it ends."""

    def __init__(self, root, background):
        self.dir, self.background, self.fh, self.start = os.path.join(root, ".graphwine"), background, None, 0

    def _try(self):
        """True: ours. False: someone else's. None: no locks on this file system."""
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except (BlockingIOError, PermissionError):
            return False
        except (OSError, ImportError):
            return None

    def _note(self, name, value=None):
        p = os.path.join(self.dir, name)
        try:
            if value is None:
                with open(p, encoding="utf8") as fh:
                    return float(fh.read() or 0)
            with open(p, "w", encoding="utf8") as fh:
                fh.write(repr(value))
        except (OSError, ValueError):
            pass
        return 0

    def take(self, newest):
        """Wait for the lock; newest is when the last changed file was written. True when another build ran meanwhile."""
        try:
            self.fh = open(os.path.join(self.dir, "build.lock"), "a+")
        except OSError:
            return False
        waited, end = False, time.time() + 120
        while self._try() is False and time.time() < end:
            if newest > self._note("build.start"):
                self._note("build.stop", time.time())
            waited = True
            time.sleep(0.03)
        return waited

    def begin(self):  # self.start: just before the files were looked at
        self._note("build.start", self.start if self.background else self.start + 1e9)  # someone waits for this one: never stopped

    def check(self):
        if self.background and self._note("build.stop") > self.start:
            raise Superseded

    def drop(self):
        if self.fh:
            self.fh.close()
            self.fh = None


def ensure(root, libs=None, force=False, quiet=False, background=False):
    """Bring the index up to date. Cheap when nothing changed: one stat per file."""
    on = gc.isenabled()
    gc.disable()  # a build makes millions of objects that all stay: collecting in between only costs time
    try:
        lock = BuildLock(root, background)
        try:
            return _ensure(root, libs, force, lock)
        finally:
            lock.drop()
    finally:
        if on:
            gc.enable()


def _ensure(root, libs, force, lock):
    t0 = time.time()
    con = connect(root)
    roots = get_roots(con, root, libs)
    version, asked, held = code_version(), force, False
    while True:
        lock.start = time.time()
        on_disk = discover(roots)
        known = {r[0]: (r[1], r[2]) for r in con.execute("select path, mtime, size from files")}
        xv = con.execute("select v from meta where k='xv'").fetchone()
        force = asked or not xv or xv[0] != version
        changed = [p for p, (m, s, _) in on_disk.items() if force or known.get(p) != (m, s)]
        gone = [p for p in known if p not in on_disk]
        if not changed and not gone and con.execute("select 1 from meta where k='built_at'").fetchone():
            return con, 0
        if held:
            break
        con.commit()  # get_roots may have written: nothing may stay locked while waiting
        held = True
        if not lock.take(time.time() if gone else max((on_disk[p][0] for p in changed), default=0)):
            break
    lock.begin()
    for p in gone:
        con.execute("delete from files where path=?", (p,))
    row = con.execute("select v from meta where k='skipped'").fetchone()
    skipped = {p: why for p, why in (json.loads(row[0]) if row else {}).items() if p in on_disk and p not in changed}
    unread, same = set(), 0
    for p, data, why in _parse_all(list(changed), sum(on_disk[p][1] for p in changed)):
        m, s, lib = on_disk[p]
        if why:
            skipped[p] = why
        if data is None:
            unread.add(p)
            con.execute("delete from files where path=?", (p,))
            continue
        if not force and p in known and not why:
            old = con.execute("select data from files where path=?", (p,)).fetchone()
            if old and (old[0] == data or len(changed) < 200 and marshal.loads(zlib.decompress(old[0])) == marshal.loads(zlib.decompress(data))):  # touched, or checked out again: nothing in it that the graph is made of changed
                con.execute("update files set mtime=?, size=? where path=?", (m, s, p))
                same += 1
                continue
        con.execute("insert or replace into files values(?,?,?,?,?)", (p, m, s, lib, data))
    changed = [p for p in changed if p not in unread]
    con.execute("insert or replace into meta values('skipped', ?)", (json.dumps(skipped),))
    if len(changed) == same and not gone and con.execute("select count(*) from nodes").fetchone()[0]:
        con.commit()
        return con, 0
    files = [(r[0], r[1], marshal.loads(zlib.decompress(r[2]))) for r in con.execute("select path, lib, data from files")]
    lock.check()
    Graph(files, os.path.abspath(root), roots, lock.check).save(con)
    con.execute("insert or replace into meta values('xv', ?)", (version,))
    con.execute("insert or replace into meta values('built_at', ?)", (str(time.time()),))
    con.execute("insert or replace into meta values('build_ms', ?)", (str(int((time.time() - t0) * 1000)),))
    con.commit()
    return con, len(changed) + len(gone)


# Annotations on an annotation type that say nothing about what it stands for.
JAVA_META_SKIP = {"Target", "Retention", "Documented", "Inherited", "Repeatable", "AliasFor", "Deprecated", "SuppressWarnings"}


def expand_annots(annots, meta, depth=0):
    """[name, args] list plus what each composed annotation stands for. Its own arguments (value, path, ...) win over the
    meta-annotation's, which is what Spring's @AliasFor does for mapping annotations."""
    out = [a for a in annots]
    have = {a[0] for a in annots}
    for name, args in annots:
        if name not in meta or depth > 3:
            continue
        for mname, margs in expand_annots(meta[name], meta, depth + 1):
            if mname in have:
                continue
            merged = dict(margs or {})
            merged.update({k: v for k, v in (args or {}).items() if v not in ("", [], None)})
            out.append([mname, merged])
            have.add(mname)
    return out


class Graph(TSMixin, PyMixin, GoMixin, KtMixin, CsMixin, PhpMixin, RsMixin, RbMixin):
    _rt = _sups = None   # caches, once the class hierarchy is known

    def __init__(self, files, root, roots=(), check=lambda: None):
        self.root = root
        self.decl = {}           # entry -> [(file, line)] of its route or schedule, when that is not next to the code
        self.check = check       # raises when a background build should give way
        self.types = {}          # fqn -> type dict (+ file ctx)
        self.simple = defaultdict(list)
        self.by_pkg = defaultdict(set)
        self._roots = roots or [[root, 0]]
        self.srcfiles = {p: f for p, _, f in files}
        self.prep_ts(files, self._roots)
        self.prep_py(files, self._roots)
        self.prep_go(files, self._roots)
        self.prep_kt(files)
        self.prep_cs(files)
        self.prep_php(files)
        self.prep_rs(files)
        self.prep_rb(files)
        meta = self.meta_annotations(files)
        for path, lib, f in files:
            lang = f.get("lang")
            is_test = ts.is_test_path(path) if lang == "ts" else py.is_test_path(relpath(path, root)) if lang == "py" else golang.is_test_path(path) or f["mocks"] if lang == "go" else f.get("test", False) if f.get("rs") or f.get("rb") else php.is_test_path(relpath(path, root)) if f.get("php") else csharp.is_test_path(relpath(path, root)) if f.get("cs") else kotlin.is_test_path(relpath(path, root)) if f.get("kt") else "/src/test/" in path.replace("\\", "/")
            for t in f["types"]:
                fqn = (f["package"] + "." if f["package"] else "") + t["name"]
                t = dict(t, fqn=fqn, file=path, pkg=f["package"], imports=f["imports"],
                         static_imports=f["static_imports"], lib=lib, test=is_test or t.get("intest", False), **f.get("tsctx", {}))
                if meta and not lang:  # composed annotations (@AnonymousPostMapping = @RequestMapping(method=POST)): add what they stand for
                    t["annots"] = expand_annots(t["annots"], meta)
                    t["methods"] = [dict(m, annots=expand_annots(m["annots"], meta)) if any(a[0] in meta for a in m["annots"]) else m
                                    for m in t["methods"]]
                self.types[fqn] = t
                self.simple[t["name"].split(".")[-1]].append(fqn)
                self.by_pkg[f["package"]].add(fqn)
        self.nodes = {}           # key -> node dict
        self.edges = {}           # (src,dst,kind) -> edge
        self.ext_supers = {}      # fqn -> external super names
        self._imps = {}
        self._topnames = {nm for _, nm in self.kttop}
        self.resolve_supers()
        self.go_satisfy()
        self._rt, self._sups = {}, {}
        self.make_nodes()
        self.ts_find_entries()
        self.py_find_entries()
        self.go_find_entries()
        self.kt_find_entries()
        self.cs_find_entries()
        self.php_find_entries()
        self.rs_find_entries()
        self.rb_find_entries()
        self.resolve_calls()
        self.add_dispatch()
        self.find_entries()
        self.declare(files)

    def declare(self, files):
        """The HTTP route an RPC has in its .proto file, the time a job has in a schedule file, and where both stand."""
        rpcs, jobs = defaultdict(list), {}
        for p, _, f in files:
            for s, name, line, http in f.get("rpcs", ()):
                rpcs[f"GRPC {s}/{name}"].append((p, line, http))
            for cls, when, line in f.get("jobs", ()):
                jobs[f"JOB {cls}"] = (p, line, when)
        for k, (kind, label) in list(self.entry.items()):
            if len(rpcs.get(label, ())) == 1:
                p, line, http = rpcs[label][0]
                self.decl[k] = [(p, line)]
                if http:
                    label = ", ".join([label] + [f"{v} {u}" for v, u in http])
            elif label in jobs:
                p, line, when = jobs[label]
                self.decl[k] = [(p, line)]
                label += f" ({when})"
            self.entry[k] = (kind, label)
            self.nodes[k]["label"] = label

    @staticmethod
    def meta_annotations(files):
        """Project annotation types that carry a Spring annotation themselves (a composed annotation), by simple name."""
        meta = {}
        for _, _, f in files:
            if f.get("lang"):
                continue
            for t in f["types"]:
                if t["kind"] == "annotation" and t["annots"]:
                    own = [a for a in t["annots"] if a[0] not in JAVA_META_SKIP]
                    if own:
                        meta[t["name"].split(".")[-1]] = own
        return meta

    # ---------- types ----------
    def import_index(self, ctx):
        """({last name: [import]}, [star import prefixes, with the dot]) of the file a type is in."""
        hit = self._imps.get(ctx["file"]) if "file" in ctx else None
        if hit is None:
            named, stars = {}, []
            for i in ctx["imports"]:
                if i.endswith(".*"):
                    stars.append(i[:-1])
                else:
                    named.setdefault(i.rpartition(".")[2], []).append(i)
            hit = named, stars
            if "file" in ctx:
                self._imps[ctx["file"]] = hit
        return hit

    def resolve_type(self, name, ctx):
        if not name:
            return None
        if self._rt is None or ctx is None or ctx.get("lang"):
            return self._resolve_type(name, ctx)
        k = (name, ctx["fqn"])
        if k not in self._rt:
            self._rt[k] = self._resolve_type(name, ctx)
        return self._rt[k]

    def _resolve_type(self, name, ctx):
        if ctx is not None and ctx.get("lang") == "py":
            return self.py_type(name, ctx)
        if ctx is not None and ctx.get("lang") == "go":
            return self.go_type(name, ctx)
        if ctx is not None and ctx.get("rb"):
            return self.rb_const(name, ctx)
        if ctx is not None and ctx.get("rs"):
            return self.rs_class(name, ctx)
        raw = re.sub(r"<.*>", "", name).replace("[]", "").replace("...", "").strip()
        if not raw:
            return None
        raw = raw.split()[-1]
        if raw in self.types:
            return raw
        parts = raw.split(".")
        head, rest = parts[0], parts[1:]
        cand = None
        if ctx is not None and ctx.get("lang") == "ts":
            if head in ctx["tsmap"]:
                cand = ctx["tsmap"][head]
            elif ctx["pkg"] + "." + head in self.types:
                cand = ctx["pkg"] + "." + head
            elif head in ctx["extimp"] or head in ctx["fnimp"] or head in ctx["valimp"]:
                return None
        elif ctx is not None:
            # nested classes of this class and its enclosing classes
            enc = ctx["fqn"]
            while enc:
                c = enc + "." + head
                if c in self.types:
                    cand = c
                    break
                enc = enc.rpartition(".")[0] if "." in enc[len(ctx["pkg"]) + 1:] else ""
            if cand is None:
                named, stars = self.import_index(ctx)
                cand = next((i for i in named.get(head, ()) if i in self.types), None) or next((p + head for p in stars if p + head in self.types), None)
            if cand is None and (ctx.get("cs") or ctx.get("php")) and rest:  # Users.Helper, from a namespace next to this one
                for p in [ctx["pkg"]] + [i[:-2] for i in ctx["imports"]]:
                    if p + "." + raw in self.types:
                        return p + "." + raw
            if cand is None:
                c = (ctx["pkg"] + "." if ctx["pkg"] else "") + head
                if c in self.types:
                    cand = c
            if cand is None:
                for s in self.supers(ctx["fqn"]):
                    if s + "." + head in self.types:
                        cand = s + "." + head
                        break
        if cand is None and len(self.simple.get(head, [])) == 1 and not any(i.endswith("." + head) for i in (ctx or {}).get("imports", [])):
            cand = self.simple[head][0]
        if cand is None:
            return None
        for r in rest:
            if cand + "." + r in self.types:
                cand = cand + "." + r
        return cand

    def resolve_supers(self):
        self.sup = {}
        self.subs = defaultdict(set)
        for fqn, t in self.types.items():
            res, ext = [], []
            for s in t["extends"] + t["implements"]:
                r = self.resolve_type(s, t)
                if r:
                    res.append(r)
                else:
                    ext.append(base_type(s))
            self.sup[fqn] = res
            if t.get("rb"):  # ActiveRecord::Base and Sidekiq::Job are known by their whole name
                ext = ext + [x for x in t["extends"] + t["implements"] if "." in x and base_type(x) in ext]
            self.ext_supers[fqn] = ext
            for r in res:
                self.subs[r].add(fqn)

    def supers(self, fqn):
        if self._sups is None:
            return self._supers(fqn)
        if fqn not in self._sups:
            self._sups[fqn] = self._supers(fqn)
        return self._sups[fqn]

    def _supers(self, fqn):
        seen, q, out = {fqn}, deque(self.sup.get(fqn, [])), []
        while q:
            s = q.popleft()
            if s in seen:
                continue
            seen.add(s)
            out.append(s)
            q.extend(self.sup.get(s, []))
        return out

    def all_subs(self, fqn):
        seen, q = set(), deque(self.subs.get(fqn, []))
        while q:
            s = q.popleft()
            if s not in seen:
                seen.add(s)
                q.extend(self.subs.get(s, []))
        return seen

    def all_ext_supers(self, fqn):
        out = set(self.ext_supers.get(fqn, []))
        for s in self.supers(fqn):
            out |= set(self.ext_supers.get(s, []))
        return out

    # ---------- nodes ----------
    def mkey(self, t, m):
        sk = m.get("sk")
        if sk is None:
            sk = m["name"] + "(" + ",".join(base_type(p[0]) for p in m["params"]) + ")"
        return t["fqn"] + "#" + sk

    def make_nodes(self):
        self.methods = defaultdict(list)   # fqn -> [(m, key)]
        self.mbn = {}                      # (fqn, name) -> [(m, key)]
        self._lk = {}
        self.repo = {}
        mbg = set()
        for fqn, t in self.types.items():
            top = fqn[len(t["pkg"]) + 1:].split(".")[0] if t["pkg"] else fqn.split(".")[0]
            outer = (t["pkg"] + "." if t["pkg"] else "") + top
            if top.endswith("Example") and any(m["name"] == "createCriteria" for m in self.types.get(outer, {}).get("methods", [])):
                mbg.add(fqn)
        self._mbg = mbg
        self._mbgk = set()
        for fqn, t in self.types.items():
            ext = self.all_ext_supers(fqn)
            self.repo[fqn] = not t.get("cs") and not t.get("php") and not t.get("rs") and not t.get("rb") and not spring.is_mapstruct(t) and (not t.get("lang") and spring.is_repo_iface(t, ext) or (not t.get("lang") and
                t["kind"] == "interface" and not t["test"] and re.search(r"(Mapper|Dao|DAO|Repository)$", t["name"]) is not None
                and not self.all_subs(fqn) and not any(not mm["abstract"] for mm in t["methods"])))
            feign = {a[0]: a[1] for a in t["annots"]}.get("FeignClient")
            for m in t["methods"]:
                key = self.mkey(t, m)
                self.methods[fqn].append((m, key))
                self.mbn.setdefault((fqn, m["name"]), []).append((m, key))
                if fqn in mbg and t["lib"]:
                    self._mbgk.add(key)   # MyBatis Generator criteria: resolvable, never drawn, no node
                    continue
                cls = t["name"]
                sub = "ctor" if m["name"] == "<init>" else ("acc" if m["acc"] else ("abstract" if m["abstract"] else ""))
                if fqn in mbg:
                    sub = "acc"  # MyBatis Generator criteria builder: a query-building helper, not logic
                kind = "fn"
                label = ""
                if t["test"]:
                    if any(a[0] == "TestHelper" for a in m["annots"]):  # a fixture or helper: tests reach code through it
                        sub = "helper"
                    elif not any(a[0] in spring.TEST_ANNOTS for a in m["annots"]):
                        continue
                    kind = "test"
                elif self.repo[fqn]:
                    kind, sub = "ext", "db"
                    label = f"DB {cls}.{m['name']}"
                elif feign is not None:
                    an = {a[0]: a[1] for a in m["annots"]}
                    for a, verb in spring.MAPPINGS.items():
                        if a in an:
                            p = spring.first(an[a].get("value") or an[a].get("path"))
                            if verb is None:  # @RequestMapping(method = RequestMethod.PUT, ...)
                                verb = str(spring.first(an[a].get("method")) or "ANY").split(".")[-1]
                            host = spring.first(feign.get("name") or feign.get("value") or feign.get("url"))
                            cm = {x[0]: x[1] for x in t["annots"]}.get("RequestMapping") or {}
                            pre = "/".join(x.strip("/") for x in (spring.first(feign.get("path")),
                                                                    spring.first(cm.get("value") or cm.get("path"))) if x and x.strip("/"))
                            p = "/".join(x.strip("/") for x in (pre, p) if x and x.strip("/"))
                            kind, sub, label = "ext", "http", f"HTTP {verb} {host.rstrip('/')}/{p}"
                if kind == "fn" and t["kind"] == "interface" and not m["abstract"]:
                    sub = "default"
                shown = cls.split(".")[-1] if m["name"] == "<init>" else m["name"]
                if t.get("lang") == "ts":
                    params = ", ".join(ts_param(p) for p in m["params"])
                    pre = " ".join(x for x in m["mods"] if x in ("private", "protected", "static", "abstract"))
                    ret = re.sub(r"\s+", " ", m["ret"] or "")
                    ret = ret if len(ret) <= 60 else ret[:57] + "…"
                    sig = (pre + " " if pre else "") + f"{shown}({params})" + (f": {ret}" if ret else "")
                elif t.get("lang") == "py":
                    sig = ("async " if "async" in m["mods"] else "") + py.signature(shown, m["params"], m["ret"])
                elif t.get("lang") == "go":
                    sig = golang.signature(shown, m)
                elif t.get("rb"):
                    sig = ruby.signature(shown, m)
                elif t.get("rs"):
                    sig = rust.signature(shown, m)
                elif t.get("php"):
                    sig = php.signature(shown, m)
                elif t.get("cs"):
                    sig = csharp.signature(shown, m)
                elif t.get("kt"):
                    sig = kotlin.signature(shown, m)
                else:
                    params = ", ".join(f"{p[0]} {p[1]}" for p in m["params"])
                    sig = (f"{m['ret']} " if m["ret"] else "") + f"{shown}({params})"
                self.nodes[key] = {
                    "key": key, "name": shown if t.get("sfcfile") and shown == cls else f"{cls}.{shown}" if m["name"] != "<init>" else f"{cls}.<init>",
                    "short": shown, "kind": kind, "sub": sub, "sig": sig, "ret": m["ret"],
                    "params": m["params"], "file": m.get("gofile") or t["file"], "line": m["line"], "end": m["end"], "owner": fqn,
                    "pkg": t["pkg"], "doc": m["doc"], "label": label, "hash": m["hash"], "loc": m["loc"],
                    "throws": m["throws"], "lib": t["lib"], "m": m, "t": t, "facts": [],
                    "tags": [a[0] for a in m["annots"] if a[0] != "TestHelper"],
                }

    def alt_bases(self, n):
        """For an HTTP target whose base URL is one of several (a field set to the free or the pro API):
        the other bases, as {"alts": [...]}."""
        if n["kind"] != "ext" or n["sub"] != "http" or not getattr(self, "url_alts", None):
            return {}
        alts = sorted({a for b, o in self.url_alts.items() if b in n["label"] for a in o})
        return {"alts": alts} if alts else {}

    def ext_node(self, key, sub, label, owner="", short=None):
        if key not in self.nodes:
            self.nodes[key] = {"key": key, "name": label.split(" ", 1)[-1] if sub == "db" else label, "short": short or label,
                               "kind": "ext", "sub": sub, "sig": label, "ret": "", "params": [], "file": "", "line": 0,
                               "end": 0, "owner": owner, "pkg": "", "doc": "", "label": label, "hash": "", "loc": 0,
                               "throws": [], "lib": 0, "m": None, "t": None, "facts": [], "tags": []}
        return key

    # ---------- typing ----------
    def field_type(self, fqn, name):
        for c in [fqn] + self.supers(fqn):
            t = self.types.get(c)
            if t and name in t["fields"]:
                return t["fields"][name], t
        # enclosing classes
        while "." in fqn:
            fqn = fqn.rpartition(".")[0]
            t = self.types.get(fqn)
            if t and name in t["fields"]:
                return t["fields"][name], t
        return None, None

    def accessor_field(self, fqn, name, argc, r=None):
        """(declaring type, field, 'r'|'w') when calling `name` on a `fqn` reads or writes one of its fields through a
        getter, setter or record accessor, written out or generated (Lombok @Data/@Getter/@Setter, records), or sets it
        on a builder (X.builder().name(..)). None otherwise."""
        cands = []
        if argc == 0 and re.match(r"(get|is)[A-Z]", name):
            f = name[3:] if name.startswith("get") else name[2:]
            cands.append((f[:1].lower() + f[1:], "r"))
            cands.append((f, "r"))
        elif argc == 1 and re.match(r"set[A-Z]", name):
            f = name[3:]
            cands.append((f[:1].lower() + f[1:], "w"))
            cands.append((f, "w"))
        elif argc == 0:
            cands.append((name, "r"))   # record accessor: point.x()
        elif argc == 1:
            cands.append((name, "w"))   # builder or fluent setter: X.builder().name(..), x.name(..)
        for f, mode in cands:
            ft, owner = self.field_type(fqn, f)
            if ft is None or owner is None or owner.get("lang"):
                continue
            if argc == 0 and mode == "r" and not name.startswith(("get", "is")) and owner["kind"] != "record" \
                    and not any(a[0] == "Accessors" for a in owner["annots"]):
                continue
            if argc == 1 and not name.startswith("set") and not any(a[0] in ("Builder", "SuperBuilder", "Accessors") for a in owner["annots"]):
                continue
            return owner["fqn"], f, mode
        return None

    def note_field(self, key, fqn, name, argc, line, r=None):
        hit = self.accessor_field(fqn, name, argc, r)
        if hit:
            self.facc.add((key, hit[0], hit[1], hit[2], line))
        return hit

    def typeof(self, r, ctx, m, depth=0):
        """Returns (type_string, ctx_type_for_resolving) or (None, None)."""
        if depth > 8:
            return None, None
        if ctx is not None and ctx.get("lang") == "py":
            return self.py_typeof(r, ctx, m)
        if ctx is not None and ctx.get("lang") == "go":
            return ("known", None) if self.go_eval(r, m, m["gofile"]) else (None, None)
        if ctx is not None and ctx.get("kt"):
            return self.kt_typeof(r, ctx, m, depth)
        k = r[0]
        if k == "this":
            return ctx["fqn"], None
        if k == "super":
            s = self.sup.get(ctx["fqn"])
            return (s[0], None) if s else (ctx["extends"][0] if ctx["extends"] else None, ctx)
        if k in ("new", "cast"):
            return r[1], ctx
        if k == "lit":
            return "String", None
        if k == "name":
            x = r[1]
            loc = m["locals"].get(x)
            if loc is not None:
                if isinstance(loc, list):
                    if loc[0] == "elem":
                        tt, c2 = self.typeof(loc[1], ctx, m, depth + 1)
                        if tt and base_type(tt) in COLLECTIONISH and type_args(tt):
                            return type_args(tt)[0], c2
                        if tt and tt.endswith("[]"):
                            return tt[:-2], c2
                        return None, None
                    return self.typeof(loc, ctx, m, depth + 1)
                return loc, ctx
            for p in m["params"]:
                if p[1] == x:
                    return p[0], ctx
            if ctx is not None and ctx.get("lang") == "ts":
                return self.ts_typeof_name(x, ctx, m, depth)
            ft, owner = self.field_type(ctx["fqn"], x)
            if ft:
                return ft, owner
            return None, None
        if k == "field":
            tt, c2 = self.typeof(r[1], ctx, m, depth + 1)
            fq = self.resolve_type(tt, c2) if tt else None
            if fq is None and r[1][0] == "name":
                fq = self.resolve_type(r[1][1], ctx)  # Outer.CONST
            if fq:
                ft, owner = self.field_type(fq, r[2])
                if ft:
                    return ft, owner
                if self.types.get(fq, {}).get("kind") == "enum" and r[2][:1].isupper():
                    return fq, None  # Enum.CONSTANT
                for c in [fq] + self.supers(fq):
                    fv = self.types.get(c, {}).get("fvals", {}).get(r[2])
                    if fv is not None:
                        return self.typeof(fv, self.types[c], EMPTY_M, depth + 1)
                if self.types.get(fq, {}).get("kind") == "module":
                    d = self.types[fq].get("vals", {}).get(r[2])
                    if d is not None:
                        return self.typeof(d, self.types[fq], EMPTY_M, depth + 1)
            return None, None
        if k == "call":
            tsx = ctx is not None and ctx.get("lang") == "ts"
            if tsx:
                tt, owner = self.ts_typeof_call(r, ctx, m, depth)
                return (self.unwrap(tt) or None), owner
            if r[1][0] == "none":
                hits = self.lookup(ctx["fqn"], r[2], r[3], up=True)
            else:
                tt, c2 = self.typeof(r[1], ctx, m, depth + 1)
                if tt is None:
                    return None, None
                fq = self.resolve_type(tt, c2)
                if fq is None and r[1][0] == "name" and m["locals"].get(r[1][1]) is None and not any(p[1] == r[1][1] for p in m["params"]):
                    fq = self.resolve_type(r[1][1], ctx)
                if fq is None:
                    b = base_type(tt)
                    ta = type_args(tt)
                    if b in OPTIONALISH and ta and r[2] in ("get", "orElseThrow", "orElse", "orElseGet", "block", "join", "getBody"):
                        return ta[0], c2
                    if b in COLLECTIONISH and ta and r[2] in ("get", "getFirst", "getLast", "next", "iterator", "getContent"):
                        return (ta[0] if r[2] != "getContent" else f"List<{ta[0]}>"), c2
                    if b == "Optional" and r[2] in ("map", "filter", "flatMap"):
                        return None, None
                    if r[2] in ("build",) and b.endswith("Builder"):
                        return b[:-len("Builder")].rstrip("."), c2
                    return None, None
                hits = self.lookup(fq, r[2], r[3], up=True)
            if hits:
                hm, hk = hits[0]
                owner = self.nodes.get(hk, {}).get("t") or ctx
                return hm["ret"] or None, owner
            return None, None
        return None, None

    def lookup(self, fqn, name, argc, up=True):
        ck = (fqn, name, argc, up)
        hit = self._lk.get(ck)
        if hit is not None:
            return hit
        chain = [fqn] + (self.supers(fqn) if up else [])
        best = []
        for c in chain:
            ms = self.mbn.get((c, name))
            if not ms:
                continue
            exact = [x for x in ms if argc < 0 or len(x[0]["params"]) == argc or
                     (x[0]["params"] and x[0]["params"][-1][0].endswith("...") and argc >= len(x[0]["params"]) - 1)]
            best = exact or ([] if name == "<init>" and not self.types.get(c, {}).get("lang") and not self.types.get(c, {}).get("kt") else ms)
            break
        self._lk[ck] = best
        return best

    # ---------- calls ----------
    def add_edge(self, src, dst, kind, line, conf, cond, via=None):
        if dst in self._mbgk or src in self._mbgk:
            return
        k = (src, dst, kind)
        e = self.edges.get(k)
        if e:
            e["n"] += 1
            e["cond"] = min(e["cond"], cond)
            if line and line not in e.setdefault("lines", [e["line"]] if e["line"] else []):
                e["lines"].append(line)
        else:
            self.edges[k] = {"src": src, "dst": dst, "kind": kind, "line": line, "conf": conf, "cond": cond, "n": 1,
                             "lines": [line] if line else []}
        if via:
            self.edges[k]["via"] = via

    def const_value(self, name, ctx):
        for c in [ctx["fqn"]] + self.supers(ctx["fqn"]):
            t = self.types.get(c)
            if t and name in t["consts"]:
                return t["consts"][name]
        for si in ctx["static_imports"]:
            cls, _, nm = si.rpartition(".")
            if nm == name and cls in self.types:
                return self.types[cls]["consts"].get(name)
        return None

    def const_ref(self, ref, ctx):
        """(value, owning type) of a constant named NAME or Type.NAME (Type.Inner.NAME), else (None, None).
        Also finds a constant by bare name in another class when only one class in the project has it."""
        if "." in ref:
            cls, _, nm = ref.rpartition(".")
            fq = self.resolve_type(cls, ctx)
            if fq and nm in self.types[fq].get("consts", {}):
                return self.types[fq]["consts"][nm], self.types[fq]
            return None, None
        for c in [ctx["fqn"]] + self.supers(ctx["fqn"]):
            t = self.types.get(c)
            if t and ref in t.get("consts", {}):
                return t["consts"][ref], t
        for si in ctx.get("static_imports", ()):
            cls, _, nm = si.rpartition(".")
            if (nm == ref or nm == "*") and cls in self.types and ref in self.types[cls].get("consts", {}):
                return self.types[cls]["consts"][ref], self.types[cls]
        if not hasattr(self, "_cby"):
            self._cby = defaultdict(list)
            for t in self.types.values():
                if not t.get("lang"):
                    for k in t.get("consts", {}):
                        self._cby[k].append(t)
        own = self._cby.get(ref, [])
        if len(own) == 1:
            return own[0]["consts"][ref], own[0]
        return None, None

    def render_consts(self, text, ctx, depth=0):
        """Fill {NAME} and {Type.NAME} holes in a built string with the constants' values, so a URL made of
        Consts.BASE + Consts.USERS reads as the real path. Holes that are not constants stay as they are."""
        if depth > 4 or "{" not in text or ctx is None or ctx.get("lang"):
            return text

        def sub(mm):
            v, owner = self.const_ref(mm.group(1), ctx)
            return self.render_consts(v, owner, depth + 1) if v is not None else mm.group(0)
        return re.sub(r"\{([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\}", sub, text)

    def arg_text(self, a0, ctx):
        if a0 is None:
            return "?"
        if a0[0] == "str":
            return self.render_consts(a0[1], ctx)
        v = self.const_value(a0[1], ctx)
        if v is None:
            v, owner = self.const_ref(a0[1], ctx)
            return self.render_consts(v, owner) if v is not None else "{" + a0[1] + "}"
        return self.render_consts(v, ctx)

    def chain_names(self, r):
        out = []
        while r and r[0] == "call":
            out.append(r[2])
            r = r[1]
        return out, r

    def resolve_calls(self):
        self.ext_impls = defaultdict(set)
        self.bean_providers = defaultdict(list)
        for fqn, t in self.types.items():
            if t["test"]:
                continue
            for b in self.ext_supers.get(fqn, []):
                self.ext_impls[b].add(fqn)
            for m, k in self.methods.get(fqn, []):
                if any(a[0] == "Bean" for a in m["annots"]) and m["ret"]:
                    rb = base_type(m["ret"])
                    if rb not in self.types and not self.resolve_type(m["ret"], t):
                        self.bean_providers[rb].append(k)
        self.unresolved = 0
        self.resolved = 0
        names = defaultdict(list)
        for key, n in self.nodes.items():
            if n["m"] is not None and n["kind"] in ("fn",) and n["sub"] not in ("acc", "ctor"):
                names[(n["m"]["name"], len(n["params"]))].append(key)
        # helpers that call a method by name on a parameter: dao.getClass().getMethod("insertList", ...).invoke(dao, ...)
        self.refl = {}
        for key, n in self.nodes.items():
            m = n["m"]
            if m is None:
                continue
            pnames = [p[1] for p in m["params"]]
            for c in m["calls"]:
                if c[0] in ("getMethod", "getDeclaredMethod") and c[5] and c[5][0] == "str":
                    _, base = self.chain_names(c[1])
                    if base and base[0] == "name" and base[1] in pnames:
                        self.refl.setdefault(key, []).append((pnames.index(base[1]), c[5][1]))
        self.by_name = defaultdict(list)   # the same, whatever the number of arguments
        for (nm, _), ks in names.items():
            self.by_name[nm] += ks
        self.sites = set()
        self.unres = set()
        self.facc = set()   # (fn key, declaring type, field, r|w, line)
        self.gates = defaultdict(list)
        self._ts_sites = []
        self.ts_names = defaultdict(list)
        for (nm, _), ks in names.items():
            for k in ks:
                if self.nodes[k]["t"].get("lang") == "ts" and nm != "<module>" and not nm.startswith("<") and not self.nodes[k]["t"].get("sfcown"):
                    self.ts_names[nm].append(k)
        for i, (key, n) in enumerate(list(self.nodes.items())):
            if i % 1000 == 0:
                self.check()
            m, t = n["m"], n["t"]
            if m is None or n["kind"] == "ext":
                continue
            for c in m["calls"]:
                name, r, argc, line, cond, a0 = c[:6]
                args = c[6] if len(c) > 6 else []
                self._tgt = None
                done = self.resolve_one(key, t, m, name, r, argc, line, cond, a0, names, args,
                                        raw=c[7] if len(c) > 7 else None, opts=c[8] if len(c) > 8 else {})
                if done:
                    self.resolved += 1
                    self.sites.add((n["file"], line, name, self._tgt or ""))
                    op = c[8] if len(c) > 8 and isinstance(c[8], dict) else {}
                    if self._tgt:  # what must hold for this call to run, and what it passes as false or empty
                        self.gates[(key, self._tgt)].append((frozenset(op.get("_req", ())), frozenset(op.get("_off", ()))))
                else:
                    self.unresolved += 1
                    if n["kind"] != "test" and not name.startswith("<") and r and r[0] not in ("none", "this", "super", "new"):
                        try:
                            tt, _ = self.typeof(r, t, m)
                        except Exception:
                            tt = None
                        # Lib.call() on a class name we don't index (FileUtil.del, StringUtils.isEmpty) is a library call too
                        static_lib = r[0] == "name" and r[1][:1].isupper() and not r[1].isupper() and "." not in r[1] \
                            and r[1] not in m["locals"] and not any(p[1] == r[1] for p in m["params"])
                        if not tt and not static_lib:  # receiver type unknown: it may be one of ours, so `gw callers` lists it; a typed library call is not
                            self.unres.add((n["file"], line, name, argc))
                if done and r[0] in ("none", "this") and self.refl:
                    for hm, hk in self.lookup(t["fqn"], name, argc):
                        for i, lit in self.refl.get(hk, ()):
                            if i < len(args) and args[i][0] in ("name", "field", "call"):
                                self.resolve_one(key, t, m, lit, args[i], -1, line, cond, None, names, [], via=hk)
        if self.has_ts:
            self.ts_wrappers()
            self.ts_refs()
        self.py_extra_edges()
        self.go_extra_edges()
        self.kt_extra_edges()
        self.php_extra_edges()

    def by_args(self, hits, args, t, m):
        """Pick overloads whose parameter types fit the argument types we can tell."""
        if len(hits) < 2 or not args:
            return hits
        at = []
        for a in args:
            if a[0] == "lit":
                at.append(a[1])
            elif a[0] == "cls":
                at.append("Class")
            else:
                tt, _ = self.typeof(a, t, m)
                at.append(base_type(tt) if tt else None)
        def fits(hm):
            score = 0
            for pp, a in zip(hm["params"], at):
                pt = pp[0]
                if a is None:
                    continue
                p = base_type(pt).rstrip(".")
                if p == a or p in ("Object", "T", "E", "K", "V"):
                    score += 1
                elif (p in COLLECTIONISH) != (a in COLLECTIONISH) or (p == "String") != (a == "String"):
                    return -1
            return score
        scored = [(fits(hm), (hm, hk)) for hm, hk in hits]
        best = max(sc for sc, _ in scored)
        if best < 0:
            return hits
        return [h for sc, h in scored if sc == best]

    def resolve_one(self, key, t, m, name, r, argc, line, cond, a0, names, args=(), via=None, raw=None, opts=None):
        # --- externals that hang off library types (not from test code: test clients are not dependencies) ---
        is_test = self.nodes[key]["kind"] == "test"
        if t.get("lang") == "py":
            return self.py_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), raw, opts or {})
        if t.get("lang") == "go":
            return self.go_resolve(key, t, m, name, r, line, cond, list(args), opts)
        if t.get("rb"):
            return self.rb_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), raw, opts or {})
        if t.get("rs"):
            return self.rs_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), raw, opts or {})
        if t.get("php"):
            return self.php_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), raw, opts or {})
        if t.get("cs") and self.cs_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), raw, opts or {}):
            return True
        if t.get("kt"):
            done = self.kt_resolve(key, t, m, name, r, argc, line, cond, a0, list(args), opts, names)
            if done is not None:
                return done
        tsx = t.get("lang") == "ts"
        self._opts = opts or {}
        if tsx and not is_test and name != "<init>" and not (r == ["this"] and self.lookup(t["fqn"], name, argc)) and self.ts_ext(key, t, m, name, r, argc, line, cond, a0, args, raw, opts or {}):
            return True
        if name == "uri" and r[0] == "call" and not is_test and not tsx:
            chain, base = self.chain_names(r)
            verb = next((spring.HTTP_VERBS[c] for c in chain if c in spring.HTTP_VERBS), None)
            if verb or "method" in chain:
                url = self.arg_text(a0, t)
                k = self.ext_node(f"http:{verb or 'HTTP'}:{url}", "http", f"HTTP {verb or 'ANY'} {url}")
                self.add_edge(key, k, "http", line, "exact", cond)
                return True
        if r[0] in ("name", "field", "call") and not is_test and not tsx:
            tt, c2 = self.typeof(r, t, m)
            b = base_type(tt) if tt else ""
            if not b and r[0] == "name":
                b = {"restTemplate": "RestTemplate", "kafkaTemplate": "KafkaTemplate", "rabbitTemplate": "RabbitTemplate",
                     "jmsTemplate": "JmsTemplate", "streamBridge": "StreamBridge"}.get(r[1], "")
            redis_op = not name.startswith(("ops", "bound")) and not re.match(r"set[A-Z]|afterPropertiesSet$|getConnectionFactory$|execute", name)
            if r[0] == "call" and redis_op:
                _, base = self.chain_names(r)
                bt, _ = self.typeof(base, t, m) if base[0] in ("name", "field") else (None, None)
                if bt and base_type(bt) in spring.REDIS:
                    k = self.ext_node(f"cache:redis:{name}", "cache", f"REDIS {name}", short=name)
                    self.add_edge(key, k, "db", line, "exact", cond)
                    return True
            if b in spring.REDIS and redis_op:
                k = self.ext_node(f"cache:redis:{name}", "cache", f"REDIS {name}", short=name)
                self.add_edge(key, k, "db", line, "exact", cond)
                return True
            if b == "RestTemplate" and name in spring.REST_TEMPLATE:
                url = self.arg_text(a0, t)
                verb = spring.REST_TEMPLATE[name]
                k = self.ext_node(f"http:{verb}:{url}", "http", f"HTTP {verb} {url}")
                self.add_edge(key, k, "http", line, "exact", cond)
                return True
            if b in spring.QUEUE_SENDERS and name in spring.QUEUE_SENDERS[b][1]:
                kind = spring.QUEUE_SENDERS[b][0]
                if kind == "event":
                    ev = self.java_event_type(args[0] if args else None, t, m)
                    if ev:  # publishEvent(new OrderPaid(..)): the @EventListener / ApplicationListener methods for that type run
                        k = self.ext_node(f"queue:event:{ev}", "queue", f"EVENT {ev}", short=ev)
                        self.add_edge(key, k, "queue", line, "exact", cond)
                        for lk in self.java_listeners_for(ev, t):
                            if lk != key:
                                self.add_edge(key, lk, "async", line, "exact", cond)
                        return True
                    k = self.ext_node(f"queue:event:{key}", "queue", "EVENT publish")
                else:
                    dest = self.arg_text(a0, t)
                    k = self.ext_node(f"queue:{kind}:{dest}", "queue", f"{kind.upper()} {dest}")
                self.add_edge(key, k, "queue", line, "exact", cond)
                return True
            if b == "ChatClient" or (r[0] == "call" and any(c == "prompt" for c in self.chain_names(r)[0]) and name in ("call", "stream", "content")):
                if name in ("call", "stream"):
                    k = self.ext_node("llm:ChatClient", "llm", "LLM ChatClient")
                    self.add_edge(key, k, "http", line, "likely", cond)
                    return True
        # --- web tests: mockMvc.perform(get("/owners/2")) or client.get().uri("/owners/2") reach the handler ---
        if is_test and a0 and a0[0] == "str" and a0[1].startswith("/") and name in ("get", "post", "put", "delete", "patch", "uri", "request", "del"):
            verb = name.upper() if name in spring.HTTP_VERBS else ("DELETE" if name == "del" else None)
            if name == "uri":
                chain, _ = self.chain_names(r)
                verb = next((spring.HTTP_VERBS[c] for c in chain if c in spring.HTTP_VERBS), None)
            hit = self.match_route(verb, a0[1])
            if hit:
                self.add_edge(key, hit, "call", line, "likely", cond)
                return True
        # --- constructors ---
        if name == "<init>":
            if r[0] == "new":
                fq = self.resolve_type(r[1], t)
            elif r[0] == "this":
                fq = t["fqn"]
            else:
                s = self.sup.get(t["fqn"])
                fq = s[0] if s else None
            if fq:
                hits = [x for x in self.lookup(fq, "<init>", argc, up=False)]
                if not hits and self.types.get(fq, {}).get("lang") == "ts":  # no constructor of its own: the parent's runs
                    hits = [x for x in self.lookup(fq, "<init>", argc, up=True)]
                if hits:
                    self.add_edge(key, hits[0][1], "call", line, "exact", cond)
                    return True
            return False
        if tsx:
            return self.ts_resolve(key, t, m, name, r, argc, line, cond, args, raw)
        # --- receiver type ---
        fq, conf = None, "exact"
        if r[0] == "none":
            hits = self.lookup(t["fqn"], name, argc)
            enc = t["fqn"]
            while not hits and "." in enc[len(t["pkg"]) + 1:]:
                enc = enc.rpartition(".")[0]
                hits = self.lookup(enc, name, argc)
            if not hits:
                for si in t["static_imports"]:
                    cls, _, nm = si.rpartition(".")
                    if (nm == name or nm == "*") and cls in self.types:
                        hits = self.lookup(cls, name, argc)
                        if hits:
                            break
            if hits:
                return self.link(key, self.by_args(hits, args, t, m), line, conf, cond)
            return False
        tt, c2 = self.typeof(r, t, m)
        if tt:
            fq = self.resolve_type(tt, c2)
        if fq is None and r[0] == "name" and r[1] not in m["locals"] and not any(p[1] == r[1] for p in m["params"]) \
                and self.field_type(t["fqn"], r[1])[0] is None:
            fq = self.resolve_type(r[1], t)  # static call: Foo.bar()
        if fq is None and r[0] == "name" and "." in r[1]:
            fq = self.resolve_type(r[1], t)
        if via:
            conf = "exact"
        if fq is None and r[0] == "call" and argc == 1:  # X.builder().name(..).pid(..): fields set on a builder
            chain, base = self.chain_names(r)
            if "builder" in chain and base and base[0] == "name":
                bfq = self.resolve_type(base[1], t)
                if bfq and self.note_field(key, bfq, name, argc, line, r):
                    return True
        if fq:
            hits = self.by_args(self.lookup(fq, name, argc), args, t, m)
            if hits:
                return self.link(key, hits, line, conf, cond, via)
            if fq in self.types and not self.types[fq].get("lang") and self.note_field(key, fq, name, argc, line, r):
                return True   # a generated getter or setter (Lombok, record): a field read or write, not a call
            if self.repo.get(fq):
                ext = self.all_ext_supers(fq)
                k = self.ext_node(f"{fq}#{name}", "db", f"DB {self.types[fq]['name']}.{name}", owner=fq, short=name)
                self.nodes[k]["inherited"] = sorted(ext)
                self.add_edge(key, k, "db", line, "exact", cond, via)
                return True
            return False
        if tt and fq is None:
            # a library interface (UserDetailsService, Converter, Runnable...) that this service implements or
            # provides as a @Bean: link the call to those implementations
            b = base_type(tt)
            hits = []
            for cf in self.ext_impls.get(b, ()):
                hits += [k for mm, k in self.lookup(cf, name, argc)]
            hits += self.bean_providers.get(b, [])
            hits = [h for h in hits if h != key and h in self.nodes]
            if hits and len(hits) <= 4:
                # one implementation or one @Bean of an injected library interface is what runs
                for h in hits:
                    self.add_edge(key, h, "call", line, "exact" if len(hits) == 1 else "likely", cond)
                return True
        static_lib = r[0] == "name" and r[1][:1].isupper() and not r[1].isupper()  # Lib.call(): a class we don't index
        if tt is None and name not in COMMON and not static_lib:
            c = names.get((name, argc), []) if argc >= 0 else self.by_name.get(name, ())
            c = [k for k in c if k != key]
            if 1 <= len(c) <= 3:
                for k in c:
                    self.add_edge(key, k, "call", line, "likely" if len(c) == 1 else "ambiguous", cond)
                return True
        return False

    # ---------- Spring application events ----------
    def java_event_type(self, a, t, m):
        """The simple type name of a publishEvent argument: new X(..), X.builder()...build(), X.of(..), or a typed variable."""
        if not a:
            return None
        if a[0] == "new":
            return base_type(a[1]).split(".")[-1] or None
        try:
            tt, _ = self.typeof(a, t, m)
        except Exception:
            tt = None
        if tt and base_type(tt) not in ("Object", "var"):
            return base_type(tt).split(".")[-1]
        if a[0] == "call":
            _, base = self.chain_names(a)
            if base and base[0] == "name" and base[1][:1].isupper():  # LoginLogEvent.builder().x(..).build()
                return base[1].split(".")[-1]
        return None

    def java_listeners_for(self, ev, ctx):
        """Listener method keys for an event type and its project supertypes."""
        if not hasattr(self, "_jl"):
            self._jl = defaultdict(list)
            for fqn, t in self.types.items():
                if t.get("lang") or t["test"]:
                    continue
                for mm, k in self.methods.get(fqn, []):
                    an = {a[0]: a[1] for a in mm["annots"]}
                    a = an.get("EventListener") or an.get("TransactionalEventListener")
                    if a is not None or "EventListener" in an or "TransactionalEventListener" in an:
                        cls = (a or {}).get("classes") or (a or {}).get("value")
                        evs = cls if isinstance(cls, list) else ([cls] if cls else [])
                        evs = [str(x).replace(".class", "") for x in evs] or ([mm["params"][0][0]] if mm["params"] else [])
                        for x in evs:
                            self._jl[base_type(x).split(".")[-1]].append(k)
                    elif mm["name"] == "onApplicationEvent":
                        for imp in t["implements"]:
                            g = re.match(r"(?:[\w.]+\.)?ApplicationListener\s*<\s*([\w.]+)", imp)
                            if g:
                                self._jl[g.group(1).split(".")[-1]].append(k)
        names = [ev]
        fq = self.resolve_type(ev, ctx)
        if fq:
            names += [s.split(".")[-1] for s in self.supers(fq)]
        out = []
        for n in names:
            out += [k for k in self._jl.get(n, []) if k not in out]
        return out

    def spring_entry(self, t, m):
        e = spring.entry_for(t, m, t["annots"])
        if e and t.get("kt") and "{" in e[1]:  # @RequestMapping("$BASE/orders")
            e = (e[0], re.sub(r"\{[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*\}", lambda x: self.render_consts(x.group(0), t), e[1]).replace("//", "/"))
        return e

    def match_route(self, verb, url):
        url = url.split("?")[0].rstrip("/") or "/"
        best = None
        if not hasattr(self, "_routes"):
            self._routes = []
            for k, n in self.nodes.items():
                m, t = n["m"], n["t"]
                if m is None or t["test"] or n["kind"] != "fn":
                    continue
                e = {"py": self.py_entries, "go": self.go_entries}.get(t.get("lang"), self.ts_entries).get(k) if t.get("lang") else self.php_entries.get(k) if t.get("php") else self.rs_entries.get(k) if t.get("rs") else self.rb_entries.get(k) if t.get("rb") else self.cs_entries.get(k) if t.get("cs") else self.kt_entries.get(k) or self.spring_entry(t, m)
                if e and e[0] == "http":
                    vs = ""
                    for path in e[1].split(", "):  # "GET /a, /b", or "GET /a, POST /a" for a method with both
                        x = re.match(r"([A-Z|]+) (.*)$", path)
                        if x:
                            vs, path = x.groups()
                        pat = "^" + re.sub(r"\\\{[^}]*\\\}|\\\*|:[A-Za-z_]\w*(?:\\\?)?", "[^/]+", re.escape(path.rstrip("/") or "/")) + "$"
                        # the most literal route wins: /users/me over /users/{id}
                        self._routes.append((k, set(vs.split("|")), re.compile(pat, re.I if t.get("cs") else 0),
                                             (-len(re.findall(r"\{|\*|/:", path)), len(path))))
        for k, vs, pat, rank in self._routes:
            if (not verb or verb in vs or "ANY" in vs) and (best is None or rank > best[1]) and pat.match(url):
                best = (k, rank)
        return best[0] if best else None

    def link(self, key, hits, line, conf, cond, via=None):
        hm, hk = hits[0]
        if getattr(self, "_tgt", 1) is None:
            self._tgt = hk
        if len(hits) > 1:
            conf = "likely"
        tgt = self.nodes.get(hk)
        if tgt is None:
            return hk in self._mbgk  # MyBatis criteria call: known, not drawn; else test-only or skipped
        if tgt["sub"] == "acc" or (tgt["sub"] == "ctor" and tgt["owner"] in getattr(self, "_mbg", ())):
            if tgt["sub"] == "acc" and hm.get("name"):
                self.note_field(key, tgt["owner"], hm["name"], len(hm["params"]), line)
            return True   # getters/setters: known, not drawn
        kind = {"db": "db", "http": "http", "queue": "queue"}.get(tgt["sub"] if tgt["kind"] == "ext" else "", "call")
        if "Async" in tgt["tags"]:
            kind = "async"
        self.add_edge(key, hk, kind, line, conf, cond, via)
        return True

    def add_dispatch(self):
        self.go_dispatch()
        for key, n in list(self.nodes.items()):
            m, t = n["m"], n["t"]
            if m is None or t.get("lang") == "go" or n["kind"] not in ("fn", "entry") or m["name"] == "<init>" or "static" in m["mods"]:
                continue
            if t.get("rb") and m["calls"] and "NotImplementedError" not in m["throws"]:  # has a body of its own: an override is not where it leads
                continue
            for s in self.all_subs(t["fqn"]):
                for sm, sk in self.methods.get(s, []):
                    if sm["name"] == m["name"] and len(sm["params"]) == len(m["params"]) and sk in self.nodes \
                            and self.nodes[sk]["kind"] in ("fn",) \
                            and all(base_type(a[0]) == base_type(b[0]) or len(base_type(a[0])) <= 1 or len(base_type(b[0])) <= 1
                                    for a, b in zip(sm["params"], m["params"])):
                        self.add_edge(key, sk, "dispatch", sm["line"], "exact" if n["sub"] == "abstract" else "likely", 0)

    # ---------- entries, vine, layout ----------
    def find_entries(self):
        self.entry = {}
        callers = defaultdict(set)
        for (s, d, k), e in self.edges.items():
            # an event or job handed to a listener doesn't make the listener a plain function, and neither does a test
            # that calls a framework callback directly (TokenFilterTest -> TokenFilter.doFilter)
            if k != "async" and self.nodes.get(s, {}).get("kind") != "test":
                callers[d].add(s)
        for key, n in self.nodes.items():
            t, m = n["t"], n["m"]
            if m is None or n["kind"] != "fn" or t["test"]:
                continue
            if t.get("lang") == "ts":
                e = self.ts_entries.get(key)
                if e is None and not callers[key] and m["name"] != "<init>":
                    e = node.callback_for(t, m, self.all_ext_supers(t["fqn"]))
                if e:
                    n["kind"] = "entry"
                    n["label"] = e[1]
                    self.entry[key] = e
                continue
            if t.get("lang") in ("py", "go"):
                e = (self.py_entries if t["lang"] == "py" else self.go_entries).get(key)
                if e:
                    n["kind"], n["label"] = "entry", e[1]
                    self.entry[key] = e
                continue
            if t.get("cs") or t.get("php") or t.get("rs") or t.get("rb"):
                e = (self.rb_entries if t.get("rb") else self.rs_entries if t.get("rs") else self.php_entries if t.get("php") else self.cs_entries).get(key)
                if e:
                    n["kind"], n["label"] = "entry", e[1]
                    self.entry[key] = e
                continue
            e = self.kt_entries.get(key) or self.spring_entry(t, m)
            override = "Override" in n["tags"] or "override" in m["mods"]
            ext = self.all_ext_supers(t["fqn"]) if override or m["name"] in ("run", "afterPropertiesSet") else set()
            if e is None and m["name"] == "run" and {"CommandLineRunner", "ApplicationRunner"} & ext:
                e = ("init", "RUNNER")
            if e is None and m["name"] == "afterPropertiesSet" and "InitializingBean" in ext:
                e = ("init", "INIT")   # same as @PostConstruct: startup work that may read tables or call out
            if e is None:
                n["role"] = spring.config_role(t, m, ext, override)
                if n["role"]:
                    continue   # @Bean factories and Spring wiring: run once at startup, not entry points
            if e is None and override and not callers[key] and not self.lookup_super_in_project(t, m) \
                    and m["name"] not in ("toString", "equals", "hashCode", "compareTo", "clone", "finalize"):
                if ext:
                    base = sorted(ext)[0]
                    if base.endswith(("Filter", "FilterBean")) or base in ("Filter", "HandlerInterceptor", "AsyncHandlerInterceptor"):
                        kind = "FILTER" if "Filter" in base else "INTERCEPTOR"
                        e = ("callback", f"{kind} {t['name']} (every request)")
                    else:
                        e = ("callback", f"CALLBACK {t['name']}.{m['name']} ({base})")
            if e:
                n["kind"] = "entry"
                n["label"] = e[1]
                self.entry[key] = e

    def lookup_super_in_project(self, t, m):
        for s in self.supers(t["fqn"]):
            for sm, _ in self.methods.get(s, []):
                if sm["name"] == m["name"] and len(sm["params"]) == len(m["params"]):
                    return True
        return False

    def file_imports(self):
        """{(importing file, imported file): the names it takes}, for imports that stay in the project."""
        out = defaultdict(set)
        for path, f in self.srcfiles.items():
            if f.get("lang") == "py":
                for a, b, nm in self.py_file_imports(path, f):
                    out[(a, b)].add(nm)
            elif f.get("lang") == "go":
                for a, b, nm in self.go_file_imports(path, f):
                    out[(a, b)].add(nm)
            elif f.get("rb"):
                for a, b, nm in self.rb_file_imports(path, f):
                    out[(a, b)].add(nm)
            elif f.get("cs"):
                for a, b, nm in self.cs_file_imports(path, f):
                    out[(a, b)].add(nm)
            elif f.get("lang") == "ts":
                for _, name, spec in f["rawimports"]:
                    tgt = self.resolve_spec(path, spec)
                    if tgt:
                        out[(path, tgt)].add(name)
            else:
                for imp in f["imports"] + f["static_imports"]:
                    for fqn in (imp, imp.rpartition(".")[0]):  # a.b.C, or a static a.b.C.member
                        if fqn in self.types:
                            out[(path, self.types[fqn]["file"])].add(fqn.rpartition(".")[2])
                            break
        return {k: v for k, v in out.items() if k[0] != k[1]}

    def save(self, con):
        self.check()
        out = defaultdict(list)
        inn = defaultdict(list)
        for e in self.edges.values():
            if e["kind"] == "test":
                continue
            out[e["src"]].append(e)
            inn[e["dst"]].append(e)
        helper = {k for k, n in self.nodes.items() if n["kind"] == "test" and n["sub"] == "helper"}
        test_keys = [k for k, n in self.nodes.items() if n["kind"] == "test" and k not in helper]
        flow = lambda k: [e["dst"] for e in out[k] if self.nodes[e["dst"]]["kind"] != "test"]
        # per-entry maps, merged by key into the vine
        reach = defaultdict(set)
        for e in self.edges.values():  # a call that only runs when a flag is set can't run from a caller that passes it false
            gs = self.gates.get((e["src"], e["dst"]))
            e["req"] = frozenset.intersection(*[g[0] for g in gs]) if gs else frozenset()
            e["off"] = frozenset.intersection(*[g[1] for g in gs]) if gs else frozenset()
        for ek in self.entry:
            seen, q = {(ek, frozenset())}, deque([(ek, frozenset())])
            while q:
                x, off = q.popleft()
                for e in out[x]:
                    y = e["dst"]
                    if self.nodes[y]["kind"] == "test" or (off and e["req"] & off):
                        continue
                    st = (y, e["off"])
                    if st not in seen:
                        seen.add(st)
                        q.append(st)
            for x, _ in seen:
                reach[x].add(ek)
        # a shared module's own main() or a callback that does nothing here is not this service's entry point
        for ek, (kind, _) in list(self.entry.items()):
            n = self.nodes[ek]
            # a one-line override that calls nothing here (isAccountNonLocked() { return true; }) starts no flow
            if (n["lib"] and (kind == "main" or (kind == "callback" and not out[ek]))) or \
                    (kind == "callback" and n["label"].startswith("CALLBACK ") and not out[ek] and n["end"] - n["line"] <= 3):
                del self.entry[ek]
                n["kind"], n["label"] = "fn", ""
                for x in reach:
                    reach[x].discard(ek)
        # drop library code nobody in this service reaches
        drop = {k for k, n in self.nodes.items() if n["lib"] and not reach[k] and n["kind"] != "test"}
        for k, n in self.nodes.items():  # a shared module's test stays when it calls code this service uses
            if n["lib"] and n["kind"] == "test" and not any(e["dst"] not in drop and self.nodes[e["dst"]]["kind"] in ("fn", "entry")
                                                           for e in out[k]):
                drop.add(k)
        for k in drop:
            del self.nodes[k]
        for k in [k for k, n in self.nodes.items() if n["kind"] == "ext" and not inn[k] and not reach[k] and n["file"] == ""]:
            del self.nodes[k]
        live = set(self.nodes)
        edges = [e for e in self.edges.values() if e["src"] in live and e["dst"] in live]
        out = defaultdict(list)
        inn = defaultdict(list)
        for e in edges:
            out[e["src"]].append(e)
            inn[e["dst"]].append(e)
        taken = {}
        ids = {k: short_id(k, taken) for k in sorted(self.nodes)}
        # tests: which functions a test reaches within 3 hops
        tests = []
        for tk in test_keys:
            if tk not in live:
                continue
            seen, q = {tk: 0}, deque([tk])
            while q:
                x = q.popleft()
                if seen[x] >= 3:
                    continue
                for e in out[x]:
                    y = e["dst"]
                    if y not in seen and (self.nodes[y]["kind"] != "test" or y in helper):
                        seen[y] = seen[x] + (0 if y in helper else 1)
                        q.append(y)
            for y, d in seen.items():
                if d and y not in helper:
                    tests.append((ids[tk], ids[y], d))
        # layers: longest path from entries (back edges dropped), externals in the last column
        vine = [k for k in self.nodes if reach[k] and self.nodes[k]["kind"] not in ("test",) and self.nodes[k]["sub"] != "acc"]
        loose = [k for k, n in self.nodes.items() if not reach[k] and n["kind"] in ("fn",) and n["sub"] != "acc"]
        layer = {}
        for group, roots in ((vine, [k for k in self.entry]), (loose, None)):
            gs = set(group)
            if roots is None:
                roots = [k for k in group if not any(e["src"] in gs for e in inn[k])] or group[:1]
            back = set()
            state = {}
            for r0 in sorted(roots):
                if r0 in state:
                    continue
                stack = [(r0, iter(sorted(e["dst"] for e in out[r0] if e["dst"] in gs)))]
                state[r0] = 1
                while stack:
                    x, it = stack[-1]
                    nxt = next(it, None)
                    if nxt is None:
                        state[x] = 2
                        stack.pop()
                        continue
                    if state.get(nxt) == 1:
                        back.add((x, nxt))
                    elif nxt not in state:
                        state[nxt] = 1
                        stack.append((nxt, iter(sorted(e["dst"] for e in out[nxt] if e["dst"] in gs))))
            # longest path via topological order
            indeg = defaultdict(int)
            for k in group:
                for e in out[k]:
                    if e["dst"] in gs and (k, e["dst"]) not in back:
                        indeg[e["dst"]] += 1
            q = deque(sorted(k for k in group if indeg[k] == 0))
            lay = {k: 0 for k in group}
            while q:
                x = q.popleft()
                for e in out[x]:
                    y = e["dst"]
                    if y in gs and (x, y) not in back:
                        lay[y] = max(lay[y], lay[x] + 1)
                        indeg[y] -= 1
                        if indeg[y] == 0:
                            q.append(y)
            mx = max([v for k, v in lay.items() if self.nodes[k]["kind"] != "ext"] or [0])
            for k in group:
                layer[k] = mx + 1 if self.nodes[k]["kind"] == "ext" else lay[k]
        pos = self.layout(vine, layer, out, inn, 0)
        y0 = max([p[1] for p in pos.values()] or [0]) + 3
        pos.update(self.layout(loose, layer, out, inn, y0))
        # facts for the one-line summary
        for k, n in self.nodes.items():
            n["summary"] = self.summarize(k, n, out)
        self.check()
        con.execute("delete from nodes")
        con.execute("delete from edges")
        con.execute("delete from containers")
        con.execute("delete from entries")
        con.execute("delete from tests")
        con.execute("delete from sites")
        con.execute("delete from facc")
        con.execute("delete from config")
        con.execute("delete from flines")
        con.execute("delete from imports")
        try:
            con.execute("delete from fts")
        except sqlite3.OperationalError:
            pass
        _rc = {}
        def rel(p):
            if not p:
                return ""
            r = _rc.get(p)
            if r is None:
                r = _rc[p] = relpath(p, self.root)
            return r
        _src = {}
        def read(path):
            if path not in _src:
                _src[path] = src_lines(path)
            return _src[path]
        recs = recur.analyze(self.nodes, edges, read)
        for r in recs.values():
            if "cycle" in r:
                r["cycle"] = [ids.get(x, x) for x in r["cycle"]]
        cids = {}
        owners = {n["owner"] for n in self.nodes.values()}
        used = self.used_types(owners, live)
        for fqn, t in self.types.items():
            if t["lib"] and fqn not in owners and fqn not in used and not (t.get("lang") and t["kind"] != "module"):
                continue
            cids[fqn] = short_id("c:" + fqn, taken)
        fcount = defaultdict(int)
        for k, n in self.nodes.items():
            if n["kind"] != "ext" or n["file"]:
                fcount[n["owner"]] += 1
        for fqn, cid in cids.items():
            t = self.types[fqn]
            parent = fqn.rpartition(".")[0] if "." in t["name"] else ""
            if t.get("flines"):
                con.execute("insert into flines values(?,?,?)", (cid, json.dumps(t["flines"]), json.dumps(t.get("fcols") or {})))
            con.execute("insert into containers values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (cid, ("test" if t["test"] else t["kind"]), t["name"], fqn, rel(t["file"]), t["line"], t["end"],
                         cids.get(parent, ""), json.dumps(t["annots"]), json.dumps(t["extends"]),
                         json.dumps(t["implements"]), json.dumps(
                             {n: (t.get("fraw", {}).get(n) or ty) + ("?" if n in t.get("fopt", ()) else "") for n, ty in t["fields"].items()}
                             if t.get("lang") else t["fields"]), t["pkg"], fcount[fqn]))
        for k, n in self.nodes.items():
            i = ids[k]
            x, y = pos.get(k, (-1, -1))
            ents = sorted(ids[e] for e in reach[k])
            fo = len({e["dst"] for e in out[k]})
            fi = len({e["src"] for e in inn[k]})
            con.execute("insert into nodes values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (i, k, n["name"], n["short"], n["kind"], n["sub"], n["sig"], n["ret"], json.dumps(n["params"]),
                         rel(n["file"]), n["line"], n["end"], cids.get(n["owner"], ""), n["pkg"], n["summary"], n["label"],
                         json.dumps(ents), layer.get(k, -1), x, y, fi, fo, n["hash"], n["loc"],
                         json.dumps({"tags": n["tags"], "throws": n["throws"], **({"iret": n["m"]["iret"]} if n.get("m") and n["m"].get("iret") else {}), **self.alt_bases(n), **({"rec": recs[k]} if k in recs else {}), **({"role": n["role"]} if n.get("role") else {}), **({"decl": [[rel(p), ln] for p, ln in dict.fromkeys(self.decl[k])][:4]} if k in self.decl else {}), "inherited": n.get("inherited", []),
                                     "reflect": self.reflective(n) and k not in self.refl})))
            try:
                con.execute("insert into fts values(?,?,?,?,?,?)",
                            (i, re.sub(r"([a-z])([A-Z])", r"\1 \2", n["name"]) + " " + n["name"], n["sig"], n["summary"],
                             rel(n["file"]), n["label"]))
            except sqlite3.OperationalError:
                pass
        self.check()
        for e in edges:
            con.execute("insert into edges(src,dst,kind,line,conf,cond,n,via,req,off,lines) values(?,?,?,?,?,?,?,?,?,?,?)",
                        (ids[e["src"]], ids[e["dst"]], e["kind"], e["line"], e["conf"], e["cond"], e["n"],
                         ids.get(e.get("via"), ""), ",".join(sorted(e.get("req", ()))), ",".join(sorted(e.get("off", ()))),
                         ",".join(str(x) for x in sorted(set(e.get("lines") or ([e["line"]] if e["line"] else []))))))
        con.executemany("insert into imports values(?,?,?)", [(rel(a), rel(b), ",".join(sorted(ns))) for (a, b), ns in self.file_imports().items()])
        con.executemany("insert into sites(file, line, name, tgt) values(?,?,?,?)",
                        [(rel(f), ln, nm, ids.get(tk, tk)) for f, ln, nm, tk in self.sites])
        typed = {(a, b, c) for a, b, c, _ in self.sites}
        con.executemany("insert into sites(file, line, name, tgt, argc) values(?,?,?,'?',?)",
                        [(rel(f), ln, nm, ac) for f, ln, nm, ac in self.unres if (f, ln, nm) not in typed])
        rcount = Counter(e for x in reach for e in reach[x])
        for k, (kind, label) in self.entry.items():
            if k in ids:
                con.execute("insert into entries values(?,?,?,?)",
                            (ids[k], kind, label, rcount.get(k, 0)))
        con.executemany("insert into tests values(?,?,?)", tests)
        con.executemany("insert into config values(?,?,?,?,?)", self.config_keys(cids))
        con.executemany("insert into facc values(?,?,?,?,?)",
                        sorted({(ids[k], cids[o], f, mode, ln) for k, o, f, mode, ln in self.facc if k in ids and o in cids}))
        stats = {"files": len({t["file"] for t in self.types.values() if not t["lib"]}),
                 "lib_files": len({t["file"] for t in self.types.values() if t["lib"]}),
                 "types": len(cids), "resolved": self.resolved, "unresolved": self.unresolved}
        con.execute("insert or replace into meta values('stats', ?)", (json.dumps(stats),))

    def config_keys(self, cids):
        """(key, default, class id, field, kind) for every Spring config key the code reads: @Value("${a.b:x}") fields,
        and @ConfigurationProperties(prefix) classes field by field (nested classes as a.b.c)."""
        kebab = lambda f: re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", f).lower()
        out = []
        for fqn, cid in cids.items():
            t = self.types[fqn]
            if t.get("lang"):
                continue
            for f, v in t["consts"].items():
                if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
                    key, _, dflt = v[2:-1].partition(":")
                    out.append((key, dflt, cid, f, "value"))
            cp = next((a[1] for a in t["annots"] if a[0] == "ConfigurationProperties"), None)
            if cp is None:
                continue
            prefix = cp.get("prefix") or cp.get("value") or ""
            if not isinstance(prefix, str):
                continue
            def walk(tt, pre, depth):
                for f, ft in tt["fields"].items():
                    key = (pre + "." if pre else "") + kebab(f)
                    nfq = self.resolve_type(ft, tt)
                    nt = self.types.get(nfq) if nfq else None
                    if nt and not nt.get("lang") and nt["kind"] == "class" and depth < 3 and nfq in cids and nt["fields"]:
                        walk(nt, key, depth + 1)
                    else:
                        out.append((key, "", cids.get(tt["fqn"], cid), f, "props"))
            walk(t, prefix, 0)
        return out

    def used_types(self, owners, live):
        """Project types this service uses without owning a kept function: the entities, DTOs, criteria and enums its
        functions take, return, read fields of or store, with their supertypes and field types. Kept in a shared module so
        `gw type`, `gw find` and `gw ls --fields` can show them."""
        seeds = set(o for _, o, _, _, _ in self.facc)
        for k in live:
            n = self.nodes[k]
            if n.get("m") is None or n["t"].get("lang"):
                continue
            ctx = n["t"]
            for ty in [n["ret"]] + [p[0] for p in n["params"]]:
                for part in [ty] + type_args(ty or ""):
                    fq = self.resolve_type(part, ctx) if part else None
                    if fq:
                        seeds.add(fq)
            if self.repo.get(n["owner"]):
                for s0 in ctx["extends"] + ctx["implements"]:
                    for part in type_args(s0):
                        fq = self.resolve_type(part, ctx)
                        if fq:
                            seeds.add(fq)
        for o in owners:  # field types of kept classes (an entity's @ManyToOne Dept dept)
            t = self.types.get(o)
            if t and not t.get("lang"):
                for ft in t["fields"].values():
                    for part in [ft] + type_args(ft):
                        fq = self.resolve_type(part, t)
                        if fq:
                            seeds.add(fq)
        used = set()
        q = deque(seeds)
        while q:
            fq = q.popleft()
            if fq in used or fq not in self.types or self.types[fq].get("lang"):
                continue
            used.add(fq)
            q.extend(self.supers(fq))
            t = self.types[fq]
            for ft in t["fields"].values():  # Dept.roles -> Role, LoginProperties.rateLimit -> RateLimit
                for part in [ft] + type_args(ft):
                    nf = self.resolve_type(part, t)
                    if nf and nf not in used:
                        q.append(nf)
        # types that mirror a used one: its mapper (BaseMapper<OrderDto, Order>) and its look-alikes (OrderDto, OrderVo)
        from .datatypes import stem
        stems = {}
        for fq in used:
            t = self.types[fq]
            if t["kind"] in ("class", "record") and t["fields"]:
                st = stem(t["name"])
                if len(st) >= 3:
                    stems.setdefault(st, set()).add(fq)
        simple = {self.types[fq]["name"].split(".")[-1] for fq in used}
        for fq, t in self.types.items():
            if fq in used or t.get("lang") or t["test"]:
                continue
            sups = t["extends"] + t["implements"]
            if t["kind"] == "interface" and re.search(r"(Mapper|Convert|Converter|Assembler)$", t["name"]) and \
                    any(base_type(a) in simple for sp in sups for a in type_args(sp)):
                used.add(fq)
            elif t["kind"] in ("class", "record") and t["fields"] and stem(t["name"]) in stems and "." not in t["name"]:
                used.add(fq)
        return used

    def layout(self, group, layer, out, inn, y0):
        cols = defaultdict(list)
        for k in group:
            cols[layer[k]].append(k)
        order = {}
        gs = set(group)
        for c in sorted(cols):
            cols[c].sort(key=lambda k: (self.nodes[k]["owner"], self.nodes[k]["line"]))
            for i, k in enumerate(cols[c]):
                order[k] = i
        for sweep in range(4):
            rng = sorted(cols) if sweep % 2 == 0 else sorted(cols, reverse=True)
            for c in rng:
                def bary(k):
                    nb = [order[e["src"]] for e in inn[k] if e["src"] in gs and layer[e["src"]] < c] if sweep % 2 == 0 else \
                         [order[e["dst"]] for e in out[k] if e["dst"] in gs and layer[e["dst"]] > c]
                    return sum(nb) / len(nb) if nb else order[k]
                cols[c].sort(key=bary)
                for i, k in enumerate(cols[c]):
                    order[k] = i
        return {k: (layer[k], y0 + order[k]) for k in group}

    @staticmethod
    def reflective(n):
        m = n["m"]
        return bool(m) and n["t"].get("lang") != "py" and any(c[0] in ("getMethod", "getDeclaredMethod", "invoke", "newInstance", "forName") for c in m["calls"])

    def summarize(self, k, n, out):
        if n["kind"] == "ext":
            if n["sub"] == "db":
                inh = " (inherited from " + ", ".join(n.get("inherited", [])) + ")" if n.get("inherited") else ""
                return f"database call, {spring.db_verb(n['short'].split('.')[-1] if n['m'] is None else n['m']['name'])}{inh}"
            return {"cache": "Redis cache operation", "http": "call to another service over HTTP", "queue": "message sent to a queue",
                    "llm": "call to a language model"}.get(n["sub"], "external")
        parts = []
        calls_out = sorted(out[k], key=lambda e: (e["line"] or 0, e["dst"]))  # the same words on every run
        if n["doc"]:
            parts.append(n["doc"].rstrip("."))
        if n["kind"] == "entry":
            parts.append("handles " + n["label"])
        db = [e for e in calls_out if e["kind"] == "db"]
        if db:
            verbs = defaultdict(list)
            for e in db:
                d = self.nodes[e["dst"]]
                if d.get("sub") == "cache":  # a Redis call rides on a db edge; say redis, not db
                    verbs[(spring.db_verb(d.get("short") or d["name"].split()[-1]), "redis")].append(d.get("short") or d["name"])
                else:
                    verbs[(spring.db_verb(d["name"].split(".")[-1]), "db")].append(d["name"])
            parts.append("; ".join(f"{v} {st} {', '.join(sorted(set(x))[:8])}" + (" …" if len(set(x)) > 8 else "") for (v, st), x in verbs.items()))
        for e in calls_out:
            if e["kind"] in ("http", "queue"):
                parts.append("calls " + self.nodes[e["dst"]]["label"])
        if not db and not n["doc"]:
            calls = [self.nodes[e["dst"]]["name"] for e in out[k] if e["kind"] in ("call", "async") and e["dst"] != k and self.nodes[e["dst"]]["kind"] != "ext"]
            if len(calls) == 1:
                parts.append("delegates to " + calls[0])
            elif calls:
                parts.append(f"calls {len(calls)} fns: " + ", ".join(sorted(set(calls))[:3]) + (" …" if len(calls) > 3 else ""))
        if self.reflective(n) and not k in self.refl:
            parts.append("calls code by reflection, so some callees are not in the graph")
        elif k in self.refl:
            parts.append("calls " + ", ".join(sorted({x[1] for x in self.refl[k]})) + " on its argument by reflection; callers' edges show the target")
        if n["throws"]:
            parts.append("throws " + ", ".join(n["throws"][:2]))
        if n["sub"] == "abstract":
            impls = sorted(self.nodes[e["dst"]]["name"] for e in out[k] if e["kind"] == "dispatch")
            parts.append("interface; impl " + (", ".join(impls[:2]) if impls else "none in service"))
        s = "; ".join(p for p in parts if p)
        return s[:400]
