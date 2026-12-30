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

## Round 3

**E1** (src/) 1. CheckoutModel.OnPost (Web/Pages/Basket/Checkout.cshtml.cs:43), [Authorize] 2. SetBasketModelAsync -> GetOrCreateBasketForUser (adds an empty Basket if the user has none) 3. invalid form -> BadRequest, nothing below runs
4. BasketService.SetQuantities: updates quantities, removes items at 0, UpdateAsync(basket) 5. OrderService.CreateOrderAsync: loads basket and catalog items, AddAsync(order) with its items 6. BasketService.DeleteBasketAsync: DeleteAsync(basket) 7. empty basket -> EmptyBasketOnCheckoutException, caught, redirect to /Basket/Index: no order, basket kept (SetQuantities has already saved) 8. success -> redirect to Success.

**M1** (server/api/) 1. UpdateMemo, PATCH /api/{memo.name=memos/*} (memo_service.go:351) 2. SetMemoAttachments, PATCH /api/{name=memos/*}/attachments (memo_attachment_service.go:21, :60) 3. SetMemoRelations, PATCH /api/{name=memos/*}/relations (memo_relation_service.go:15, :50)
4. they call dispatchMemoUpdatedSideEffects -> DispatchMemoUpdatedWebhook -> dispatchMemoRelatedWebhook -> webhook.PostAsync 5. when someone other than the creator edits: UpdateMemo -> finishDelegatedMemoUpdate -> dispatchMemoUpdatedWebhookAsCreator (memo_service.go:542), and dispatchMemoRelatedWebhook switches to the same function for the other two (memo_service_webhooks.go:98) 6. only if the memo's creator has webhooks; as-creator also needs the creator active and able to read the memo. Creating, deleting or commenting sends other events and is wrong here.

**V1** (app/) 1. plugins/magic-keys.client.ts:36 defaultPublishDialog, the `c` key when signed in and not typing 2. pages/intent/post.vue:9, opening the intent/post page 3. StatusActionsMore.vue:102 delete and re-draft 4. StatusActionsMore.vue:117 reply (when not on the details view) 5. StatusActionsMore.vue:122 editStatus 6. mentionUser (composables/masto/statusDrafts.ts:195) from StatusActionsMore.vue:288 and AccountMoreButton.vue:89 7. privateMentionUser (statusDrafts.ts:201) from AccountMoreButton.vue:96.

**R1** (app/) 1. api/v1/statuses_controller.rb:88 destroy, DELETE /api/v1/statuses/:id 2. api/v1/statuses/reblogs_controller.rb:30 destroy, POST /api/v1/statuses/:status_id/unreblog 3. models/admin/moderation_action.rb:58 handle_delete!, POST to the account's moderation action (admin/accounts/moderation_actions_controller.rb:28), type delete 4. services/account_statuses_cleanup_service.rb:18 <- Scheduler::AccountsStatusesCleanupScheduler (every minute) 5. workers/scheduler/user_cleanup_scheduler.rb:31 <- Scheduler::UserCleanupScheduler (daily). Direct RemoveStatusService calls are not enqueues.

## Added after the runs (not used for grading)

The agents found true things this key had missed. Checked in the source:
- **G2** the auth middleware also writes `users.last_login_at` (api/middleware.go:78, :185) and `api_keys.last_used_at` (:79) before the handler.
- **K2** `playlistStore.update` calls the same method as `this.byId` (stores/playlistStore.ts:166).
- **A2** a first run also writes the key file and the host id (meta.db) if they are missing.
- **R1** a one-off migration also enqueues it: db/post_migrate/20190519130537_remove_boosts_widening_audience.rb:19 (`push_bulk`). All three tools found it.
