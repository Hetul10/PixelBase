"""add phase 1 social tables

Creates all Phase 1 tables: posts, post_media, post_stats,
post_create_idempotency_keys, follows, likes, comments, saves,
user_stats, and outbox_events.

Revision ID: 0004_add_phase_1_social_tables
Revises: 0003_add_avatar_url

Upgrade:   creates tables in dependency-safe order (parent before child).
Downgrade: drops tables in dependency-safe reverse order (child before parent).

Portable indexes are created via op.create_index().
PostgreSQL-only partial indexes are created with an inline ``postgresql_where``
clause so SQLite tests (which use Base.metadata.create_all, not Alembic) are
unaffected.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_add_phase_1_social_tables"
down_revision: Union[str, Sequence[str], None] = "0003_add_avatar_url"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # posts
    # ------------------------------------------------------------------
    op.create_table(
        "posts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False, server_default="photo"),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("location_name", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="processing"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('photo', 'video', 'story')",
            name="ck_posts_kind",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'processing', 'published', 'failed', 'deleted')",
            name="ck_posts_status",
        ),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    # Profile-grid ordering index.
    op.create_index(
        "ix_posts_author_id",
        "posts",
        ["author_id"],
        unique=False,
    )
    op.create_index(
        "ix_posts_author_created_id",
        "posts",
        ["author_id", sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
    )
    # Portable index covering status + deleted_at for published-post filters.
    op.create_index(
        "ix_posts_published",
        "posts",
        ["status", "deleted_at"],
        unique=False,
    )
    # PostgreSQL-only partial index for published, non-deleted posts.
    op.create_index(
        "ix_posts_published_partial",
        "posts",
        ["author_id", sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
        postgresql_where=sa.text("status = 'published' AND deleted_at IS NULL"),
    )

    # ------------------------------------------------------------------
    # post_media
    # ------------------------------------------------------------------
    op.create_table(
        "post_media",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("media_type", sa.String(length=10), nullable=False, server_default="image"),
        sa.Column("original_key", sa.String(length=512), nullable=True),
        sa.Column("display_key", sa.String(length=512), nullable=True),
        sa.Column("thumbnail_key", sa.String(length=512), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="uploaded"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("position >= 0", name="ck_post_media_position_non_negative"),
        sa.CheckConstraint(
            "media_type IN ('image', 'video')",
            name="ck_post_media_media_type",
        ),
        sa.CheckConstraint(
            "status IN ('uploaded', 'processing', 'ready', 'failed', 'deleted')",
            name="ck_post_media_status",
        ),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("post_id", "position", name="uq_post_media_post_position"),
    )
    op.create_index("ix_post_media_post_id", "post_media", ["post_id"], unique=False)

    # ------------------------------------------------------------------
    # post_stats
    # ------------------------------------------------------------------
    op.create_table(
        "post_stats",
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column("like_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("comment_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("save_count", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("post_id"),
    )

    # ------------------------------------------------------------------
    # post_create_idempotency_keys
    # ------------------------------------------------------------------
    op.create_table(
        "post_create_idempotency_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False, server_default="in_progress"),
        sa.Column("post_id", sa.Integer(), nullable=True),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_idempotency_user_key"),
        sa.CheckConstraint(
            "state IN ('in_progress', 'completed', 'failed')",
            name="ck_post_create_idempotency_keys_state",
        ),
    )
    op.create_index("ix_idempotency_user_id", "post_create_idempotency_keys", ["user_id"], unique=False)
    op.create_index("ix_idempotency_expires_at", "post_create_idempotency_keys", ["expires_at"], unique=False)

    # ------------------------------------------------------------------
    # user_stats
    # ------------------------------------------------------------------
    op.create_table(
        "user_stats",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("post_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("follower_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("following_count", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )

    # ------------------------------------------------------------------
    # follows
    # ------------------------------------------------------------------
    op.create_table(
        "follows",
        sa.Column("follower_id", sa.Integer(), nullable=False),
        sa.Column("following_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "follower_id <> following_id",
            name="ck_follows_no_self_follow",
        ),
        sa.ForeignKeyConstraint(["follower_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["following_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("follower_id", "following_id"),
    )
    # Follower-listing index: "who follows {following_id}?" newest first.
    op.create_index(
        "ix_follows_following_created",
        "follows",
        ["following_id", sa.text("created_at DESC")],
        unique=False,
    )

    # ------------------------------------------------------------------
    # likes
    # ------------------------------------------------------------------
    op.create_table(
        "likes",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "post_id"),
    )
    op.create_index(
        "ix_likes_post_created",
        "likes",
        ["post_id", sa.text("created_at DESC")],
        unique=False,
    )

    # ------------------------------------------------------------------
    # comments
    # ------------------------------------------------------------------
    op.create_table(
        "comments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_comments_post_id", "comments", ["post_id"], unique=False)
    op.create_index("ix_comments_author_id", "comments", ["author_id"], unique=False)
    op.create_index(
        "ix_comments_post_created_id",
        "comments",
        ["post_id", sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
    )

    # ------------------------------------------------------------------
    # saves
    # ------------------------------------------------------------------
    op.create_table(
        "saves",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "post_id"),
    )
    op.create_index(
        "ix_saves_post_created",
        "saves",
        ["post_id", sa.text("created_at DESC")],
        unique=False,
    )

    # ------------------------------------------------------------------
    # outbox_events
    # ------------------------------------------------------------------
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_id", sa.Integer(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        # No FK on aggregate_id — it is polymorphic.
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_outbox_events_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    # Worker claim: due pending events.
    op.create_index(
        "ix_outbox_status_available_id",
        "outbox_events",
        ["status", "available_at", "id"],
        unique=False,
    )
    # Expired-lease recovery.
    op.create_index(
        "ix_outbox_status_lease_id",
        "outbox_events",
        ["status", "lease_expires_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    # Drop in dependency-safe reverse order: children first, parents last.

    # outbox_events (no FK children)
    op.drop_index("ix_outbox_status_lease_id", table_name="outbox_events")
    op.drop_index("ix_outbox_status_available_id", table_name="outbox_events")
    op.drop_table("outbox_events")

    # saves
    op.drop_index("ix_saves_post_created", table_name="saves")
    op.drop_table("saves")

    # comments
    op.drop_index("ix_comments_post_created_id", table_name="comments")
    op.drop_index("ix_comments_author_id", table_name="comments")
    op.drop_index("ix_comments_post_id", table_name="comments")
    op.drop_table("comments")

    # likes
    op.drop_index("ix_likes_post_created", table_name="likes")
    op.drop_table("likes")

    # follows
    op.drop_index("ix_follows_following_created", table_name="follows")
    op.drop_table("follows")

    # user_stats
    op.drop_table("user_stats")

    # post_create_idempotency_keys
    op.drop_index("ix_idempotency_expires_at", table_name="post_create_idempotency_keys")
    op.drop_index("ix_idempotency_user_id", table_name="post_create_idempotency_keys")
    op.drop_table("post_create_idempotency_keys")

    # post_stats (references posts)
    op.drop_table("post_stats")

    # post_media (references posts)
    op.drop_index("ix_post_media_post_id", table_name="post_media")
    op.drop_table("post_media")

    # posts (drop indexes first)
    op.drop_index("ix_posts_published_partial", table_name="posts")
    op.drop_index("ix_posts_published", table_name="posts")
    op.drop_index("ix_posts_author_created_id", table_name="posts")
    op.drop_index("ix_posts_author_id", table_name="posts")
    op.drop_table("posts")
