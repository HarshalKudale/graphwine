"""Optional Claude Code hooks. They never block a tool: at session start, and after a Grep or a whole-file Read
of a source file in an indexed service, they add one line suggesting the gw command that answers the same
question for less. After an edit of such a file they refresh the index in the background and say nothing. A session opened above the indexes (a monorepo root) finds them below."""
import json
import os
import re
import shlex
import subprocess
import sys

from .paths import relpath

HOOKS = {
    "SessionStart": [{"hooks": [{"type": "command", "command": "gw hook-run session"}]}],
    "PostToolUse": [{"matcher": "Grep|Read", "hooks": [{"type": "command", "command": "gw hook-run post"}]},
                    {"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": "gw hook-run edit"}]}],
}
MARK = "gw hook-run"
CODE = (".java", ".kt", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte", ".py", ".go", ".cs", ".php", ".rs", ".rb", ".rake")


def is_code(path):
    from . import declared   # here, so that the hook stays quick to start
    return path.endswith(CODE) or declared.is_source(os.path.basename(path), os.path.dirname(path))


def settings_path(scope, base=None):
    """user: ~/.claude/settings.json. project: .claude/settings.local.json, the per-person file Claude Code keeps out
    of git, so teammates without gw don't get hooks they can't run."""
    if scope == "user":
        return os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    return os.path.join(base or os.getcwd(), ".claude", "settings.local.json")


def _drop_ours(p):
    """Take our hooks out of an older shared .claude/settings.json (earlier versions wrote there). Leaves the file
    alone when it holds none."""
    if not os.path.exists(p):
        return False
    try:
        with open(p, encoding="utf8") as fh:
            cur = json.load(fh)
    except (OSError, ValueError):
        return False
    hooks = cur.get("hooks") or {}
    changed = False
    for ev in HOOKS:
        keep = [h for h in hooks.get(ev, []) if not any(MARK in x.get("command", "") for x in h.get("hooks", []))]
        if len(keep) != len(hooks.get(ev, [])):
            changed = True
            if keep:
                hooks[ev] = keep
            else:
                del hooks[ev]
    if not changed:
        return False
    if not hooks:
        cur.pop("hooks", None)
    with open(p, "w", encoding="utf8") as fh:
        json.dump(cur, fh, indent=2)
        fh.write("\n")
    return True


def run(action, scope="project", base=None):
    p = settings_path(scope, base)
    note = ""
    if scope == "project" and action != "show":
        old = os.path.join(os.path.dirname(p), "settings.json")
        if _drop_ours(old):
            note = f" (and took the older copy out of {old})"
    cur = {}
    if os.path.exists(p):
        with open(p, encoding="utf8") as fh:
            cur = json.load(fh)
    hooks = cur.setdefault("hooks", {})
    for ev in HOOKS:  # drop ours, keep everyone else's
        hooks[ev] = [h for h in hooks.get(ev, []) if not any(MARK in x.get("command", "") for x in h.get("hooks", []))]
        if not hooks[ev]:
            del hooks[ev]
    if action == "show":
        return json.dumps({"hooks": HOOKS}, indent=2)
    if action == "install":
        for ev, hs in HOOKS.items():
            hooks.setdefault(ev, []).extend(hs)
    if not hooks:
        cur.pop("hooks", None)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf8") as fh:
        json.dump(cur, fh, indent=2)
    return f"{'installed' if action == 'install' else 'removed'} graphwine hooks in {p}{note}"


def _say(event, text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


CMDS = ("`gw trace|callers|impact|sites|path|touches|apis|ext|entries|find|node|ls|type|field|config|tests|stack|at`")


def _where(cwd):
    """The index for cwd: one above it, or the ones below it (a monorepo opened at its root)."""
    from .cli import find_root, find_below
    root = find_root(cwd)
    return ([root], "") if root else (find_below(cwd), "below")


def _q(p):
    """A path as one safe shell word that can't be read as an option."""
    return shlex.quote("./" + p if p.startswith("-") else p)


def _dash_c(root, cwd):
    """'' when gw run from cwd finds this index by itself, else '-C <dir> '."""
    cwd = os.path.abspath(cwd)
    if cwd == root or cwd.startswith(root + os.sep):
        return ""
    rel = relpath(root, cwd)
    if not rel.startswith("..") and rel.count("/") < 3:
        return ""  # gw finds indexes below the current folder by itself (and asks each one when there are several)
    return f"-C {_q(rel)} "


def _refresh(root):
    """Bring the index up to date in a process of its own, so the next question doesn't wait for it."""
    kw = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}  # no window, own group
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # -m looks in the current folder first: not the project's
    subprocess.Popen([sys.executable, "-m", "graphwine", "index", "--background", os.path.abspath(root)], cwd=here,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


def hook_run(kind):
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    cwd = data.get("cwd") or os.getcwd()
    if kind == "session":
        roots, how = _where(cwd)
        if roots and not how:
            _say("SessionStart", f"graphwine index for {os.path.basename(roots[0])}: {CMDS} answer call-graph questions (who calls, "
                                 "what it reaches, what a change affects) in a few lines. Use grep as usual for text (see the graphwine block in CLAUDE.md).")
        elif roots:
            rel = ", ".join(_q(relpath(r, cwd)) for r in roots)
            _say("SessionStart", f"graphwine indexes in this repo: {rel}. {CMDS} run here answer call-graph questions from the service "
                                 "that has the name (`-C <dir>` asks one service). Use grep as usual for text (see the graphwine block in CLAUDE.md).")
        return
    tool, ti = data.get("tool_name"), data.get("tool_input") or {}
    if kind == "edit":
        from .cli import find_root
        fp = os.path.join(cwd, ti.get("file_path") or "")
        root = find_root(os.path.dirname(fp)) if is_code(fp) else None
        if root:
            _refresh(root)
        return
    if tool == "Grep":
        pat = ti.get("pattern", "")
        roots, how = _where(ti.get("path") or cwd)
        word = re.fullmatch(r"(?:\\b)?([A-Za-z_]\w*)(?:\\s\*\\\(|\\\(|\(|\\b)?", pat)
        acc = re.fullmatch(r"(?:\\b|\\.)?(?:get|set|is)([A-Z]\w*)(?:\\b|\\\(|\()?", pat)
        if roots and acc:
            c = _dash_c(roots[0], cwd) if len(roots) == 1 else ""
            f = acc.group(1)[:1].lower() + acc.group(1)[1:]
            _say("PostToolUse", f"graphwine (optional): `gw {c}field CLASS.{f}` lists every read and write of that field with its code "
                                f"and endpoints (getters, setters, builders), typed by class; `gw {c}type CLASS` shows the class's fields.")
            return
        if roots and word:
            n = word.group(1)
            c = _dash_c(roots[0], cwd) if len(roots) == 1 else ("" if all(not _dash_c(r, cwd) for r in roots) else "-C <service> ")
            _say("PostToolUse", f"graphwine (optional): if you need who calls {n} or which endpoints reach it, `gw {c}callers {n}`; "
                                   f"to place grep hits in functions and endpoints, pipe grep -n output into `gw {c}at`.")
    elif tool == "Read":
        from .cli import find_root
        fp = ti.get("file_path", "")
        root = find_root(os.path.dirname(fp)) if fp.endswith(CODE) else None
        if root and not ti.get("offset"):
            c = _dash_c(root, cwd)
            _say("PostToolUse", f"graphwine (optional): `gw {c}ls {_q(os.path.basename(fp))} --callers` lists this file's functions with their callers.")
