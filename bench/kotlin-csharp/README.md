# Kotlin and C#: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, and no independent referee: the counts say how much each
tool has, not how much of it is right. `bench/diff.py` lists the edges only one of them has, with the source line of each.

| Repo (commit) | | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|---|
| spring-petclinic-kotlin a2a8457 | Kotlin | 101 | 56 | 56 | 0 | 0.04 s | 0.59 s |
| Spring's Kotlin tutorial b663974 | Kotlin | 18 | 8 | 8 | 0 | 0.02 s | 0.37 s |
| ktor-samples 2725b11 | Kotlin | 691 | 395 | 285 | 110 | 0.28 s | 2.6 s |
| aspnetcore-realworld dc4c19f | C# | 246 | 155 | 155 | 0 | 0.14 s | 1.2 s |
| CleanArchitecture daf46a6 | C# | 191 | 108 | 108 | 0 | 0.11 s | 1.2 s |
| eShopOnWeb 4da8212 | C# | 456 | 207 | 200 | 7 | 0.23 s | 1.5 s |
| **bitwarden/server 3d2177d** | C# | 80,489 | 51,840 | 51,141 | 699 | 15 s | 84 s |

Bitwarden is the fair row: it was not used while writing the C# support, and nothing was changed for it except build time. The others were.

- ktor-samples is many small programs in one folder. Most of the 110 link a route call such as `get("/")` to a function named `get` in another sample, which is wrong;
  others are calls inside a route block, which graphwine lists as a function of its own. A few are calls graphwine misses.
- The 7 in eShopOnWeb are calls inside a route lambda, which graphwine lists as a function of its own.
- Of the 699 in bitwarden, 24 were looked at: some are such lambdas, some name a different overload, and some are extension methods graphwine did not resolve.
- What graphwine adds is mostly constructors, calls on objects whose type has to be inferred, messages sent through a mediator to their handler, and test requests to routes.
