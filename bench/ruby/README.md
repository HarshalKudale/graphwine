# Ruby: graphwine vs Graphify

2026-12-30, Graphify 0.9.138 (`graphify update .`, no language model). No agents, and no independent referee: the counts say how much each tool
has, not how much of it is right. `bench/diff.py` lists the edges only one of them has, with their source lines.

| Repo (commit) | graphwine | Graphify | both | only Graphify | index, graphwine | index, Graphify |
|---|---|---|---|---|---|---|
| rails-realworld-example-app a2ae4ff | 86 | 7 | 7 | 0 | 0.03 s | 0.5 s |
| sidekiq db3a06e | 4,296 | 552 | 505 | 47 | 0.6 s | 2.7 s |
| lobsters 3eef2f6, Rails | 6,029 | 637 | 610 | 27 | 1.0 s | 2.5 s |
| mastodon aa68118, Rails with a React front end | 52,648 | 9,816 | 9,285 | 531 | 6.0 s | 34 s |

Not a blind run: the first comparison showed that mailer calls were missing and that a spec could see another spec's `let`; both are fixed in these numbers.
Graphify also has edges that end at a class or an attribute, which graphwine does not keep as calls; those are left out of the table (1,444 in sidekiq).

Many of graphwine's edges are ones Rails makes and no line of code spells out: an action to its `before_action` methods, `save` to the model's callbacks (marked `?`),
a request spec to the action behind the URL, a test to its `before` and `let`. They make the difference look larger than a count of written calls would.

Edges only Graphify has: in lobsters and sidekiq most are a local name or an attribute matched to an unrelated method (`about` in `User` linked to `AboutController.about`).
In mastodon 1,651 more were React components used in JSX, which graphwine did not count as calls until this comparison showed it.

About 90 of the edges only graphwine has were listed with their source lines. One rule was wrong (`touch` was taken to run validations) and was fixed.
That is a look by the author of the code, not a precision score.
