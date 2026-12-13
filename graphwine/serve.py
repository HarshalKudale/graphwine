"""The 2D map: `gw serve` (live, re-reads the index on every load) and `gw export` (one static HTML file)."""
import http.server
import json
import os

from . import build
from .cli import G

UI = os.path.join(os.path.dirname(__file__), "ui", "index.html")


def service_data(root, with_src=True, max_src=4000):
    con, _ = build.ensure(root)
    g = G(root, con)
    stats = json.loads(con.execute("select v from meta where k='stats'").fetchone()[0])
    stats["build_ms"] = int(con.execute("select v from meta where k='build_ms'").fetchone()[0] or 0)
    nodes = []
    src = {}
    files = {}
    for v in g.n.values():
        if v["sub"] == "acc":
            continue
        nodes.append({k: v[k] for k in ("id", "name", "short", "kind", "sub", "sig", "file", "line", "end", "owner",
                                        "summary", "label", "entries", "layer", "x", "y", "fan_in", "fan_out")} |
                     {"throws": v["tags"].get("throws", []), "annots": v["tags"].get("tags", [])})
        if with_src and v["file"] and v["kind"] != "test":
            if v["file"] not in files:
                try:
                    with open(os.path.join(root, v["file"]), encoding="utf8", errors="replace") as fh:
                        files[v["file"]] = fh.read().splitlines()
                except OSError:
                    files[v["file"]] = []
            body = "\n".join(files[v["file"]][v["line"] - 1:v["end"]])
            src[v["id"]] = body[:max_src]
    keep = {n["id"] for n in nodes}
    edges = [[e["src"], e["dst"], e["kind"], e["line"], e["conf"], e["cond"]]
             for es in g.out.values() for e in es if e["src"] in keep and e["dst"] in keep]
    tests = {}
    for t, fn, d in con.execute("select test, fn, depth from tests"):
        tests.setdefault(fn, []).append([t, d])
    cons = [{k: c[k] for k in ("id", "kind", "name", "fqn", "file", "line", "end", "pkg", "nfn")} | {"annots": [a[0] for a in json.loads(c["annots"])]}
            for c in g.c.values()]
    return {"name": os.path.basename(root.rstrip("/")), "stats": stats, "nodes": nodes, "edges": edges,
            "containers": cons, "tests": tests, "src": src}


def page(roots, title="graphwine"):
    data = {"title": title, "services": [service_data(r) for r in roots]}
    with open(UI, encoding="utf8") as fh:
        html = fh.read()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return html.replace("/*GW_DATA*/null", blob).replace("<title>graphwine</title>", f"<title>{title}</title>")


def export(roots, out, title="graphwine"):
    with open(out, "w", encoding="utf8") as fh:
        fh.write(page(roots, title))


def serve(root, port=7878):
    allowed = {f"{h}:{port}" for h in ("127.0.0.1", "localhost", "[::1]")} | ({"127.0.0.1", "localhost"} if port == 80 else set())
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            # only answer requests made to this machine by name, so a web page can't read the map through DNS rebinding
            host = (self.headers.get("Host") or "").lower()
            if host not in allowed:
                self.send_error(403, "graphwine serves only http://127.0.0.1 and http://localhost")
                return
            body = page([root], os.path.basename(root)).encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    print(f"graphwine map of {root} at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
