# Phase 1: Agent-Ready Implementation Breakdown

## Purpose

This document divides the Phase 1 social-content backend into small, well-bounded tasks that can be assigned to lower-reasoning coding agents. It is an implementation plan, not a second product design. The source of truth for behaviour remains [Phase 1 Social Activity Backend Design](phase-1-social-backend-design.md).

The project is a FastAPI modular monolith using SQLAlchemy, Alembic, PostgreSQL in development, SQLite in tests, MinIO for object storage, and synchronous service functions. Preserve those choices in this phase.

## Definition of Phase 1

A signed-in user can upload one valid image and receive a processing post. A worker produces a display image and thumbnail, then publishes the post. Users can view published posts, follow/unfollow authors, like/unlike posts, add/delete flat comments, and save/unsave posts. Counters remain correct when a request is repeated. Deleted posts vanish from public reads immediately and their media is eventually removed.

Not included: feeds, ranking, stories, videos, replies to comments, private accounts, notifications, Redis, Celery, a public MinIO bucket, malware scanning, and frontend work.

### Deferred messaging note

Do not add RabbitMQ in any Phase 1 packet. After the polling worker and its idempotent handlers are proven, RabbitMQ may replace polling execution with `outbox publisher -> RabbitMQ -> consumer worker`. PostgreSQL outbox writes remain mandatory so database changes and event records are committed together. See the “Deferred RabbitMQ upgrade path” in `phase-1-social-backend-design.md` before planning that migration.

## Project facts agents must not rediscover

| Topic | Existing project decision |
| --- | --- |
| API prefix | All application routes start with `/api/v1`. |
| Authentication | Import `get_current_user` from `app.users.router`; it returns the authenticated `User`. |
| Database dependency | Import `get_db` from `app.core.database`. It provides a synchronous SQLAlchemy `Session`. |
| ORM base | All models inherit `app.core.database.Base`. |
| Migration workflow | Every schema change needs a handwritten Alembic migration under `alembic/versions/`. `alembic/env.py` must import each model module so autogeneration and metadata see it. |
| Tests | Tests use in-memory SQLite and `Base.metadata.create_all`. New PostgreSQL-only SQL must have a SQLite-compatible implementation or be isolated to production migration SQL. |
| Storage | `app.core.storage` already owns the private MinIO/S3 client. Add narrowly named helpers there; do not create a second client elsewhere. |
| API layering | `router.py` parses HTTP and dependencies; `service.py` owns permissions, transactions, and counter changes; `schemas.py` owns request/response shapes. |
| Existing user model | `User.id` is an integer. Do not change it, the auth routes, or existing profile/avatars. |
| Existing test command | `pytest -q` from the repository root. |

## Shared implementation rules

Every agent must follow these rules. They avoid integration defects that smaller agents commonly introduce.

1. Work only inside the task's **Allowed files**. If another file is genuinely required, stop and report it rather than editing it silently.
2. Do not edit an existing Alembic migration. Create one new, correctly chained migration.
3. Use database uniqueness constraints for `follows`, `likes`, and `saves`. Never implement idempotency with “query, then insert” alone.
4. Services make exactly one transaction per successful write. On an error after calling `db.add`, use `db.rollback()` before raising an HTTP error.
5. ORM model fields use `Mapped[...]` and `mapped_column`, matching `app/users/models.py`.
6. Route responses use Pydantic response models; never return a raw ORM relationship graph.
7. All routes that read or mutate user-owned content require `get_current_user`. Permission checks happen in services, never only in the router or frontend.
8. Never expose an S3/MinIO object key, bucket name, storage credentials, original filename, or original upload URL in a response.
9. All timestamps are UTC-aware at the database/API boundary. Use `DateTime(timezone=True)` and `datetime.now(UTC)` where application time is needed.
10. Do not add Celery, Redis, a background FastAPI task, or a new web framework. The `outbox_events` table plus a polling command is Phase 1's job mechanism.
11. Do not remove, rename, or regress existing auth/profile endpoints. Before handoff, run the full test suite.

## Shared contracts (freeze these before implementation)

The first agent to add these types is the owner of the contract. Later agents import them instead of making lookalike versions.

### Status values

| Field | Allowed values | Meaning |
| --- | --- | --- |
| `posts.kind` | `photo`, `video`, `story` | Only `photo` is accepted by Phase 1 routes. The other values exist solely for future migrations. |
| `posts.status` | `processing`, `published`, `failed`, `deleted` | A post becomes publicly readable only at `published`. |
| `post_media.media_type` | `image`, `video` | Phase 1 creates only `image`. |
| `post_media.status` | `uploaded`, `processing`, `ready`, `failed`, `deleted` | Worker transitions upload to ready or failed. |
| `outbox_events.status` | `pending`, `processing`, `completed`, `failed` | The worker claims due pending events and safely reclaims expired processing leases. |

