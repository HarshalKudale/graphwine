# Benchmark: graphwine vs Graphify vs grep on macrozheng/mall

Codebase: macrozheng/mall, modules mall-admin (service, 154 files) plus mall-common, mall-security and mall-mbg (412 Java files, about 78k lines).
Each of the 8 questions ran three times, once per tool, each in a fresh Claude Opus 5.5 subagent with only a shell, its own copy of the code and that tool's agent instructions
(`agent-snippet-graphwine.md`, and the CLAUDE.md section that `graphify claude install` writes for Graphify 0.9.129).
Tokens in `runs.tsv` are the agent's final context size; subtract the no-tool calibration run (134,100) to get tokens added by the work. One run per cell.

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
