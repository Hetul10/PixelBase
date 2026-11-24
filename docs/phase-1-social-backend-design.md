# Phase 1 — Social Activity Backend Design

## Purpose and first delivery

This document defines the backend shape for PixelBase's first social loop:

1. A signed-in user creates a **photo post**.
2. Other users can view it, follow its author, like it, comment on it, or save it.
3. The post has stable media URLs and correct counters.

The first implementation accepts one image per post. The schema deliberately models media separately from posts so a carousel, video, and Stories can be added without replacing the post system.

### In scope now

| Capability | First-version decision |
| --- | --- |
| Photo post | One JPEG, PNG, or WebP image; caption; optional location text |
| Follow | Directed relationship; private accounts are not part of Phase 1 |
| Like | One active like per user and post; repeated like is safe |
| Comment | Flat comments, newest-first cursor pagination; no replies yet |
| Save | Private bookmark; it does not alter public counters |
| Delete | Author can soft-delete their post; its media is removed asynchronously |
| Counts | Materialized counters for fast reads; relationship tables remain the source of truth |

### Explicitly deferred

- Feed ranking, Explore, search, mentions, hashtags, notifications, blocks, reports, and account privacy.
- Multi-image carousels, video upload/playback, and Stories are covered as extension points below, not implemented in this phase.

## Architectural boundary

Keep the current FastAPI application as a modular monolith. PostgreSQL owns all transactional social state; MinIO owns immutable media objects. A worker process handles work that is too slow or failure-prone for an HTTP request.

```text
Browser / future mobile app
        |
        v
FastAPI: auth + validation + transactional writes
   |                    |
   v                    v
PostgreSQL          MinIO / S3-compatible storage
   |                    ^
   v                    |
Durable job table -> worker -> derived images / cleanup
```

Do not introduce separate microservices, Redis, or a message broker before the first loop works. The transactional outbox table below is the durable seam: it can be polled by a simple worker now and published to Celery/Redis later without losing events.

### Deferred RabbitMQ upgrade path

RabbitMQ is deliberately deferred until the Phase 1 post-processing loop is proven with the polling worker. The future change replaces the **polling execution mechanism**, not the transactional outbox guarantee:

```text
Phase 1 now:
PostgreSQL outbox -> polling worker -> media processing

Future RabbitMQ:
PostgreSQL outbox -> outbox publisher/relay -> RabbitMQ queue -> consumer worker -> media processing
```

The API must still write the domain change and its outbox event in the same PostgreSQL transaction. A small publisher claims outbox rows with the existing lease/retry rules, publishes a message containing only the event ID, then marks the outbox row completed. A RabbitMQ consumer loads the event/domain records from PostgreSQL and performs the same idempotent handler currently used by the polling worker. RabbitMQ acknowledgements happen only after the consumer's database transaction succeeds. This preserves crash recovery and avoids the unsafe “database write succeeded but message was lost” failure mode.

Do not add RabbitMQ to Compose or application dependencies during Phase 1. Introduce it in a later messaging/notification phase, retain the current event payload contracts, use durable queues plus a dead-letter queue, and migrate one event type at a time behind a configuration switch. The existing polling worker remains a useful fallback until the RabbitMQ path has been load-tested and observed in production-like conditions.

### Database connection pool and startup readiness

The API and worker share SQLAlchemy's configured database engine. For PostgreSQL, configure an explicit bounded `QueuePool`; do not rely on driver defaults or open a new connection per request.

| Setting | Initial default | Purpose |
| --- | --- | --- |
| `DATABASE_POOL_SIZE` | `5` | Persistent connections per API/worker process. |
| `DATABASE_MAX_OVERFLOW` | `5` | Temporary connections allowed above the base pool during short bursts. |
| `DATABASE_POOL_TIMEOUT_SECONDS` | `30` | Maximum time a request waits for a pool connection before failing clearly. |
| `DATABASE_POOL_RECYCLE_SECONDS` | `1800` | Replaces aged connections before infrastructure idle timeouts commonly do. |
| `DATABASE_POOL_PRE_PING` | `true` | Tests a checked-out connection so stale connections are replaced. |
| `DATABASE_STARTUP_CHECK` | `true` outside tests | Forces one `SELECT 1` checkout/release at API and worker startup. |

