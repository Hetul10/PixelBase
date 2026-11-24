"""
Service layer for the Phase 1 Post lifecycle API (Packet E):
- Create photo post (bounded upload, plain-text validation, durable idempotency,
  private temporary upload, transactional post/media/stats/outbox creation).
- Read single visible post.
- List user posts with cursor pagination.
- Soft-delete post (author-only, atomic counter decrement if published,
  durable media cleanup outbox event).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, UploadFile
from pydantic import ValidationError
from sqlalchemy import case, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.activity.service import enqueue_event
from app.core.config import settings
from app.core.storage import (
    delete_post_object,
    generate_upload_uuid,
    upload_post_source,
)
from app.posts.models import (
    Post,
    PostCreateIdempotencyKey,
    PostMedia,
    PostStats,
)
from app.posts.processing_service import EVENT_MEDIA_PROCESS_REQUESTED
from app.posts.query import (
    InvalidCursor,
    build_post_page,
    decode_cursor,
    get_post_page_query,
    get_visible_post_or_404,
    serialize_post,
)
from app.posts.schemas import PostCreateMeta, PostPage, PostRead
from app.social.models import UserStats
from app.users.models import User

logger = logging.getLogger("pixelbase.posts.service")

EVENT_MEDIA_CLEANUP_REQUESTED = "post.media_cleanup_requested"
IN_PROGRESS_DETAIL = "Post creation is already in progress"

_UPLOAD_READ_CHUNK_BYTES = 65_536


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def validate_idempotency_key(raw_key: str | None) -> str:
    """
    Validate the required ``Idempotency-Key`` header.

    Must be present, non-empty, 1..255 chars, contain no control characters,
    and not have surrounding whitespace.
    """
    if raw_key is None:
        raise HTTPException(status_code=400, detail="Missing Idempotency-Key header")
    if not raw_key or not raw_key.strip() or raw_key != raw_key.strip():
        raise HTTPException(status_code=400, detail="Invalid Idempotency-Key header")
    if len(raw_key) > 255 or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_key):
        raise HTTPException(status_code=400, detail="Invalid Idempotency-Key header")
    return raw_key


def read_bounded_upload(upload: UploadFile) -> bytes:
    """
    Read at most ``settings.post_max_upload_bytes`` bytes from ``upload``.
    Raises HTTP 413 if the payload exceeds the limit, or HTTP 415 if empty or
    not a JPEG/PNG/WebP magic-byte signature.
    """
    max_bytes = settings.post_max_upload_bytes
    chunks: list[bytes] = []
    total = 0

    while total <= max_bytes:
        chunk = upload.file.read(min(_UPLOAD_READ_CHUNK_BYTES, (max_bytes + 1) - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)

    if total > max_bytes:
        raise HTTPException(status_code=413, detail="Uploaded image exceeds maximum size")

    data = b"".join(chunks)
    if not _has_allowed_image_magic(data):
        raise HTTPException(
            status_code=415,
            detail="Unsupported image format; only JPEG, PNG, and WebP are accepted",
        )
    return data


def _has_allowed_image_magic(data: bytes) -> bool:
    """Lightweight magic-byte check for JPEG, PNG, and WebP (no pixel decoding)."""
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def validate_post_meta(
    caption: str | None,
    location_name: str | None,
) -> PostCreateMeta:
    """
    Normalize and validate plain-text caption and location_name.
    Blank strings normalize to None. Raises HTTP 422 on invalid input.
    """
    norm_caption = _normalize_optional_text(caption, field_name="caption")
    norm_location = _normalize_optional_text(location_name, field_name="location_name")

    try:
        return PostCreateMeta(caption=norm_caption, location_name=norm_location)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid caption or location") from exc


def _normalize_optional_text(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    if "\x00" in value:
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}")
    stripped = value.strip()
    return stripped if stripped else None


def compute_request_hash(
    *,
    caption: str | None,
    location_name: str | None,
    raw_bytes: bytes,
) -> str:
    """Compute deterministic SHA-256 hex digest of normalized metadata + file bytes."""
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    canonical = json.dumps(
        {
            "caption": caption,
            "location_name": location_name,
            "file_sha256": file_sha256,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _ensure_user_stats_exists(db: Session, user_id: int) -> None:
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = (
        insert_fn(UserStats)
        .values(user_id=user_id, post_count=0, follower_count=0, following_count=0)
        .on_conflict_do_nothing(index_elements=[UserStats.user_id])
    )
    db.execute(stmt)


def _cleanup_in_progress_claim(db: Session, claim_id: int) -> None:
    """Best-effort removal of an unreleased in-progress idempotency claim."""
    try:
        db.rollback()
        db.execute(
            delete(PostCreateIdempotencyKey).where(
                PostCreateIdempotencyKey.id == claim_id,
                PostCreateIdempotencyKey.state == "in_progress",
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.warning("Could not clean up in-progress idempotency claim id=%d", claim_id)


def _claim_idempotency_key(
    db: Session,
    *,
    user_id: int,
    idempotency_key: str,
    request_hash: str,
    now: datetime,
) -> tuple[int | None, tuple[int, dict] | None]:
    """
    Attempt to claim ``(user_id, idempotency_key)`` with ``state='in_progress'``.

    Returns:
      (claim_id, None)              – fresh claim acquired; caller owns upload & create.
      (None, (status, body_dict))   – completed replay; caller returns stored response.
    Raises HTTP 409 for hash mismatch or concurrent in-progress claim.
    """
    expires_at = now + timedelta(hours=settings.post_idempotency_ttl_hours)

    for _ in range(2):
        claim = PostCreateIdempotencyKey(
            user_id=user_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            state="in_progress",
            expires_at=expires_at,
        )
        db.add(claim)
        try:
            db.commit()
            db.refresh(claim)
            return claim.id, None
        except IntegrityError:
            db.rollback()

        existing = db.scalar(
            select(PostCreateIdempotencyKey).where(
                PostCreateIdempotencyKey.user_id == user_id,
                PostCreateIdempotencyKey.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            # Concurrent claim was cleaned up between IntegrityError and SELECT; retry once.
            continue

        if existing.request_hash != request_hash:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key already used with a different request",
            )

        if existing.state == "failed" or _as_utc(existing.expires_at) <= now:
            # Reclaim expired or matching-hash failed slot and retry insert.
            db.execute(
                delete(PostCreateIdempotencyKey).where(
                    PostCreateIdempotencyKey.id == existing.id,
                )
            )
            db.commit()
            continue

        if existing.state == "completed":
            return None, (
                existing.response_status or 202,
                existing.response_json or {},
            )

        if existing.state == "in_progress":
            raise HTTPException(status_code=409, detail=IN_PROGRESS_DETAIL)

    raise HTTPException(status_code=409, detail=IN_PROGRESS_DETAIL)


def create_post(
    db: Session,
    *,
    current_user: User,
    idempotency_key_header: str | None,
    upload: UploadFile,
    caption: str | None,
    location_name: str | None,
) -> tuple[int, dict]:
    """
    Create a processing photo post following Packet E's exact algorithm.

    Returns ``(http_status_code, response_json_dict)`` for the 202 response (or
    replayed idempotent response).
    """
    # 1. Validate Idempotency-Key header.
    idem_key = validate_idempotency_key(idempotency_key_header)

    # 2. Bounded upload read + lightweight magic-byte check + plain-text validation.
    raw_bytes = read_bounded_upload(upload)
    meta = validate_post_meta(caption, location_name)

    # 3. Compute request hash and claim idempotency slot before touching storage.
    now = _utc_now()
    request_hash = compute_request_hash(
        caption=meta.caption,
        location_name=meta.location_name,
        raw_bytes=raw_bytes,
    )
    claim_id, replay = _claim_idempotency_key(
        db,
        user_id=current_user.id,
        idempotency_key=idem_key,
        request_hash=request_hash,
        now=now,
    )
    if replay is not None:
        return replay

    assert claim_id is not None

    # 4. Upload raw bytes to private temporary object key.
    upload_uuid = generate_upload_uuid()
    try:
        source_key = upload_post_source(upload_uuid, raw_bytes)
    except (BotoCoreError, ClientError, OSError) as exc:
        _cleanup_in_progress_claim(db, claim_id)
        raise HTTPException(status_code=503, detail="Media storage is unavailable") from exc
    finally:
        del raw_bytes

    # 5. Single atomic transaction creating Post, PostMedia, PostStats, UserStats,
    #    outbox event, and completing the idempotency record.
    try:
        post = Post(
            author_id=current_user.id,
            kind="photo",
            caption=meta.caption,
            location_name=meta.location_name,
            status="processing",
            created_at=now,
        )
        db.add(post)
        db.flush()

        media = PostMedia(
            post_id=post.id,
            position=0,
            media_type="image",
            original_key=source_key,
            status="uploaded",
            created_at=now,
        )
        db.add(media)
        db.flush()

        db.add(PostStats(post_id=post.id))
        _ensure_user_stats_exists(db, current_user.id)

        enqueue_event(
            db,
            EVENT_MEDIA_PROCESS_REQUESTED,
            "post",
            post.id,
            {"post_id": post.id, "media_id": media.id},
            available_at=now,
        )

        post_read: PostRead = serialize_post(db, post, viewer_id=current_user.id)
        response_body = post_read.model_dump(mode="json")

        idem_res = db.execute(
            update(PostCreateIdempotencyKey)
            .where(
                PostCreateIdempotencyKey.id == claim_id,
                PostCreateIdempotencyKey.state == "in_progress",
            )
            .values(
                post_id=post.id,
                state="completed",
                response_status=202,
                response_json=response_body,
            )
        )
        if idem_res.rowcount != 1:
            raise RuntimeError("Idempotency claim lost before commit")

        # 6. Commit.
        db.commit()
    except Exception as exc:
        db.rollback()
        try:
            delete_post_object(source_key)
        except Exception as cleanup_exc:
            logger.warning(
                "Best-effort temporary upload cleanup failed: %s",
                type(cleanup_exc).__name__,
            )
        _cleanup_in_progress_claim(db, claim_id)
        if isinstance(exc, HTTPException):
            raise
        logger.exception("Failed to commit post creation post_user_id=%d", current_user.id)
        raise HTTPException(status_code=500, detail="Could not create post") from exc

    # 7. Return 202 with serialized processing post.
    return 202, response_body


def get_post(db: Session, *, post_id: int, viewer_id: int) -> PostRead:
    """Fetch a single visible post using B's visibility and canonical serializer."""
    post = get_visible_post_or_404(db, post_id, viewer_id, include_author_private=True)
    if post.created_at.tzinfo is None:
        post.created_at = post.created_at.replace(tzinfo=timezone.utc)
    return serialize_post(db, post, viewer_id)


