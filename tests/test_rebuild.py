"""When the graph is rebuilt, and when it is not."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from graphwine import build  # noqa: E402
from test_agent_paths import run, write  # noqa: E402


class RebuildTest(unittest.TestCase):
    def built(self, root):
        con = sqlite3.connect(os.path.join(root, ".graphwine", "graph.db"))
        try:
            return con.execute("select v from meta where k='built_at'").fetchone()[0]
        finally:
            con.close()

    def test_touch_keeps_the_graph_and_an_edit_rebuilds_it(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {"a.go": "package main\n\nfunc main() { f() }\n\nfunc f() {}\n", "go.mod": "module x\n"})
            run(root, "index", ".")
            p, t = os.path.join(root, "a.go"), self.built(root)
            os.utime(p, (1, 1))
            self.assertIn("main", run(root, "callers", "f"))
            self.assertEqual(t, self.built(root))
            write(root, "", {"a.go": "package main\n\nfunc main() { f(); g() }\n\nfunc f() {}\n\nfunc g() { f() }\n"})
            self.assertIn(".g ", run(root, "callers", "f") + " ")
            self.assertNotEqual(t, self.built(root))

    def test_only_one_build_runs_and_a_stale_background_one_gives_way(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {"a.go": "package main\n\nfunc main() { f() }\n\nfunc f() {}\n", "go.mod": "module x\n"})
            run(root, "index", ".")
            other = build.BuildLock(root, True)   # a background refresh that looked at the files long ago
            other.start = 1000.0
            self.assertFalse(other.take(0))
            other.begin()
            other.check()
            write(root, "", {"a.go": "package main\n\nfunc main() { f() }\n\nfunc f() {}\n\nfunc g() { f() }\n"})
            p = subprocess.Popen([sys.executable, "-m", "graphwine", "-C", root, "callers", "f"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                end = time.time() + 30
                while time.time() < end:
                    try:
                        other.check()
                    except build.Superseded:
                        break
                    time.sleep(0.02)
                else:
                    self.fail("the stale build was not told to stop")
                self.assertIsNone(p.poll())   # still waiting for the lock
            finally:
                other.drop()
                out = p.communicate(timeout=60)[0].decode()
            self.assertIn(".g ", out + " ")

    def test_a_question_joins_a_background_build_that_is_up_to_date(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {"a.go": "package main\n\nfunc main() {}\n", "go.mod": "module x\n"})
            run(root, "index", ".")
            other = build.BuildLock(root, True)
            other.start = time.time() + 5   # it looks at the files after the edit below
            other.take(0)
            other.begin()
            write(root, "", {"a.go": "package main\n\nfunc main() { f() }\n\nfunc f() {}\n"})
            p = subprocess.Popen([sys.executable, "-m", "graphwine", "-C", root, "callers", "f"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            time.sleep(1)
            self.assertIsNone(p.poll())
            other.check()   # not told to stop
            other.drop()
            self.assertIn("main", p.communicate(timeout=60)[0].decode())

    def test_the_edit_hook_refreshes_by_itself(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {"a.go": "package main\n\nfunc main() {}\n", "go.mod": "module x\n"})
            run(root, "index", ".")
            t = self.built(root)
            write(root, "", {"a.go": "package main\n\nfunc main() { f() }\n\nfunc f() {}\n"})
            write(root, "", {"graphwine/__init__.py": "raise SystemExit(3)\n"})   # a project folder with our name is not us
            data = json.dumps({"cwd": root, "tool_name": "Edit", "tool_input": {"file_path": os.path.join(root, "a.go")}})
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            r = subprocess.run([sys.executable, "-m", "graphwine", "hook-run", "edit"], input=data.encode(), capture_output=True, cwd=here)
            self.assertEqual((0, b"", b""), (r.returncode, r.stdout, r.stderr))
            end = time.time() + 30
            while self.built(root) == t and time.time() < end:
                time.sleep(0.1)
            self.assertNotEqual(t, self.built(root))
            build.BuildLock(root, False).take(0)   # let it finish before the folder goes

    def test_several_cores_give_the_same_files(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", {f"m{i}.py": f"def f{i}():\n    return {i}\n" for i in range(12)})
            ps = [os.path.join(root, f"m{i}.py") for i in range(12)]
            self.assertEqual(sorted(build._parse_all(ps, 0)), sorted(build._parse_all(ps, 10_000_000)))

    def test_a_missing_grammar_costs_its_own_files_only(self):
        from graphwine import golang
        keep = golang._PARSER
        golang._PARSER = type(keep)("tree_sitter_not_there")
        try:
            with tempfile.TemporaryDirectory() as root:
                write(root, "", {"a.go": "package main\n"})
                _, data, why = build._parse(os.path.join(root, "a.go"))
                self.assertIn("no usable grammar for .go files", why)
                self.assertTrue(data)
        finally:
            golang._PARSER = keep


if __name__ == "__main__":
    unittest.main()
