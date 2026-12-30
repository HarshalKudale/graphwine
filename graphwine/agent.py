"""One-step setup for agents: `gw setup` indexes the backend services in a repo, keeps the index out of git,
writes the instruction block into CLAUDE.md (and AGENTS.md when the repo has one), adds the Claude Code hint
hooks and git hooks that rebuild the index after a pull or branch switch. `gw skill install` adds the
/graphwine skill that has Claude Code run all of this itself."""
import json
import os
import re
import shlex
import stat
import subprocess

from . import hook
from .paths import relpath

START, END = "<!-- graphwine:start -->", "<!-- graphwine:end -->"
GSTART, GEND = "# graphwine:start", "# graphwine:end"
GIT_HOOKS = ("post-checkout", "post-merge", "post-rewrite")
SKIP = {"node_modules", "dist", "build", "target", "out", "coverage", "bin", "vendor", "__pycache__", "venv", "virtualenv", "site-packages"}
BACKEND_PY = ("fastapi", "flask", "django", "djangorestframework", "starlette", "litestar", "sanic", "quart", "aiohttp", "tornado", "bottle",
              "django-ninja", "flask-restful", "celery", "dramatiq", "faststream", "mcp", "fastmcp")
TOOLS_PY = ("typer", "click")  # a command-line tool: indexed, unless a real service sits inside the same folder
PY_FILES = ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile", "manage.py")
BACKEND_JS = ("@nestjs/core", "express", "fastify", "koa", "@hapi/hapi", "hapi", "@trpc/server", "hono")


def instructions(dirs, top):
    rel = [relpath(d, top) for d in dirs]
    q = [shell_path(r) for r in rel]
    if rel == ["."]:
        where = "Run gw from the repo root."
    elif len(rel) == 1:
        where = f"Run gw from the repo root (the index is in `{rel[0]}`)."
    else:
        where = ("Indexed services: " + ", ".join(f"`{r}`" for r in q) + ". Run gw from the repo root: a function is looked up in "
                 "every service and answered from the ones that have it, lists come back per service; `-C DIR` asks one.")
    where += " File paths in its answers are relative to where you run it, ready to open."
    return f"""{START}
## Code index (graphwine)

This repo has a graphwine index. {where} It is a call graph to use alongside your normal tools, not instead of them: keep using grep/rg and reading files for text, strings, config and docs. Reach for gw when the question is about the graph: who calls this, what an endpoint or function reaches (db, cache, HTTP, queues), what a change affects, which entry points lead to a line. Answers include file:line; read the source before you edit. `?` marks an edge the graph guessed. The index refreshes itself on every gw call.

- `gw trace FN|"GET /route"` call tree + every db/redis/http/queue/event it reaches, on into the other services of this repo it calls over HTTP; add `--code` to get the source of the functions on the way in the same answer, with line numbers, instead of opening their files · `gw callers FN` up to the entry points, with their routes, schedules and where those are written (or a CLASS: who uses it; `--code` too) · `gw importers FILE|CLASS` · `gw impact FN` affected entry points, tests (with the command to run them) and calling services · `gw path A B`
- Before you edit: `gw sites FN` every declaration, override and call site with its code (signature changes) · `gw type CLASS` fields with lines and columns, table, mappers, look-alike DTOs, APIs that take or return it · `gw field CLASS.f` every read and write of a field through getters, setters, records and builders (adding or renaming a field) · `gw config [key]` settings and environment variables the code reads, what sets them, readers and endpoints · `gw tests FN` tests that reach it and the command to run them
- `gw entries` · `gw apis [text]` HTTP APIs with body types · `gw ext [text]` external systems · `gw touches db|redis|http|queue|NAME --writes|--reads` entry points reaching a table, cache or service
- `gw find NAME` functions, classes, routes by name (not file contents) · `gw node FN` signature, callers, calls · `gw ls CLASS|FILE` · `gw stack "PASTED TRACE"` · `gw changed [git range]` · `gw recursion`
- `grep -rn TEXT <dir> | gw at` maps your grep or rg hits to the functions and entry points they sit in
Marks: `↻` a call to itself, `(if)` conditional, `⇒` interface dispatch, `(via X)` call made through helper X, `EVENT x` an emitted event reaching its listener.
{END}
"""


