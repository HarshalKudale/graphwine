"""Recursion: find functions that call themselves, directly or through others, and say from the code
what stops them and roughly what they cost.

graphwine can't know how many times a recursive function runs: that depends on the data. It can read
what the recursive call passes compared with what the function received, and what guards the call:
- counter: an argument goes up or down by a constant and a guard compares it to a limit (retries)
- divide: an argument is halved or sliced (binary search, merge sort), depth O(log n)
- tree walk: the call gets a part of what it received (a child, a property, an element), so depth is
  the nesting depth of the data and the work is one call per node
- fixed arguments: the call passes constants that fail the guard around it, so it goes one level deep
- unknown: nothing shrinks; the depth depends on data graphwine can't see
On top of that: several recursive calls per level (branching, exponential), a list passed through
unchanged and scanned at every level (O(n^2)), and no base case or no visited set (risks).
"""
import re
from collections import defaultdict

KINDS = ("call", "dispatch")
_LOOPVAR = [
    re.compile(r"\bfor\s+([\w\s,]+?)\s+in\b"),  # Python
    re.compile(r"for\s*\(\s*(?:const|let|var|final)?\s*(?:[\w<>\[\]?,.]+\s+)?\[?\s*([\w\s,]+?)\s*\]?\s+(?:of|in)\b"),
    re.compile(r"for\s*\(\s*(?:final\s+)?[\w<>\[\]?,.]+\s+(\w+)\s*:"),
    re.compile(r"\(\s*\[?\s*([\w\s,]+?)\s*\]?\s*(?::\s*[\w<>\[\]|, ]+)?\)\s*=>"),
    re.compile(r"(?<![\w.])(\w+)\s*=>"),
    re.compile(r"\(\s*([\w\s,]+?)\s*\)\s*->"),
    re.compile(r"(?<![\w.])(\w+)\s*->"),
]
_ITER = r"(?:\b{p}\s*\.\s*(?:stream|forEach|map|flatMap|filter|find|some|every|reduce|entrySet|keySet|values|iterator|length|size)\b" \
        r"|(?:Object\.(?:keys|values|entries)|Array\.from)\s*\(\s*{p}\b|\bfor\s*\([^)]*(?:\bof\b|\bin\b|:)\s*{p}\b|\bfor\s+[\w\s,]+?\s+in\s+(?:\w+\(\s*)?{p}\b)"
_VISITED = re.compile(r"\b(visited|seen|memo|cache|done)\b", re.I)


def sccs(nodes, edges):
    """Strongly connected groups of functions (size > 1) and functions with a self-call."""
    g = defaultdict(set)
    for e in edges:
        if e["kind"] in KINDS and e["src"] != e["dst"] and nodes.get(e["dst"], {}).get("kind") in ("fn", "entry"):
            g[e["src"]].add(e["dst"])
    idx, low, st, on, out, c = {}, {}, [], set(), [], [0]
    for root in list(g):
        if root in idx:
            continue
        work = [(root, iter(g[root]))]
        idx[root] = low[root] = c[0]; c[0] += 1; st.append(root); on.add(root)
        while work:
            v, it = work[-1]
            w = next(it, None)
            if w is not None:
                if w not in idx:
                    idx[w] = low[w] = c[0]; c[0] += 1; st.append(w); on.add(w)
                    work.append((w, iter(g[w])))
                elif w in on:
                    low[v] = min(low[v], idx[w])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == idx[v]:
                comp = []
                while True:
                    w = st.pop(); on.discard(w); comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    out.append(comp)
    return out


def _balanced(text, start):
    """Text inside the parentheses that open at text[start]."""
    d = 0
    for j in range(start, len(text)):
        ch = text[j]
        if ch in "([{":
            d += 1
        elif ch in ")]}":
            d -= 1
            if d == 0:
                return text[start + 1:j]
    return None