The maximum possible connections **per process** is `pool_size + max_overflow`; size it against PostgreSQL's total `max_connections`, including Uvicorn workers, worker processes, migrations, and administration tools. The initial 10-per-process ceiling is deliberately conservative for local development.

On application and worker startup, acquire one connection from the configured pool, run `SELECT 1`, release it, and log pool configuration/status without logging the database URL or credentials. If the configured startup check fails, fail readiness/startup rather than accepting requests that cannot reach PostgreSQL. On controlled shutdown, call `engine.dispose()` so idle connections close cleanly. `get_db()` continues to close each `Session`, which returns its connection to the pool; it does not dispose the pool per request.

SQLite is a test/local compatibility exception: do not pass PostgreSQL `QueuePool` arguments to an in-memory or `StaticPool` test engine. Tests must inject their test engine into both request sessions and the startup checker, or disable only the startup check in the test fixture; they must never accidentally probe the developer/production database.

## Domain modules

Add feature folders rather than expanding `app/users/`:

```text
app/
  posts/          # post, post media, comments, saves, upload/processing service
  social/         # follows and relationship helpers
  activity/       # outbox jobs now; notifications later
  core/            # storage, authentication dependency, configuration
```

Each feature owns `models.py`, `schemas.py`, `service.py`, `router.py`, and tests. Routers only parse HTTP input and return responses. Services own permissions, transactions, and counter changes.

## Data model

All timestamps are UTC `timestamptz`. IDs may remain integer IDs to match `users`; public API IDs should be opaque later if enumeration becomes a concern.

### Tables

| Table | Key columns | Why it exists |
| --- | --- | --- |
| `posts` | `id`, `author_id`, `kind`, `caption`, `location_name`, `status`, `created_at`, `deleted_at` | The public content record and lifecycle owner. `kind` starts as `photo`. |
| `post_media` | `id`, `post_id`, `position`, `media_type`, `original_key`, `display_key`, `thumbnail_key`, `width`, `height`, `duration_ms`, `status` | A post's ordered media assets and processing state. Exactly one row for a Phase 1 post. |
| `follows` | `follower_id`, `following_id`, `created_at` | Directed social graph. Composite primary key makes follow idempotent. |
| `likes` | `user_id`, `post_id`, `created_at` | Source of truth for likes. Composite primary key makes like idempotent. |
| `comments` | `id`, `post_id`, `author_id`, `body`, `created_at`, `deleted_at` | Flat discussion. Soft deletion preserves moderation/audit context and count correction. |
| `saves` | `user_id`, `post_id`, `created_at` | Private source of truth for saved posts. Composite primary key. |
| `user_stats` | `user_id`, `post_count`, `follower_count`, `following_count` | Fast profile counters, recomputable from base tables. |
| `post_stats` | `post_id`, `like_count`, `comment_count`, `save_count` | Fast post counters. `save_count` is internal only unless product later exposes it. |
| `outbox_events` | `id`, `event_type`, `aggregate_type`, `aggregate_id`, `payload_json`, `status`, `attempts`, `available_at`, `locked_at`, `locked_by`, `lease_expires_at`, `last_error`, `completed_at` | Durable hand-off for image processing and future notifications, including a recoverable worker lease. |
| `post_create_idempotency_keys` | `id`, `user_id`, `idempotency_key`, `request_hash`, `state`, `post_id`, `response_status`, `response_json`, `created_at`, `expires_at` | Prevents a client retry from creating a second post after a timeout. |

`post_media` is not premature abstraction: the existing avatar flow already uses object storage; separating media lets post records remain stable while variants and content types evolve.

### Relationship sketch

```text
users 1 --- * posts 1 --- * post_media
  |               |
  |               + --- 1 post_stats
  |
  + --- * follows (follower_id / following_id both point to users)
  + --- * likes -------- * --- posts
  + --- * comments ----- * --- posts
  + --- * saves -------- * --- posts
  + --- 1 user_stats
```

### Required constraints and indexes

