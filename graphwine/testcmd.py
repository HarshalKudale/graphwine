"""The command that runs a given set of tests, worked out from the build files around them (Maven, Gradle, Nx, Jest,
Vitest, the repo's own package.json scripts), so an agent doesn't read pom.xml or package.json to find out."""
import json
import os
import re
import shlex


def _up(start, stop, names):
    d = os.path.abspath(start)
    stop = os.path.abspath(stop)
    while True:
        for n in names:
            if os.path.exists(os.path.join(d, n)):
                return d, n
        if d == stop or os.path.dirname(d) == d:
            return None, None
        d = os.path.dirname(d)


def _top_pom(d):
    top = d
    p = os.path.dirname(d)
    while os.path.exists(os.path.join(p, "pom.xml")) and p != os.path.dirname(p):
        top = p
        p = os.path.dirname(p)
    return top


def _rel(p):
    r = os.path.relpath(p).replace("\\", "/")
    return r


def _cd(d, cmd):
    r = _rel(d)
    return cmd if r == "." else f"cd {shlex.quote(r)} && {cmd}"


def java_cmds(tests, stop):
    """tests: [(abs file, class simple name, method)] -> [command]"""
    groups = {}
    for f, cls, meth in tests:
        d, kind = _up(os.path.dirname(f), stop, ("pom.xml", "build.gradle", "build.gradle.kts"))
        if not d:
            continue
        groups.setdefault((d, kind), {}).setdefault(cls, set()).add(meth)
    out = []
    for (d, kind), classes in sorted(groups.items()):
        sel = ",".join(c + ("#" + "+".join(sorted(m for m in ms if m)) if all(ms) and len(ms) <= 8 else "") for c, ms in sorted(classes.items()))
        if kind == "pom.xml":
            top = _top_pom(d)
            mvn = "./mvnw" if os.path.exists(os.path.join(top, "mvnw")) else "mvn"
            pl = "" if top == d else f" -pl {os.path.relpath(d, top).replace(os.sep, '/')} -am"
            on = ""
            poms = ""
            for x in {top, d}:
                try:
                    with open(os.path.join(x, "pom.xml"), encoding="utf-8", errors="replace") as fh:
                        poms += fh.read()
                except OSError:
                    pass
            if re.search(r"<skipTests>\s*true\s*</skipTests>", poms):   # tests off by default: turn them on for this run
                on += " -DskipTests=false"
            if re.search(r"<maven\.test\.skip>\s*true\s*</maven\.test\.skip>", poms):
                on += " -Dmaven.test.skip=false"
            out.append(_cd(top, f"{mvn} -q{pl} test{on} -Dtest='{sel}' -Dsurefire.failIfNoSpecifiedTests=false"))
        else:
            top = d
            p = os.path.dirname(d)
            while p != os.path.dirname(p) and (os.path.exists(os.path.join(p, "settings.gradle")) or os.path.exists(os.path.join(p, "settings.gradle.kts"))):
                top = p
                p = os.path.dirname(p)
            gw = "./gradlew" if os.path.exists(os.path.join(top, "gradlew")) else "gradle"
            task = "test" if top == d else ":" + os.path.relpath(d, top).replace(os.sep, ":") + ":test"
            filt = " ".join(f"--tests '{c}'" for c in sorted(classes))
            out.append(_cd(top, f"{gw} {task} {filt}"))
    return out


