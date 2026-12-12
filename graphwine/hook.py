"""Optional Claude Code hooks. They never block a tool: after a Grep or a Read of a .java file inside an
indexed service, they add one line suggesting the gw command that answers the same question for less."""
import json
import os
import re
import sys

HOOKS = {
    "SessionStart": [{"hooks": [{"type": "command", "command": "gw hook-run session"}]}],
    "PostToolUse": [{"matcher": "Grep|Read", "hooks": [{"type": "command", "command": "gw hook-run post"}]}],
}
MARK = "gw hook-run"


def settings_path(scope):
    base = os.path.expanduser("~") if scope == "user" else os.getcwd()
    return os.path.join(base, ".claude", "settings.json")


def run(action, scope="project"):
    p = settings_path(scope)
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
    return f"{'installed' if action == 'install' else 'removed'} graphwine hooks in {p}"


def _say(event, text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def hook_run(kind):
    from .cli import find_root
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    cwd = data.get("cwd") or os.getcwd()
    if kind == "session":
        root = find_root(cwd)
        if root:
            _say("SessionStart", f"graphwine index for {os.path.basename(root)}: use `gw find|node|ls|callers|trace|impact|tests|src` "
                                 "before grep or reading whole files; each answer is a few lines.")
        return
    tool, ti = data.get("tool_name"), data.get("tool_input") or {}
    if tool == "Grep":
        pat = ti.get("pattern", "")
        root = find_root(ti.get("path") or cwd)
        word = re.fullmatch(r"\\b?([A-Za-z_]\w*)(\\s\*\\\(|\\\(|\(|\\b)?", pat)
        if root and word:
            n = word.group(1)
            _say("PostToolUse", f"graphwine: `gw callers {n}` gives typed callers plus entry points; `gw find {n}` gives signatures.")
    elif tool == "Read":
        fp = ti.get("file_path", "")
        root = find_root(os.path.dirname(fp)) if fp.endswith((".java", ".kt", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")) else None
        if root and not ti.get("offset"):
            _say("PostToolUse", f"graphwine: `gw ls {os.path.basename(fp)}` lists this file's functions with callers; `gw src <fn>` prints one function.")