- `posts.kind IN ('photo', 'video', 'story')`; Phase 1 permits only `photo` at the API layer.
- `posts.status IN ('draft', 'processing', 'published', 'failed', 'deleted')`.
- `post_media.position >= 0`, unique `(post_id, position)`; `media_type IN ('image', 'video')`.
- `follows` has primary key `(follower_id, following_id)`, a database check `follower_id <> following_id`, and an index `(following_id, created_at DESC)` for follower listing.
- `likes` and `saves` have primary keys `(user_id, post_id)` plus indexes `(post_id, created_at DESC)`.
- `comments` has index `(post_id, created_at DESC, id DESC)`; all post reads filter `deleted_at IS NULL`.
- `posts` has index `(author_id, created_at DESC, id DESC)` and a partial index for published rows: `WHERE status = 'published' AND deleted_at IS NULL`.
- `outbox_events` has indexes `(status, available_at, id)` and `(status, lease_expires_at, id)` for worker claims and expired-lease recovery.
- `post_create_idempotency_keys` has a unique constraint on `(user_id, idempotency_key)` and an index on `expires_at` for retention cleanup. `idempotency_key` is at most 255 characters and `request_hash` is a SHA-256 hex digest.

Use database constraints for every uniqueness rule. Application-level “check then insert” logic alone races under concurrent requests.

### Counter rule

The relationship/content tables are the source of truth; stats tables are a cached projection. For the first implementation, update the base row and its counter in one PostgreSQL transaction. A periodic reconciliation command compares and repairs counters later.

This produces immediate, intuitive results locally while retaining a path to eventual consistency when writes are moved onto a queue at larger scale.

### Exact counter transactions

Every row change and its cached-counter change occur in **one database transaction**. The database write's affected-row count, not a preceding `SELECT`, decides whether the counter changes.

| Operation | Source-table write | Counter update, only when source changed |
| --- | --- | --- |
| Worker publishes a post | Update one processing post/media to `published`/`ready` | Increment the author's `user_stats.post_count` once. |
| Delete published post | Change one published post to `deleted` | Decrement the author's `post_count` once; deleting processing/failed post does not change it. |
| Follow | `INSERT ... ON CONFLICT DO NOTHING` | If one row inserted, increment actor `following_count` and target `follower_count`. |
| Unfollow | `DELETE ... RETURNING` | If one row deleted, decrement those two counts. |
| Like | `INSERT ... ON CONFLICT DO NOTHING` | If one row inserted, increment `post_stats.like_count`. |
| Unlike | `DELETE ... RETURNING` | If one row deleted, decrement `like_count`. |
| Create comment | Insert one non-deleted comment | Increment `comment_count`. |
| Delete comment | Soft-delete only where `deleted_at IS NULL` | If one row updated, decrement `comment_count`. |
| Save / unsave | Conflict-safe insert / `DELETE ... RETURNING` | Increment/decrement internal `save_count` only when the relationship changed. |

Counter updates use a non-negative guarded expression (for example `GREATEST(count - 1, 0)`) as a last defence. A guarded decrement is not a substitute for the affected-row rule. The reconciliation job remains authoritative for repairing any historic/manual drift.

### Post, media, and outbox state machines

The following transitions are the only permitted transitions. A service must verify the old state in its `UPDATE ... WHERE` condition so a duplicate worker or a late retry cannot regress a newer state.

| Record | Allowed transitions | Notes |
| --- | --- | --- |
| Post | `draft -> processing|deleted` (reserved; unused by Phase 1 routes), `processing -> published|failed|deleted`, `published -> deleted`, `failed -> deleted` | `deleted` is terminal. A future explicit retry endpoint may transition `failed -> processing` only after it verifies a retained private source and creates a new outbox event. Phase 1 has no retry endpoint; automatic worker retries happen while the post remains `processing`. |
| Post media | `uploaded -> processing`, `processing -> ready`, `processing -> failed`, `uploaded/processing/ready/failed -> deleted` | `ready` is required before its post can become `published`. The future explicit retry transition is `failed -> processing`. |
| Outbox event | `pending -> processing`, `processing -> pending`, `processing -> completed`, `processing -> failed` | An expired `processing` lease is claimable again; it is not permanently stuck. |

