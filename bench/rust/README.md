# Rust: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, and no independent referee (rust-analyzer would be one):
the counts say how much each tool has, not how much of it is right. `bench/diff.py` lists the edges only one of them has, with their source lines.

| Repo (commit) | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|
| launchbadge/realworld-axum-sqlx f1b2565 | 44 | 28 | 28 | 0 | 0.04 s | 0.5 s |
| tokio-rs/mini-redis 3d93b42 | 215 | 89 | 78 | 11 | 0.08 s | 0.6 s |
| atuinsh/atuin eff017f, 1,170 files | 44,975 | 31,129 | 28,624 | 2,465 | 9.3 s | 27 s |

Not a blind run: the first comparison found bugs, and the numbers are from after fixing them. The first run gave mini-redis 68, because the crate's name
was not found in its `Cargo.toml`, and atuin 43,827.

Edges only Graphify has: the 11 in mini-redis were read one by one and are wrong or point at the wrong type (`drop(permit)` linked to the `Drop` of an unrelated
type, `e.get()` on a map entry linked to `Db.get`). In atuin they are a mix. Many are the same kind of name match; others are real calls graphwine
misses: closures and functions passed through generic helpers, `async` blocks inside combinators, methods on tuples taken out of iterators.

Edges only graphwine has: 45 of atuin's were listed with their source lines. One was wrong, a parameter linked to a function with its name; fixing that
removed about 1,000 edges, so the sample was not drawn from the final graph. That is a look by the author of the code, not a precision score.
