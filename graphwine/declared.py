"""Where an entry point is declared when that is not in the code itself: the HTTP route of an RPC in a .proto file, and
when a job runs in a Rails schedule file. Read line by line; they are part of the index like any source file."""
import os
import re

SCHEDULES = {"sidekiq.yml", "sidekiq_schedule.yml", "sidekiq_cron.yml", "sidekiq-cron.yml", "schedule.yml", "recurring.yml", "resque_schedule.yml"}


def is_source(name, base):
    return name.endswith(".proto") or name in SCHEDULES and os.path.basename(base) == "config"


def extract(path, data):
    text = data.decode("utf-8", "replace").split("\n")
    out = {"path": path, "package": "", "imports": [], "static_imports": [], "types": [], "rpcs": [], "jobs": []}
    (_proto if path.endswith(".proto") else _schedule)(text, out)
    return out


def _proto(text, out):
    service = rpc = None
    inside = False
    for n, s in enumerate(text, 1):
        s = re.sub(r"^\s*//.*", "", s)
        m = re.match(r"\s*service\s+(\w+)", s)
        if m:
            service, rpc = m.group(1), None
        m = re.match(r"\s*rpc\s+(\w+)", s)
        if m and service:
            rpc, inside = [service, m.group(1), n, []], False
            out["rpcs"].append(rpc)
        if rpc is None:
            continue
        inside = inside or "google.api.http" in s
        for verb, url in re.findall(r'\b(get|put|post|delete|patch)\s*:\s*"([^"]+)"', s) if inside else ():
            rpc[3].append([verb.upper(), _plain(url)])


def _plain(url):
    """/api/{memo.name=memos/*}/relations is /api/memos/{memo}/relations to whoever calls it."""
    def one(m):
        name, _, shape = m.group(1).partition("=")
        if not shape or shape in ("*", "**"):
            return "{" + name + "}"
        segs = shape.split("/")
        return "/".join("{" + (re.sub(r"s$", "", segs[i - 1]) if i else name) + "}" if s in ("*", "**") else s for i, s in enumerate(segs))
    return re.sub(r"\{([^{}]+)\}", one, url)


def _schedule(text, out):
    """Blocks of keys at one indentation that name a class and a time."""
    stack = []   # [(indentation, {key: value}, first line)]
    def close(to):
        while stack and stack[-1][0] > to:
            _, kv, ln = stack.pop()
            when = next((f"{k} {kv[k]}" for k in ("cron", "every", "interval", "schedule") if kv.get(k)), None)
            if kv.get("class") and when:
                out["jobs"].append([kv["class"].replace("::", "."), re.sub(r"^(interval|schedule) ", "every " if when.startswith("interval") else "", when), ln])
    for n, s in enumerate(text, 1):
        m = re.match(r"( *)([\w.-]+):\s*(.*?)\s*$", s)
        if not m:
            continue
        ind = len(m.group(1))
        close(ind)
        if not stack or stack[-1][0] < ind:
            stack.append((ind, {}, n))
        elif not stack[-1][1]:
            stack[-1] = (ind, {}, n)
        v = re.sub(r"<%.*?%>", "?", m.group(3))   # a time picked when the app starts
        v = re.sub(r"\s+#.*", "", v).strip("'\"")
        stack[-1][1][m.group(2)] = v
    close(-1)