The worker writes variants to deterministic, server-generated keys derived from the existing post/media IDs. If it writes one or both variants and crashes before committing PostgreSQL, the post remains `processing` and is not publicly visible. When its lease expires, another worker reclaims the event, safely overwrites the same private keys, validates both variants, and then commits the media/post state change in one transaction. If the database transaction fails after object writes, those objects remain private and are safe to overwrite on retry; orphan cleanup removes them later. Only after the database commit may temporary-source deletion be attempted, and that deletion is itself retryable.

### Outbox locking, lease, and retry policy

`outbox_events` is a queue implemented in PostgreSQL. A worker must not hold a database transaction open while it downloads or resizes an image.

1. The worker has a generated `worker_id`. In a short transaction it selects one due `pending` event, or one `processing` event with `lease_expires_at <= now()`, using `FOR UPDATE SKIP LOCKED` in PostgreSQL.
2. It atomically sets `status='processing'`, `locked_at=now()`, `locked_by=worker_id`, `lease_expires_at=now()+lease_duration`, increments `attempts`, and commits. SQLite tests may use a serialized fallback because SQLite has no `SKIP LOCKED`.
3. The worker performs storage/image work outside that transaction. If work can run longer than the configured lease, it renews the lease only when `locked_by` still matches its own `worker_id`.
4. On success, in one transaction it applies the domain state change, sets the event `completed`, records `completed_at`, and clears lease fields.
5. On a retryable failure before the maximum attempt count, it sets the event back to `pending`, records a sanitized `last_error`, clears lease fields, and sets `available_at` with bounded exponential backoff (for example 5 s, 10 s, 20 s, capped at 5 min). Do not store credentials, media bytes, or user captions in `last_error`.
6. At the maximum attempt count, it sets `status='failed'`, keeps the sanitized error, clears the lease, and marks the related post/media `failed` when the event is a media-processing event. Operators can inspect or explicitly requeue failed events later.

An event with an expired lease is safe to reclaim because handlers must be idempotent. This strategy covers a process crash, machine restart, and a worker that dies after writing objects but before a database commit.

### Post creation idempotency

`POST /posts` requires an `Idempotency-Key`. The `post_create_idempotency_keys` row is an explicit durable request record, not an in-memory cache.

1. The API normalizes caption/location and computes `request_hash` from those values plus the SHA-256 of the bounded upload bytes.
2. Before storage upload, it inserts `(user_id, idempotency_key, request_hash, state='in_progress')` in a short transaction. The unique constraint is the concurrency gate.
3. On a uniqueness conflict, a different `request_hash` returns `409`. The same hash with `state='completed'` returns the persisted `response_status` and `response_json` verbatim. The same hash with `state='in_progress'` returns `409` with `Post creation is already in progress`; it never uploads a second object.
4. After temporary-object storage succeeds, the post, media, stats, outbox row, `post_id`, and completed `202` response are committed together. The idempotency row becomes `completed` in that transaction.
5. If upload or database creation fails, clean up the temporary object best-effort and remove the in-progress claim (or mark it failed with a short expiry) so the same valid request can be retried. Do not retain a fake successful response.
6. Retain completed records for a configured period (initially 24 hours), then remove them with a scheduled cleanup. They are not an audit log.

### Foreign keys, deletion, and retention

Soft deletion is the normal Phase 1 post lifecycle. Database cascades apply only when a later retention job hard-deletes the parent row.

| Child table / reference | Foreign-key action | Phase 1 retention rule |
| --- | --- | --- |
| `posts.author_id -> users.id` | `RESTRICT` | Account deletion is out of scope; do not orphan content accidentally. |
| `post_media.post_id`, `post_stats.post_id -> posts.id` | `CASCADE` on hard delete | Keep rows while the post is soft-deleted so cleanup/reconciliation can inspect them; hard-delete only after media cleanup and the configured retention period. |
| `likes.post_id`, `saves.post_id -> posts.id` | `CASCADE` on hard delete | Relations disappear with a permanently purged post; until then they remain source data but public queries exclude the post. |
| `comments.post_id -> posts.id` | `CASCADE` on hard delete | Retain soft-deleted comments while the post is retained; comments are excluded from reads/counts after deletion. |
| `likes.user_id`, `saves.user_id`, `comments.author_id`, `follows.* -> users.id` | `RESTRICT` | Account deletion policy is deferred; retain social/audit data rather than silently destroying it. |
| `user_stats.user_id -> users.id` | `CASCADE` | It is a recomputable cache and has no independent retention value. |
| `post_create_idempotency_keys.user_id -> users.id` | `CASCADE` | Ephemeral retry-protection data; remove at expiry or with its user. |
| `outbox_events.aggregate_id` | No database FK | It is polymorphic for future aggregates. Retain completed/failed events for a short operational period; do not hard-delete a post until its media-cleanup event is completed. |