def _split(s):
    parts, d, cur, q = [], 0, "", None
    for ch in s:
        if q:
            cur += ch
            if ch == q:
                q = None
            continue
        if ch in "'\"`":
            q = ch
        elif ch in "([{<":
            d += 1
        elif ch in ")]}>":
            d -= 1
        if ch == "," and d == 0:
            parts.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def _pnames(params):
    """Parameter names; a destructured TS parameter gives its field names."""
    names, destr = [], False
    for p in params:
        nm = (p[1] if len(p) > 1 else "") or ""
        if nm.startswith("{"):
            destr = True
            names += [re.split(r"[:=]", x)[0].strip() for x in nm.strip("{} ").split(",") if x.strip()]
        else:
            names.append(re.sub(r"^\.\.\.|^\*+|[?=].*$", "", nm).strip())
    return names, destr


def _args(callee, text, names, destr):
    """(param, expression) pairs the recursive call passes, or None when the call isn't found."""
    m = re.search(r"(?<![\w$])" + re.escape(callee) + r"\s*\(", text)
    if not m:
        return None
    inner = _balanced(text, m.end() - 1)
    if inner is None:
        return None
    parts = _split(inner)
    if destr and len(parts) == 1 and parts[0].startswith("{"):
        pairs = []
        for x in _split(parts[0].strip()[1:-1]):
            if x.startswith("..."):
                continue
            k, _, v = x.partition(":")
            pairs.append((k.strip(), (v or k).strip()))
        return pairs
    return [(names[i] if i < len(names) else f"#{i}", a) for i, a in enumerate(parts)]


def _root(expr):
    m = re.match(r"\s*(?:this\.|self\.)?([A-Za-z_$][\w$]*)", expr)
    return m.group(1) if m else ""


def _classify_arg(p, a, names, loopvars):
    a = a.strip()
    if a in (p, f"this.{p}", f"self.{p}"):
        return "same"
    if re.search(rf"\b{re.escape(p)}\s*(?:\+\+|--)|(?:\+\+|--)\s*{re.escape(p)}\b|\b{re.escape(p)}\s*[-+]\s*\d+\b", a):
        return "step+" if re.search(r"\+\s*\d|\+\+", a) else "step-"
    if re.search(r"/\s*2\b|>>\s*1|>>>\s*1|\b(mid|middle|half|pivot)\w*\b|\.(slice|subList|substring|subarray|splice)\s*\(", a):
        return "divide"
    r = _root(a)
    if r in loopvars or (r in names and re.match(r"\s*(?:this\.)?[\w$]+\s*(?:\?\.|\.|\[)", a)):
        return "part"
    if not re.search(r"[A-Za-z_$]", a) or re.fullmatch(r"\s*(['\"`]).*\1\s*|\s*(true|false|null|undefined)\s*", a) \
            or re.fullmatch(r"\s*[A-Z][A-Z0-9_]*(\.[A-Z][A-Z0-9_]*)*\s*|\s*[\w.]*\.[A-Z][A-Z0-9_]+\s*", a):
        return "const"
    if r and r not in names:
        return "other"
    return "changed"


def _const_value(name, src_all):
    last = name.split(".")[-1]
    m = re.search(rf"\b{re.escape(last)}\s*(?::\s*\w+\s*)?=\s*(-?\d+)\s*[;,\n]", src_all)
    return m.group(1) if m else None


def _guard_limit(p, body):
    """The limit a counter is compared with, from a guard such as `if (attempt > MAX)`."""
    for m in re.finditer(rf"\b{re.escape(p)}\s*(>=|>|<=|<|===|==)\s*([\w.]+)|([\w.]+)\s*(<=|<|>=|>)\s*{re.escape(p)}\b", body):
        lim = m.group(2) or m.group(3)
        if lim and lim != p:
            return lim
    return None