### Database entities and minimum fields

All IDs are integer primary keys except relationship tables, which have composite primary keys.

| Entity | Required fields |
| --- | --- |
| `Post` | `id`, `author_id`, `kind`, `caption` nullable, `location_name` nullable, `status`, `created_at`, `deleted_at` nullable |
| `PostMedia` | `id`, `post_id`, `position`, `media_type`, `original_key` nullable, `display_key` nullable, `thumbnail_key` nullable, `width` nullable, `height` nullable, `duration_ms` nullable, `status`, `created_at` |
| `PostStats` | `post_id` primary key, `like_count`, `comment_count`, `save_count` |
| `UserStats` | `user_id` primary key, `post_count`, `follower_count`, `following_count` |
| `Follow` | `follower_id`, `following_id`, `created_at` |
| `Like` | `user_id`, `post_id`, `created_at` |
| `Comment` | `id`, `post_id`, `author_id`, `body`, `created_at`, `deleted_at` nullable |
| `Save` | `user_id`, `post_id`, `created_at` |
| `OutboxEvent` | `id`, `event_type`, `aggregate_type`, `aggregate_id`, `payload_json`, `status`, `attempts`, `available_at`, `locked_at` nullable, `locked_by` nullable, `lease_expires_at` nullable, `last_error` nullable, `created_at`, `completed_at` nullable |
| `PostCreateIdempotencyKey` | `id`, `user_id`, `idempotency_key`, `request_hash`, `state`, `post_id` nullable, `response_status` nullable, `response_json` nullable, `created_at`, `expires_at` |

Use `JSON` for `payload_json` and `response_json`. Numeric counter columns are non-nullable integers with a server/application default of `0`.

### Non-negotiable lifecycle rules

- Posts: `draft -> processing|deleted` (reserved and unused by Phase 1 routes), `processing -> published|failed|deleted`, `published -> deleted`, `failed -> deleted`; `deleted` is terminal. A future explicit retry route may perform `failed -> processing`, but Phase 1 automatic retries keep the post in `processing`.
- Media: `uploaded -> processing -> ready|failed`; any non-deleted media can transition to `deleted`. A future explicit retry may move `failed -> processing` only if its private source remains available.
- Outbox: `pending -> processing -> completed|failed|pending`. `processing -> pending` is a retry. A `processing` row with an expired lease can be reclaimed.
- All state transitions must include the expected old state in the SQL `WHERE` clause. Never allow a late worker to overwrite a published or deleted state.
- Variant keys are deterministic from post/media IDs. If a worker crashes after writing them but before its DB transaction commits, the post is still private; a reclaimed job overwrites/validates the same keys and commits state safely.

### Exact counter rule

Use the write's affected row count in the same transaction: an inserted follow/like/save increments once; a deleted relation decrements once; a soft-deleted comment decrements only when it was previously active. The worker increments `post_count` only when it publishes a post; delete decrements it only when it deletes a published post. Guard decrements at zero, then rely on reconciliation to repair any historical drift.

### Foreign-key and retention rule

Use `RESTRICT` for user-owned social/content references because account deletion is out of scope. Use `CASCADE` from a hard-deleted post to post media, stats, likes, saves, and comments, but do not hard-delete during normal API deletion: soft-delete first, clean media, retain, then purge. `UserStats` and post-create idempotency records can cascade from users because they are recomputable/ephemeral. `OutboxEvent.aggregate_id` has no FK because it is polymorphic; do not purge a post before its media-cleanup event completes.

### Public post response shape

All post read/list endpoints return this logical shape. Fields may be `null` only where stated.

```json
{
  "id": 42,
  "kind": "photo",
  "status": "published",
  "caption": "Sunset",
  "location_name": null,
  "author": {"id": 7, "username": "maya", "avatar_url": "/api/v1/profile/avatar/..."},
  "media": [{"position": 0, "display_url": "/api/v1/media/posts/.../display.webp", "thumbnail_url": "/api/v1/media/posts/.../thumb.webp", "width": 1080, "height": 1350}],
  "counts": {"likes": 12, "comments": 3},
  "viewer": {"liked": false, "saved": false, "follows_author": true},
  "created_at": "2026-11-24T10:30:00Z"
}
```

`save_count` is never included in public output. A processing/failed post may be read only by its author; other callers receive `404`, not `403`.

### Cursor contract

All list cursors use a URL-safe base64 encoding of this JSON object:

```json
{"created_at":"2026-11-24T10:30:00+00:00","id":42}
```

Ordering is `created_at DESC, id DESC`. The next page predicate is:

```text
created_at < cursor.created_at
OR (created_at = cursor.created_at AND id < cursor.id)
```

