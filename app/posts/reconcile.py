"""
Counter reconciliation service for UserStats and PostStats (Packet I).

Recomputes authoritative counts from base tables using batched GROUP BY queries:
- UserStats:
    * post_count      <- COUNT(posts WHERE status = 'published' AND deleted_at IS NULL)
    * follower_count  <- COUNT(follows WHERE following_id = user_id)
    * following_count <- COUNT(follows WHERE follower_id = user_id)
- PostStats:
    * like_count      <- COUNT(likes WHERE post_id = post_id)
    * comment_count   <- COUNT(comments WHERE post_id = post_id AND deleted_at IS NULL)
    * save_count      <- COUNT(saves WHERE post_id = post_id)

Dry-run by default (``apply=False``): reports all differences without mutating
any database rows. Only ``apply=True`` writes repairs in a single transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.posts.models import Post, PostStats
from app.social.models import Comment, Follow, Like, Save, UserStats
from app.users.models import User


@dataclass(frozen=True, slots=True)
class CounterDiff:
    """Single counter field discrepancy between stored and authoritative counts."""

    entity_type: str  # "user_stats" or "post_stats"
    entity_id: int
    field: str
    stored: int
    expected: int


@dataclass(slots=True)
class ReconciliationReport:
    """Result of a counter reconciliation scan (and optional repair)."""

    user_diffs: list[CounterDiff] = field(default_factory=list)
    post_diffs: list[CounterDiff] = field(default_factory=list)
    applied: bool = False
    users_repaired: int = 0
    posts_repaired: int = 0

    @property
    def has_drift(self) -> bool:
        return bool(self.user_diffs or self.post_diffs)


def _group_counts(db: Session, stmt) -> dict[int, int]:
    return {row_id: int(count) for row_id, count in db.execute(stmt).all()}


def reconcile_counters(db: Session, *, apply: bool = False) -> ReconciliationReport:
    """
    Compare stored ``UserStats`` and ``PostStats`` against authoritative base
    tables. Applies repairs only when ``apply=True``.
    """
    report = ReconciliationReport(applied=apply)

    # ------------------------------------------------------------------
    # 1. Recompute expected UserStats
    # ------------------------------------------------------------------
    all_user_ids = set(db.scalars(select(User.id)).all())
    stored_user_stats = {
        row.user_id: row for row in db.scalars(select(UserStats)).all()
    }
    all_user_ids |= set(stored_user_stats.keys())

    expected_post_counts = _group_counts(
        db,
        select(Post.author_id, func.count(Post.id))
        .where(Post.status == "published", Post.deleted_at.is_(None))
        .group_by(Post.author_id),
    )
    expected_follower_counts = _group_counts(
        db,
        select(Follow.following_id, func.count(Follow.follower_id)).group_by(
            Follow.following_id
        ),
    )
    expected_following_counts = _group_counts(
        db,
        select(Follow.follower_id, func.count(Follow.following_id)).group_by(
            Follow.follower_id
        ),
    )

    user_repairs: list[tuple[int, int, int, int]] = []
    for uid in sorted(all_user_ids):
        exp_posts = expected_post_counts.get(uid, 0)
        exp_followers = expected_follower_counts.get(uid, 0)
        exp_following = expected_following_counts.get(uid, 0)

        existing = stored_user_stats.get(uid)
        if existing is None:
            # Only flag missing UserStats as drift if the user has non-zero activity.
            if exp_posts == 0 and exp_followers == 0 and exp_following == 0:
                continue
            stored_posts, stored_followers, stored_following = 0, 0, 0
        else:
            stored_posts = existing.post_count
            stored_followers = existing.follower_count
            stored_following = existing.following_count

        drifted = False
        for fname, stored_val, exp_val in (
            ("post_count", stored_posts, exp_posts),
            ("follower_count", stored_followers, exp_followers),
            ("following_count", stored_following, exp_following),
        ):
            if stored_val != exp_val:
                drifted = True
                report.user_diffs.append(
                    CounterDiff(
                        entity_type="user_stats",
                        entity_id=uid,
                        field=fname,
                        stored=stored_val,
                        expected=exp_val,
                    )
                )

        if drifted:
            user_repairs.append((uid, exp_posts, exp_followers, exp_following))

    # ------------------------------------------------------------------
    # 2. Recompute expected PostStats
    # ------------------------------------------------------------------
    all_post_ids = set(db.scalars(select(Post.id)).all())
    stored_post_stats = {
        row.post_id: row for row in db.scalars(select(PostStats)).all()
    }
    all_post_ids |= set(stored_post_stats.keys())

    expected_like_counts = _group_counts(
        db,
        select(Like.post_id, func.count(Like.user_id)).group_by(Like.post_id),
    )
    expected_comment_counts = _group_counts(
        db,
        select(Comment.post_id, func.count(Comment.id))
        .where(Comment.deleted_at.is_(None))
        .group_by(Comment.post_id),
    )
    expected_save_counts = _group_counts(
        db,
        select(Save.post_id, func.count(Save.user_id)).group_by(Save.post_id),
    )

    post_repairs: list[tuple[int, int, int, int]] = []
    for pid in sorted(all_post_ids):
        exp_likes = expected_like_counts.get(pid, 0)
        exp_comments = expected_comment_counts.get(pid, 0)
        exp_saves = expected_save_counts.get(pid, 0)

        existing = stored_post_stats.get(pid)
        if existing is None:
            if exp_likes == 0 and exp_comments == 0 and exp_saves == 0:
                continue
            stored_likes, stored_comments, stored_saves = 0, 0, 0
        else:
            stored_likes = existing.like_count
            stored_comments = existing.comment_count
            stored_saves = existing.save_count

        drifted = False
        for fname, stored_val, exp_val in (
            ("like_count", stored_likes, exp_likes),
            ("comment_count", stored_comments, exp_comments),
            ("save_count", stored_saves, exp_saves),
        ):
            if stored_val != exp_val:
                drifted = True
                report.post_diffs.append(
                    CounterDiff(
                        entity_type="post_stats",
                        entity_id=pid,
                        field=fname,
                        stored=stored_val,
                        expected=exp_val,
                    )
                )

        if drifted:
            post_repairs.append((pid, exp_likes, exp_comments, exp_saves))

    # ------------------------------------------------------------------
    # 3. Apply repairs only when explicitly requested
    # ------------------------------------------------------------------
    if not apply:
        db.rollback()
        return report

    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert

    for uid, exp_posts, exp_followers, exp_following in user_repairs:
        stmt = (
            insert_fn(UserStats)
            .values(
                user_id=uid,
                post_count=exp_posts,
                follower_count=exp_followers,
                following_count=exp_following,
            )
            .on_conflict_do_update(
                index_elements=[UserStats.user_id],
                set_={
                    "post_count": exp_posts,
                    "follower_count": exp_followers,
                    "following_count": exp_following,
                },
            )
        )
        db.execute(stmt)
        report.users_repaired += 1

    for pid, exp_likes, exp_comments, exp_saves in post_repairs:
        stmt = (
            insert_fn(PostStats)
            .values(
                post_id=pid,
                like_count=exp_likes,
                comment_count=exp_comments,
                save_count=exp_saves,
            )
            .on_conflict_do_update(
                index_elements=[PostStats.post_id],
                set_={
                    "like_count": exp_likes,
                    "comment_count": exp_comments,
                    "save_count": exp_saves,
                },
            )
        )
        db.execute(stmt)
        report.posts_repaired += 1

    db.commit()
    return report