def analyze(nodes, edges, read):
    """{function key: recursion info} for every function that calls itself or is in a call cycle.
    read(path) gives a file's lines."""
    # super().save() calls the parent's version, whose dispatch back to this override is not a loop
    edges = [e for e in edges if not (e.get("sup") and any(x["src"] == e["dst"] and x["dst"] == e["src"] and x["kind"] == "dispatch" for x in edges))] \
        if any(e.get("sup") for e in edges) else edges
    groups = sccs(nodes, edges)
    member = {k: grp for grp in groups for k in grp}
    selfs = {e["src"] for e in edges if e["src"] == e["dst"] and e["kind"] in KINDS
             and nodes.get(e["src"], {}).get("kind") in ("fn", "entry")}
    rec, by_src = {}, defaultdict(list)
    for e in edges:
        by_src[e["src"]].append(e)
    for k in selfs | set(member):
        n = nodes.get(k)
        if not n or not n.get("file"):
            continue
        grp = member.get(k, [k])
        inside = set(grp)
        lines = read(n["file"]) or []
        # call sites in this function's own file; a dispatch edge's line is the override's
        # declaration in another file, so it is never a site here
        sites = sorted({ln for e in by_src[k] if e["dst"] in inside and e["kind"] == "call"
                        for ln in (e.get("lines") or [e["line"]]) if ln and 0 < ln <= len(lines)})
        targets = {e["dst"]: e for e in by_src[k] if e["dst"] in inside and e["kind"] in KINDS}
        body = "\n".join(lines[n["line"] - 1:n["end"]])
        info = {"kind": "", "sites": sites}
        if len(grp) > 1:
            info["cycle"] = _cycle(k, grp, by_src)
        loopvars = set()
        for rx in _LOOPVAR:
            for m in rx.finditer(body):
                loopvars |= {x.strip() for x in m.group(1).split(",") if x.strip()}
        kinds, steps, nrec_direct = [], [], 0
        for ln in sites:
            seg = "\n".join(lines[ln - 1:min(ln + 8, n["end"])])
            for dk, e in targets.items():
                dn = nodes[dk]
                names, destr = _pnames(dn["params"])
                loopvars -= set(names)
                pairs = _args(dn["short"], seg, names, destr)
                if pairs is None:
                    continue
                cls = {p: _classify_arg(p, a, names, loopvars) for p, a in pairs}
                kinds.append((ln, cls, pairs, names))
                if not re.search(r"\b(for|while)\b|\.(map|flatMap|forEach|filter|stream|reduce|some|every)\s*\(|=>|->",
                                 "\n".join(lines[max(n["line"] - 1, ln - 4):ln])):
                    row = lines[ln - 1] if ln <= len(lines) else ""
                    calls = [m.start() for m in re.finditer(r"(?<![\w$])" + re.escape(dn["short"]) + r"\s*\(", row)]
                    # two calls on one line count twice unless a ternary picks one of them
                    if len(calls) > 1 and re.search(r"\?", row[:calls[1]]) and ":" in row[calls[0]:calls[1]]:
                        calls = calls[:1]
                    if not re.match(r"\s*(\}\s*)?else\b", row):
                        nrec_direct += max(1, len(calls))
                break
        allcls = [c for _, cls, _, _ in kinds for c in cls.values()]
        names_self, _ = _pnames(n["params"])
        if "step+" in allcls or "step-" in allcls:
            p = next(p for _, cls, _, _ in kinds for p, c in cls.items() if c in ("step+", "step-"))
            lim = _guard_limit(p, body)
            val = _const_value(lim, "\n".join(lines)) if lim and not lim.isdigit() else lim
            up = "step+" in allcls
            info["kind"] = "counter"
            info["what"] = f"{p} {'+' if up else '-'}1 each call"
            if lim and up:
                info["bound"] = f"stops when {p} passes {lim}" + (f" (= {val})" if val and val != lim else "") + \
                                (f": about {val} levels at most" if val and val.isdigit() else "")
                info["cost"] = f"O({val if val and val.isdigit() else lim})"
            elif lim:
                info["bound"] = f"counts {p} down to {lim}" + (f" (= {val})" if val and val != lim else "") + \
                                f": depth = the starting {p}"
                info["cost"] = f"O({p})"
            else:
                info["bound"] = f"no limit found for {p}"
                info["risk"] = f"no guard compares {p} to a limit"
                info["cost"] = "O(n)"
        elif "divide" in allcls:
            info["kind"] = "divide"
            info["what"] = "an argument is halved or sliced each call"
            info["bound"] = "depth O(log n)"
            info["cost"] = "O(n log n)" if nrec_direct >= 2 else "O(log n)"
        elif "part" in allcls:
            parts = [a for _, cls, pairs, _ in kinds for p, a in pairs if cls.get(p) == "part"]
            info["kind"] = "tree walk"
            info["what"] = f"recurses on {parts[0]}" if parts else "recurses on a part of its input"
            info["bound"] = "depth = how deeply the data nests"
            info["cost"] = "O(n) in the nodes walked"
            if not _VISITED.search(body):
                info["note"] = "no visited set: assumes the data has no cycles"
        elif allcls and all(c in ("const", "same") for c in allcls) and "const" in allcls:
            info["kind"] = "fixed arguments"
            ln, cls, pairs, _ = kinds[0]
            stops = _fixed_stops(body, lines, ln, n["line"], pairs, cls)
            info["what"] = "calls itself with " + ", ".join(a for p, a in pairs if cls[p] == "const")
            info["bound"] = "one level: the inner call fails the guard around it" if stops else "depth depends on state the code changes"
            info["cost"] = "O(1)" if stops else "unknown"
        else:
            info["kind"] = "unknown"
            info["what"] = "no argument shrinks toward a limit"
            info["bound"] = "depth depends on data or state"
            info["cost"] = "unknown"
        # several recursive calls per level, not inside a loop over parts: exponential
        if nrec_direct >= 2 and info["kind"] in ("counter", "unknown"):
            info["cost"] = f"O({nrec_direct}^n): {nrec_direct} recursive calls per level"
            info["risk"] = "exponential: each level calls itself more than once (memoize?)"
        # a list passed through unchanged and scanned at every level
        same = {p for _, cls, _, _ in kinds for p, c in cls.items() if c == "same"} & set(names_self)
        scanned = [p for p in same if re.search(_ITER.format(p=re.escape(p)), body)]
        if scanned and info["kind"] in ("tree walk", "counter", "unknown"):
            p = scanned[0]
            src_of = any(re.search(_ITER.format(p=re.escape(p)) + r"[\s\S]{0,200}?" + re.escape(lv), body) for lv in loopvars)
            info["cost"] = f"O(n²) in {p}: scans all of {p} at every level" if (info["kind"] == "tree walk" and src_of) \
                else f"{info['cost']} × size of {p}: scans all of {p} at every level"
        # base case: some guard, early return or throw before the recursive call, or a loop that ends
        if info["kind"] not in ("tree walk", "fixed arguments") and sites and sites[0] <= len(lines):
            row = lines[sites[0] - 1]
            pre = "\n".join(lines[n["line"]:sites[0] - 1]) + "\n" + row[:row.find(nodes[next(iter(targets))]["short"])] if targets else ""
            guarded = any(e.get("cond") for e in targets.values()) or re.search(r"\b(if|while|for|switch)\b|\?\s*[^:]+:", pre)
            if not guarded:
                info["risk"] = "no base case found before the recursive call"
        rec[k] = info
    return rec


