# Python benchmark: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model), ripgrep 16 on PATH for its cross-check.
Unlike the Java and TypeScript runs, no agents were used, so this measures the graphs and the commands, not tokens or time per task.

## Call edges, graded by a third party

`score.py` resolves every call site with jedi, a static analyser independent of both tools, and checks which caller → callee pairs each graph has.

| Repo (commit) | | jedi pairs | graphwine | Graphify |
|---|---|---|---|---|
| healthchecks 5be3570, Django | app | 750 | 748 (99.7%) | 625 (83%) |
| | tests | 1,316 | 1,309 (99%) | 1,226 (93%) |
| Netflix dispatch dd2837e, FastAPI | all | 2,827 | 2,709 (96%) | 2,577 (91%) |
| djangoproject.com c3b0146, Django | app | 214 | 213 | 190 (89%) |
| | tests | 577 | 576 | 398 (69%) |
| full-stack-fastapi-template 7578e89 | all | 152 | 152 | 152 |
| microblog a975ef6, Flask | all | 49 | 49 | 45 (92%) |

The last three repos were used while writing the Python support, so they flatter graphwine. The first two were not: on its first run there
graphwine scored 748/750, 1,284/1,316 and 2,719/2,827. Fixes for what those runs showed are included in the table, so they are no longer unseen.
Dispatch went down by ten because Alembic migrations kept in a `revisions` folder are now skipped on purpose. Most of its other misses are
`Depends(PermissionsDependency([..]))`, where graphwine links the `__call__` that runs instead of the constructor jedi names.

graphwine also has edges jedi can't give: `Depends`, decorators, properties, Django managers, functions passed as values, fixtures, test requests
to routes. 60 of those picked at random from app code in the two first repos were read against the source: all 60 were right.
That is a sample read by the author of the code, not a precision score.

## Questions, one command each

| Question | graphwine | Graphify |
|---|---|---|
| callers of a Django queryset method | 8 callers, 373 B | none in the graph; the rg fallback lists 11 lines by name, 3 of them another class's, 875 B |
| what `PATCH /users/{id}` does | auth, db reads and writes, conditions, 509 B | 2 calls, 92 B |
| what a change to `get_current_user` affects (used through `Depends`) | 17 routes, 37 tests | "rg agrees": nothing |
| tests for a view reached by URL | 14 and the command to run them | none found |
| path from a route to its auth check | 1 hop | no path |
| who uses a class | 21 functions, 27 tests | 1 test |
| who reads a property | 13+ | "rg agrees": nothing |
| files importing `blog/models.py` | 8, 376 B | importers of every `models.py`, 3,070 B |
| outline of `blog/models.py` | that file, 1,403 B | every `models.py`, 14,720 B |
| handler of a URL | the function, 171 B | 85 nodes, handler among them, 6,523 B |
| where a class is defined | 614 B | 56 B: **Graphify is shorter** |

Index of djangoproject.com: graphwine 0.7 s, Graphify 2.2 s. After one file changed: 0.3 s and 1.3 s.

## Where Graphify is ahead

- It reads some 25 languages, SQL, and documents; graphwine reads Java, TypeScript/JavaScript and Python.
- `graphify def` is terser than `gw find`.

## Run it again

    gw -C COPY_A stats ; (cd COPY_B && graphify update .)
    python bench/python/score.py COPY_A COPY_B -v     # needs jedi; -v lists every miss and every extra edge