def list_user_posts(
    db: Session,
    *,
    username: str,
    viewer_id: int,
    cursor: str | None,
    limit: int,
) -> PostPage:
    """
    List a user's posts with cursor pagination.
    Published posts for other viewers; author also sees own processing/failed posts.
    """
    target_user = db.scalar(select(User).where(User.username == username))
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    cursor_dt: datetime | None = None
    cursor_id: int | None = None
    if cursor is not None:
        try:
            cursor_dt, cursor_id = decode_cursor(cursor)
        except (InvalidCursor, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=422, detail="Invalid cursor") from exc

    include_private = viewer_id == target_user.id
    stmt = get_post_page_query(
        author_id=target_user.id,
        viewer_id=viewer_id,
        cursor_dt=cursor_dt,
        cursor_id=cursor_id,
        include_non_published=include_private,
    ).limit(limit + 1)

    rows = list(db.scalars(stmt).all())
    for row in rows:
        if row.created_at.tzinfo is None:
            row.created_at = row.created_at.replace(tzinfo=timezone.utc)
    return build_post_page(db, rows, viewer_id=viewer_id, limit=limit)


def delete_post(db: Session, *, post_id: int, current_user_id: int) -> None:
    """
    Soft-delete a post owned by ``current_user_id``, decrement ``UserStats.post_count``
    only if it was previously published, and enqueue ``post.media_cleanup_requested``.

    Raises HTTP 404 if missing, already deleted, or not authored by caller.
    """
    now = _utc_now()

    # Transition published -> deleted atomically first so post_count decrements iff published.
    pub_res = db.execute(
        update(Post)
        .where(
            Post.id == post_id,
            Post.author_id == current_user_id,
            Post.deleted_at.is_(None),
            Post.status == "published",
        )
        .values(status="deleted", deleted_at=now)
    )
    was_published = pub_res.rowcount == 1

    if not was_published:
        other_res = db.execute(
            update(Post)
            .where(
                Post.id == post_id,
                Post.author_id == current_user_id,
                Post.deleted_at.is_(None),
                Post.status.in_(("draft", "processing", "failed")),
            )
            .values(status="deleted", deleted_at=now)
        )
        if other_res.rowcount != 1:
            db.rollback()
            raise HTTPException(status_code=404, detail="Post not found")

    if was_published:
        db.execute(
            update(UserStats)
            .where(UserStats.user_id == current_user_id)
            .values(
                post_count=case(
                    (UserStats.post_count > 0, UserStats.post_count - 1),
                    else_=0,
                )
            )
        )

    enqueue_event(
        db,
        EVENT_MEDIA_CLEANUP_REQUESTED,
        "post",
        post_id,
        {"post_id": post_id},
        available_at=now,
    )
    db.commit()