def _fixed_stops(body, lines, ln, start, pairs, cls):
    """True when a guard on the recursive call compares a parameter with a value the call doesn't pass."""
    ctx = "\n".join(lines[max(start - 1, ln - 12):ln])
    for p, a in pairs:
        if cls[p] != "const":
            continue
        for m in re.finditer(rf"\b{re.escape(p)}\s*===?\s*([\w.'\"]+)|([\w.'\"]+)\s*===?\s*{re.escape(p)}\b|"
                             rf"\b{re.escape(p)}\.equals\(\s*([\w.'\"]+)\s*\)|([\w.'\"]+)\.equals\(\s*{re.escape(p)}\s*\)", ctx):
            v = next(x for x in m.groups() if x)
            if v.strip("'\"") != a.strip().strip("'\"`"):
                return True
    return False


def _cycle(k, grp, by_src):
    """One loop through the group starting at k, as keys."""
    inside = set(grp)
    nxt = defaultdict(list)
    for x in grp:
        for e in by_src[x]:
            if e["dst"] in inside and e["dst"] != x and e["kind"] in KINDS:
                nxt[x].append(e["dst"])
    path, seen, x = [k], {k}, k
    while True:
        ys = nxt[x]
        if k in ys and len(path) > 1:
            return path + [k]
        y = next((y for y in ys if y not in seen), None)
        if y is None:
            return path + [k]
        path.append(y); seen.add(y); x = y
