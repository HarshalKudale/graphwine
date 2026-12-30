# Ground truth

Read from the source with grep only, before any agent ran. An answer is *complete* with every numbered item, *partial* with one or more missing or wrong.

**G1** RefreshFeedEntries (storage/entry.go:331) <- handler.RefreshFeed (reader/handler/handler.go:335) <-
1. PUT /v1/feeds/{feedID}/refresh 2. POST /feed/{feedID}/refresh 3. CLI refresh-feeds (cli/refresh_feeds.go:55)
4. worker (worker/worker.go:48), fed by Pool.Push from: PUT /v1/feeds/refresh, PUT /v1/categories/{categoryID}/refresh, POST /feeds/refresh, POST /category/{categoryID}/feeds/refresh, POST /category/{categoryID}/entries/refresh, and the scheduler (cli/scheduler.go:48).

**G2** 1. setEntryStatusAndStarredHandler (api/entry_handlers.go:175) 2. ValidateEntriesStatusAndStarredUpdateRequest: IDs not empty, status or starred given, status read/unread
3. status != "" -> SetEntriesStatus: entries.status, changed_at 4. starred != nil -> SetEntriesStarredState: entries.starred, changed_at. Two separate statements.

**L1** 1. comments_controller.rb:238 unvote, :252 upvote, :274 flag 2. stories_controller.rb:408 unvote, :418 upvote, :436 flag 3. story.rb:765 record_initial_upvote, after_create. (comment.rb:487 is only a comment.)

**L2** 1. votes row (vote.rb:118) 2. author's users.karma unless own comment 3. comments.score/flags/confidence (comment.rb:362) 4. story comments_count/last_comment_at (story.rb:1044) 5. topic cached columns, if any (topic.rb:263)
6. ModNotification.notice_comment, only at 2+ flags 7. HotspotIndexJob, only if flags changed 8. after_action refill_story_page_cache (application_controller.rb:129). Nothing happens if the vote is unchanged.

**K1** 1. POST favorites/toggle -> FavoriteController::toggle 2. POST interaction/like -> ToggleLikeSongController 3. both -> FavoriteService::toggleFavorite -> SongFavoriteToggled, only for a Song
4. -> LoveTrackOnLastfm (queued listener), only if scrobbleable and Last.fm connected. The batch endpoints use batchToggleLoveTracks and are wrong here.

**K2** 1. ManageItems.vue:73 2. ManageItems.vue:87 3. PlaylistScreen.vue:259 4. useDragAndDrop.ts:204 5. useDragAndDrop.ts:237 6. playableStore.ts:314

**A1** 1. sync.rs:120 (true) 2. sync.rs:151 (true) 3. setup.rs:445 Found::detect (false) 4. search/interactive.rs:2075 (false). Test helpers do not count.

**A2** 1. kv::Cmd::run (loads key, host id, opens kv db); empty namespace rejected; value from argument or stdin 2. KvStore::set 3. push_record: last() for the index, encrypt, SqliteStore push to the record store 4. then kv_db.save to the kv database

## Added after the runs (not used for grading)

The agents found true things this key had missed. Checked in the source:
- **G2** the auth middleware also writes `users.last_login_at` (api/middleware.go:78, :185) and `api_keys.last_used_at` (:79) before the handler.
- **K2** `playlistStore.update` calls the same method as `this.byId` (stores/playlistStore.ts:166).
- **A2** a first run also writes the key file and the host id (meta.db) if they are missing.
