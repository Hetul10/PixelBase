"""
ORM models for posts, post media, post statistics, and post-creation
idempotency keys.

Foreign-key policy (from phase-1-agent-work-breakdown.md):
  - posts.author_id -> users.id          RESTRICT  (account deletion out of scope)
  - post_media.post_id -> posts.id       CASCADE   (hard-delete propagates)
  - post_stats.post_id -> posts.id       CASCADE   (hard-delete propagates)
  - post_create_idempotency_keys.user_id -> users.id  CASCADE (ephemeral)

All timestamps are UTC-aware (timezone=True).
Counter columns are non-nullable integers defaulting to 0.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# ---------------------------------------------------------------------------
# Post
# ---------------------------------------------------------------------------

POST_KIND_VALUES = ("photo", "video", "story")
POST_STATUS_VALUES = ("draft", "processing", "published", "failed", "deleted")


class Post(Base):
    """The public content record and lifecycle owner."""

    __tablename__ = "posts"

    __table_args__ = (
        CheckConstraint(
            "kind IN ('photo', 'video', 'story')",
            name="ck_posts_kind",
        ),
        CheckConstraint(
            "status IN ('draft', 'processing', 'published', 'failed', 'deleted')",
            name="ck_posts_status",
        ),
        # Profile grid ordering: author's posts newest-first with stable ID tie-breaker.
        Index("ix_posts_author_created_id", "author_id", sa.text("created_at DESC"), sa.text("id DESC")),
        # Partial index for published, non-deleted posts (PostgreSQL-only SQL expression).
        # A portable non-partial version is included below; the migration adds the partial one.
        Index("ix_posts_published", "status", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    author_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="photo")
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    location_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="processing")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------
# PostMedia
# ---------------------------------------------------------------------------

MEDIA_TYPE_VALUES = ("image", "video")
MEDIA_STATUS_VALUES = ("uploaded", "processing", "ready", "failed", "deleted")


class PostMedia(Base):
    """Ordered media assets attached to a post and their processing state."""

    __tablename__ = "post_media"

    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_post_media_position_non_negative"),
        CheckConstraint(
            "media_type IN ('image', 'video')",
            name="ck_post_media_media_type",
        ),
        CheckConstraint(
            "status IN ('uploaded', 'processing', 'ready', 'failed', 'deleted')",
            name="ck_post_media_status",
        ),
        UniqueConstraint("post_id", "position", name="uq_post_media_post_position"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_type: Mapped[str] = mapped_column(String(10), nullable=False, default="image")

    # Storage object keys — never exposed in API responses.
    original_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    display_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    thumbnail_key: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # Dimensions / metadata (populated by worker after processing).
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="uploaded")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ---------------------------------------------------------------------------
# PostStats
# ---------------------------------------------------------------------------


class PostStats(Base):
    """Materialized counters for a post.  post_id is both PK and FK."""

    __tablename__ = "post_stats"

    post_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        primary_key=True,
    )
    like_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    comment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    save_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---------------------------------------------------------------------------
# PostCreateIdempotencyKey
# ---------------------------------------------------------------------------

IDEMPOTENCY_STATE_VALUES = ("in_progress", "completed", "failed")


class PostCreateIdempotencyKey(Base):
    """Durable request record that prevents double-post on client retry."""

    __tablename__ = "post_create_idempotency_keys"

    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_user_key"),
        CheckConstraint(
            "state IN ('in_progress', 'completed', 'failed')",
            name="ck_post_create_idempotency_keys_state",
        ),
        # Retention-cleanup index: drop expired rows efficiently.
        Index("ix_idempotency_expires_at", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # At most 255 chars; SHA-256 hex digest for request_hash.
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="in_progress")
    post_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Stored response for cache-hit replay.
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_json: Mapped[dict | None] = mapped_column(
        sa.JSON().with_variant(JSON(), "postgresql"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
