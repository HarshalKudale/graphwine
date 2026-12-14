"""The built-in text search behind gw grep, gw uses and the callers cross-check: needs no outside tool.

Run: python tests/test_textsearch.py
"""
import os
import re
import shutil
import tempfile
import unittest

from graphwine import textsearch as ts


def put(root, rel, data):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return p


class TextSearch(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        ts._listing.clear()
        ts._text.clear()
        ts._text_bytes[0] = 0
        os.makedirs(os.path.join(self.root, ".git", "info"))
        put(self.root, ".git/info/exclude", "local-only/\n")
        put(self.root, ".gitignore", "build/\n*.log\n/generated\n!keep.log\nsub/**/tmp/\n")
        put(self.root, "src/A.java", "class A {\n  void run() { foo(); }\n  void foo() {}\n}\n")
        put(self.root, "src/Crlf.java", "class Crlf {\r\n  int url = 1;\r\n  void x() { foo(); }\r\n}\r\n")
        put(self.root, "src/Bom.java", "﻿class Bom { String s = \"用户名\"; }\n")
        put(self.root, "src/Bin.java", b"foo\0\0binary")
        put(self.root, "build/Gen.java", "foo();\n")
        put(self.root, "generated/G.java", "foo();\n")
        put(self.root, "deep/generated/G.java", "foo();\n")  # /generated is anchored: this one stays
        put(self.root, "node_modules/x/I.java", "foo();\n")
        put(self.root, "local-only/L.java", "foo();\n")
        put(self.root, "sub/a/tmp/T.java", "foo();\n")
        put(self.root, "app.log", "foo\n")
        put(self.root, "keep.log", "foo\n")
        put(self.root, ".env", "SECRET=foo\n")
        put(self.root, "web/app.min.js", "foo()\n")
        put(self.root, "web/types.d.ts", "declare function foo(): void\n")
        put(self.root, "web/app.ts", "export const fooBar = () => foo();\n")
        put(self.root, "conf/application.yml", "app:\n  timeout: 30\n")
        put(self.root, "sub/.gitignore", "*.txt\n")
        put(self.root, "sub/notes.txt", "foo\n")
        put(self.root, "notes.txt", "foo\n")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def rel(self, hits):
        return sorted((os.path.relpath(p, self.root).replace(os.sep, "/"), n) for p, n, _ in hits)

    def test_skips(self):
        got = {os.path.relpath(p, self.root).replace(os.sep, "/") for p in ts.files(self.root)}
        for gone in ("build/Gen.java", "generated/G.java", "node_modules/x/I.java", "local-only/L.java", "sub/a/tmp/T.java",
                     "app.log", ".env", "web/app.min.js", "web/types.d.ts", "sub/notes.txt"):
            self.assertNotIn(gone, got)
        for kept in ("src/A.java", "deep/generated/G.java", "keep.log", "notes.txt", "web/app.ts"):
            self.assertIn(kept, got)

    def test_lines_crlf_bom_binary(self):
        hits = ts.search([self.root], r"foo\(\)", ["*.java", "*.ts"])
        self.assertEqual(self.rel(hits), [("deep/generated/G.java", 1), ("src/A.java", 2), ("src/A.java", 3),
                                          ("src/Crlf.java", 3), ("web/app.ts", 1)])
        hits = ts.search([self.root], "x() { foo(); }$", ["*.java"], fixed=False)
        self.assertEqual(self.rel(hits), [])  # the pattern is a regex: ( ) group, not literal
        hits = ts.search([self.root], "foo(); }", ["*.java"], fixed=True)
        self.assertEqual(self.rel(hits), [("src/A.java", 2), ("src/Crlf.java", 3)])
        hits = ts.search([self.root], r"\}$", ["*.java"])  # $ at a CRLF line end
        self.assertIn(("src/Crlf.java", 4), self.rel(hits))
        hits = ts.search([self.root], "^class Bom", ["*.java"])  # BOM dropped
        self.assertEqual(self.rel(hits), [("src/Bom.java", 1)])
        self.assertEqual(self.rel(ts.search([self.root], "用户名", ["*.java"])), [("src/Bom.java", 1)])

    def test_flags(self):
        self.assertEqual(self.rel(ts.search([self.root], "URL", ["*.java"], icase=True)), [("src/Crlf.java", 2)])
        self.assertEqual(self.rel(ts.search([self.root], "URL", ["*.java"])), [])
        self.assertEqual(self.rel(ts.search([self.root], "foo", ["*.ts"], word=True)), [("web/app.ts", 1)])
        self.assertEqual(self.rel(ts.search([self.root], "fooBar", ["*.ts"], word=True)), [("web/app.ts", 1)])
        self.assertEqual(self.rel(ts.search([self.root], "Bar", ["*.ts"], word=True)), [])
        self.assertEqual(self.rel(ts.search([self.root], "timeout", ["*.yml"])), [("conf/application.yml", 2)])
        # a regex Python can't read is searched as plain text
        self.assertEqual(self.rel(ts.search([self.root], "foo(", ["*.java"])),
                         [("deep/generated/G.java", 1), ("src/A.java", 2), ("src/A.java", 3), ("src/Crlf.java", 3)])

    def test_needles_match_regex(self):
        """The substring shortcut must never drop a line the regex alone would find."""
        lines = ["a.getParameter (x)", "x::getParameter", "new  Foo<T>(", "getparameter(", "foo.bar", "foo-bar", "${x.y}",
                 "  url = 1", "curl", "TIMEOUT_KEY", "MY_TIMEOUT_KEY"]
        txt = "\n".join(lines) + "\n"
        for pat, kw in [(r"(\.|^|[^\w.])getParameter\s*\(|::getParameter\b", {}), (r"\bnew\s+Foo\s*[(<]", {}),
                        (r"\bfoo\.bar\b", {}), ("${x", {"fixed": True}), ("url", {"word": True}),
                        ("GETPARAMETER", {"icase": True}), (r"\bTIMEOUT_KEY\b", {}), ("a|b", {}), (r"^\s+url", {})]:
            rx = ts.compile_pattern(pat, **{k: v for k, v in kw.items()})
            want = [(i, ln) for i, ln in enumerate(lines, 1) if rx.search(ln)]
            got = ts._lines_in(txt, rx, ts.needles(rx), bool(rx.flags & re.IGNORECASE))
            self.assertEqual(got, want, pat)


if __name__ == "__main__":
    unittest.main()