Every list response is `{ "items": [...], "next_cursor": "... or null" }`. Reject an invalid cursor with `422` and the detail `Invalid cursor`.

### Route status contract

| Route | Success | Required error behaviour |
| --- | --- | --- |
| `POST /api/v1/posts` | `202` | `400` missing/invalid idempotency key; `413` too large; `415` unsupported image; `422` bad caption/location; `503` storage unavailable |
| `GET /api/v1/posts/{id}` | `200` | `404` missing/not visible |
| `DELETE /api/v1/posts/{id}` | `204` | `404` missing/not visible; do not reveal an existing post to a non-author |
| `PUT /api/v1/posts/{id}/like` | `200` | `404` missing/not published |
| `DELETE /api/v1/posts/{id}/like` | `200` | `404` missing/not published |
| `POST /api/v1/posts/{id}/comments` | `201` | `404` missing/not published; `422` body outside 1–1000 chars |
| `DELETE /api/v1/comments/{id}` | `204` | `404` missing/already deleted/not owned |
| `PUT` or `DELETE /api/v1/posts/{id}/save` | `200` | `404` missing/not published |
| `POST /api/v1/users/{username}/follow` | `200` | `400` self-follow; `404` missing target |
| `DELETE /api/v1/users/{username}/follow` | `204` | `404` missing target |

All mutating routes require a valid bearer token and otherwise return the existing auth layer's `401` response.

## Integration order

Do not start tasks only by numeric order. Use these waves so an agent is never guessing a missing interface.

```text
Wave 0:  J (database pool/startup readiness)
Wave 1:  A (model/migration contract)
Wave 2:  B (schemas/query helpers)     C (storage/media primitives)
Wave 3:  D (outbox worker)             E (post create/read/delete)
Wave 4:  F (follows)                   G (likes/comments/saves)
Wave 5:  H (media delivery)             I (reconciliation, rate limits, final E2E)
```

J must merge first because all later API/worker work requires predictable database readiness. Wave 3 requires A, B, and C. D and E may proceed together once those are merged. Wave 4 requires E because social actions need the canonical “published post” lookup. H requires C and E. I is last because it tests and hardens the assembled system.

## Task packets

Each packet below is intentionally small enough for one agent. “Done” means all listed tests pass, not merely that files exist.

---

## J. Database connection pool and startup readiness

**Goal:** Make PostgreSQL connection use explicit, bounded, observable, and checked at API/worker startup without breaking isolated SQLite tests.

**Depends on:** nothing. Complete before A.

**Allowed files:**

- `app/core/config.py`
- `app/core/database.py`
- `app/main.py`
- `tests/test_database_pool.py`
- `tests/conftest.py` (only if required to inject the same test engine into startup readiness)

**Steps:**

1. Add these overrideable settings with the frozen defaults: `database_pool_size=5`, `database_max_overflow=5`, `database_pool_timeout_seconds=30`, `database_pool_recycle_seconds=1800`, `database_pool_pre_ping=True`, and `database_startup_check=True` outside the test fixture.
2. For PostgreSQL URLs, construct the SQLAlchemy engine with a bounded `QueuePool`, `pool_size`, `max_overflow`, `pool_timeout`, `pool_recycle`, and `pool_pre_ping`. Do not log the database URL or credentials.
3. Keep SQLite support correct. An in-memory SQLite test engine uses its existing `StaticPool`; do not send PostgreSQL pool arguments to it.
4. Implement `check_database_connection(engine_override=None)`: acquire one connection, execute `SELECT 1`, release it, and return/record only safe pool status. This must use the supplied engine in tests instead of a hidden global production engine.
5. During FastAPI startup, when the configuration check is enabled, run this readiness check before declaring the app ready. During controlled shutdown, dispose the application engine. The worker startup must call the same check before polling.
6. Ensure `get_db()` still closes its `Session` per request so the connection returns to the pool; it must not dispose the pool per request.
7. Update the test fixture only as necessary so `TestClient` startup never probes the developer or production database. Do not disable startup checking in normal local/production configuration merely to make tests pass.

**Do not:** create a connection per request, open the whole pool eagerly, add a third-party pooling library, use a raw password/DSN in logs, or alter existing authentication behaviour.

**Acceptance tests:**

- A PostgreSQL-engine construction test asserts the configured pool size, max overflow, timeout, recycle, and pre-ping options.
- A readiness test uses a supplied SQLite test engine and proves `SELECT 1` succeeds and returns the connection to its pool.
- A failed readiness query raises a clear startup/readiness failure, without exposing a DSN or credentials.
- Existing `TestClient` tests run with their isolated in-memory engine and make no connection to the configured development database.
- `pytest -q` passes.

**Handoff:** Report settings names/defaults, database helper signatures, startup/shutdown hook location, and how the test fixture injects its engine.

---

## A. Social data model and migration contract

