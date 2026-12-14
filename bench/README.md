# Benchmark: graphwine vs Graphify vs grep on macrozheng/mall

Note (2026-12-14): these runs used `gw grep` and `gw uses`, which have since been removed. graphwine no longer searches text; agents use their own grep and `gw at` places the hits in the graph.

Codebase: macrozheng/mall, module mall-admin plus mall-common, mall-security and mall-mbg (412 Java files, about 78k lines).
Every run is a fresh agent with only a shell, its own copy of the code and that tool's agent instructions
(`agent-snippet-graphwine.md`, and the CLAUDE.md section that `graphify claude install` writes for Graphify 0.9.129).
Tokens are what the work added to the agent's context, after subtracting each tool's own no-question calibration run.

## Round 2 (13 questions, 2 to 4 runs per cell, averages)

All three tools answered every question correctly. graphwine was best or level on every question.

| Tool | Tokens added | Tool calls | Agent time |
|---|---|---|---|
| graphwine | 65,930 | 24 | 121 s |
| Graphify | 135,397 | 58 | 285 s |
| grep and read | 145,796 | 49 | 219 s |

| Q | graphwine tok / calls / s | Graphify | grep |
|---|---|---|---|
| 1 callers + entry points | 4,533 / 1 / 7.4 | 8,519 / 4 / 20.3 | 9,546 / 3 / 15.7 |
| 2 what POST /admin/login does | 8,479 / 3 / 18.7 | 19,257 / 8 / 43.6 | 27,476 / 9.5 / 41.9 |
| 3 impact of delAdmin | 3,816 / 1 / 5.1 | 8,044 / 4 / 16.5 | 8,395 / 3 / 11.9 |
| 4 public methods of a class | 3,755 / 1 / 5.1 | 4,292 / 2 / 8.4 | 3,663 / 1 / 4.9 |
| 5 shortest call path | 3,620 / 1 / 4.6 | 7,552 / 2.5 / 11.5 | 6,518 / 1.5 / 6.5 |
| 6 takes, returns, writes | 5,634 / 2 / 9.4 | 8,795 / 3 / 15.4 | 8,738 / 3 / 14.8 |
| 7 endpoints writing ums_admin | 5,232 / 3 / 10.0 | 8,575 / 4 / 17.1 | 9,668 / 3.5 / 12.6 |
| 8 endpoints and filters touching Redis | 6,735 / 3 / 13.4 | 20,268 / 8.5 / 42.9 | 19,781 / 6.5 / 27.8 |
| 9 config key redis.key.admin | 4,626 / 1 / 9.1 | 13,200 / 6 / 27.1 | 12,336 / 5 / 22.5 |
| 10 reads and writes of UmsAdmin.status | 4,978 / 2 / 10.5 | 11,054 / 5.5 / 27.3 | 20,924 / 4 / 22.2 |
| 11 map a production stack trace | 5,554 / 1.5 / 12.7 | 6,858 / 3 / 19.0 | 6,102 / 2 / 12.7 |
| 12 count APIs, find body type | 4,800 / 2 / 7.3 | 9,694 / 4.5 / 20.6 | 6,566 / 4 / 14.6 |
| 13 where an error message comes from | 4,168 / 3 / 7.4 | 9,290 / 3.5 / 15.6 | 6,084 / 3 / 10.9 |

Question 4 is a one-call lookup for both graphwine and grep; the 92-token gap is inside run-to-run spread
(graphwine runs 3,687 to 3,795, grep runs 3,614 to 3,749). Rows for 4, 9 and 11 use only runs made after the fixes below.
Raw runs: `runs2.tsv`; answers checked against `ground-truth.md`; `python3 bench/summarize.py` rebuilds the tables.

What changed after round 1, where graphwine trailed grep:
- `gw stack` shows the code around the throw, what each called function does, which outer frames catch it, what runs after, and corrects trace lines that drifted from the source. Stack-trace questions went from 5 calls to 1 or 2.
- `gw ls` prints one short line per method; output went from 762 to 592 bytes.
- `gw uses` lists the call sites of each function that uses a key or field, so the agent no longer looks them up.
- Filters and interceptors show as entry points (`FILTER JwtAuthenticationTokenFilter (every request)`).
- One changed file now refreshes in 0.35 to 0.4 s instead of a full rebuild; `graphify update .` took 10 s on the same code.

## Round 1 (8 questions, one run per cell)

| Tool | Correct | Tokens added | Tool calls | Agent time |
|---|---|---|---|---|
| graphwine | 8/8 | 55,067 | 20 | 85 s |
| Graphify | 8/8 | 66,930 | 32 | 125 s |
| grep and read | 8/8 | 68,622 | 26 | 103 s |


Index: graphwine 2.4 s full build, 77 MB peak, 7 MB on disk; Graphify 7.7 s, 268 MB peak, 25 MB graph.json.
Questions:
1. Direct callers of UmsAdminServiceImpl.getAdminByUsername and the entry points that reach it.
2. Everything POST /admin/login does, including database, Redis and other external calls.
3. HTTP endpoints affected by a change to UmsAdminCacheService.delAdmin, with call sites.
4. Public methods of OmsOrderServiceImpl with types.
5. Shortest call path from the order delivery endpoint to OmsOrderOperateHistoryDao.insertList.
6. What PmsProductServiceImpl.create takes, returns and writes (seven writes go through reflection).
7. HTTP endpoints that write the ums_admin table through UmsAdminMapper.
8. HTTP endpoints and filters that set or delete Redis keys.