def _pkg(d):
    try:
        with open(os.path.join(d, "package.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def ts_cmds(files, stop):
    """files: [abs spec file] -> [command]"""
    out = []
    by_dir = {}
    for f in files:
        proj, _ = _up(os.path.dirname(f), stop, ("project.json",))
        cfg, cname = _up(os.path.dirname(f), stop, ("jest.config.ts", "jest.config.js", "jest.config.cjs", "jest.config.mjs", "jest.config.json",
                                                   "vitest.config.ts", "vitest.config.js", "vitest.config.mts", "vite.config.ts"))
        by_dir.setdefault((proj, cfg, cname), []).append(f)
    top, _ = _up(stop, "/", (".git",))
    top = top or stop
    for (proj, cfg, cname), fs in sorted(by_dir.items(), key=lambda x: str(x[0])):
        names = sorted({os.path.basename(f) for f in fs})
        pkg_top = _pkg(top)
        deps = {**pkg_top.get("dependencies", {}), **pkg_top.get("devDependencies", {})}
        jest_v = re.match(r"\D*(\d+)", deps.get("jest", "") or "")
        flag = "--testPathPatterns" if jest_v and int(jest_v.group(1)) >= 30 else "--testPathPattern"
        pat = "|".join(re.escape(n) for n in names) if len(names) > 1 else names[0]
        if proj:
            try:
                with open(os.path.join(proj, "project.json"), encoding="utf-8") as fh:
                    pname = json.load(fh).get("name") or os.path.basename(proj)
            except (OSError, ValueError):
                pname = os.path.basename(proj)
            script = next((k for k, v in pkg_top.get("scripts", {}).items() if re.search(rf"\bnx test {re.escape(pname)}\b", v)), None)
            if script:
                out.append(_cd(top, f"npm run {script} -- {flag}={shlex.quote(pat)}"))
            else:
                out.append(_cd(top, f"npx nx test {pname} {flag}={shlex.quote(pat)}"))
            continue
        if cname and cname.startswith(("vitest", "vite")):
            out.append(_cd(cfg, "npx vitest run " + " ".join(shlex.quote(os.path.relpath(f, cfg).replace(os.sep, "/")) for f in fs)))
        elif cfg:
            out.append(_cd(cfg, "npx jest " + " ".join(shlex.quote(os.path.relpath(f, cfg).replace(os.sep, "/")) for f in fs)))
        else:
            d, _ = _up(os.path.dirname(fs[0]), stop, ("package.json",))
            d = d or top
            scripts = _pkg(d).get("scripts", {})
            if "test" in scripts:
                out.append(_cd(d, "npm test -- " + " ".join(shlex.quote(os.path.relpath(f, d).replace(os.sep, "/")) for f in fs)))
    return out


def py_cmds(tests, stop):
    """tests: [(abs file, class name or '', function)] -> [command]: pytest, or Django's own runner."""
    groups = {}
    for f, cls, fn in tests:
        d, _ = _up(os.path.dirname(f), stop, ("manage.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "setup.py", "requirements.txt"))
        groups.setdefault(d or stop, {}).setdefault(f, set()).add((cls, fn))
    out = []
    for d, files in sorted(groups.items()):
        conf = ""
        for n in sorted(os.listdir(d)):
            if n in ("pytest.ini", "conftest.py"):
                conf += " pytest "
            elif n in ("pyproject.toml", "setup.cfg", "tox.ini") or re.match(r"requirements.*\.txt$", n):
                try:
                    with open(os.path.join(d, n), encoding="utf-8", errors="replace") as fh:
                        conf += fh.read()
                except OSError:
                    pass
        run = "python -m "
        for lock, pre in (("uv.lock", "uv run "), ("poetry.lock", "poetry run "), ("pdm.lock", "pdm run "), ("Pipfile.lock", "pipenv run ")):
            if _up(d, stop, (lock,))[0]:
                run = pre
        rel = lambda f: os.path.relpath(f, d).replace(os.sep, "/")
        if sum(len(ts) for ts in files.values()) > 12:  # a long list: whole files
            files = {f: set(range(9)) for f in files}
        if os.path.exists(os.path.join(d, "manage.py")) and "pytest" not in conf:
            sel = [rel(f)[:-3].replace("/", ".") + ("" if len(ts) > 8 else f".{c}.{t}" if c else "") for f, ts in sorted(files.items())
                   for c, t in (sorted(ts) if len(ts) <= 8 else [("", "")])]
            out.append(_cd(d, f"{run if run != 'python -m ' else ''}python manage.py test " + " ".join(shlex.quote(s) for s in dict.fromkeys(sel))))
        else:
            sel = [rel(f) + ("" if len(ts) > 8 else "::" + (c.replace(".", "::") + "::" if c else "") + t) for f, ts in sorted(files.items())
                   for c, t in (sorted(ts) if len(ts) <= 8 else [("", "")])]
            out.append(_cd(d, f"{run}pytest " + " ".join(shlex.quote(s) for s in dict.fromkeys(sel))))
    return out


def cs_cmds(tests, stop):
    """tests: [(abs file, class, method)] -> one `dotnet test` per test project."""
    by = {}
    for f, cls, fn in tests:
        d = os.path.dirname(f)
        while True:
            pj = [x for x in os.listdir(d) if x.endswith(".csproj")] if os.path.isdir(d) else []
            if pj or os.path.abspath(d) == os.path.abspath(stop) or os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)
        by.setdefault((d, pj[0] if pj else ""), []).append(f"{cls}.{fn}")
    out = []
    for (d, pj), names in sorted(by.items()):
        names = sorted(set(names))
        if len(names) > 12:
            names = sorted({n.rpartition(".")[0] + "." for n in names})
        rel = os.path.relpath(os.path.join(d, pj), stop)
        out.append(_cd(stop, f"dotnet test {shlex.quote(rel)} --filter " + shlex.quote("|".join("FullyQualifiedName~" + n for n in names))))
    return out


def php_cmds(tests, stop):
    """tests: [(abs file, method)] -> one command per composer project."""
    by = {}
    for f, fn in tests:
        by.setdefault(_up(os.path.dirname(f), stop, ("composer.json",))[0] or stop, []).append((f, fn))
    out = []
    for d, ts in sorted(by.items()):
        try:
            with open(os.path.join(d, "composer.json"), encoding="utf8", errors="replace") as fh:
                pest = "pestphp/pest" in fh.read()
        except OSError:
            pest = False
        cmd = "php artisan test" if os.path.exists(os.path.join(d, "artisan")) else "vendor/bin/pest" if pest else "vendor/bin/phpunit"
        fs, names = sorted({os.path.relpath(f, d) for f, _ in ts}), sorted({n for _, n in ts})
        flt = " --filter " + shlex.quote("(" + "|".join(re.escape(n).replace("\\ ", " ") for n in names) + ")") if len(names) <= 12 else ""
        out += [_cd(d, f"{cmd} {shlex.quote(f)}{flt}") for f in fs[:8]]
    return out


def rb_cmds(tests, stop):
    """tests: [(abs file, name, line)] -> rspec by file and line, Minitest by name."""
    by = {}
    for f, fn, ln in tests:
        by.setdefault(_up(os.path.dirname(f), stop, ("Gemfile", ".rspec", "Rakefile"))[0] or stop, []).append((f, fn, ln))
    out = []
    for d, ts in sorted(by.items()):
        spec = [t for t in ts if t[0].endswith("_spec.rb")]
        if spec:
            at = {}
            for f, _, ln in spec:
                at.setdefault(os.path.relpath(f, d), set()).add(ln)
            few = len(spec) <= 12
            pre = "bin/rspec" if os.path.exists(os.path.join(d, "bin", "rspec")) else "bundle exec rspec"
            out.append(_cd(d, pre + " " + " ".join(shlex.quote(f + ("".join(f":{x}" for x in sorted(ls)) if few else "")) for f, ls in sorted(at.items())[:40])))
        mini = [t for t in ts if not t[0].endswith("_spec.rb")]
        rails = os.path.exists(os.path.join(d, "bin", "rails"))
        for f in sorted({t[0] for t in mini})[:8]:
            names = sorted({re.sub(r"\s+", "_", n if n.startswith("test_") else "test_" + n) for g, n, _ in mini if g == f})
            flt = " -n " + shlex.quote("/^(" + "|".join(re.escape(n) for n in names) + ")$/") if len(names) <= 12 else ""
            out.append(_cd(d, ("bin/rails test " if rails else "bundle exec ruby -Itest -Ilib ") + shlex.quote(os.path.relpath(f, d)) + flt))
    return out


def rs_cmds(tests, stop):
    """tests: [(abs file, function)] -> one `cargo test` per crate, and per file under tests/."""
    by = {}
    for f, fn in tests:
        d = _up(os.path.dirname(f), stop, ("Cargo.toml",))[0] or stop
        rel = os.path.relpath(f, d).replace(os.sep, "/").split("/")
        by.setdefault((d, rel[1].replace(".rs", "") if rel[0] == "tests" and len(rel) > 1 else ""), set()).add(fn)
    return [_cd(d, "cargo test" + (f" --test {t}" if t else "") + (" -- " + " ".join(shlex.quote(n) for n in sorted(ns)) if len(ns) <= 12 else "")) for (d, t), ns in sorted(by.items())]


def go_cmds(tests, stop):
    """tests: [(abs file, type or '', function)] -> [command], one per package, with the build tags its files ask for."""
    groups = {}
    for f, cls, fn in tests:
        groups.setdefault(os.path.dirname(f), []).append((f, cls, fn))
    out = {}
    for d, ts in sorted(groups.items()):
        mod = _up(d, stop, ("go.mod",))[0] or d
        tags = set()
        for f in {f for f, _, _ in ts}:
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    m = re.search(r"^//go:build\s+(\w+)\s*$", fh.read(2000), re.M)
            except OSError:
                m = None
            if m and m.group(1) not in ("linux", "darwin", "windows", "unix", "cgo"):
                tags.add(m.group(1))
        names = sorted({fn for _, cls, fn in ts}) if all(not cls for _, cls, _ in ts) else []  # suite methods run through their suite's test
        rel = os.path.relpath(d, mod).replace(os.sep, "/")
        out.setdefault((mod, ",".join(sorted(tags))), []).append(("./" + rel if rel != "." else ".", names))
    cmds = []
    for (mod, tags), ps in out.items():
        names = sorted({n for _, ns in ps for n in ns}) if all(ns for _, ns in ps) else []
        run = " -run " + shlex.quote("^(" + "|".join(names) + ")$") if 0 < len(names) <= 12 else ""
        cmds.append(_cd(mod, "go test" + (f" -tags {tags}" if tags else "") + run + " " + " ".join(shlex.quote(p) for p, _ in ps)))
    return cmds


def commands(g, test_ids):
    """Run commands for these test nodes of graph g."""
    from .services import repo_top
    stop = repo_top(g.root)
    java, ts, py, go, cs, ph, rs, rb = [], [], [], [], [], [], [], []
    for t in test_ids:
        v = g.n.get(t)
        if not v or not v["file"]:
            continue
        f = os.path.normpath(os.path.join(g.root, v["file"]))
        if f.endswith((".java", ".kt")):
            cls, _, meth = v["name"].rpartition(".")
            java.append((f, cls.split(".")[-1], meth))
        elif f.endswith(".rb"):
            rb.append((f, v["short"], v["line"]))
        elif f.endswith(".rs"):
            rs.append((f, v["short"]))
        elif f.endswith(".php"):
            ph.append((f, v["short"]))
        elif f.endswith(".cs"):
            cls, _, meth = v["name"].rpartition(".")
            cs.append((f, cls.split(".")[-1], meth))
        elif f.endswith(".go"):
            c = g.c.get(v["owner"])
            go.append((f, "" if not c or c["kind"] in ("module", "test") and c["line"] == 1 else c["name"], v["short"]))
        elif f.endswith(".py"):
            c = g.c.get(v["owner"])
            py.append((f, c["name"] if c and c["line"] > 1 else "", v["short"]))  # the module's own container starts at line 1
        else:
            ts.append(f)
    return java_cmds(java, stop) + ts_cmds(sorted(set(ts)), stop) + py_cmds(py, stop) + go_cmds(go, stop) + cs_cmds(cs, stop) + php_cmds(ph, stop) + rs_cmds(rs, stop) + rb_cmds(rb, stop)
