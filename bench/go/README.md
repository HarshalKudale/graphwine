# Go: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, so nothing here is about tokens.

`python bench/diff.py REPO REPO_WITH_GRAPHIFY_OUT` lists the call edges only one of the two tools has, with the source line of each.

| Repo (commit) | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|
| gin-realworld de2be2a | 563 | 468 | 465 | 3 | 0.15 s | 0.57 s |
| gophish 9da5f49 | 1,021 | 779 | 749 | 30 | 0.29 s | 4.0 s |
| memos 33c4e2d | 11,784 | 10,135 | 10,125 | 10 | 2.4 s | 8.95 s |
| miniflux 39078c5 | 7,661 | 6,232 | 6,077 | 155 | 2.0 s | 3.3 s |

These counts say how much each tool has, not how much of it is right: there is no referee, because no Go toolchain was at hand to run a type checker.
All four repos were used while writing the Go support, so they flatter graphwine. In the samples read by hand, the edges only Graphify has were
route registrations (graphwine keeps those as routes), calls inside a closure that graphwine lists as a function of its own, or wrong targets
where a local variable hides a package or function name.