def shell_path(p):
    """A path as one safe shell word: quoted when it holds anything but plain characters, and never read as an option."""
    if p.startswith("-"):
        p = "./" + p
    return shlex.quote(p)


def git_top(start):
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start, capture_output=True, text=True, encoding="utf-8", timeout=10)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except Exception:
        return None


def _has_sources(d):
    from .ts import is_source
    from .py import is_source as is_py
    from .golang import is_source as is_go
    for base, subdirs, files in os.walk(d):
        subdirs[:] = [s for s in subdirs if s not in SKIP and not s.startswith(".")]
        if any(f.endswith((".java", ".kt", ".cs", ".php", ".rs", ".rb", ".rake")) or is_source(f) or is_py(f) or is_go(f) for f in files):
            return True
    return False


BOOT_FILES = ("main.ts", "main.js", "server.ts", "server.js", "index.ts", "index.js", "app.ts", "app.js", "main.mts", "server.mjs")
BOOT_RE = re.compile(r"NestFactory\.create|\bexpress\(\)|\bFastify\(|\bfastify\(|new Koa\(|new Hono\(|\.listen\(")


def _is_workspace(base, files):
    if any(f in files for f in ("nx.json", "pnpm-workspace.yaml", "turbo.json", "lerna.json")):
        return True
    try:
        return bool(json.load(open(os.path.join(base, "package.json"), encoding="utf8")).get("workspaces"))
    except Exception:
        return False


def _js_apps(ws):
    """Folders inside a JS workspace whose entry file starts a server (NestFactory.create, express(), app.listen ...)."""
    apps = []
    for base, subdirs, files in os.walk(ws):
        subdirs[:] = sorted(x for x in subdirs if x not in SKIP and not x.startswith("."))
        if relpath(base, ws).count("/") >= 3:
            subdirs[:] = []
        for f in files:
            if f not in BOOT_FILES:
                continue
            try:
                txt = open(os.path.join(base, f), encoding="utf8", errors="replace").read(200000)
            except OSError:
                continue
            if not BOOT_RE.search(txt) or re.search(r"\b(bootstrapApplication|platformBrowserDynamic|createRoot|ReactDOM)\b", txt):
                continue
            d = base
            while d != ws and not any(os.path.exists(os.path.join(d, m)) for m in ("project.json", "package.json")):
                d = os.path.dirname(d)
            if d == ws:
                d = os.path.dirname(base) if os.path.basename(base) == "src" else base
            if d != ws and d not in apps:
                apps.append(d)
    return apps


def _py_backend(base, files, libs=BACKEND_PY):
    """Why this folder is a Python service: a manage.py, or a server, worker or CLI framework among its dependencies."""
    if "manage.py" in files:
        return "Django (manage.py)"
    names = [f for f in files if f in PY_FILES or re.match(r"requirements[\w.-]*\.txt$", f)]
    if "requirements" in os.listdir(base) and os.path.isdir(os.path.join(base, "requirements")):
        names += [os.path.join("requirements", f) for f in sorted(os.listdir(os.path.join(base, "requirements"))) if f.endswith(".txt")]
    for f in sorted(names):
        txt = _read(os.path.join(base, f)).lower()
        for d in libs:
            if re.search(r"(^|[\s\"'\[,])" + re.escape(d) + r"(\[[^\]]*\])?\s*([\"'=<>~!;,^@\]]|$)", txt, re.M):
                return f"{d} ({f})"
    return None


def _go_program(base):
    """A Go module that builds a program: a `package main` outside tests and examples."""
    for d, subdirs, files in os.walk(base):
        subdirs[:] = [s for s in subdirs if s not in SKIP | {"examples", "example", "testdata", "tools", "hack"} and not s.startswith((".", "_"))
                      and not os.path.exists(os.path.join(d, s, "go.mod"))]
        for f in files:
            if f.endswith(".go") and not f.endswith("_test.go") and re.search(r"^package main\b", _read(os.path.join(d, f)), re.M):
                return "Go program (go.mod)"
    return None


