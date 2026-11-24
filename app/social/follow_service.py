"""
Service layer for the directed follow graph and UserStats updates (Packet F).

Guarantees:
- Self-follow rejected with HTTP 400 before any write.
- Missing target user returns HTTP 404.
- Follow/unfollow are idempotent using conflict-safe SQL (`INSERT ... ON CONFLICT
  DO NOTHING` and `DELETE ... RETURNING`).
- `UserStats.follower_count` / `following_count` change ONLY when a `follows`
  row actually changes, creating missing `UserStats` rows safely.
- `follow.created` outbox event is enqueued only on newly inserted follows.
- Followers/following lists use cursor pagination ordered by
  `(created_at DESC, user_id DESC)` and batch-load viewer `following` flags.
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
from app.posts.query import InvalidCursor, decode_cursor, encode_cursor
from app.social.models import Follow, UserStats
from app.social.schemas import RelationshipState, UserSummary, UserSummaryPage
from app.users.models import User

EVENT_FOLLOW_CREATED = "follow.created"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _get_user_by_username_or_404(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def _increment_user_stat(
    db: Session,
    *,
    user_id: int,
    field: Literal["follower_count", "following_count"],
) -> None:
    """Atomically increment follower_count or following_count, creating UserStats if missing."""
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    initial_follower = 1 if field == "follower_count" else 0
    initial_following = 1 if field == "following_count" else 0
    col = getattr(UserStats, field)
    stmt = (
        insert_fn(UserStats)
        .values(
            user_id=user_id,
            post_count=0,
            follower_count=initial_follower,
            following_count=initial_following,
        )
        .on_conflict_do_update(
            index_elements=[UserStats.user_id],
            set_={field: col + 1},
        )
    )
    db.execute(stmt)


def _decrement_user_stat(
    db: Session,
    *,
    user_id: int,
    field: Literal["follower_count", "following_count"],
) -> None:
    """Decrement follower_count or following_count guarded at 0."""
    col = getattr(UserStats, field)
    db.execute(
        update(UserStats)
        .where(UserStats.user_id == user_id)
        .values({field: case((col > 0, col - 1), else_=0)})
    )


def follow_user(
    db: Session,
    *,
    current_user: User,
    username: str,
) -> RelationshipState:
    """Idempotently follow ``username`` and return current follower count."""
    target = _get_user_by_username_or_404(db, username)
    if target.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot follow yourself")

    now = _utc_now()
    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    res = db.execute(
        insert_fn(Follow)
        .values(
            follower_id=current_user.id,
            following_id=target.id,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=[Follow.follower_id, Follow.following_id])
    )
    inserted = res.rowcount == 1

    if inserted:
        _increment_user_stat(db, user_id=current_user.id, field="following_count")
        _increment_user_stat(db, user_id=target.id, field="follower_count")
        enqueue_event(
            db,
            EVENT_FOLLOW_CREATED,
            "user",
            target.id,
            {"follower_id": current_user.id, "following_id": target.id},
            available_at=now,
        )

    db.commit()

    follower_count = db.scalar(
        select(UserStats.follower_count).where(UserStats.user_id == target.id)
    )
    return RelationshipState(
        following=True,
        follower_count=follower_count if follower_count is not None else 0,
    )


def unfollow_user(
    db: Session,
    *,
    current_user: User,
    username: str,
) -> None:
    """Idempotently unfollow ``username``, decrementing counts only if a row was deleted."""
    target = _get_user_by_username_or_404(db, username)

    deleted_rows = db.execute(
        delete(Follow)
        .where(
            Follow.follower_id == current_user.id,
            Follow.following_id == target.id,
        )
        .returning(Follow.follower_id)
    ).all()

    if deleted_rows:
        _decrement_user_stat(db, user_id=current_user.id, field="following_count")
        _decrement_user_stat(db, user_id=target.id, field="follower_count")

    db.commit()


def _list_follow_relations(
    db: Session,
    *,
    username: str,
    viewer_id: int,
    direction: Literal["followers", "following"],
    cursor: str | None,
    limit: int,
) -> UserSummaryPage:
    target = _get_user_by_username_or_404(db, username)

    cursor_dt: datetime | None = None
    cursor_id: int | None = None
    if cursor is not None:
        try:
            cursor_dt, cursor_id = decode_cursor(cursor)
        except (InvalidCursor, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=422, detail="Invalid cursor") from exc

    if direction == "followers":
        filter_col = Follow.following_id
        peer_col = Follow.follower_id
    else:
        filter_col = Follow.follower_id
        peer_col = Follow.following_id

    stmt = (
        select(Follow.created_at, User)
        .join(User, User.id == peer_col)
        .where(filter_col == target.id)
    )
    if cursor_dt is not None and cursor_id is not None:
        stmt = stmt.where(
            or_(
                Follow.created_at < cursor_dt,
                and_(Follow.created_at == cursor_dt, peer_col < cursor_id),
            )
        )

    stmt = stmt.order_by(Follow.created_at.desc(), peer_col.desc()).limit(limit + 1)
    rows = db.execute(stmt).all()

    has_next = len(rows) > limit
    page_rows = rows[:limit] if has_next else rows

    peer_ids = [user.id for _, user in page_rows]
    viewer_following_ids: set[int] = set()
    if peer_ids:
        viewer_following_ids = set(
            db.scalars(
                select(Follow.following_id).where(
                    Follow.follower_id == viewer_id,
                    Follow.following_id.in_(peer_ids),
                )
            ).all()
        )

    items = [
        UserSummary(
            id=user.id,
            username=user.username,
            avatar_url=user.avatar_url,
            following=user.id in viewer_following_ids,
        )
        for _, user in page_rows
    ]

    next_cursor: str | None = None
    if has_next and page_rows:
        last_created_at, last_user = page_rows[-1]
        next_cursor = encode_cursor(_as_utc(last_created_at), last_user.id)

    return UserSummaryPage(items=items, next_cursor=next_cursor)


def list_followers(
    db: Session,
    *,
    username: str,
    viewer_id: int,
    cursor: str | None,
    limit: int,
) -> UserSummaryPage:
    """List users who follow ``username``, newest first."""
    return _list_follow_relations(
        db,
        username=username,
        viewer_id=viewer_id,
        direction="followers",
        cursor=cursor,
        limit=limit,
    )


def list_following(
    db: Session,
    *,
    username: str,
    viewer_id: int,
    cursor: str | None,
    limit: int,
) -> UserSummaryPage:
    """List users whom ``username`` follows, newest first."""
    return _list_follow_relations(
        db,
        username=username,
        viewer_id=viewer_id,
        direction="following",
        cursor=cursor,
        limit=limit,
    )
