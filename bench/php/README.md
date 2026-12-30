# PHP: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, and no independent referee: the counts say how much each
tool has, not how much of it is right. `bench/diff.py` lists the edges only one of them has, with the source line of each.

| Repo (commit) | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|
| laravel-realworld e45c37c | 161 | 66 | 66 | 0 | 0.08 s | 1.9 s |
| symfony/demo 2057831 | 141 | 97 | 97 | 0 | 0.07 s | 0.8 s |
| koel ced42e9, Laravel | 8,716 | 6,721 | 6,715 | 6 | 1.2 s | 10 s |
| monica 82f5d10, Laravel | 40,356 | 19,790 | 19,787 | 3 | 6.3 s | 63 s |

This is the first run on all four, before any fix prompted by the comparison (one for aliased base classes, seen in koel's entry list, is in it).
The syntax and route files of these repos were looked at while writing the support, their call edges were not.

What graphwine adds is mostly constructors, Eloquent scopes and relations, calls on objects whose type has to be inferred, events and jobs linked to
the code that handles them, and test requests linked to the action behind the route, by URL or by route name. 64 of those edges, picked at random, were
listed with their source lines and none looked wrong. That is a look by the author of the code, not a precision score.

koel's row was measured before graphwine read Laravel front ends (`resources/`). With its Vue code included see `bench/vue/README.md`.