def _read(p):
    try:
        return open(p, encoding="utf8", errors="replace").read()
    except OSError:
        return ""


def _jvm_modules(root):
    """Modules of a Maven or Gradle multi-module build: {name: (dir, {names it depends on})}, recursively."""
    mods = {}

    def maven(d):
        pom = _read(os.path.join(d, "pom.xml"))
        if not pom:
            return
        for m in re.findall(r"<module>\s*([^<]+?)\s*</module>", pom):
            md = os.path.normpath(os.path.join(d, m))
            sub = _read(os.path.join(md, "pom.xml"))
            if not sub:
                continue
            own = re.sub(r"<parent>.*?</parent>|<dependencies>.*?</dependencies>|<build>.*?</build>|<dependencyManagement>.*?</dependencyManagement>", "", sub, flags=re.S)
            aid = re.search(r"<artifactId>\s*([^<]+?)\s*</artifactId>", own)
            deps = set()
            for block in re.findall(r"<dependencies>(.*?)</dependencies>", re.sub(r"<dependencyManagement>.*?</dependencyManagement>", "", sub, flags=re.S), flags=re.S):
                deps |= set(re.findall(r"<artifactId>\s*([^<]+?)\s*</artifactId>", block))
            mods[aid.group(1) if aid else os.path.basename(md)] = (md, deps)
            maven(md)

    maven(root)
    for sf in ("settings.gradle", "settings.gradle.kts"):
        txt = _read(os.path.join(root, sf))
        for inc in re.findall(r"include\s*\(?([^\n)]*)", txt):
            for name in re.findall(r"[\"']:?([\w.:-]+)[\"']", inc):
                md = os.path.join(root, *name.split(":"))
                b = _read(os.path.join(md, "build.gradle")) + _read(os.path.join(md, "build.gradle.kts"))
                deps = {x.split(":")[-1] for x in re.findall(r"project\(\s*(?:path\s*[:=]\s*)?[\"']:?([\w.:-]+)[\"']", b)}
                mods[name.split(":")[-1]] = (md, deps)
    return mods


def _spring_apps(root):
    """[(app dir, [library module dirs])] for each module with a @SpringBootApplication class."""
    mods = _jvm_modules(root)
    apps = []
    for name, (d, _) in mods.items():
        hit = False
        for base, subdirs, files in os.walk(os.path.join(d, "src", "main")):
            if any(f.endswith((".java", ".kt")) and "@SpringBootApplication" in _read(os.path.join(base, f)) for f in files):
                hit = True
                break
        if not hit:
            continue
        seen, todo = set(), list(mods[name][1])
        while todo:
            x = todo.pop()
            if x in mods and x not in seen and x != name:
                seen.add(x)
                todo += list(mods[x][1])
        apps.append((d, sorted(mods[x][0] for x in seen)))
    return apps


def _dotnet_app(base, files, whole):
    """A solution with a web, worker or function project in it, or such a project on its own."""
    for b, subdirs, fs in os.walk(base):
        subdirs[:] = [s for s in subdirs if s not in SKIP and s != "obj" and not s.startswith(".")] if whole else []
        for f in fs:
            if f.endswith(".csproj") and re.search(r"Sdk\.(Web|Worker)|Microsoft\.(AspNetCore\.App|NET\.Sdk\.Functions|Azure\.Functions)", _read(os.path.join(b, f))):
                return f"ASP.NET ({next((x for x in files if x.endswith(('.sln', '.slnx'))), f)})"
    return None


def libs_for(d, top):
    """Library modules a given service folder depends on, when it is a module of a multi-module JVM build."""
    for base in {top, os.path.dirname(d)}:
        for a, libs in _spring_apps(base):
            if os.path.abspath(a) == os.path.abspath(d):
                return libs
    return []


