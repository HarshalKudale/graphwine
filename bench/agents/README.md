# Agent benchmark on the newer languages

Fresh agents answer questions about open-source code with graphwine, with Graphify 0.9.138, or with grep and file reads only.
Each has only a shell, its own copy of the code and its tool's own instructions. Tokens are what the work added to the agent's context: total minus that tool's no-question calibration run.

- `questions.md` the questions, `ground-truth.md` the answers, both written from the source before the agents ran (additions made later are marked there and not used for grading)
- `runs.tsv` every run, raw totals

## Round 3: the fair comparison

Four questions on four projects this benchmark had not used, committed with their answers before any run. Each was run twice per tool (`3` and `3b` in `runs.tsv`) with graphwine unchanged at 3908ecf.

| Tool | Complete answers | Tokens added, run 1 | run 2 | both | Tool calls | Agent time |
|---|---|---|---|---|---|---|
| graphwine | 8 of 8 | 79,250 | 77,479 | 156,729 | 34 | 228 s |
| Graphify | 8 of 8 | 91,128 | 79,780 | 170,908 | 41 | 253 s |
| grep | 8 of 8 | 94,477 | 83,520 | 177,997 | 37 | 224 s |

| Question (run 1 / run 2) | graphwine | Graphify | grep |
|---|---|---|---|
| E1 checkout, eShopOnWeb (C#) | 18,897 / 16,102 | 19,032 / 20,720 | 19,574 / 20,286 |
| M1 webhook, memos (Go) | 30,642 / 34,344 | 39,183 / 33,354 | 41,935 / 28,380 |
| V1 publish dialog, elk (Vue) | 15,236 / 12,334 | 14,404 / 11,613 | 15,805 / 17,588 |
| R1 job enqueues, mastodon (Ruby) | 14,475 / 14,699 | 18,509 / 14,093 | 17,163 / 17,266 |

graphwine used 8% fewer tokens than Graphify in total, but it was the cheaper of the two in only 4 of the 8 runs, and the lead fell from 13% to 3% in the second run: call it level.
Against grep it used 12% fewer and was cheaper in 7 of 8 runs, with no difference in time.

## Round 1: a tie

Eight questions on miniflux (Go), lobsters (Ruby), koel (PHP and Vue) and atuin (Rust), graphwine at ff38c91.

| Tool | Complete answers | Tokens added | Tool calls | Agent time |
|---|---|---|---|---|
| graphwine | 8 of 8 | 129,614 | 30 | 181 s |
| Graphify | 8 of 8 | 129,594 | 34 | 199 s |
| grep | 8 of 8 | 151,502 | 30 | 178 s |

Graphify beat graphwine on 4 of the 8 questions, grep on 2.

## Round 2: graphwine again, after fixes

The same eight questions with graphwine at 3908ecf: 8 of 8, 109,586 tokens, 27 calls, 181 s.
The fixes came from reading the round 1 runs, so this shows that they work on these questions, not that graphwine beats the others. G1 got worse (13,199 to 19,355).
What changed: `--code` on `gw trace` and `gw callers`, long trees cut by depth, tests counted apart, routes matched however they are written, and more Ruby and Rust writes found.

## Read with care

- Two runs per cell in round 3, one in the others. The same tool on the same question differed by up to 13,555 tokens (grep on M1), so small leads mean nothing.
- Every answer was complete, so this measures cost, not correctness.
- The questions, the answers and the grading are by graphwine's author's agent. The four round 3 projects had been used earlier to compare the two call graphs, though never with agents or these questions.
- Agents still read much of the code themselves after the graph's answer, and that is most of the tokens in every arm.