**Goal:** Create all Phase 1 ORM models and one migration that safely creates the tables, constraints, and indexes.

**Depends on:** nothing.

**Allowed files:**

- `app/posts/__init__.py`
- `app/posts/models.py`
- `app/social/__init__.py`
- `app/social/models.py`
- `app/activity/__init__.py`
- `app/activity/models.py`
- `alembic/versions/<new_revision>_add_phase_1_social_tables.py`
- `alembic/env.py`
- `app/main.py` (model imports only; do not add routes)
- `tests/test_phase1_models.py`

**Steps:**

1. Create the three feature packages and model files.
2. Define `Post`, `PostMedia`, `PostStats`, and `PostCreateIdempotencyKey` in `app.posts.models`.
3. Define `Follow`, `Like`, `Comment`, `Save`, and `UserStats` in `app.social.models`.
4. Define `OutboxEvent` in `app.activity.models`.
5. Apply the frozen foreign-key policy: `RESTRICT` for user-owned social/content rows; `CASCADE` from hard-deleted posts to post media/stats/likes/saves/comments; `CASCADE` for `user_stats` and idempotency from a user; no FK for polymorphic outbox aggregate IDs. `post_stats` and `user_stats` use the parent ID as primary key.
6. Add every constraint/index listed in the design document: composite primary keys, no self-follow check, unique media position, post/profile/comment ordering indexes, unique `(user_id, idempotency_key)`, idempotency-expiry index, and both due/expired-lease outbox claim indexes.
7. Use SQLAlchemy metadata constraints that SQLite can create. If a partial PostgreSQL index cannot be expressed portably, include the PostgreSQL partial index in the migration while retaining a normal portable index for tests.
8. Import every new model module in both `alembic/env.py` and `app/main.py`. This is required because test setup invokes `Base.metadata.create_all` after importing `app.main`.
9. Write a manual migration whose `down_revision` is the current latest revision (`0003_add_avatar_url`). The downgrade must drop objects in dependency-safe reverse order.

**Do not:** create relationships that eagerly load collections, write routes/services, or change `User` fields.

**Acceptance tests:**

- `Base.metadata.create_all()` creates every table in SQLite.
- A duplicate `Like` or `Follow` fails at the database layer.
- A self-follow fails at the database layer.
- Two media rows for the same post/position fail.
- A duplicate `(user_id, idempotency_key)` fails at the database layer.
- Counter defaults are zero and non-null.
- `alembic upgrade head` runs against PostgreSQL.

**Handoff:** Report the model class names, table names, and migration revision ID. Later agents must import exactly those names.

---

## B. Shared API schemas, cursors, and post read assembly

**Goal:** Establish the response models, cursor codec, and one canonical read-query/serializer used by every post list and social response.

**Depends on:** A.

**Allowed files:**

- `app/posts/schemas.py`
- `app/posts/query.py`
- `app/posts/__init__.py`
- `tests/test_post_schemas.py`

**Steps:**

1. Define Pydantic models for post creation metadata, author, media, counts, viewer state, post read, cursor page, comment creation/read, and relationship-state responses.
2. Define `encode_cursor(created_at, id) -> str` and `decode_cursor(value) -> tuple[datetime, int]`. Use URL-safe base64 JSON without padding ambiguity. Invalid base64, invalid JSON, missing keys, invalid timestamp, or non-integer ID must raise a single project exception that routes turn into `HTTP 422, "Invalid cursor"`.
3. Implement `get_visible_post_or_404(db, post_id, viewer_id, include_author_private=True)`. It returns a post only if it is published and not deleted, except its author may see their processing/failed non-deleted post. Do not expose a deleted post even to its author.
4. Implement `serialize_post(db, post, viewer_id) -> PostRead`. It must provide author, ready image media, public counts, and viewer booleans. Do not issue one query per field or per post; list support may query viewer relationship IDs in batches.
5. Implement `build_post_page(...)` or equivalent reusable helper for profile and saved-post pages using the frozen cursor ordering contract.

**Do not:** register a route, change database models, or perform writes.

**Acceptance tests:**

- A cursor round-trips with a timezone-aware timestamp and an integer ID.
- Malformed cursors result in the defined error path.
- `serialize_post` never emits `original_key`, `thumbnail_key`, raw storage URLs, `save_count`, or `PostCreateIdempotencyKey` data.
- A viewer sees their own liked/saved/follows-author flags; another viewer sees their own flags, not the author's flags.
- Non-author cannot load processing/failed/deleted posts.

**Handoff:** Export the exact schema and query function names from this packet. Do not change their field names after E begins.

---

## C. Safe post-media storage and image-processing primitives

**Goal:** Add narrowly scoped storage helpers plus a pure, testable image validation/normalization function.

**Depends on:** A for model status names; may start with provisional string constants while A finishes.

