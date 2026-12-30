# Questions

Written, with `ground-truth.md`, before any agent ran.

- **G1** (miniflux, Go) Which entry points (HTTP routes with method and path, CLI commands, background jobs) can end up running `Storage.RefreshFeedEntries`? Include ones that go through the worker pool.
- **G2** (miniflux, Go) What does `PUT /v1/entries` do, from handler to database? Name the handler, the validation, each function that writes, the table and columns written, and the condition for each write.
- **L1** (lobsters, Ruby) List every non-test place in `app/` that calls `Vote.on`, with file:line, and the HTTP route (or model callback) that leads to it.
- **L2** (lobsters, Ruby) A user upvotes a comment with `POST /comments/:id/upvote`. List everything that is written or triggered as a result (tables, counters, jobs, notifications, caches), with file:line.
- **K1** (koel, PHP) Which HTTP endpoints can lead to `LastfmService::toggleLoveTrack`, and through what chain? Note any step that is asynchronous or conditional.
- **K2** (koel, Vue/TypeScript) List every non-test use of `playlistStore.byId` in the front end, with file:line and the enclosing function or component.
- **A1** (atuin, Rust) List every non-test caller of the history database's `history_count`, with file:line, the enclosing function, and whether deleted rows are counted.
- **A2** (atuin, Rust) What does `atuin kv set` do, from the command to storage? Name each function and each store written, in order.

## Round 3: projects not used before

Written and committed, with their answers, before any round 3 agent ran. graphwine was frozen at 3908ecf.

- **E1** (eShopOnWeb, C#) A signed-in user submits the checkout page (`POST /Basket/Checkout`). What happens, from the page handler to storage? Name each function, each entity written and in what order, and what happens when the basket is empty or the form is invalid.
- **M1** (memos, Go) Which API operations (RPC name and HTTP route) can end up sending the `memos.memo.updated` webhook, through which functions, and under what conditions?
- **V1** (elk, Vue/TypeScript) List every place that can open the publish dialog through `openPublishDialog`, directly or through a helper function, with file:line, the enclosing function or component, and what the user does to trigger it.
- **R1** (mastodon, Ruby) List every non-test place that enqueues `RemovalWorker`, with file:line, and the HTTP route or scheduled job that leads to it.