When a post is soft-deleted, no relationship rows are immediately deleted. A retention worker first confirms its cleanup event completed, then after the configured retention period hard-deletes the post; child rows with `CASCADE` are removed atomically by PostgreSQL. Failed cleanup events block permanent purge and remain operational work, not public content.

## Media storage and photo publishing

### Object key convention

Use generated UUIDs, never a filename supplied by the client:

```text
posts/{post_id}/{media_id}/original.{extension}
posts/{post_id}/{media_id}/display.webp
posts/{post_id}/{media_id}/thumb.webp
```

Uploads first land under `uploads/{upload_uuid}/source` and are private. The worker either moves the retained original to the permanent key or deletes the temporary source after it has written the derived variants. Only durable object keys are persisted. API responses expose an application media endpoint initially (or a short-lived pre-signed URL later), not the raw bucket path. This keeps MinIO private and makes a CDN migration possible.

### Accepted photo contract

- Types: JPEG, PNG, WebP.
- Default maximum request size: 10 MB. Make it configuration, not a magic constant.
- Inspect magic bytes and decode with an image library; do not trust `Content-Type` or the extension.
- Strip EXIF metadata, including GPS location.
- Reject corrupt images and dimensions outside documented bounds; protect image decoding against decompression bombs.
- Produce a normalized display WebP plus thumbnail. Preserve the original only if product needs future reprocessing; otherwise discard it after a successful derived variant is written.

### Upload security checklist

An uploaded file is untrusted input. It must not become visible merely because it reached storage.

- **Allowlist, do not blocklist:** accept only JPEG, PNG, and WebP after checking their file signatures *and* successfully decoding them. Reject SVG, GIF, HTML, PDFs, archives, and every unknown type. SVG is excluded because it can contain active/script-like content.
- **Never trust client metadata:** ignore the filename and browser-provided `Content-Type` when deciding whether a file is safe. Generate all storage keys with server-side UUIDs; never place an original filename in an object key or response header.
- **Bound resource use:** enforce a configurable byte-size limit (initially 10 MB), maximum width/height, maximum total pixels, and image-processing timeouts. Decode and resize in a worker with memory/CPU limits to defend against decompression bombs and malformed-image parser attacks.
- **Normalize before publish:** decode the source, remove all metadata (especially EXIF GPS/camera data), and re-encode the display and thumbnail variants. Only these generated variants may be public. The raw original stays private or is discarded after processing succeeds.
- **Keep storage private:** put temporary uploads under a private `uploads/` prefix, use bucket credentials only from backend/worker configuration, and never expose a public MinIO bucket or an arbitrary object-read route. Return an application media URL now, or a short-lived signed URL later.
- **Verify object ownership:** the API must record the server-generated temporary key and only process that recorded key. A user cannot submit an arbitrary storage key for processing, viewing, retrying, or deletion.
- **Protect the endpoint:** require authentication, enforce per-user and per-IP post limits, cap concurrent uploads, and require an `Idempotency-Key` for post creation. Return a generic validation error rather than internal parser or storage details.
- **Isolate failures:** processing has explicit timeout/retry limits and marks the post `failed` after exhaustion. Failed, processing, and deleted posts are visible only to their author; worker errors must not make the original file public.
- **Clean up safely:** delete temporary/orphaned uploads after a grace period and queue deletion of published-media objects after a post is removed. Log actor ID, object ID, size, type, and outcome—but never media bytes, filenames if sensitive, credentials, or tokens.
- **Production hardening:** add malware scanning before publish when deploying beyond a local learning environment. Image decode/re-encode is a valuable containment step, but it is not antivirus scanning.

### Publishing flow