**Allowed files:**

- `app/core/config.py`
- `app/core/storage.py`
- `app/posts/media.py`
- `requirements.txt`
- `tests/test_post_media.py`

**Implementation choice:** Add Pillow to `requirements.txt`. It is required to decode images, inspect actual image content, remove EXIF metadata, and generate WebP variants. Do not trust MIME type or filename.

**Steps:**

1. Add configuration values with safe defaults: `post_max_upload_bytes=10 * 1024 * 1024`, `post_max_width`, `post_max_height`, `post_max_pixels`, `post_thumbnail_max_side`, `post_display_max_side`, and a processing timeout/retry configuration. Use descriptive names and make values overrideable through `.env`.
2. Add storage helpers for streaming/uploading an object, reading an object by recorded key, writing derived objects, and deleting a non-default object. They must use the existing bucket/client functions and never accept a user-provided key.
3. Add key-generation helpers that take server-generated UUIDs/IDs and return only these forms: `uploads/{upload_uuid}/source`, `posts/{post_id}/{media_id}/original.{extension}`, `posts/{post_id}/{media_id}/display.webp`, and `posts/{post_id}/{media_id}/thumb.webp`.
4. In `app/posts/media.py`, implement an input function that accepts bytes/stream input and returns a small value object containing validated source format, width, height, and normalized display/thumbnail bytes. It must accept only JPEG, PNG, and WebP after Pillow successfully opens and verifies/loads the image.
5. Enforce byte count before decoding, width/height and total-pixel limits after opening, and a decompression-bomb error path. Reject GIF, SVG, HTML, PDF, corrupt data, and unknown content with a controlled validation exception.
6. Strip metadata by loading pixels and saving fresh WebP output without copying EXIF. Generate display and thumbnail variants. Preserve aspect ratio. Never return or log source bytes.

**Do not:** add public storage URLs, call processing inline from a future HTTP route, or change avatar handling.

**Acceptance tests:**

- JPEG, PNG, and WebP fixtures pass regardless of a fake/incorrect `Content-Type`.
- GIF/SVG-like text/corrupt bytes are rejected.
- A valid JPEG with EXIF data produces a WebP without EXIF.
- Oversize bytes and excessive dimensions/pixels are rejected before an unbounded decode/rescale.
- Generated keys contain no client filename and match the four documented prefixes/forms.

**Handoff:** State the media function name, return fields, exceptions, config names, and storage helpers. E/D must only use those interfaces.

---

## D. Durable outbox repository and worker command

**Goal:** Process media jobs from the `outbox_events` table safely and idempotently.

**Depends on:** A and C.

**Allowed files:**

- `app/activity/service.py`
- `app/activity/worker.py`
- `app/posts/processing_service.py`
- `app/posts/media.py` (only if an integration seam is truly missing; otherwise do not edit)
- `scripts/run-worker.py`
- `tests/test_outbox_worker.py`

**Steps:**

1. Implement `enqueue_event(...)` to add an `OutboxEvent` to the caller's current session. It must not commit; the post-creation/deletion service commits the entire transaction.
2. Implement a claim function that selects either a due `pending` event or a `processing` event whose `lease_expires_at <= now`, then atomically marks it `processing`, assigns `locked_by`, `locked_at`, and `lease_expires_at`, and increments attempts. PostgreSQL must use `FOR UPDATE SKIP LOCKED`; provide a SQLite-safe serialized test fallback. Do not keep this claim transaction open while processing media.
3. Handle `post.media_process_requested` only. Load the event's recorded `post_id`, `media_id`, and temporary key; never use keys passed from an event payload without matching the database record.
4. If media is already `ready` and post is already `published`, mark the duplicate event completed without rewriting objects or counters.
5. For a pending uploaded item: read temporary source, normalize it with C's helper, write deterministic display/thumb private objects, then in one database transaction update dimensions/keys/status, mark post published, increment `UserStats.post_count` exactly once, set event `completed`/`completed_at`, and clear lease fields. A duplicate job or a job reclaimed after a crash must no-op after success.
6. For a retryable failure before the configured maximum: record a sanitized `last_error`, clear the lease, return event to `pending`, and set `available_at` using bounded exponential backoff. On final failure mark media/post failed, mark event failed, clear the lease, and clean temporary/partially-created derivative objects best-effort. Never place bytes, captions, keys, credentials, or tokens in `last_error`.
7. Provide a simple executable `scripts/run-worker.py --once` (one claim) and default polling mode. It must have no FastAPI server dependency.

**Do not:** implement notifications, use an in-process background task, publish raw originals, or delete a post's media here.

**Acceptance tests:**

