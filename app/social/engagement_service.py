"""
Service layer for likes, flat comments, and private saves (Packet G).

Guarantees:
- Every engagement action requires a published, non-deleted post via Packet B's
  canonical ``get_visible_post_or_404(..., include_author_private=False)``.
- Likes and saves use conflict-safe SQL (`INSERT ... ON CONFLICT DO NOTHING` and
  `DELETE ... RETURNING`) and adjust `PostStats` counters only when the
  relationship row actually changed.
- `post.liked` outbox event is enqueued only on newly inserted likes.
- Comments validate trimmed plain-text length (1..1000 chars), increment
  `PostStats.comment_count` and enqueue `comment.created` atomically, list
  newest-first excluding soft-deleted rows, and allow author-only atomic
  soft-delete (decrementing `comment_count` once).
- Saved post list returns only the caller's saves joined to published,
  non-deleted posts and uses Packet B's canonical ``build_post_page``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import and_, case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.activity.service import enqueue_event
from app.posts.models import Post, PostStats
from app.posts.query import (
    InvalidCursor,
    build_post_page,
    decode_cursor,
    encode_cursor,
    get_visible_post_or_404,
)
from app.posts.schemas import PostAuthor
from app.social.models import Comment, Like, Save
from app.social.schemas import (
    CommentPage,
    CommentRead,
    LikeState,
    PostPage,
    SaveState,
)
from app.users.models import User

EVENT_POST_LIKED = "post.liked"
EVENT_COMMENT_CREATED = "comment.created"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _decode_cursor_or_422(cursor: str | None) -> tuple[datetime | None, int | None]:
    if cursor is None:
        return None, None
    try:
        return decode_cursor(cursor)
    except (InvalidCursor, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc


def _increment_post_stat(
    db: Session,
    *,
    post_id: int,
    field: Literal["like_count", "comment_count", "save_count"],
) -> None:
    """Atomically increment a PostStats counter, creating the row if missing."""
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    col = getattr(PostStats, field)
    stmt = (
        insert_fn(PostStats)
        .values(
            post_id=post_id,
            like_count=1 if field == "like_count" else 0,
            comment_count=1 if field == "comment_count" else 0,
            save_count=1 if field == "save_count" else 0,
        )
        .on_conflict_do_update(
            index_elements=[PostStats.post_id],
            set_={field: col + 1},
        )
    )
    db.execute(stmt)


def _decrement_post_stat(
    db: Session,
    *,
    post_id: int,
    field: Literal["like_count", "comment_count", "save_count"],
) -> None:
    """Decrement a PostStats counter guarded at 0."""
    col = getattr(PostStats, field)
    db.execute(
        update(PostStats)
        .where(PostStats.post_id == post_id)
        .values({field: case((col > 0, col - 1), else_=0)})
    )


# ---------------------------------------------------------------------------
# Likes
# ---------------------------------------------------------------------------


def like_post(db: Session, *, post_id: int, current_user: User) -> LikeState:
    """Idempotently like a published post and return current like count."""
    get_visible_post_or_404(db, post_id, current_user.id, include_author_private=False)

    now = _utc_now()
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    res = db.execute(
        insert_fn(Like)
        .values(user_id=current_user.id, post_id=post_id, created_at=now)
        .on_conflict_do_nothing(index_elements=[Like.user_id, Like.post_id])
    )
    inserted = res.rowcount == 1

    if inserted:
        _increment_post_stat(db, post_id=post_id, field="like_count")
        enqueue_event(
            db,
            EVENT_POST_LIKED,
            "post",
            post_id,
            {"user_id": current_user.id, "post_id": post_id},
            available_at=now,
        )

    db.commit()

    like_count = db.scalar(
        select(PostStats.like_count).where(PostStats.post_id == post_id)
    )
    return LikeState(liked=True, like_count=like_count if like_count is not None else 0)


def unlike_post(db: Session, *, post_id: int, current_user: User) -> LikeState:
    """Idempotently unlike a published post and return current like count."""
    get_visible_post_or_404(db, post_id, current_user.id, include_author_private=False)

    deleted_rows = db.execute(
        delete(Like)
        .where(Like.user_id == current_user.id, Like.post_id == post_id)
        .returning(Like.user_id)
    ).all()

    if deleted_rows:
        _decrement_post_stat(db, post_id=post_id, field="like_count")

    db.commit()

    like_count = db.scalar(
        select(PostStats.like_count).where(PostStats.post_id == post_id)
    )
    return LikeState(liked=False, like_count=like_count if like_count is not None else 0)


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------


def _validate_comment_body(raw_body: str) -> str:
    if "\x00" in raw_body:
        raise HTTPException(status_code=422, detail="Invalid comment body")
    trimmed = raw_body.strip()
    if not trimmed or len(trimmed) > 1000:
        raise HTTPException(
            status_code=422,
            detail="Comment body must be between 1 and 1000 characters",
        )
    return trimmed


def create_comment(
    db: Session,
    *,
    post_id: int,
    current_user: User,
    raw_body: str,
) -> CommentRead:
    """Create a flat comment on a published post and increment comment_count."""
    body = _validate_comment_body(raw_body)
    get_visible_post_or_404(db, post_id, current_user.id, include_author_private=False)

    now = _utc_now()
    comment = Comment(
        post_id=post_id,
        author_id=current_user.id,
        body=body,
        created_at=now,
    )
    db.add(comment)
    db.flush()

    _increment_post_stat(db, post_id=post_id, field="comment_count")
    enqueue_event(
        db,
        EVENT_COMMENT_CREATED,
        "comment",
        comment.id,
        {"comment_id": comment.id, "post_id": post_id, "author_id": current_user.id},
        available_at=now,
    )
    db.commit()

    return CommentRead(
        id=comment.id,
        post_id=comment.post_id,
        author=PostAuthor(
            id=current_user.id,
            username=current_user.username,
            avatar_url=current_user.avatar_url,
        ),
        body=comment.body,
        created_at=_as_utc(comment.created_at),
    )


def list_comments(
    db: Session,
    *,
    post_id: int,
    viewer_id: int,
    cursor: str | None,
    limit: int,
) -> CommentPage:
    """List active (non-deleted) comments for a published post, newest first."""
    get_visible_post_or_404(db, post_id, viewer_id, include_author_private=False)
    cursor_dt, cursor_id = _decode_cursor_or_422(cursor)

    stmt = (
        select(Comment, User)
        .join(User, User.id == Comment.author_id)
        .where(
            Comment.post_id == post_id,
            Comment.deleted_at.is_(None),
        )
    )
    if cursor_dt is not None and cursor_id is not None:
        stmt = stmt.where(
            or_(
                Comment.created_at < cursor_dt,
                and_(Comment.created_at == cursor_dt, Comment.id < cursor_id),
            )
        )

    stmt = stmt.order_by(Comment.created_at.desc(), Comment.id.desc()).limit(limit + 1)
    rows = db.execute(stmt).all()

    has_next = len(rows) > limit
    page_rows = rows[:limit] if has_next else rows

    items = [
        CommentRead(
            id=comment.id,
            post_id=comment.post_id,
            author=PostAuthor(
                id=author.id,
                username=author.username,
                avatar_url=author.avatar_url,
            ),
            body=comment.body,
            created_at=_as_utc(comment.created_at),
        )
        for comment, author in page_rows
    ]

    next_cursor: str | None = None
    if has_next and items:
        last = items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return CommentPage(items=items, next_cursor=next_cursor)


def delete_comment(db: Session, *, comment_id: int, current_user_id: int) -> None:
    """
    Soft-delete a comment authored by ``current_user_id`` and decrement
    ``PostStats.comment_count`` once. Raises HTTP 404 if missing, already deleted,
    or not owned by the caller.
    """
    now = _utc_now()
    deleted_post_id = db.execute(
        update(Comment)
        .where(
            Comment.id == comment_id,
            Comment.author_id == current_user_id,
            Comment.deleted_at.is_(None),
        )
        .values(deleted_at=now)
        .returning(Comment.post_id)
    ).scalar_one_or_none()

    if deleted_post_id is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Comment not found")

    _decrement_post_stat(db, post_id=deleted_post_id, field="comment_count")
    db.commit()


# ---------------------------------------------------------------------------
# Private saves
# ---------------------------------------------------------------------------


def save_post(db: Session, *, post_id: int, current_user: User) -> SaveState:
    """Idempotently save a published post privately without exposing save_count."""
    get_visible_post_or_404(db, post_id, current_user.id, include_author_private=False)

    now = _utc_now()
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    res = db.execute(
        insert_fn(Save)
        .values(user_id=current_user.id, post_id=post_id, created_at=now)
        .on_conflict_do_nothing(index_elements=[Save.user_id, Save.post_id])
    )
    if res.rowcount == 1:
        _increment_post_stat(db, post_id=post_id, field="save_count")

    db.commit()
    return SaveState(saved=True)


def unsave_post(db: Session, *, post_id: int, current_user: User) -> SaveState:
    """Idempotently unsave a published post."""
    get_visible_post_or_404(db, post_id, current_user.id, include_author_private=False)

    deleted_rows = db.execute(
        delete(Save)
        .where(Save.user_id == current_user.id, Save.post_id == post_id)
        .returning(Save.user_id)
    ).all()

    if deleted_rows:
        _decrement_post_stat(db, post_id=post_id, field="save_count")

    db.commit()
    return SaveState(saved=False)


def list_saved_posts(
    db: Session,
    *,
    current_user_id: int,
    cursor: str | None,
    limit: int,
) -> PostPage:
    """
    List the authenticated caller's saved posts using Packet B's canonical
    ``PostPage`` serializer. Excludes deleted and non-published posts.
    """
    cursor_dt, cursor_id = _decode_cursor_or_422(cursor)

    stmt = (
        select(Post)
        .join(Save, Save.post_id == Post.id)
        .where(
            Save.user_id == current_user_id,
            Post.status == "published",
            Post.deleted_at.is_(None),
        )
    )
    if cursor_dt is not None and cursor_id is not None:
        stmt = stmt.where(
            or_(
                Post.created_at < cursor_dt,
                and_(Post.created_at == cursor_dt, Post.id < cursor_id),
            )
        )

    stmt = stmt.order_by(Post.created_at.desc(), Post.id.desc()).limit(limit + 1)
    rows = list(db.scalars(stmt).all())
    for row in rows:
        if row.created_at.tzinfo is None:
            row.created_at = row.created_at.replace(tzinfo=timezone.utc)

    return build_post_page(db, rows, viewer_id=current_user_id, limit=limit)
