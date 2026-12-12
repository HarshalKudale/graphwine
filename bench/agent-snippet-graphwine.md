## graphwine

mall-admin has a code index (mall-common, mall-security, mall-mbg included). Run gw from /tmp/bench/gw/mall-admin. Use gw instead of grep/find/cat; read a file only at a line gw points to. Answers already include file:line and the entry points (HTTP routes, beans, filters) that reach each hit, and callers are cross-checked with rg, so don't re-verify.

- `gw find TEXT` functions, classes, routes · `gw node FN` signature, summary, callers, calls · `gw src FN` its source · `gw ls CLASS --public`
- `gw callers FN -d 3` · `gw trace FN|"GET /route"` call tree + every db/redis/http it reaches · `gw path A B` · `gw impact FN` call sites + affected endpoints
- `gw touches db|redis|http|NAME --writes|--reads` endpoints reaching a table, mapper or cache · `gw apis [text]` all HTTP APIs · `gw ext` all external systems
- `gw uses Type|Class.field|CONST|config.key` where it is used · `gw grep TEXT` text search, answered per function and endpoint · `gw stack "PASTED TRACE"` map a stack trace
Marks: `(if)` conditional, `⇒` interface dispatch, `(via X)` call made through helper X.