- A valid queued post transitions `processing/uploaded` to `published/ready` and gains display + thumbnail keys.
- Re-running the same event is a no-op and never increments `post_count` twice.
- A bad source becomes failed after the configured retry limit and remains invisible to public queries.
- An event claim cannot be processed twice in the same test scenario.
- An event whose worker lease expires is reclaimed and completed by a later worker.
- Retryable failures clear the lease, schedule a later attempt, and retain only a sanitized error; final failures become terminal.

**Handoff:** Report command invocation and the exact event payload keys. E must enqueue those keys exactly.

---

## E. Post lifecycle API: create, read, list, and delete

**Goal:** Deliver the first vertical slice of Phase 1 posts using the contracts from B, C, and D.

**Depends on:** A, B, C, D.

**Allowed files:**

- `app/posts/router.py`
- `app/posts/service.py`
- `app/posts/schemas.py` (only to use, not rename, B's frozen fields)
- `app/main.py` (router registration only)
- `tests/test_posts.py`

**Routes to implement:**

| Method | Route | Notes |
| --- | --- | --- |
| `POST` | `/api/v1/posts` | Multipart: `file`, optional `caption`, optional `location_name`; requires `Idempotency-Key`. |
| `GET` | `/api/v1/posts/{post_id}` | Use B's visibility logic and canonical serializer. |
| `GET` | `/api/v1/users/{username}/posts?cursor=&limit=` | Published posts only for other viewers; author sees own non-deleted processing/failed posts. |
| `DELETE` | `/api/v1/posts/{post_id}` | Author only; soft delete then queue cleanup. |

**Create algorithm (follow in this exact order):**

1. Authenticate. Validate header exists, has reasonable length (for example 1–255), and has no surrounding whitespace-only value.
2. Read a bounded upload, validate caption (plain text, maximum 2,200 characters) and location (plain text, maximum 100 characters). Do not accept HTML as a special format.
3. Calculate a deterministic request hash from normalized caption/location and the uploaded bytes' SHA-256. Before storage upload, claim a `PostCreateIdempotencyKey` row in a short transaction with `state="in_progress"`; the unique `(user_id, idempotency_key)` constraint is the concurrency gate. A different hash returns `409`; same hash/completed returns stored status/body; same hash/in-progress returns `409` with `Post creation is already in progress` and does not upload another object.
4. Generate a UUID temporary key and write the bounded bytes privately to `uploads/{uuid}/source`. If storage fails, clean/remove or short-expire the in-progress claim, return `503`, and create no post/event.
5. In one database transaction create `Post(status="processing")`, one `PostMedia(status="uploaded", position=0)`, zeroed `PostStats`, ensure `UserStats` exists, one D-compatible media event, and update the claimed idempotency row with `post_id`, `state="completed"`, and the `202` response body/status.
6. Commit. If this database transaction fails after storage succeeds, attempt to delete the temporary object and clean/remove or short-expire the in-progress claim; do not leave a published post.
7. Return `202` with the processing post serialized for its author. Do not call worker/image normalization within the route.

**Delete algorithm:**

1. Use a service lookup that returns `404` if the post is missing, already deleted, or not authored by the caller.
2. In one transaction set `deleted_at` and `status="deleted"`, and enqueue `post.media_cleanup_requested` with only the post ID.
3. Return `204`; public reads must exclude the post immediately after commit.

**Acceptance tests:**

- Missing authentication is `401` for every route.
- Valid mocked-storage create is `202`, creates exactly one post/media/stats/outbox/idempotency record, and returns a processing post visible only to its author.
- Same idempotency key + same completed request returns the original result without extra rows; same key + different request returns `409`.
- A second same-key request that arrives while the first holds an in-progress claim returns `409` and never uploads a second object.
- Storage failure creates no post/event/idempotency record.
- Public published GET/list response exactly follows B's response model and hides originals/save counters.
- Cursor pagination has no duplicate/omitted boundary row when two posts share `created_at`.
- A non-author cannot delete or read a processing/failed/deleted post.
- Delete immediately removes the post from profile list and creates one cleanup event.

**Handoff:** Report all registered routes and any error detail strings that social task agents should reuse for post visibility.

---

## F. Follow graph and user statistics API

**Goal:** Implement directed, idempotent follow/unfollow and cursor-paginated follower/following lists.

**Depends on:** A; ideally E for consistent user/public-read helpers. It must not require media processing.

**Allowed files:**

- `app/social/follow_service.py`
- `app/social/router.py`
- `app/social/schemas.py`
- `app/main.py` (router registration only, if not already registered by G)
- `tests/test_follows.py`

**Routes to implement:**

- `POST /api/v1/users/{username}/follow`
- `DELETE /api/v1/users/{username}/follow`
- `GET /api/v1/users/{username}/followers?cursor=&limit=`
- `GET /api/v1/users/{username}/following?cursor=&limit=`

**Write algorithm:**

1. Resolve target username. Missing target is `404` for both follow and unfollow.
2. Reject self-follow before a database write with `400`.
3. Follow uses a conflict-safe insert. Only if it inserted a row, increment actor `following_count` and target `follower_count` in the same transaction, and enqueue `follow.created` (the worker may leave it unhandled for now).
4. Unfollow deletes the exact pair. Only if it deleted a row, decrement both counts in the same transaction, never below zero.
5. Follow response is `200` and includes `{ "following": true, "follower_count": <current target count> }`. Unfollow returns `204`.

**List requirements:**

- Use the shared cursor format/order, based on follow `created_at, follower_id` or `following_id` as a stable tie-breaker. If B's cursor permits only `id`, document and consistently use the relationship-side user ID as that integer.
- Return public user summaries only: `id`, `username`, `avatar_url`, and viewer-specific `following` boolean if useful. Never include email.

**Acceptance tests:**

- Self-follow, absent target, unauthenticated request, repeated follow, and repeated unfollow cases.
- Repeated follow creates one row and increments counts only once.
- Repeated unfollow leaves both counts unchanged after the first removal.
- Followers/following lists paginate stably and never include a user's email.
- A direct duplicate insert fails via the database uniqueness constraint.

---

## G. Likes, flat comments, and private saves API

**Goal:** Implement the remaining social write loops against E's canonical published-post lookup.

**Depends on:** A, B, E.

**Allowed files:**

- `app/social/engagement_service.py`
- `app/social/router.py`
- `app/social/schemas.py`
- `app/main.py` (router registration only, coordinated with F)
- `tests/test_engagement.py`

**Routes to implement:**

- `PUT /api/v1/posts/{post_id}/like`
- `DELETE /api/v1/posts/{post_id}/like`
- `POST /api/v1/posts/{post_id}/comments`
- `GET /api/v1/posts/{post_id}/comments?cursor=&limit=`
- `DELETE /api/v1/comments/{comment_id}`
- `PUT /api/v1/posts/{post_id}/save`
- `DELETE /api/v1/posts/{post_id}/save`
- `GET /api/v1/me/saved?cursor=&limit=`

**Like/save algorithm:**

1. Confirm target post is published and visible via E/B helper; otherwise `404`.
2. Insert/delete the composite-key relationship with conflict-safe SQL.
3. Adjust the appropriate `PostStats` counter only if the relationship row changed. Never increment for a duplicate PUT or decrement for a no-op DELETE.
4. Like response is `200` with `{ "liked": true|false, "like_count": <current count> }`. Save response is `200` with `{ "saved": true|false }` and never exposes `save_count`.
5. Insert an outbox `post.liked` only for an inserted like. The unimplemented worker must tolerate it.

**Comment algorithm:**

1. Validate body as plain text after trimming outer whitespace: 1–1,000 characters. Reject all-whitespace input.
2. Confirm target post is published. Create a comment and increment `comment_count` in one transaction. Enqueue `comment.created` in that same transaction.
3. List newest first with shared cursor semantics. Exclude `deleted_at IS NOT NULL` records.
4. Only the comment author may delete. Soft delete it and decrement `comment_count` exactly once. A second delete returns `404`.

**Saved list requirements:**

- Only return the caller's saves.
- Join to the post and omit saves pointing to deleted/non-published posts.
- Use B's canonical `PostRead` serializer so response fields match all other post lists.

**Acceptance tests:**

- Duplicate like/save PUT creates one relation and one counter increment.
- Delete of nonexistent like/save leaves the counter correct and succeeds with the current state response.
- Comments accept 1 and 1,000 characters, reject blank and 1,001-character bodies.
- Comment deletion hides it and changes count once; another user receives `404`.
- A viewer cannot interact with a processing, failed, or deleted post.
- Saved posts are invisible to a different authenticated user and public post data excludes save count.

---

## H. Application media delivery and deletion cleanup worker

**Goal:** Serve only generated media through the API and execute queued post media cleanup safely.

**Depends on:** C, D, and E.

**Allowed files:**

- `app/posts/media_router.py`
- `app/posts/processing_service.py`
- `app/activity/worker.py`
- `app/main.py` (router registration only)
- `tests/test_media_delivery_and_cleanup.py`

**Steps:**

1. Add a `GET /api/v1/media/posts/{post_id}/{media_id}/{variant}` route where `variant` is exactly `display` or `thumbnail`; do not accept arbitrary paths.
2. Validate that the post is published and not deleted before reading the matching ready media key. Return `404` for anything else, including original variants.
3. Stream the object with `image/webp`, never redirect to MinIO and never return its raw key.
4. Extend the worker to handle `post.media_cleanup_requested`: load all media rows for the deleted post; delete their temporary/original/display/thumbnail keys best-effort; mark media deleted and event completed. It must be safe to run twice.
5. If one delete fails, use bounded retry handling and retain enough database state to retry. Do not restore the public post.

**Acceptance tests:**

- Only the expected generated display/thumbnail variants are streamed.
- Unknown variant, deleted post, processing post, original key path, and missing object all return `404` without leaking storage details.
- Delete event removes associated object keys and repeat processing does not fail or affect another post.

---

## I. Operational hardening, reconciliation, and end-to-end verification

**Goal:** Add the final safety rails and prove the complete Phase 1 slice works as one system.

**Depends on:** A through H.

**Allowed files:**

- `app/core/rate_limit.py`
- `app/core/config.py`
- `app/posts/reconcile.py`
- `scripts/reconcile-counters.py`
- `tests/test_phase1_end_to_end.py`
- `tests/test_counter_reconciliation.py`
- `README.md` (run instructions only)

**Steps:**

1. Add a simple configurable in-process rate limiter keyed by action + user ID + client IP. It must cover post creation, follows, likes, comments, and saves. Return `429` with a clear detail when exceeded. Document that it is per-process and must become shared storage before multi-process deployment.
2. Add structured action logs for post create/delete, follow, like, comment, save, worker success/failure. Include request/action/actor/target/outcome/latency where available. Never log token, caption, object bytes, original filename, or storage credential.
3. Implement a reconciliation function/command that recomputes `UserStats` from follows/published posts and `PostStats` from likes/non-deleted comments/saves, reports differences, and applies repairs only when an explicit `--apply` flag is supplied.
4. Write one end-to-end test with storage helpers mocked: register two users, create a post, run worker once, confirm public read, follow/like/comment/save from the second user, verify counters/viewer state, paginate, delete the post, run cleanup, and confirm invisibility.
5. Add a small concurrent/idempotency test appropriate to SQLite or service-level transactions. At minimum, prove repeated requests preserve exactly one relation row and accurate counters.
6. Update README with exact worker and reconciliation commands and the required MinIO/PostgreSQL startup prerequisite.

**Do not:** claim this in-memory limiter supports multiple API processes, turn it into Redis, or add metrics infrastructure beyond the requested logs.

**Acceptance tests:**

- All existing tests and all new Phase 1 tests pass with `pytest -q`.
- `python scripts/run-worker.py --once` is documented and exits cleanly with no work.
- `python scripts/reconcile-counters.py` reports drift without changing counts; `--apply` repairs deliberately corrupted stats in a test.
- A rate-limit breach produces `429` and normal requests still succeed below the configured threshold.

## Suggested agent prompt template

Give a lower-reasoning agent one packet at a time. Include this prompt unchanged except for the packet letter:

```text
You own Phase 1 packet <LETTER> in docs/phase-1-agent-work-breakdown.md.

Read the whole packet and the Shared implementation rules before editing. Work only in its Allowed files. Do not redesign adjacent packets or change frozen contracts. Inspect existing code before making assumptions. Implement every stated acceptance test, run the smallest relevant test file, then run pytest -q. In your final handoff provide: changed files, test commands/results, exact public functions/routes created, and any integration issue that requires the next packet owner to act. Do not edit existing Alembic migrations.
```

## Maintainer integration checklist

Use this checklist when merging packet branches. It protects against changes that pass one isolated agent's test but break the system.

- [ ] Merge A first; run `alembic upgrade head` and `pytest -q`.
- [ ] Merge B and C next; confirm no duplicate schema/key helper types were created.
- [ ] Merge D before E; confirm worker payload field names exactly match E's enqueue call.
- [ ] Merge F and G carefully because both touch `app/social/router.py` and `app/social/schemas.py`. One owner should resolve this small, expected conflict while preserving every route.
- [ ] Merge H after E; manually check that media URLs use the application route, not MinIO.
- [ ] Merge I last; run full tests, migrations, a real MinIO smoke test, and worker once.
- [ ] Verify no response contains `original_key`, `display_key`, `thumbnail_key`, `save_count`, email in social lists, or storage credentials.
- [ ] Verify a failed/deleted/processing post cannot be publicly read or interacted with.

## Final Phase 1 exit checklist

- [ ] Valid JPEG/PNG/WebP upload reaches `published` with WebP display and thumbnail.
- [ ] Invalid/corrupt/oversized media never becomes public.
- [ ] Profile-post, comment, follower, following, and saved lists use stable cursors.
- [ ] Repeated follows, likes, saves, and deletes have correct idempotent outcomes and counters.
- [ ] A post deletion is immediately invisible and has a durable cleanup event.
- [ ] Worker retries are bounded and duplicate events are harmless.
- [ ] Counter reconciliation detects and repairs intentionally introduced drift.
- [ ] `pytest -q`, `alembic upgrade head`, and the documented local worker command all succeed.