def detect_services(top):
    """Backend services under top: Spring Boot builds, and package.json files that depend on a server framework."""
    found, tools = [], []
    for base, subdirs, files in os.walk(top):
        subdirs[:] = [s for s in subdirs if s not in SKIP and not s.startswith(".")]
        rel_depth = relpath(base, top).count("/")
        if rel_depth > 4:
            subdirs[:] = []
        why = None
        for b in ("pom.xml", "build.gradle", "build.gradle.kts"):
            if b in files:
                try:
                    txt = open(os.path.join(base, b), encoding="utf8", errors="replace").read()
                except OSError:
                    txt = ""
                if "spring-boot" in txt or "springframework" in txt:
                    why = f"Spring ({b})"
        if why and ("<modules>" in _read(os.path.join(base, "pom.xml")) or any(f.startswith("settings.gradle") for f in files)):
            apps = _spring_apps(base)
            if apps:  # multi-module build: one index per Spring Boot app, its shared modules as libraries
                for a, libs in apps:
                    if not any(a == f[0] or a.startswith(f[0] + os.sep) for f in found):
                        found.append((a, "Spring Boot app module", libs))
                subdirs[:] = []
                continue
        if "package.json" in files and not why:
            try:
                pj = json.load(open(os.path.join(base, "package.json"), encoding="utf8"))
            except Exception:
                pj = {}
            deps = {**(pj.get("dependencies") or {}), **(pj.get("devDependencies") or {})}
            hit = [d for d in BACKEND_JS if d in deps]
            if hit:
                why = f"{hit[0]} (package.json)"
        sln = [f for f in files if f.endswith((".sln", ".slnx"))]
        if not why and (sln or any(f.endswith(".csproj") for f in files)):
            why = _dotnet_app(base, files, bool(sln))
        if not why and "composer.json" in files:
            x = re.search(r'"(laravel/framework|laravel/lumen-framework|symfony/framework-bundle|symfony/runtime|slim/slim|laminas/laminas-mvc|cakephp/cakephp|api-platform/\w+)"',
                          _read(os.path.join(base, "composer.json")))
            why = f"{x.group(1)} (composer.json)" if x else None
        if not why and "Gemfile" in files:
            g = re.search(r"^\s*gem\s+[\"'](rails|sinatra|grape|hanami|roda|padrino)[\"']", _read(os.path.join(base, "Gemfile")), re.M)
            if g or os.path.exists(os.path.join(base, "config", "application.rb")):
                why = f"{g.group(1) if g else 'rails'} (Gemfile)"
        if not why and "Cargo.toml" in files:
            x = _read(os.path.join(base, "Cargo.toml"))
            if "[workspace]" in x or os.path.exists(os.path.join(base, "src", "main.rs")) or os.path.isdir(os.path.join(base, "src", "bin")):
                why = "Rust program (Cargo.toml)"
        if not why and "go.mod" in files:
            why = _go_program(base)
        if not why:
            why = _py_backend(base, files)
            tool = None if why else _py_backend(base, files, TOOLS_PY)
            if tool:
                tools.append((base, tool, []))
        if why and "package.json" in files and _is_workspace(base, files):
            apps = _js_apps(base)
            if apps:  # a workspace root (Nx, pnpm, Turbo, npm workspaces): index the server apps, not the frontends
                for a in apps:
                    if not any(a.startswith(f[0] + os.sep) or a == f[0] for f in found):
                        found.append((a, why.replace("package.json", "server bootstrap in a workspace"), []))
                subdirs[:] = []
                continue
        if why and _has_sources(base):
            # a parent that is itself a service already covers this folder
            if not any(base.startswith(f[0] + os.sep) for f in found):
                found.append((base, why, []))
    for t in tools:
        if not any((f[0] + os.sep).startswith(t[0] + os.sep) or (t[0] + os.sep).startswith(f[0] + os.sep) for f in found):
            found.append(t)
    if not found and _has_sources(top):
        found.append((top, "source files at the root", []))
    return found


def write_block(path, block):
    old = open(path, encoding="utf8").read() if os.path.exists(path) else ""
    if START in old and END in old:
        new = re.sub(re.escape(START) + r".*?" + re.escape(END) + r"\n?", lambda m: block, old, flags=re.S)
    else:
        new = old + ("\n" if old and not old.endswith("\n") else "") + ("\n" if old else "") + block
    if new != old:
        with open(path, "w", encoding="utf8") as fh:
            fh.write(new)
        return "updated" if old else "created"
    return "unchanged"


