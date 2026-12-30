"""Line numbers and recursion checks on files with Windows line endings and odd separators.

Run: python tests/test_lines.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

from graphwine import build

PKG = os.path.join("src", "main", "java", "com", "x")


def write(root, name, text, eol="\n"):
    p = os.path.join(root, PKG, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(text.replace("\n", eol))
    return p


def gw(root, *args):
    r = subprocess.run([sys.executable, "-m", "graphwine", "-C", root, *args], capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


TREE = """package com.x;
import java.util.*;
public class Tree implements Node {
    List<Node> kids = new ArrayList<>();
""" + "".join(f"    int f{i}() {{ return {i}; }}\n" for i in range(20)) + """    public int depth() {
        int d = 0;
        for (Node k : kids) d = Math.max(d, k.depth());
        return d + 1;
    }
    int count(int n) {
        if (n <= 0) return 0;
        return count(n - 1) + 1;
    }
}
"""
NODE = "package com.x;\npublic interface Node {\n    int depth();\n}\n"


class Lines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        open(os.path.join(self.root, "pom.xml"), "w").write("<project/>")

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, eol, extra=""):
        write(self.root, "Node.java", NODE, eol)
        write(self.root, "Tree.java", TREE.replace("    int f3()", extra + "    int f3()"), eol)
        code, out = gw(self.root, "index", self.root)
        self.assertEqual(code, 0, out)
        code, out = gw(self.root, "recursion")
        self.assertEqual(code, 0, out)
        self.assertIn("Tree.count", out)
        self.assertIn("counts n down to 0", out)
        self.assertIn("cycle Tree.depth", out)          # recursion through the interface
        code, out = gw(self.root, "src", "count")
        self.assertEqual(code, 0, out)
        self.assertIn("int count(int n) {", out.splitlines()[1])

    def test_lf(self):
        self.check("\n")

    def test_crlf(self):
        self.check("\r\n")

    def test_odd_separators(self):
        # form feed, vertical tab, file separator, U+2028 and a lone \r inside comments
        self.check("\r\n", "    // a\x0cb\x0bc\x1cd e\r    // f\n")

    def test_src_lines_matches_parser(self):
        p = write(self.root, "T.java", "a\r\nb\rc\x0cd\n e\n")
        self.assertEqual(build.src_lines(p), ["a", "b\rc\x0cd", " e", ""])
        self.assertEqual(build.src_lines(os.path.join(self.root, "missing.java")), [])


if __name__ == "__main__":
    unittest.main()
