# Vue and Svelte: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, and no independent referee: the counts say how much each tool
has, not how much of it is right. `bench/diff.py` lists the edges only one of them has, with their source lines.

| Repo (commit) | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|
| sveltejs/realworld df79670, SvelteKit | 40 | 6 | 6 | 0 | 0.05 s | 0.5 s |
| vue-realworld-example-app d461064, Vue Router and Pinia | 155 | 4 | 4 | 0 | 0.07 s | 0.6 s |
| elk 8b6ffc7, Nuxt | 1,498 | 275 | 268 | 7 | 0.8 s | 1.7 s |
| koel ced42e9, Laravel with a Vue front end | 14,381 | 7,424 | 7,419 | 5 | 2.3 s | not timed again |

Not a blind run: the first comparison showed that functions passed as values (`addEventListener('pointerup', onDragEnd)`) were missing and that
`this.set()` in a class named Cache was taken for Redis. Both are fixed in these numbers. Functions passed as values are marked `?`.

Most of the difference is child components in markup, which graphwine counts as calls. Graphify also has edges that end at something graphwine
has no function for; those are left out of the table (151 in elk, 2,232 in koel).

Of the edges only Graphify has, most are a call to a destructured local (`reset()`) matched to a function of that name in another component.
Real misses are functions returned from a composable and called by name: graphwine links the composable, not the function inside it.

55 edges that touch a component, picked at random from elk and koel, were read against their source lines and all were right.
That is a look by the author of the code, not a precision score.