def hooks_dir(top):
    r = subprocess.run(["git", "rev-parse", "--git-path", "hooks"], cwd=top, capture_output=True, text=True, encoding="utf-8")
    p = r.stdout.strip()
    return os.path.join(top, p) if p and not os.path.isabs(p) else p


def git_hook_block(dirs, top):
    rel = " ".join(shell_path(relpath(d, top)) for d in dirs)
    return (f"{GSTART} (rebuild the graphwine index in the background after a pull, merge, rebase or branch switch)\n"
            f'if command -v gw >/dev/null 2>&1; then\n'
            f'  ( cd "$(git rev-parse --show-toplevel)" && for d in {rel}; do gw index "$d" >/dev/null 2>&1; done ) </dev/null >/dev/null 2>&1 &\n'
            f"fi\n{GEND}\n")


def tracked_hooks(top, hd):
    """The hooks folder when it is part of the repo (core.hooksPath set to a committed folder such as .githooks):
    editing it would change hooks the whole team runs."""
    rel = relpath(os.path.realpath(hd), os.path.realpath(top))
    if rel.startswith("..") or rel == ".git" or rel.startswith(".git/"):
        return None
    r = subprocess.run(["git", "ls-files", "--", rel], cwd=top, capture_output=True, text=True, encoding="utf-8")
    return rel if r.stdout.strip() else None