```text
1. Client POSTs multipart image + caption to /posts.
2. API authenticates, validates caption and lightweight file limits.
3. API streams the file to a temporary/private upload key. If this fails, no
   database row is created.
4. In ONE DB transaction, API creates posts(status=processing),
   post_media(status=uploaded), and an outbox `post.media_process_requested`
   event that references the stored object; it then returns 202.
5. Worker claims the outbox event, validates/decode the stored file, creates
   display + thumbnail variants, and atomically marks media and post `published`.
6. If processing fails, worker marks the post `failed`; the author can retry
   or delete it. A failed post is never visible to other users.
```

If the database transaction fails after storage succeeds, the API attempts a best-effort temporary-object delete; a scheduled orphan-upload cleanup job removes any remaining `uploads/` objects after a short grace period. This is preferable to an event that can race ahead of the actual upload.

For the first small deployment, multipart upload through FastAPI is simpler than pre-signed uploads. Move to a two-step pre-signed upload only when API instances become the bandwidth bottleneck. That future endpoint would create an upload intent, then finalize it after verifying the uploaded object.

### Why publish after processing

Publishing only after display media exists prevents blank posts in profiles and feeds. The client can poll `GET /posts/{id}` after its `202` response; WebSocket status updates can be added later without changing the state machine.

## Social write flows

### Follow / unfollow

```text
POST /users/{username}/follow
  -> reject self-follow and missing/deleted target
  -> INSERT follows ... ON CONFLICT DO NOTHING
  -> increment both user_stats counters only if a row was inserted
  -> add outbox `follow.created` event only when inserted

DELETE /users/{username}/follow
  -> DELETE follows ... RETURNING
  -> decrement stats only if a row was deleted; clamp/reconcile if needed
```

Both requests are idempotent: following an already-followed user and unfollowing an already-unfollowed user still yield the current relationship state with HTTP 200/204.

### Like / unlike

```text
PUT    /posts/{post_id}/like  -> insert unique (user_id, post_id), increment post_stats if inserted
DELETE /posts/{post_id}/like  -> delete the pair, decrement post_stats if deleted
```

Use `PUT` because the target state is “liked,” which naturally makes retries safe. The response includes `liked_by_viewer` and the current `like_count`. Do not trust a client-provided count.

### Comment / delete comment

```text
POST   /posts/{post_id}/comments -> create comment, increment counter, outbox event
DELETE /comments/{comment_id}    -> author (or future moderator) soft-deletes, decrement counter once
```

Phase 1 comments are flat. When replies are needed, add nullable `parent_comment_id` and a depth constraint, but do not expose nesting until pagination and moderation rules are designed.

### Save / unsave

```text
PUT    /posts/{post_id}/save
DELETE /posts/{post_id}/save
GET    /me/saved?cursor=...
```

Saved posts are private. The baseline should not create a notification or display public save counts.

## API contract surface

All routes use `/api/v1`, JWT authentication, and FastAPI response schemas. List endpoints use cursor pagination, not offset pagination, because new posts/comments continuously arrive.

| Method and route | Responsibility | Notes |
| --- | --- | --- |
| `POST /posts` | Begin photo post creation | multipart; returns `202` and processing post |
| `GET /posts/{post_id}` | Read one published post | author can also read own processing/failed post |
| `DELETE /posts/{post_id}` | Soft-delete author's post | returns `204`; queues media cleanup |
| `GET /users/{username}/posts?cursor=` | Profile grid/list | only published posts for other viewers |
| `PUT/DELETE /posts/{post_id}/like` | Set or clear viewer like | idempotent |
| `POST /posts/{post_id}/comments` | Create comment | 1–1,000 characters initially |
| `GET /posts/{post_id}/comments?cursor=` | List comments | newest-first initially |
| `DELETE /comments/{comment_id}` | Delete own comment | soft delete |
| `PUT/DELETE /posts/{post_id}/save` | Set or clear save | private |
| `GET /me/saved?cursor=` | Saved posts | private |
| `POST/DELETE /users/{username}/follow` | Set or clear follow | idempotent |
| `GET /users/{username}/followers?cursor=` | List followers | cursor-paginated |
| `GET /users/{username}/following?cursor=` | List followed accounts | cursor-paginated |

### Read shape

Return the viewer-specific fields with public data so the frontend does not make an extra request per card:

