"""gw find searches the graph's own names (functions, classes, routes, externals), never file contents;
gw at places grep output in the graph; there is no gw grep or gw uses; callers come from the graph only.

Run: python tests/test_find.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

BASE = os.path.join("src", "main", "java", "com", "x")

FILES = {
    "client/external/OxClient.java": """package com.x.client.external;
import org.springframework.stereotype.Component;
@Component
public class OxClient {
    public String locations(String id) { return id; }
}
""",
    "domain/OrderService.java": """package com.x.domain;
import org.springframework.stereotype.Service;
import com.x.client.external.OxClient;
@Service
public class OrderService {
    private final OxClient ox;
    public OrderService(OxClient ox) { this.ox = ox; }
    // the text "utexternal" and "ut/external" appear here only in comments and strings
    /** 按位置查找 → returns the matching client */
    public String find(String id) { String s = "ut/external"; return ox.locations(id); }
    public String findAll() { return "all"; }
    public String reorder(String id) { return id; }
}
""",
    "domain/Raw.java": """package com.x.domain;
import com.lib.Registry;
public class Raw {
    public String run() { return Registry.lookup("orders").find("a"); }
}
""",
    "web/OrderController.java": """package com.x.web;
import org.springframework.web.bind.annotation.*;
import com.x.domain.OrderService;
@RestController
@RequestMapping("/client")
public class OrderController {
    private final OrderService svc;
    public OrderController(OrderService svc) { this.svc = svc; }
    @PutMapping("/findbylocations")
    public String findByLocations(@RequestParam String id) { return svc.find(id); }
    @GetMapping("/orders")
    public String orders() { return svc.findAll(); }
}
""",
}


def gw(root, *args, stdin=None, env=None):
    r = subprocess.run([sys.executable, "-m", "graphwine", "-C", root, *args], capture_output=True, input=(stdin or "").encode("utf-8"),
                       env=dict(os.environ, **(env or {})))
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


class FindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = cls.tmp.name
        for rel, body in FILES.items():
            p = os.path.join(root, BASE, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf8") as fh:
                fh.write(body)
        code, out = gw(root, "index", root)
        assert code == 0, out

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def find(self, *q):
        code, out = gw(self.root, "find", *q)
        return out.strip().splitlines()

    def test_exact_name_first(self):
        lines = self.find("find")
        self.assertTrue(lines[0].startswith("OrderService.find "), lines)
        self.assertFalse(any("reorder" in l for l in lines), "an exact hit hides substring ones: " + repr(lines))

    def test_prefix(self):
        lines = self.find("findBy")
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("OrderController.findByLocations", lines[0])

    def test_class_name(self):
        lines = self.find("OrderService")
        self.assertTrue(lines[0].startswith("class OrderService "), lines)
        self.assertFalse(any("OrderService.find " in l for l in lines), "a class query does not list each method: " + repr(lines))

    def test_route(self):
        lines = self.find("/client/findbylocations")
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("PUT /client/findbylocations", lines[0])

    def test_path_fragment_is_exact_not_fuzzy(self):
        lines = self.find("nt/external")  # a literal piece of the folder path client/external
        self.assertEqual(lines, [l for l in lines if "OxClient" in l], lines)
        self.assertTrue(lines and lines[0].startswith("class OxClient "), lines)
        lines = self.find("ut/external")  # not in any path: nothing, rather than near misses
        self.assertTrue(lines[0].startswith("nothing in the graph"), lines)
        lines = self.find("nowhere/at/all")
        self.assertTrue(lines[0].startswith("nothing in the graph"), lines)

    def test_not_file_contents(self):
        lines = self.find("utexternal")
        self.assertTrue(lines[0].startswith("nothing in the graph"), lines)

    def test_substring_only_when_nothing_better(self):
        lines = self.find("order")
        self.assertTrue(any("reorder" in l for l in lines) or any("Order" in l for l in lines), lines)
        lines = self.find("eorde")
        self.assertTrue(any("reorder" in l for l in lines), lines)

    def test_json(self):
        code, out = gw(self.root, "--json", "find", "OrderService")
        data = json.loads(out)
        self.assertTrue(data[0].get("container"), data[0])

    def test_no_text_search_commands(self):
        for cmd in ("grep", "uses"):
            code, out = gw(self.root, cmd, "x")
            self.assertNotEqual(code, 0, cmd)

    def test_at_maps_grep_output(self):
        svc = os.path.join(BASE, "domain", "OrderService.java")
        code, out = gw(self.root, "at", stdin=f"{svc}:10:    public String find(String id) {{ ... }}\nnot a hit\n")
        self.assertEqual(code, 0, out)
        self.assertIn("OrderService.find", out)
        self.assertIn("PUT /client/findbylocations", out)
        self.assertIn("1 line without file:line skipped", out)
        code, out = gw(self.root, "at", "OrderService.java:10")
        self.assertIn("OrderService.find", out)

    def test_non_ascii_output_on_a_code_page_console(self):
        # a Windows console or pipe defaults to a code page such as cp1252, which has no 按 or →
        for args in (("find", "find"), ("node", "OrderService.find"), ("trace", "PUT /client/findbylocations")):
            code, out = gw(self.root, *args, env={"PYTHONIOENCODING": "cp1252"})
            self.assertEqual(code, 0, out)
        code, out = gw(self.root, "find", "find", env={"PYTHONIOENCODING": "cp1252"})
        self.assertIn("按位置查找", out)

    def test_callers_from_the_graph(self):
        code, out = gw(self.root, "--json", "callers", "OrderService.find")
        data = json.loads(out)
        self.assertEqual(len(data["callers"]), 2, data)  # the controller, and Raw.run as a guessed (?) edge
        self.assertIn("unresolved_calls", data)
        code, out = gw(self.root, "callers", "OrderService.find")
        self.assertIn("Raw.run", out)
        self.assertNotIn("text search", out)

if __name__ == "__main__":
    unittest.main()
