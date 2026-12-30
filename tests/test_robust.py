"""gw on awkward input: broken links, unreadable or enormous files, a damaged or moved index, bad arguments, uncommitted work.

Run: python tests/test_robust.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import HERE, run, write  # noqa: E402

A = """package a;
public class A {
    void top() { if (ready() && go()) { stay(); } }
    boolean ready() { return true; }
    boolean go() { return true; }
    void stay() { }
}
"""


def gw(cwd, *args):
    env = dict(os.environ, PYTHONPATH=HERE)
    return subprocess.run([sys.executable, "-m", "graphwine", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", env=env)


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                   cwd=cwd, check=True, capture_output=True)


class Robust(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "svc")
        write(self.root, "", {"src/a/A.java": A})

    def test_dangling_link_and_unreadable_file(self):
        os.symlink("/nowhere/B.java", os.path.join(self.root, "src", "a", "B.java"))
        write(self.root, "", {"src/a/C.java": "package a; class C {}"})
        os.chmod(os.path.join(self.root, "src", "a", "C.java"), 0)
        self.addCleanup(os.chmod, os.path.join(self.root, "src", "a", "C.java"), 0o644)
        run(self.root, "index", ".")
        self.assertIn("A.top", run(self.root, "loose", "--all"))
        if hasattr(os, "getuid") and os.getuid():  # Windows and root read it anyway
            self.assertIn("C.java", run(self.root, "stats"))

    def test_same_index_on_every_run(self):
        """Sets are ordered by a per-process seed; none of that may reach the index."""
        import sqlite3
        write(self.root, "", {"src/a/Shape.java": "package a; interface Shape { int area(); }",
                              **{f"src/a/S{i}.java": f"package a; class S{i} implements Shape {{ public int area() {{ return {i}; }} }}" for i in range(9)}})
        seen = set()
        for seed in "0123":
            env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=HERE)
            subprocess.run([sys.executable, "-m", "graphwine", "index", "."], cwd=self.root, capture_output=True, env=env, check=True)
            db = os.path.join(self.root, ".graphwine", "graph.db")
            con = sqlite3.connect(db)
            seen.add(repr(con.execute("select key, id, summary from nodes order by key").fetchall()))
            con.close()
            for f in os.listdir(os.path.dirname(db)):
                if f.startswith("graph.db"):
                    os.remove(os.path.join(os.path.dirname(db), f))
        self.assertEqual(len(seen), 1)

    def test_very_deep_expressions(self):
        chain = "x" + ".y()" * 3000
        write(self.root, "", {"src/a/D.java": "package a; class D { void d() { " + chain + "; } }",
                              "src/d.ts": "export function d(x: any) { return " + chain + " }\n",
                              "src/e.py": "def e(x):\n    return " + chain + "\n"})
        run(self.root, "index", ".")
        out = run(self.root, "stats")
        self.assertIn("4 files", out)
        self.assertNotIn("not indexed", out)

    def test_damaged_index_is_rebuilt(self):
        run(self.root, "index", ".")
        with open(os.path.join(self.root, ".graphwine", "graph.db"), "wb") as fh:
            fh.write(b"not a database" * 100)
        self.assertIn("A.top", run(self.root, "node", "A.stay"))

    def test_moved_repo_keeps_its_libraries(self):
        lib = os.path.join(self.tmp.name, "lib")
        write(lib, "", {"src/b/L.java": "package b; public class L { public static void help() { } }"})
        write(self.root, "", {"src/a/U.java": "package a; import b.L; class U { public static void main(String[] a) { L.help(); } }"})
        run(self.root, "index", ".", "--lib", "../lib")
        new = os.path.join(self.tmp.name, "elsewhere")
        os.makedirs(new)
        shutil.move(self.root, new)
        shutil.move(lib, new)
        self.assertIn("U.main", run(os.path.join(new, "svc"), "callers", "L.help"))

    def test_condition_is_not_conditional(self):
        run(self.root, "index", ".")
        out = run(self.root, "node", "A.top")
        self.assertNotRegex(out, r"A\.ready \w+ \(if\)")
        self.assertRegex(out, r"A\.go \w+ \(if\)")
        self.assertRegex(out, r"A\.stay \w+ \(if\)")

    def test_close_names_and_json_errors(self):
        run(self.root, "index", ".")
        r = gw(self.root, "callers", "raedy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("A.ready", r.stdout + r.stderr)
        r = gw(self.root, "--json", "callers", "raedy")
        self.assertIn("error", json.loads(r.stdout or r.stderr))

    def test_changed(self):
        write(self.root, "", {".gitignore": ".graphwine/\n"})
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "x")
        run(self.root, "index", ".")
        write(self.root, "", {"src/a/N.java": "package a; class N { void fresh() { } }"})
        self.assertIn("N.fresh", run(self.root, "changed"))  # a file git does not track yet
        r = gw(self.root, "changed", "no-such-ref")
        self.assertEqual(r.returncode, 2)
        json.loads(run(self.root, "--json", "changed"))
        link = self.root + "-link"
        try:
            os.symlink(self.root, link, target_is_directory=True)
        except OSError:  # Windows without the right to make links
            return
        self.addCleanup(os.remove, link)
        self.assertIn("N.fresh", run(link, "changed"))  # git answers with the real path


if __name__ == "__main__":
    unittest.main()