```json
{
  "id": 42,
  "kind": "photo",
  "status": "published",
  "caption": "Sunset",
  "author": {"id": 7, "username": "maya", "avatar_url": "..."},
  "media": [{"position": 0, "display_url": "...", "thumbnail_url": "...", "width": 1080, "height": 1350}],
  "counts": {"likes": 12, "comments": 3},
  "viewer": {"liked": false, "saved": false, "follows_author": true},
  "created_at": "2026-11-24T10:30:00Z"
}
```

Query viewer state with batched joins/subqueries for a list page—never one SQL query per post.

## Authorization, reliability, and abuse controls

- Reuse `get_current_user` for all mutations. Ownership checks happen in services, not the frontend.
- Only authors may delete their posts/comments; a moderator role can be introduced separately later.
- Hide deleted, failed, and processing posts from everyone except their author.
- Cap photo creation, follows, likes, comments, and saves per user/IP in a configurable window. Start with application-level limits; move to Redis only when multiple API processes require a shared limiter.
- Treat client retries and double-clicks as normal: write endpoints must be idempotent or accept an idempotency key for post creation.
- Post creation should accept an `Idempotency-Key` header. Store its request hash and result per user so a network retry cannot create two posts.
- Validate and normalize captions; render text safely in clients. Store plain text, not HTML.
- Log request ID, actor ID, target ID, action, latency, and result. Never log access tokens, media bytes, or captions if logs are shared outside development.
- A worker may receive an event more than once; it must inspect the post/media state and safely no-op after successful processing.

## Delete and retention lifecycle

`DELETE /posts/{id}` updates `posts.deleted_at` and `status='deleted'` transactionally, removes it from every public query immediately, and creates an outbox cleanup event. The worker deletes media objects and can hard-delete dependent relationship rows after a retention period. This avoids a broken page when storage deletion succeeds but a database transaction fails (or vice versa).

## Future-compatible additions

### Video (Phase 4)

Keep `posts.kind='video'` and `post_media.media_type='video'`. Add an upload-intent/table for multipart chunk tracking; the worker transcodes the original to HLS plus preview image, then persists a manifest key and rendition metadata. The post lifecycle and API response remain the same: it is `processing` until a playable rendition is ready.

### Stories (Phase 3)

Stories should use a distinct `stories` table rather than overloading normal posts with expiry semantics. It can still share `post_media` or a general `media_assets` table. Add `expires_at`, an index on it, a scheduled expiration job, viewer records, and story-specific read authorization. A Story event may link to a normal post, but it should not appear in the permanent profile grid or post feed.

### Notifications (Phase 3)

`follow.created`, `post.liked`, and `comment.created` outbox events become input to a notification worker. Deduplicate per actor/recipient/object/time bucket and never let a notification outage roll back social writes.

### Feed and scale (Phase 2)

First use fan-out-on-read: query recent posts from followed author IDs, ordered by cursor. It is simple and correct for a learning project. Cache only after measuring. When high-follower accounts make fan-out writes expensive, use a hybrid: fan out regular accounts and pull celebrity content at read time. This decision is intentionally postponed until actual feed data exists.

## Implementation order and acceptance checks

1. Configure the bounded PostgreSQL connection pool and fail-fast database startup check, with test-safe engine injection.
2. Add migrations and ORM models for posts, media, stats, outbox, and post-creation idempotency; register models with Alembic.
3. Build photo upload plus a testable processing service; add a worker command that polls outbox rows.
4. Ship post read/delete/profile-post listing with cursor pagination.
5. Add follows and `user_stats` with concurrent/idempotency tests.
6. Add likes, comments, and saves with counter-correctness tests.
7. Add rate limits, structured action logs, counter reconciliation, and end-to-end tests against MinIO.

The Phase 1 slice is complete when:

- a valid photo goes from upload to `published` and has display/thumbnail variants;
- invalid or failed media is never publicly visible;
- concurrent duplicate follows/likes leave exactly one source row and correct counters;
- deleting a post immediately removes it from public reads and eventually cleans its objects;
- list APIs remain stable while new rows are created; and
- the architecture can add video and Stories without changing the post ownership, social graph, or event-delivery guarantees.