def keep_local(top, rel):
    """Keep a file we create out of git without touching the shared .gitignore: add it to .git/info/exclude."""
    r = subprocess.run(["git", "check-ignore", "-q", "--", rel], cwd=top, capture_output=True)
    if r.returncode == 0:
        return
    r = subprocess.run(["git", "rev-parse", "--git-path", "info/exclude"], cwd=top, capture_output=True, text=True, encoding="utf-8")
    p = r.stdout.strip()
    if r.returncode != 0 or not p:
        return
    p = p if os.path.isabs(p) else os.path.join(top, p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    old = open(p, encoding="utf8").read() if os.path.exists(p) else ""
    line = "/" + rel.replace(os.sep, "/")
    if line not in old.splitlines():
        with open(p, "a", encoding="utf8") as fh:
            fh.write(("" if not old or old.endswith("\n") else "\n") + line + "\n")


def drop_local(top, rel):
    """Undo keep_local: take our line out of .git/info/exclude."""
    r = subprocess.run(["git", "rev-parse", "--git-path", "info/exclude"], cwd=top, capture_output=True, text=True, encoding="utf-8")
    p = r.stdout.strip()
    if r.returncode != 0 or not p:
        return
    p = p if os.path.isabs(p) else os.path.join(top, p)
    if not os.path.exists(p):
        return
    line = "/" + rel.replace(os.sep, "/")
    old = open(p, encoding="utf8").read()
    lines = old.splitlines()
    if line in lines:
        with open(p, "w", encoding="utf8") as fh:
            fh.write("".join(x + "\n" for x in lines if x != line))


def install_git_hooks(dirs, top, remove=False):
    hd = hooks_dir(top)
    if not hd:
        return []
    if tracked_hooks(top, hd):
        return None
    os.makedirs(hd, exist_ok=True)
    block = git_hook_block(dirs, top)
    done = []
    for name in GIT_HOOKS:
        p = os.path.join(hd, name)
        old = open(p, encoding="utf8").read() if os.path.exists(p) else ""
        body = re.sub(re.escape(GSTART) + r".*?" + re.escape(GEND) + r"\n?", "", old, flags=re.S)
        if remove:
            new = body
        elif body.startswith("#!"):  # ours goes right after the shebang, so an early `exit` can't skip it
            first, _, rest = body.partition("\n")
            new = first + "\n" + block + rest
        else:
            new = "#!/bin/sh\n" + block + body
        if remove and body.strip() in ("", "#!/bin/sh"):
            if os.path.exists(p):
                os.remove(p)
            done.append(name)
            continue
        if new != old:
            with open(p, "w", encoding="utf8") as fh:
                fh.write(new)
            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            done.append(name)
    return done


def setup(dirs, args):
    from . import build
    top = git_top(dirs[0] if dirs else os.getcwd()) or os.path.abspath(dirs[0] if dirs else os.getcwd())
    if dirs:
        svcs = [(os.path.abspath(d), "given", libs_for(os.path.abspath(d), top)) for d in dirs]
    else:
        svcs = detect_services(top)
    out = []
    if not svcs:
        return "no Java, TypeScript/JavaScript or Python sources found here; nothing to index"
    out.append("services:" + "".join(
        f"\n  {relpath(d, top)}  ({why})" + (f"\n    with shared modules: {', '.join(relpath(l, top) for l in libs)}" if libs else "")
        for d, why, libs in svcs))
    dirs = [d for d, _, _ in svcs]
    plan = [f"index {len(dirs)} service{'s' if len(dirs) > 1 else ''} (the index git-ignores itself)"]
    if not args.no_claude_md:
        plan.append("write the gw instruction block into CLAUDE.md" + (" and AGENTS.md" if os.path.exists(os.path.join(top, "AGENTS.md")) else ""))
    if not args.no_hook:
        plan.append("add the Claude Code hint hooks to .claude/settings.local.json (your own file, kept out of git)")
    if not args.no_git_hooks and git_top(top):
        hd = hooks_dir(top)
        th = tracked_hooks(top, hd) if hd else None
        plan.append(f"skip git hooks: this repo's hooks live in {th}, which is committed and shared" if th else
                    "add post-checkout, post-merge and post-rewrite git hooks that rebuild the index in the background")
    if args.dry_run:
        return "\n".join(out + ["plan (dry run, nothing changed):"] + [f"  - {p}" for p in plan])
    import time
    for d, _, libs in svcs:
        t = time.time()
        con, n = build.ensure(d, libs=libs or None, force=args.force)
        out.append(f"indexed {relpath(d, top)}: {n} files in {int((time.time() - t) * 1000)} ms")
    if not args.no_claude_md:
        block = instructions(dirs, top)
        out.append(f"CLAUDE.md {write_block(os.path.join(top, 'CLAUDE.md'), block)}")
        if os.path.exists(os.path.join(top, "AGENTS.md")):
            out.append(f"AGENTS.md {write_block(os.path.join(top, 'AGENTS.md'), block)}")
    for scope in ("user", "project"):  # an older /graphwine skill: bring its text up to date with this version
        sp = skill_path(scope, base=top)
        if os.path.exists(sp) and open(sp, encoding="utf8").read() != SKILL:
            with open(sp, "w", encoding="utf8") as fh:
                fh.write(SKILL)
            out.append(f"updated the /graphwine skill at {sp}")
    if not args.no_hook:
        out.append(hook.run("install", "project", base=top))
        if git_top(top):
            keep_local(top, os.path.join(".claude", "settings.local.json"))
    if not args.no_git_hooks and git_top(top):
        done = install_git_hooks(dirs, top)
        if done is None:
            out.append(f"git hooks: skipped, this repo's hooks live in {tracked_hooks(top, hooks_dir(top))}, which is committed and shared. "
                       "The index still refreshes itself on every gw call.")
        else:
            out.append("git hooks: " + (", ".join(done) + " installed" if done else "already in place"))
    out.append("done. Try: gw apis")
    return "\n".join(out)


def unsetup(top):
    top = git_top(top) or os.path.abspath(top)
    out = []
    for f in ("CLAUDE.md", "AGENTS.md"):
        p = os.path.join(top, f)
        if os.path.exists(p):
            old = open(p, encoding="utf8").read()
            new = re.sub(r"\n?" + re.escape(START) + r".*?" + re.escape(END) + r"\n?", "\n", old, flags=re.S)
            if new != old:
                if new.strip():
                    with open(p, "w", encoding="utf8") as fh:
                        fh.write(new.strip("\n") + "\n")
                    out.append(f"removed the block from {f}")
                else:
                    os.remove(p)
                    out.append(f"deleted {f} (it held only the graphwine block)")
    out.append(hook.run("remove", "project", base=top))
    sp = hook.settings_path("project", base=top)
    try:
        if json.load(open(sp, encoding="utf8")) == {}:  # we left it empty: tidy up what setup created
            os.remove(sp)
            os.rmdir(os.path.dirname(sp))
    except (OSError, ValueError):
        pass
    if git_top(top):
        drop_local(top, os.path.join(".claude", "settings.local.json"))
        done = install_git_hooks([], top, remove=True)
        out.append("git hooks removed: " + (", ".join(done or []) or "none"))
    out.append("indexes (.graphwine folders) left in place; delete them by hand if you want")
    return "\n".join(out)


SKILL = """---
name: graphwine
description: Set up graphwine, a code index that answers where code is, who calls it and what it touches in a few lines, for this repo. Use when the user runs /graphwine or asks to set up, refresh or remove graphwine or gw.
---

# Set up graphwine in this repo

graphwine (`gw`) indexes the backend services in a repo (Java and Spring Boot, TypeScript and JavaScript with NestJS, Express, Fastify and the like, Python with FastAPI, Flask, Django, Celery and the like) so you can answer call-graph questions (who calls this, what an endpoint reaches, what a change affects) in a few lines. It works next to grep, not instead of it.

1. Check that `gw` is installed: run `gw --help`. If it is missing, try `python3 -m graphwine --help` (`python -m graphwine --help` on Windows).
   If that works, graphwine is installed but pip's scripts folder is not on PATH: tell the user to add it (README, "If gw is not found") and stop, because the hooks setup adds need `gw` on PATH.
   If neither works, stop and tell the user to install it once per machine:
   `python3 -m pip install --user "git+https://github.com/HarshalKudale/graphwine"` (`python` instead of `python3` on Windows)
   Don't install it yourself unless they ask.
2. From the repo root, run `gw setup --dry-run`. It lists the backend services it found and what it will change.
   Check the list against the repo: each entry should be a backend service (its own server or Spring Boot app), not a frontend app or the whole repo when the repo holds several apps. If one is missing or wrong, pass the service folders yourself: `gw setup --dry-run path/one path/two`.
   If the repo has no Java, TypeScript/JavaScript or Python code, tell the user graphwine can't help here yet and stop.
3. Run `gw setup` (with the same folders, if you passed any). It:
   - indexes each service; the index lives in `<service>/.graphwine/` and git-ignores itself,
   - writes a gw instruction block into CLAUDE.md (and AGENTS.md if the repo has one), between graphwine markers,
   - adds the Claude Code hint hooks to `.claude/settings.local.json` (the user's own file, kept out of git),
   - adds post-checkout, post-merge and post-rewrite git hooks that rebuild the index in the background.
4. Check it works: run `gw stats` and `gw apis` (or `gw entries`) from the repo root (with several services each answers under its own name), and show the user the stats line and one or two entry points.
5. Tell the user in a few lines what changed. CLAUDE.md is a shared file: committing the block is their call (on a team or work repo they may want to keep it uncommitted). The index and `.claude/settings.local.json` stay out of git.

To remove everything except the index folders: `gw setup --remove`. To rebuild an index from scratch: `gw index <service> --force`.
After setup, follow the instruction block in CLAUDE.md for code questions in this repo.
"""


def skill_path(scope, base=None):
    root = os.path.expanduser("~") if scope == "user" else (base or git_top(os.getcwd()) or os.getcwd())
    return os.path.join(root, ".claude", "skills", "graphwine", "SKILL.md")


def skill(action, scope):
    p = skill_path(scope)
    if action == "show":
        return SKILL
    if action == "remove":
        if os.path.exists(p):
            os.remove(p)
            try:
                os.rmdir(os.path.dirname(p))
            except OSError:
                pass
            return f"removed {p}"
        return "no graphwine skill installed there"
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf8") as fh:
        fh.write(SKILL)
    return f"installed the /graphwine skill at {p}"
