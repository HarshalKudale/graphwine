# Agent benchmark on the newer languages

Fresh agents answer questions about open-source code with graphwine, with Graphify 0.9.138, or with grep and file reads only.
Each has only a shell, its own copy of the code and its tool's own instructions. Tokens are what the work added to the agent's context: total minus that tool's no-question calibration run.

- `questions.md` the questions, `ground-truth.md` the answers, both written from the source before the agents ran (additions made later are marked there and not used for grading)
- `runs.tsv` every run, raw totals

## Round 3: the fair comparison

Four questions on four projects this benchmark had not used, committed with their answers before any run. graphwine was not changed in between.

| Tool | Complete answers | Tokens added | Tool calls | Agent time |
|---|---|---|---|---|
| graphwine | 4 of 4 | 79,250 | 16 | 112 s |
| Graphify | 4 of 4 | 91,128 | 20 | 131 s |
| grep | 4 of 4 | 94,477 | 21 | 122 s |

| Question | graphwine | Graphify | grep |
|---|---|---|---|
| E1 checkout, eShopOnWeb (C#) | 18,897 | 19,032 | 19,574 |
| M1 webhook, memos (Go) | 30,642 | 39,183 | 41,935 |
| V1 publish dialog, elk (Vue) | 15,236 | 14,404 | 15,805 |
| R1 job enqueues, mastodon (Ruby) | 14,475 | 18,509 | 17,163 |

graphwine used 13% fewer tokens than Graphify and 16% fewer than grep. Nearly all of that comes from M1 and R1; E1 is level and Graphify won V1.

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

- One run per cell. Two runs of the same question can differ by several thousand tokens, so single questions prove little and a 13% lead over four questions is a sign, not proof.
- Every answer was complete, so this measures cost, not correctness.
- The questions, the answers and the grading are by graphwine's author's agent. The four round 3 projects had been used earlier to compare the two call graphs, though never with agents or these questions.
- Agents still read much of the code themselves after the graph's answer, and that is most of the tokens in every arm.
