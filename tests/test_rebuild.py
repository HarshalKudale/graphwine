"""When the graph is rebuilt, and when it is not."""
import os
import sqlite3
import sys
import tempfile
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
