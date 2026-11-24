"""
ORM models for the social graph: follows, likes, comments, saves, and
per-user statistics.

Foreign-key policy (from phase-1-agent-work-breakdown.md):
  - follows.follower_id / following_id -> users.id   RESTRICT
  - likes.user_id -> users.id                        RESTRICT
  - likes.post_id -> posts.id                        CASCADE (hard-delete)
  - comments.author_id -> users.id                   RESTRICT
  - comments.post_id -> posts.id                     CASCADE (hard-delete)
  - saves.user_id -> users.id                        RESTRICT
  - saves.post_id -> posts.id                        CASCADE (hard-delete)
  - user_stats.user_id -> users.id                   CASCADE (recomputable cache)

Composite primary keys on Follow, Like, and Save make idempotent
insert/delete safe at the database level.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# ---------------------------------------------------------------------------
# Follow
# ---------------------------------------------------------------------------


class Follow(Base):
    """Directed social-graph edge: follower -> following."""

    __tablename__ = "follows"

    __table_args__ = (
        # Prevent self-follow at the database layer.
        CheckConstraint(
            "follower_id <> following_id",
            name="ck_follows_no_self_follow",
        ),
        # Index for efficient "who follows this user?" queries (follower listing).
        Index("ix_follows_following_created", "following_id", sa.text("created_at DESC")),
    )

    follower_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
        nullable=False,
    )
    following_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ---------------------------------------------------------------------------
# Like
# ---------------------------------------------------------------------------


class Like(Base):
    """One active like per (user, post) pair."""

    __tablename__ = "likes"

    __table_args__ = (
        # Efficient "how many/who liked this post?" queries.
        Index("ix_likes_post_created", "post_id", sa.text("created_at DESC")),
    )

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
        nullable=False,
    )
    post_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ---------------------------------------------------------------------------
# Comment
# ---------------------------------------------------------------------------


class Comment(Base):
    """Flat discussion comment on a post.  Soft-deleted via deleted_at."""

    __tablename__ = "comments"

    __table_args__ = (
        # Newest-first comment listing with stable ID tie-breaker.
        Index("ix_comments_post_created_id", "post_id", sa.text("created_at DESC"), sa.text("id DESC")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------


class Save(Base):
    """Private bookmark: one save per (user, post) pair."""

    __tablename__ = "saves"

    __table_args__ = (
        # Efficient "saved posts for this user?" queries.
        Index("ix_saves_post_created", "post_id", sa.text("created_at DESC")),
    )

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
        nullable=False,
    )
    post_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ---------------------------------------------------------------------------
# UserStats
# ---------------------------------------------------------------------------


class UserStats(Base):
    """Materialized profile counters.  user_id is both PK and FK."""

    __tablename__ = "user_stats"

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    post_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    follower_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    following_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
