## graphwine

mall-admin has a function graph at mall-admin/.graphwine/ (built with mall-common, mall-security and mall-mbg as libraries). Run every gw command from /tmp/bench/gw/mall-admin.

Rules:
- Use gw before your first grep or source-file read for a codebase question. Answers are compact: short ids, file:line, `?` marks a guessed edge, `(if)` a conditional call, `(impl)` interface dispatch.
- `gw find TEXT` finds functions, classes and routes. `gw node FN` shows signature, what it does, takes, returns, throws, callers, calls and the entry points that reach it. `gw src FN` prints just that function's source.
- `gw callers FN -d 3` walks callers up to entry points and cross-checks with rg, so do not grep again to confirm. `gw callees FN` and `gw trace FN` walk down (trace ends at db, http, queue and cache externals).
- `gw impact FN` lists the entry points, call paths and tests a change would touch. `gw path A B` gives the shortest call path. `gw ls CLASS|FILE` lists a class's methods (`--public`, `--fields`). `gw tests FN` lists tests. `gw takes TYPE` / `gw returns TYPE` find functions by type. `gw entries` lists endpoints, listeners, jobs and beans.
- Read raw files only for the lines these commands point to. Add --json for machine output.
