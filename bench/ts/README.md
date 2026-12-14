# TypeScript benchmark: ghostfolio API

Note (2026-12-14): these runs used `gw grep` and `gw uses`, which have since been removed. graphwine no longer searches text; agents use their own grep and `gw at` places the hits in the graph.

Project: ghostfolio `apps/api` + `libs/common` (NestJS, Prisma, Bull, Redis), 696 .ts files, about 87k lines.
Method, same as the Java run: one fresh agent per question per arm, the same prompt template and questions
(`questions.md`), answers checked by hand against `ground-truth.md`. Tokens are the agent's total minus a
per-arm calibration run (an agent that answers without exploring). Runs are in `runs.tsv`; graphwine runs made
before a fix for that question are left out (see `summarize.py`).

Arms: **graphwine** (`gw`), **Graphify** (`graphify` CLI + graph.json), **grep** (rg/grep/find/read).

```
                  graphwine               Graphify                   grep
Q1      7.8K  3.0  17.1s n1   10.6K  5.5  27.3s n2   20.3K 11.5  44.6s n2 
Q2     21.0K 11.0  47.3s n2   34.8K 14.0  65.7s n2   52.3K 24.5  79.2s n2 
Q3      7.5K  4.0  21.5s n2    9.3K  4.0  25.1s n2   17.5K 10.0  37.3s n2 
Q4      8.2K  4.0  17.5s n1   10.5K  4.0  19.3s n1   10.3K  4.0  19.5s n1 
Q5      4.8K  2.0   9.7s n2    9.0K  6.0  23.2s n2   10.2K  5.5  19.6s n2 
Q6     12.1K  4.0  20.4s n2   13.0K  6.0  29.2s n2   23.5K  9.0  37.1s n2 
Q7     11.2K  4.5  22.8s n2   24.8K 11.5  49.0s n2   24.7K 13.0  53.4s n2 
Q8     14.3K  6.0  25.1s n2   16.5K  6.5  26.5s n2   15.0K  6.5  27.1s n2 
Q9      6.6K  3.0  14.6s n2   11.4K  4.5  18.9s n2    9.5K  4.0  18.9s n2 
Q10     9.0K  3.5  19.3s n2   16.0K  8.0  36.0s n2   19.0K  9.0  37.3s n2 
Q11     8.1K  3.0  18.5s n1    8.6K  4.5  22.4s n2   12.1K  5.5  24.5s n2 
Q12     6.4K  3.0  11.6s n2   15.5K  9.5  35.4s n2   16.2K  6.5  30.0s n2 
Q13    11.7K  4.0  24.8s n1   15.1K  5.5  28.1s n2   13.2K  6.0  30.0s n2 
Q14    12.2K  5.0  24.9s n1   18.6K  5.5  32.7s n2   24.5K  7.0  39.9s n2 
graphwine   140.9K tokens  60.0 calls    295s  partial 0/23
Graphify    213.6K tokens  95.0 calls    439s  partial 3/27
grep        268.4K tokens 122.0 calls    498s  partial 0/27
```

Index build on ghostfolio: graphwine 2.0–2.4 s, 63 MB peak memory, 5.7 MB graph.db (493 files, 1033 types,
210 entry points, 2744 edges). Graphify: 5.5 s, 159 MB peak, 7.1 MB graph.json (14 MB graphify-out).

Fixes made during the run (each shown by a rerun):
- Q1: `gw callers/touches` show feature-flag gates and which paths were ruled out.
- Q4: `gw ls --public` gives full TS signatures and inferred Prisma return types.
- Q6: `gw node` lists each call's effects (db/queue/http/event) with the `if` guarding it.
- Q11: `gw stack` shows the arguments of each frame and the checks that had already passed.
- Q13: `gw grep` says whether a message is thrown, logged or returned, and follows short caller chains.
- Q14: `gw ext http` shows each call's calling method and line, and alternative base URLs.

## Recursion branch (`recursion`)

Rerun of every question with the recursion work and all call sites kept (`python3 bench/ts/summarize.py --branch`),
plus Q15, a new question on recursive functions. graphwine runs on this branch have run ids `R*`.

```
                  graphwine               Graphify                   grep
Q1      7.9K  3.0  15.6s n1   10.6K  5.5  27.3s n2   20.3K 11.5  44.6s n2 
Q2     20.8K 10.0  49.6s n1   34.8K 14.0  65.7s n2   52.3K 24.5  79.2s n2 
Q3      7.8K  4.0  23.5s n1    9.3K  4.0  25.1s n2   17.5K 10.0  37.3s n2 
Q4      8.2K  3.0  16.6s n1   10.5K  4.0  19.3s n1   10.3K  4.0  19.5s n1 
Q5      5.2K  2.0  10.1s n1    9.0K  6.0  23.2s n2   10.2K  5.5  19.6s n2 
Q6     14.2K  5.0  26.0s n3   13.0K  6.0  29.2s n2   23.5K  9.0  37.1s n2  behind gfy:tok
Q7      8.7K  3.0  18.9s n1   24.8K 11.5  49.0s n2   24.7K 13.0  53.4s n2 
Q8     13.4K  6.0  24.7s n1   16.5K  6.5  26.5s n2   15.0K  6.5  27.1s n2 
Q9      7.1K  3.0  14.5s n1   11.4K  4.5  18.9s n2    9.5K  4.0  18.9s n2 
Q10    10.3K  4.0  20.5s n1   16.0K  8.0  36.0s n2   19.0K  9.0  37.3s n2 
Q11     6.2K  2.0  15.6s n1    8.6K  4.5  22.4s n2   12.1K  5.5  24.5s n2 
Q12     6.2K  3.0  12.3s n1   15.5K  9.5  35.4s n2   16.2K  6.5  30.0s n2 
Q13    13.8K  5.0  26.1s n3   15.1K  5.5  28.1s n2   13.2K  6.0  30.0s n2  behind base:tok
Q14    10.5K  3.0  16.4s n1   18.6K  5.5  32.7s n2   24.5K  7.0  39.9s n2 
Q15    10.1K  4.0  22.0s n1   40.9K 14.0  71.9s n1   26.8K 18.0  80.3s n1 
graphwine   150.3K tokens  60.0 calls    312s  partial 0/19
Graphify    254.5K tokens 109.0 calls    511s  partial 3/28
grep        295.2K tokens 140.0 calls    579s  partial 0/28
```

- Q1–Q14 total: 140.2K tokens on the branch against 140.9K on main; every answer still complete.
- Q15 (recursion): graphwine 10.1K tokens, 4 calls; Graphify 40.9K, 14 calls; grep 26.8K, 18 calls. All three found the 5
  functions; graphwine got there with one `gw recursion` call.
- Q6 and Q13 come out about 1K tokens behind the best arm. The gw output for those questions is within 110 bytes of
  main's (the extra lines are the second call sites now kept), and the same questions run on main code in the same
  session cost 12.0K and 12.8K (run ids `M1`), so the gap is run-to-run variation in answer length, not the change.
