# Speed and size: graphwine and Graphify

Made with `python bench/speed.py --gw "gw" --graphify "graphify" REPO...` (what each column means is at the top of that file). graphwine 81e929b, Graphify 0.9.138, Linux, 32 cores, three groups of repos at a time. Each cell is graphwine / Graphify; lower is better.

| Repo | First index, s | Answer after an edit, s | Lookup, s | Answer, characters | Index, MB | Peak memory, MB |
|---|---|---|---|---|---|---|
| spring-petclinic (Java) | 0.1 / 1.0 | 0.1 / 0.9 | 0.08 / 0.08 | 185 / 673 | 0.6 / 3.3 | 36 / 76 |
| dispatch (Python) | 1.9 / 8.7 | 1.1 / 6.1 | 0.15 / 0.21 | 182 / 112 | 8.7 / 29.9 | 102 / 209 |
| miniflux (Go) | 2.5 / 3.3 | 0.9 / 3.1 | 0.15 / 0.17 | 323 / 484 | 9.6 / 25.2 | 132 / 156 |
| eshopweb (C#) | 0.3 / 1.8 | 0.2 / 1.3 | 0.09 / 0.11 | 168 / 149 | 1.6 / 9.2 | 77 / 102 |
| node-express-realworld-example-app (TypeScript) | 0.1 / 0.5 | 0.1 / 0.6 | 0.09 / 0.08 | 224 / 156 | 0.3 / 0.6 | 77 / 77 |
| lobsters (Ruby) | 1.2 / 2.3 | 0.7 / 1.5 | 0.14 / 0.10 | 845 / 313 | 6.0 / 9.1 | 88 / 104 |
| elk (Vue) | 0.8 / 1.7 | 0.3 / 1.2 | 0.10 / 0.10 | 127 / 76 | 2.3 / 4.6 | 58 / 100 |
| ktor-samples (Kotlin) | 0.4 / 2.9 | 0.2 / 1.3 | 0.10 / 0.10 | 258 / 377 | 1.6 / 8.0 | 44 / 99 |
| koel (PHP, Vue) | 2.4 / 10.4 | 2.0 / 8.9 | 0.29 / 0.30 | 319 / 329 | 25.4 / 53.5 | 205 / 313 |
| atuin (Rust) | 9.5 / 27.8 | 8.4 / 19.2 | 0.52 / 0.62 | 160 / 237 | 55.2 / 134.5 | 528 / 576 |

Median, Graphify against graphwine: first index 4.2 times, after an edit 4.8 times, lookup 1.0 times, answer length 1.0 times, index size 2.5 times, memory 1.4 times.

- "After an edit" is without the Claude Code edit hook, which does graphwine's part in the background. For Graphify it is `graphify update .` and then the lookup.
- Graphify's text search is kept out of `graphify-out/`, which is its best case: without that, a lookup in elk or koel can print its whole graph file (megabytes).
- Answer length is not quality. A longer answer can hold more callers, or more noise; `bench/agents/` measures what agents make of it.
- Eight functions per repo, drawn at random from names both tools know. Whether the answers are right is not checked here.
