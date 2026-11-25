"""
Post media processing handler for ``post.media_process_requested`` (Packet D).

Lifecycle guarantees:
- Never holds a database transaction open while downloading or resizing media.
- Never uses storage keys passed from an event payload without matching the
  database ``PostMedia.original_key`` record.
- No-ops safely if media is already ``ready`` and post is already ``published``,
  or if the post/media was soft-deleted.
- All state transitions verify the expected prior state in SQL ``WHERE`` clauses.
- On success, atomically marks media ``ready``, post ``published``, increments
  ``UserStats.post_count`` once, marks the event ``completed``, and clears lease
  fields in a single database transaction.
- On failure before ``post_worker_max_attempts``, schedules bounded exponential
  backoff and clears the lease while keeping the post in ``processing``.
- On terminal failure, marks media, post, and outbox event ``failed``, clears the
  lease, and performs best-effort cleanup of temporary/partial objects.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from app.activity.models import OutboxEvent
from app.activity.service import (
    as_utc,
    compute_backoff_seconds,
    mark_event_completed,
    mark_event_failed,
    mark_event_retry,
    renew_event_lease,
    sanitize_error,
)
from app.core.config import settings
from app.core.storage import (
    StorageObjectTooLargeError,
    delete_object,
    delete_post_object,
    get_post_object_bytes,
    make_display_key,
    make_thumbnail_key,
    put_post_derived,
)
from app.posts.media import ImageTooLargeError, ImageValidationError, process_image
from app.posts.models import Post, PostMedia
from app.social.models import UserStats

logger = logging.getLogger("pixelbase.posts.processing")
action_logger = logging.getLogger("pixelbase.actions")

EVENT_MEDIA_PROCESS_REQUESTED = "post.media_process_requested"
EVENT_MEDIA_CLEANUP_REQUESTED = "post.media_cleanup_requested"


def _log_worker_action(
    *,
    action: str,
    worker_id: str,
    event_id: int,
    post_id: int | None,
    outcome: str,
    latency_ms: float,
) -> None:
    record: dict[str, object] = {
        "action": action,
        "actor_id": worker_id,
        "outcome": outcome,
        "request_id": f"outbox:{event_id}",
        "latency_ms": round(latency_ms, 2),
    }
    if post_id is not None:
        record["target"] = f"post:{post_id}"
    action_logger.info(json.dumps(record, separators=(",", ":"), sort_keys=True))


def _extract_ids(event: OutboxEvent) -> tuple[int, int] | None:
    """
    Validate and extract ``(post_id, media_id)`` from ``event.payload_json``.
    Requires ``event.aggregate_type == "post"`` and ``event.aggregate_id == post_id``.
    """
    if event.aggregate_type != "post":
        return None
    payload = event.payload_json
    if not isinstance(payload, dict):
        return None
    post_id = payload.get("post_id")
    media_id = payload.get("media_id")
    if type(post_id) is not int or post_id <= 0:
        return None
    if type(media_id) is not int or media_id <= 0:
        return None
    if event.aggregate_id != post_id:
        return None
    return post_id, media_id


def _increment_user_post_count(db: Session, user_id: int) -> None:
    """Atomically increment UserStats.post_count by 1, creating the row if needed."""
    res = db.execute(
        update(UserStats)
        .where(UserStats.user_id == user_id)
        .values(post_count=UserStats.post_count + 1)
    )
    if res.rowcount == 0:
        dialect = db.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = (
            insert_fn(UserStats)
            .values(user_id=user_id, post_count=1, follower_count=0, following_count=0)
            .on_conflict_do_update(
                index_elements=[UserStats.user_id],
                set_={"post_count": UserStats.post_count + 1},
            )
        )
        db.execute(stmt)


def _fail_terminal_without_media(
    session_factory: sessionmaker[Session],
    *,
    event_id: int,
    worker_id: str,
    error_message: str,
    post_id: int | None = None,
    media_id: int | None = None,
) -> None:
    with session_factory() as db:
        updated = mark_event_failed(
            db,
            event_id=event_id,
            worker_id=worker_id,
            error_message=error_message,
        )
        if updated and post_id is not None and media_id is not None:
            db.execute(
                update(PostMedia)
                .where(
                    PostMedia.id == media_id,
                    PostMedia.post_id == post_id,
                    PostMedia.status.in_(("uploaded", "processing")),
                )
                .values(status="failed")
            )
            db.execute(
                update(Post)
                .where(
                    Post.id == post_id,
                    Post.status == "processing",
                    Post.deleted_at.is_(None),
                )
                .values(status="failed")
            )
        if updated:
            db.commit()
        else:
            db.rollback()


def _complete_noop(
    session_factory: sessionmaker[Session],
    *,
    event_id: int,
    worker_id: str,
    now: datetime,
) -> None:
    with session_factory() as db:
        if mark_event_completed(db, event_id=event_id, worker_id=worker_id, now=now):
            db.commit()
        else:
            db.rollback()


def _post_is_confirmed_deleted(
    session_factory: sessionmaker[Session],
    *,
    post_id: int,
) -> bool:
    """Return True only when a post completed its soft-delete transition."""
    with session_factory() as db:
        post = db.get(Post, post_id)
        return post is not None and post.status == "deleted" and post.deleted_at is not None


def _discard_late_derived_variants_after_delete(
    session_factory: sessionmaker[Session],
    *,
    post_id: int,
    display_key: str,
    thumbnail_key: str,
) -> None:
    """Remove variants written by a media worker that lost a delete race."""
    if not _post_is_confirmed_deleted(session_factory, post_id=post_id):
        return
    for key in (display_key, thumbnail_key):
        try:
            delete_post_object(key)
        except Exception:
            logger.warning(
                "Could not discard late derived variant post_id=%d",
                post_id,
                exc_info=True,
            )


_EXPECTED_PROCESSING_ERRORS = (
    StorageObjectTooLargeError,
    ImageTooLargeError,
    ImageValidationError,
    ClientError,
    BotoCoreError,
    OSError,
)


class _LeaseHeartbeat:
    """
    Background lease-renewal heartbeat for long-running media processing.

    When *enabled* is True (real-time worker execution, ``now is None``), a
    daemon thread wakes every ``max(0.05, lease_seconds / 3)`` seconds and
    calls ``renew_event_lease`` as long as this worker still owns the lease.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        event_id: int,
        worker_id: str,
        lease_seconds: int,
        enabled: bool,
    ) -> None:
        self._session_factory = session_factory
        self._event_id = event_id
        self._worker_id = worker_id
        self._lease_seconds = max(1, lease_seconds)
        self._enabled = enabled
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        interval = max(0.05, self._lease_seconds / 3.0)
        while not self._stop.wait(interval):
            try:
                with self._session_factory() as hb_db:
                    renewed = renew_event_lease(
                        hb_db,
                        event_id=self._event_id,
                        worker_id=self._worker_id,
                        lease_seconds=self._lease_seconds,
                    )
                if not renewed:
                    logger.warning(
                        "Lease heartbeat stopped: lost ownership event_id=%d worker_id=%s",
                        self._event_id,
                        self._worker_id,
                    )
                    return
            except Exception:
                logger.warning(
                    "Lease heartbeat renewal error event_id=%d worker_id=%s",
                    self._event_id,
                    self._worker_id,
                    exc_info=True,
                )

    def __enter__(self) -> _LeaseHeartbeat:
        if self._enabled:
            self._thread = threading.Thread(
                target=self._run,
                name=f"outbox-hb-{self._event_id}",
                daemon=True,
            )
            self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def _record_processing_failure(
    session_factory: sessionmaker[Session],
    *,
    event: OutboxEvent,
    worker_id: str,
    post_id: int,
    media_id: int,
    source_key: str,
    display_key: str,
    thumbnail_key: str,
    err_msg: str,
    fail_time: datetime,
    force_terminal: bool = False,
) -> None:
    """Persist retryable backoff or terminal failure and clean up objects if terminal."""
    is_terminal = force_terminal or (event.attempts >= settings.post_worker_max_attempts)
    updated = False

    with session_factory() as db:
        if is_terminal:
            updated = mark_event_failed(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message=err_msg,
            )
            if updated:
                db.execute(
                    update(PostMedia)
                    .where(
                        PostMedia.id == media_id,
                        PostMedia.post_id == post_id,
                        PostMedia.status.in_(("uploaded", "processing")),
                    )
                    .values(status="failed")
                )
                db.execute(
                    update(Post)
                    .where(
                        Post.id == post_id,
                        Post.status == "processing",
                        Post.deleted_at.is_(None),
                    )
                    .values(status="failed")
                )
                db.commit()
            else:
                db.rollback()
        else:
            backoff_seconds = compute_backoff_seconds(event.attempts)
            next_available = fail_time + timedelta(seconds=backoff_seconds)
            updated = mark_event_retry(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message=err_msg,
                available_at=next_available,
            )
            if updated:
                db.commit()
            else:
                db.rollback()

    if is_terminal and updated:
        # Best-effort cleanup of temporary upload and any partial derivatives.
        delete_post_object(display_key)
        delete_post_object(thumbnail_key)
        if source_key.startswith("uploads/"):
            delete_post_object(source_key)

    logger.warning(
        "Media processing failed event_id=%d post_id=%d attempts=%d terminal=%s error=%s",
        event.id,
        post_id,
        event.attempts,
        is_terminal,
        err_msg,
    )


