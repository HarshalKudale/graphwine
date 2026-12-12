## graphwine

The ghostfolio API (apps/api, with libs/common) has a code index. Run gw from /tmp/bench-ts/gw/ghostfolio/apps/api. Use gw instead of grep/find/cat; read a file only at a line gw points to. Answers already include file:line and the entry points (HTTP routes, MCP tools, Bull jobs, event listeners, startup hooks) that reach each hit, and callers are cross-checked with rg, so don't re-verify.

- `gw find TEXT` functions, classes, routes · `gw node FN` signature, summary, callers, calls · `gw src FN` its source · `gw ls CLASS --public` (fields too for DTOs)
- `gw callers FN -d 3` · `gw trace FN|"GET /route"` call tree + every db/redis/http/queue/event it reaches · `gw path A B` · `gw impact FN` call sites + affected entry points
- `gw touches db|redis|http|queue|NAME --writes|--reads` entry points reaching a table, cache or service · `gw apis [text]` all HTTP APIs with their body types · `gw ext [text]` all external systems
- `gw uses Type|Class.field|CONST|config.key` where it is used · `gw grep TEXT` text search answered per function and entry point (finds log lines built from templates) · `gw stack "PASTED TRACE"` map a stack trace · `gw recursion` recursive functions, what stops them, cost
Marks: `↻` a call to itself, `(if)` conditional, `⇒` interface dispatch, `(via X)` call made through helper X, `EVENT x` an emitted event reaching its listener.
