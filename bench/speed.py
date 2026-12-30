"""Time and size of graphwine and Graphify on the same code.

usage: python speed.py --gw "CMD" [--graphify "CMD"] [--runs 3] [--names 8] [--tsv OUT] REPO...
Each repo is copied to a temporary folder per tool; the original is not touched and none of its code is run.

  index    first index of a clean copy (one run)
  again    a lookup when nothing changed (median)
  edit     a function is added to a file: from there to the first correct answer: graphwine updates by itself, Graphify needs `update .` (median)
  answer   characters printed by `callers NAME`, mean over the same functions for both tools
  disk     what the tool leaves in the repo;  memory  peak while indexing
Functions are drawn at random (fixed seed) from names that are unique in both graphs and have a caller in either.
"""
import argparse
import collections
import json
import os
import random
import re
import shlex
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SKIP = shutil.ignore_patterns(".git", ".graphwine", "graphify-out", "node_modules", ".claude", "CLAUDE.md", "AGENTS.md")


def run(cmd, cwd):
    t = time.perf_counter()
    with tempfile.TemporaryFile() as f:
        p = subprocess.Popen(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        _, status, ru = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        dt = time.perf_counter() - t
        f.seek(0)
        out = f.read().decode("utf8", "replace")
    return dt, out, ru.ru_maxrss // 1024, p.returncode


def size(d):
    return sum(os.path.getsize(os.path.join(a, x)) for a, _, fs in os.walk(d) for x in fs) / 1e6


def short(label):
    return re.split(r"\.|::", label.strip("().").split("(")[0])[-1]


def names(gwdir, gfdir, n):
    db = sqlite3.connect(os.path.join(gwdir, ".graphwine", "graph.db"))
    rows = db.execute("select id, name, file from nodes where file != '' and line > 0 and kind != 'test'").fetchall()
    called = {r[0] for r in db.execute("select distinct dst from edges where kind in ('call', 'async')")}
    count = collections.Counter(short(r[1]) for r in rows)
    mine = {short(r[1]): (r[0] in called, r[2]) for r in rows}
    if gfdir:
        g = json.load(open(os.path.join(gfdir, "graphify-out", "graph.json"), encoding="utf8"))
        label = {x["id"]: short(x.get("label", "")) for x in g["nodes"]}
        other = collections.Counter(label.values())
        theirs = {label.get(e["target"]) for e in g.get("links") or g["edges"] if e.get("relation") == "calls"}
    else:
        other, theirs = count, set()
    ok = sorted(k for k, (c, f) in mine.items() if re.fullmatch(r"[A-Za-z_]\w{3,}", k) and count[k] == 1 and other[k] == 1 and (c or k in theirs))
    random.Random(7).shuffle(ok)
    return [(k, mine[k][1]) for k in ok[:n]]


NEW = {".py": "def {n}():\n    return 1\n", ".rb": "def {n}\n  1\nend\n", ".go": "func {n}() int {{\n\treturn 1\n}}\n", ".rs": "fn {n}() -> i32 {{\n    1\n}}\n",
       ".kt": "fun {n}(): Int {{\n    return 1\n}}\n", ".ts": "export function {n}() {{\n  return 1\n}}\n",
       ".java": "    public int {n}() {{\n        return 1;\n    }}\n", ".php": "    public function {n}()\n    {{\n        return 1;\n    }}\n"}
NEW[".cs"], NEW[".js"] = NEW[".java"], NEW[".ts"]


def add_function(path, name):
    """A new function at the end of the file, inside its last class where the language needs one."""
    ext = os.path.splitext(path)[1]
    with open(path, encoding="utf8") as f:
        s = f.read()
    new = "\n" + NEW[ext].format(n=name)
    at = s.rstrip().rfind("}") if ext in (".java", ".cs", ".php") else len(s)
    with open(path, "w", encoding="utf8") as f:
        f.write(s[:at].rstrip() + "\n" + new + s[at:])


def has(d, t, name):
    if t == "graphwine":
        return bool(sqlite3.connect(os.path.join(d, ".graphwine", "graph.db")).execute("select 1 from nodes where name like ?", ("%" + name,)).fetchone())
    with open(os.path.join(d, "graphify-out", "graph.json"), encoding="utf8") as f:
        return name in f.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--gw", required=True)
    ap.add_argument("--graphify")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--names", type=int, default=8)
    ap.add_argument("--tsv")
    a = ap.parse_args()
    rows = []
    for repo in a.repos:
        name = os.path.basename(os.path.abspath(repo))
        with tempfile.TemporaryDirectory(prefix="gwbench") as tmp:
            tools = {"graphwine": (shlex.split(a.gw), ["index", "."], ".graphwine")}
            if a.graphify:
                tools["graphify"] = (shlex.split(a.graphify), ["update", "."], "graphify-out")
            res, dirs = {}, {}
            for t, (cmd, index, out) in tools.items():
                d = dirs[t] = os.path.join(tmp, t, name)
                shutil.copytree(repo, d, ignore=SKIP, symlinks=True)
                with open(os.path.join(d, ".ignore"), "a", encoding="utf8") as f:  # or Graphify's text search prints its own graph.json, megabytes on one line
                    f.write("\n.graphwine/\ngraphify-out/\n")
                sec, text, mem, rc = run(cmd + index, d)
                if rc or not os.path.isdir(os.path.join(d, out)):
                    sys.exit(f"{t} could not index {name}: {text[-400:]}")
                res[t] = {"index": sec, "memory": mem, "disk": size(os.path.join(d, out))}
            pick = names(dirs["graphwine"], dirs.get("graphify"), a.names)
            edit = [(k, f) for k, f in pick if os.path.splitext(f)[1] in NEW]
            if not edit:
                sys.exit(f"no function to look up in {name}")
            for t, (cmd, index, out) in tools.items():
                d, r = dirs[t], res[t]
                got = [run(cmd + ["callers", k], d) for k, _ in pick]
                r["again"] = statistics.median(x[0] for x in got)
                r["answer"] = statistics.mean(len(x[1]) for x in got)
                r["failed"] = sum(1 for x in got if x[3])
                edits = []
                for i in range(a.runs):
                    k, f = edit[i % len(edit)]
                    add_function(os.path.join(d, f), f"benchNew{i}")
                    sec = 0 if t == "graphwine" else run(cmd + index, d)[0]
                    edits.append(sec + run(cmd + ["callers", k], d)[0])
                    if not has(d, t, f"benchNew{i}"):
                        sys.exit(f"{t} did not notice the edit to {f} in {name}")
                r["edit"] = statistics.median(edits)
                rows.append((name, t, *(round(r[c], 2) for c in COLS)))
                print("\t".join(map(str, rows[-1])), flush=True)
    if a.tsv:
        with open(a.tsv, "w", encoding="utf8") as f:
            f.write("\t".join(("repo", "tool") + COLS) + "\n" + "".join("\t".join(map(str, r)) + "\n" for r in rows))


COLS = ("index", "again", "edit", "answer", "disk", "memory", "failed")
if __name__ == "__main__":
    main()