def process_media_event(
    session_factory: sessionmaker[Session],
    event: OutboxEvent,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    """
    Process a claimed ``post.media_process_requested`` outbox event.

    Returns True when the event ends in ``completed`` (either processed or
    safely skipped as a duplicate/deleted no-op), and False on failure/retry.
    """
    start = time.perf_counter()
    ids = _extract_ids(event)
    post_id = ids[0] if ids is not None else None
    ok = _process_media_event_impl(
        session_factory,
        event,
        worker_id=worker_id,
        now=now,
    )
    _log_worker_action(
        action="worker.media_process",
        worker_id=worker_id,
        event_id=event.id,
        post_id=post_id,
        outcome="success" if ok else "failed",
        latency_ms=(time.perf_counter() - start) * 1000.0,
    )
    return ok


def _process_media_event_impl(
    session_factory: sessionmaker[Session],
    event: OutboxEvent,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    current_time = as_utc(now)
    ids = _extract_ids(event)
    if ids is None:
        _fail_terminal_without_media(
            session_factory,
            event_id=event.id,
            worker_id=worker_id,
            error_message="InvalidEventPayload: missing or invalid post_id/media_id",
        )
        return False

    post_id, media_id = ids
    payload = event.payload_json or {}

    # ------------------------------------------------------------------
    # 1. Short pre-check transaction: verify state & transition uploaded -> processing
    # ------------------------------------------------------------------
    source_key: str | None = None
    with session_factory() as db:
        post = db.get(Post, post_id)
        media = db.get(PostMedia, media_id)

        if post is None or media is None or media.post_id != post_id:
            if mark_event_failed(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message="MissingTargetRecord: post or post_media not found",
            ):
                db.commit()
            else:
                db.rollback()
            return False

        # Deleted posts/media must never be resurrected.
        if post.deleted_at is not None or post.status == "deleted" or media.status == "deleted":
            if mark_event_completed(db, event_id=event.id, worker_id=worker_id, now=current_time):
                db.commit()
            else:
                db.rollback()
            return True

        # Idempotent no-op when already published and ready.
        if post.status == "published" and media.status == "ready":
            if mark_event_completed(db, event_id=event.id, worker_id=worker_id, now=current_time):
                db.commit()
            else:
                db.rollback()
            logger.info("Skipping already-published media event_id=%d post_id=%d", event.id, post_id)
            return True

        # Do not regress a failed post/media in automatic Phase 1 worker flow.
        if post.status != "processing" or media.status not in ("uploaded", "processing"):
            if mark_event_failed(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message="InvalidTargetState: post or media not in processable state",
            ):
                db.commit()
            else:
                db.rollback()
            return False

        # Never trust payload keys unless they match the DB record.
        source_key = media.original_key
        payload_source = payload.get("source_key") or payload.get("original_key")
        if not source_key or (payload_source is not None and payload_source != source_key):
            db.rollback()
            _fail_terminal_without_media(
                session_factory,
                event_id=event.id,
                worker_id=worker_id,
                error_message="InvalidSourceKey: missing or mismatched source key",
                post_id=post_id,
                media_id=media_id,
            )
            return False

        if media.status == "uploaded":
            db.execute(
                update(PostMedia)
                .where(
                    PostMedia.id == media_id,
                    PostMedia.post_id == post_id,
                    PostMedia.status == "uploaded",
                )
                .values(status="processing")
            )
            db.commit()
        else:
            db.rollback()

    # ------------------------------------------------------------------
    # 2. Outside any DB transaction: download, validate/resize, upload variants
    # ------------------------------------------------------------------
    display_key = make_display_key(post_id, media_id)
    thumbnail_key = make_thumbnail_key(post_id, media_id)

    try:
        with _LeaseHeartbeat(
            session_factory,
            event_id=event.id,
            worker_id=worker_id,
            lease_seconds=settings.post_worker_lease_seconds,
            enabled=(now is None),
        ):
            raw_bytes = get_post_object_bytes(source_key)
            processed = process_image(raw_bytes)
            del raw_bytes
            put_post_derived(display_key, processed.display_bytes)
            put_post_derived(thumbnail_key, processed.thumbnail_bytes)
    except _EXPECTED_PROCESSING_ERRORS as exc:
        _record_processing_failure(
            session_factory,
            event=event,
            worker_id=worker_id,
            post_id=post_id,
            media_id=media_id,
            source_key=source_key,
            display_key=display_key,
            thumbnail_key=thumbnail_key,
            err_msg=sanitize_error(exc),
            fail_time=as_utc(now),
            force_terminal=False,
        )
        return False
    except Exception as exc:
        # Unexpected programming/runtime bug: log full traceback distinctly and
        # fail safely rather than masking a bug behind retry loops.
        logger.exception(
            "Unexpected error during media processing event_id=%d post_id=%d exc_type=%s",
            event.id,
            post_id,
            type(exc).__name__,
        )
        _record_processing_failure(
            session_factory,
            event=event,
            worker_id=worker_id,
            post_id=post_id,
            media_id=media_id,
            source_key=source_key,
            display_key=display_key,
            thumbnail_key=thumbnail_key,
            err_msg=f"UnexpectedProcessingError: {type(exc).__name__}",
            fail_time=as_utc(now),
            force_terminal=True,
        )
        return False

    # ------------------------------------------------------------------
    # 3. Short atomic commit transaction: ready + published + post_count + completed
    # ------------------------------------------------------------------
    done_time = as_utc(now)
    is_temp_upload = source_key.startswith("uploads/")
    with session_factory() as db:
        if not mark_event_completed(
            db,
            event_id=event.id,
            worker_id=worker_id,
            now=done_time,
        ):
            # Lease was reclaimed by another worker or event already completed.
            db.rollback()
            logger.warning(
                "Lost outbox lease before commit event_id=%d post_id=%d",
                event.id,
                post_id,
            )
            return False

        media_res = db.execute(
            update(PostMedia)
            .where(
                PostMedia.id == media_id,
                PostMedia.post_id == post_id,
                PostMedia.status.in_(("uploaded", "processing")),
            )
            .values(
                status="ready",
                original_key=None if is_temp_upload else source_key,
                display_key=display_key,
                thumbnail_key=thumbnail_key,
                width=processed.width,
                height=processed.height,
            )
        )
        post_res = db.execute(
            update(Post)
            .where(
                Post.id == post_id,
                Post.status == "processing",
                Post.deleted_at.is_(None),
            )
            .values(status="published")
        )

        if media_res.rowcount == 1 and post_res.rowcount == 1:
            post_row = db.get(Post, post_id)
            if post_row is None:
                db.rollback()
                return False
            _increment_user_post_count(db, post_row.author_id)
            db.commit()
            # Only after DB commit succeeds, best-effort discard temporary upload.
            if is_temp_upload:
                delete_post_object(source_key)
            logger.info(
                "Published post_id=%d media_id=%d event_id=%d",
                post_id,
                media_id,
                event.id,
            )
            return True

        # Post was concurrently deleted or published by another worker; do not
        # mutate media/post/counters — record the duplicate/obsolete event complete.
        db.rollback()

    _discard_late_derived_variants_after_delete(
        session_factory,
        post_id=post_id,
        display_key=display_key,
        thumbnail_key=thumbnail_key,
    )
    _complete_noop(session_factory, event_id=event.id, worker_id=worker_id, now=done_time)
    return True


def _extract_cleanup_post_id(event: OutboxEvent) -> int | None:
    """
    Validate and extract ``post_id`` for ``post.media_cleanup_requested``.
    Requires ``aggregate_type == "post"``, ``payload_json == {"post_id": post_id}``,
    and ``aggregate_id == post_id``.
    """
    if event.aggregate_type != "post":
        return None
    payload = event.payload_json
    if not isinstance(payload, dict):
        return None
    post_id = payload.get("post_id")
    if type(post_id) is not int or post_id <= 0:
        return None
    if event.aggregate_id != post_id:
        return None
    return post_id


def _record_cleanup_failure(
    session_factory: sessionmaker[Session],
    *,
    event: OutboxEvent,
    worker_id: str,
    post_id: int,
    err_msg: str,
    fail_time: datetime,
    force_terminal: bool = False,
) -> None:
    """
    Persist retryable backoff or terminal failure for a cleanup event.
    Never restores or republishes the post, and never marks media deleted on failure.
    """
    is_terminal = force_terminal or (event.attempts >= settings.post_worker_max_attempts)

    with session_factory() as db:
        if is_terminal:
            updated = mark_event_failed(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message=err_msg,
            )
        else:
            backoff_seconds = compute_backoff_seconds(event.attempts)
            next_available = fail_time + timedelta(seconds=backoff_seconds)
            updated = mark_event_retry(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message=err_msg,
                available_at=next_available,
            )

        if updated:
            db.commit()
        else:
            db.rollback()

    logger.warning(
        "Media cleanup failed event_id=%d post_id=%d attempts=%d terminal=%s error=%s",
        event.id,
        post_id,
        event.attempts,
        is_terminal,
        err_msg,
    )


def process_cleanup_event(
    session_factory: sessionmaker[Session],
    event: OutboxEvent,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    """
    Process a claimed ``post.media_cleanup_requested`` outbox event.

    Deletes every server-recorded storage key (original, display, thumbnail)
    for all non-deleted ``PostMedia`` rows of the deleted post using strict
    deletion so storage failures trigger bounded retries. On full deletion
    success, atomically marks relevant ``PostMedia`` rows ``deleted`` and
    completes the outbox event without hard-deleting database rows.
    """
    start = time.perf_counter()
    post_id = _extract_cleanup_post_id(event)
    ok = _process_cleanup_event_impl(
        session_factory,
        event,
        worker_id=worker_id,
        now=now,
    )
    _log_worker_action(
        action="worker.media_cleanup",
        worker_id=worker_id,
        event_id=event.id,
        post_id=post_id,
        outcome="success" if ok else "failed",
        latency_ms=(time.perf_counter() - start) * 1000.0,
    )
    return ok


def _process_cleanup_event_impl(
    session_factory: sessionmaker[Session],
    event: OutboxEvent,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    current_time = as_utc(now)
    post_id = _extract_cleanup_post_id(event)
    if post_id is None:
        _fail_terminal_without_media(
            session_factory,
            event_id=event.id,
            worker_id=worker_id,
            error_message="InvalidEventPayload: missing or invalid post_id",
        )
        return False

    # ------------------------------------------------------------------
    # 1. Short read transaction: verify deleted post and collect keys
    # ------------------------------------------------------------------
    keys_to_delete: list[str] = []
    with session_factory() as db:
        post = db.get(Post, post_id)
        if post is None:
            _complete_noop_result = mark_event_completed(
                db, event_id=event.id, worker_id=worker_id, now=current_time
            )
            db.commit() if _complete_noop_result else db.rollback()
            return True

        if post.status != "deleted" or post.deleted_at is None:
            if mark_event_failed(
                db,
                event_id=event.id,
                worker_id=worker_id,
                error_message="InvalidTargetState: post is not deleted",
            ):
                db.commit()
            else:
                db.rollback()
            return False

        media_rows = db.scalars(
            select(PostMedia)
            .where(PostMedia.post_id == post_id)
            .order_by(PostMedia.id.asc())
        ).all()

        non_deleted_media = [m for m in media_rows if m.status != "deleted"]
        if not non_deleted_media:
            # Already cleaned up (duplicate cleanup event or post had no media).
            if mark_event_completed(
                db, event_id=event.id, worker_id=worker_id, now=current_time
            ):
                db.commit()
            else:
                db.rollback()
            return True

        seen_keys: dict[str, None] = {}
        for media in non_deleted_media:
            for key in (media.original_key, media.display_key, media.thumbnail_key):
                if key:
                    seen_keys[key] = None
        keys_to_delete = list(seen_keys.keys())
        db.rollback()

    # ------------------------------------------------------------------
    # 2. Outside any DB transaction: strictly delete every unique object key
    # ------------------------------------------------------------------
    try:
        with _LeaseHeartbeat(
            session_factory,
            event_id=event.id,
            worker_id=worker_id,
            lease_seconds=settings.post_worker_lease_seconds,
            enabled=(now is None),
        ):
            for key in keys_to_delete:
                delete_object(key)
    except (ClientError, BotoCoreError, OSError) as exc:
        _record_cleanup_failure(
            session_factory,
            event=event,
            worker_id=worker_id,
            post_id=post_id,
            err_msg=sanitize_error(exc),
            fail_time=as_utc(now),
            force_terminal=False,
        )
        return False
    except Exception as exc:
        logger.exception(
            "Unexpected error during media cleanup event_id=%d post_id=%d exc_type=%s",
            event.id,
            post_id,
            type(exc).__name__,
        )
        _record_cleanup_failure(
            session_factory,
            event=event,
            worker_id=worker_id,
            post_id=post_id,
            err_msg=f"UnexpectedCleanupError: {type(exc).__name__}",
            fail_time=as_utc(now),
            force_terminal=True,
        )
        return False

    # ------------------------------------------------------------------
    # 3. Short atomic commit: mark media rows deleted & complete outbox event
    # ------------------------------------------------------------------
    done_time = as_utc(now)
    with session_factory() as db:
        if not mark_event_completed(
            db,
            event_id=event.id,
            worker_id=worker_id,
            now=done_time,
        ):
            db.rollback()
            logger.warning(
                "Lost outbox lease before cleanup commit event_id=%d post_id=%d",
                event.id,
                post_id,
            )
            return False

        db.execute(
            update(PostMedia)
            .where(
                PostMedia.post_id == post_id,
                PostMedia.status != "deleted",
            )
            .values(status="deleted")
        )
        db.commit()

    logger.info(
        "Completed media cleanup post_id=%d keys_deleted=%d event_id=%d",
        post_id,
        len(keys_to_delete),
        event.id,
    )
    return True
