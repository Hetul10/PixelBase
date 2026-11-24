"""
Acceptance tests for Packet A: Social data model and migration contract.

Coverage:
  1. Base.metadata.create_all() creates every Phase 1 table in SQLite.
  2. Duplicate Like fails at the database layer (composite PK uniqueness).
  3. Duplicate Follow fails at the database layer.
  4. Self-follow fails at the database layer (check constraint).
  5. Duplicate (post_id, position) in PostMedia fails.
  6. Duplicate (user_id, idempotency_key) in PostCreateIdempotencyKey fails.
  7. Counter defaults are zero and non-null (PostStats, UserStats).
  8. Duplicate Save fails at the database layer.
  9. Invalid idempotency/outbox states fail at the database layer.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base

# Import all models so Base.metadata is fully populated.
from app.users import models as _user_models  # noqa: F401
from app.posts import models as _post_models  # noqa: F401
from app.social import models as _social_models  # noqa: F401
from app.activity import models as _activity_models  # noqa: F401

from app.posts.models import Post, PostMedia, PostStats, PostCreateIdempotencyKey
from app.social.models import Follow, Like, Comment, Save, UserStats
from app.activity.models import OutboxEvent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine():
    """In-memory SQLite engine shared for the whole module."""
    _engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(_engine)
    yield _engine
    Base.metadata.drop_all(_engine)
    _engine.dispose()


@pytest.fixture()
def db(engine):
    """Fresh session per test; rolls back after each test."""
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    yield session
    session.rollback()
    session.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_user(db, username: str, email: str | None = None):
    """Insert a minimal User row and return its id."""
    from app.users.models import User

    u = User(
        email=email or f"{username}@example.com",
        username=username,
        hashed_password="hashed",
    )
    db.add(u)
    db.flush()
    return u.id


def _make_post(db, author_id: int, status: str = "published") -> int:
    """Insert a minimal Post and return its id."""
    p = Post(author_id=author_id, kind="photo", status=status)
    db.add(p)
    db.flush()
    return p.id


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 1. Table creation
# ---------------------------------------------------------------------------


class TestTableCreation:
    EXPECTED_TABLES = {
        "posts",
        "post_media",
        "post_stats",
        "post_create_idempotency_keys",
        "follows",
        "likes",
        "comments",
        "saves",
        "user_stats",
        "outbox_events",
    }

    def test_all_phase1_tables_exist(self, engine):
        from sqlalchemy import inspect

        inspector = inspect(engine)
        existing = set(inspector.get_table_names())
        missing = self.EXPECTED_TABLES - existing
        assert not missing, f"Missing tables: {missing}"


# ---------------------------------------------------------------------------
# 2. Duplicate Like fails at database layer
# ---------------------------------------------------------------------------


class TestLikeUniqueness:
    def test_duplicate_like_raises_integrity_error(self, db):
        uid = _make_user(db, "like_user1")
        pid = _make_post(db, uid)
        db.add(Like(user_id=uid, post_id=pid, created_at=_now()))
        db.flush()
        db.add(Like(user_id=uid, post_id=pid, created_at=_now()))
        with pytest.raises(IntegrityError):
            db.flush()

    def test_different_users_can_like_same_post(self, db):
        uid1 = _make_user(db, "like_userA")
        uid2 = _make_user(db, "like_userB")
        pid = _make_post(db, uid1)
        db.add(Like(user_id=uid1, post_id=pid, created_at=_now()))
        db.add(Like(user_id=uid2, post_id=pid, created_at=_now()))
        db.flush()  # must not raise


# ---------------------------------------------------------------------------
# 3. Duplicate Follow fails at database layer
# ---------------------------------------------------------------------------


class TestFollowUniqueness:
    def test_duplicate_follow_raises_integrity_error(self, db):
        uid1 = _make_user(db, "follow_userX")
        uid2 = _make_user(db, "follow_userY")
        db.add(Follow(follower_id=uid1, following_id=uid2, created_at=_now()))
        db.flush()
        db.add(Follow(follower_id=uid1, following_id=uid2, created_at=_now()))
        with pytest.raises(IntegrityError):
            db.flush()


# ---------------------------------------------------------------------------
# 4. Self-follow fails at database layer (check constraint)
# ---------------------------------------------------------------------------


class TestSelfFollowConstraint:
    def test_self_follow_raises_integrity_error(self, db):
        uid = _make_user(db, "self_follow_user")
        db.add(Follow(follower_id=uid, following_id=uid, created_at=_now()))
        with pytest.raises(IntegrityError):
            db.flush()


# ---------------------------------------------------------------------------
# 5. Duplicate (post_id, position) in PostMedia fails
# ---------------------------------------------------------------------------


class TestPostMediaPositionUniqueness:
    def test_duplicate_post_media_position_raises(self, db):
        uid = _make_user(db, "media_user")
        pid = _make_post(db, uid)
        db.add(PostMedia(post_id=pid, position=0, media_type="image", status="uploaded"))
        db.flush()
        db.add(PostMedia(post_id=pid, position=0, media_type="image", status="uploaded"))
        with pytest.raises(IntegrityError):
            db.flush()

    def test_different_positions_allowed(self, db):
        uid = _make_user(db, "media_user2")
        pid = _make_post(db, uid)
        db.add(PostMedia(post_id=pid, position=0, media_type="image", status="uploaded"))
        db.add(PostMedia(post_id=pid, position=1, media_type="image", status="uploaded"))
        db.flush()  # must not raise


# ---------------------------------------------------------------------------
# 6. Duplicate (user_id, idempotency_key) fails at database layer
# ---------------------------------------------------------------------------


class TestIdempotencyKeyUniqueness:
    def test_duplicate_idempotency_key_raises(self, db):
        uid = _make_user(db, "idem_user")
        expires = datetime(2099, 1, 1, tzinfo=timezone.utc)
        db.add(
            PostCreateIdempotencyKey(
                user_id=uid,
                idempotency_key="key-abc",
                request_hash="a" * 64,
                state="in_progress",
                expires_at=expires,
            )
        )
        db.flush()
        db.add(
            PostCreateIdempotencyKey(
                user_id=uid,
                idempotency_key="key-abc",
                request_hash="b" * 64,
                state="in_progress",
                expires_at=expires,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()

    def test_same_key_different_user_allowed(self, db):
        uid1 = _make_user(db, "idem_userA")
        uid2 = _make_user(db, "idem_userB")
        expires = datetime(2099, 1, 1, tzinfo=timezone.utc)
        db.add(
            PostCreateIdempotencyKey(
                user_id=uid1,
                idempotency_key="shared-key",
                request_hash="c" * 64,
                state="in_progress",
                expires_at=expires,
            )
        )
        db.add(
            PostCreateIdempotencyKey(
                user_id=uid2,
                idempotency_key="shared-key",
                request_hash="d" * 64,
                state="in_progress",
                expires_at=expires,
            )
        )
        db.flush()  # must not raise


# ---------------------------------------------------------------------------
# 7. Counter defaults are zero and non-null
# ---------------------------------------------------------------------------


class TestCounterDefaults:
    def test_post_stats_defaults_to_zero(self, db):
        uid = _make_user(db, "stats_user")
        pid = _make_post(db, uid)
        ps = PostStats(post_id=pid)
        db.add(ps)
        db.flush()
        db.refresh(ps)
        assert ps.like_count == 0
        assert ps.comment_count == 0
        assert ps.save_count == 0

    def test_user_stats_defaults_to_zero(self, db):
        uid = _make_user(db, "ustats_user")
        us = UserStats(user_id=uid)
        db.add(us)
        db.flush()
        db.refresh(us)
        assert us.post_count == 0
        assert us.follower_count == 0
        assert us.following_count == 0

    def test_post_stats_counters_non_null(self, db):
        uid = _make_user(db, "nonnull_user")
        pid = _make_post(db, uid)
        ps = PostStats(post_id=pid)
        db.add(ps)
        db.flush()
        db.refresh(ps)
        assert ps.like_count is not None
        assert ps.comment_count is not None
        assert ps.save_count is not None


# ---------------------------------------------------------------------------
# 8. Duplicate Save fails at database layer
# ---------------------------------------------------------------------------


class TestSaveUniqueness:
    def test_duplicate_save_raises_integrity_error(self, db):
        uid = _make_user(db, "save_user1")
        pid = _make_post(db, uid)
        db.add(Save(user_id=uid, post_id=pid, created_at=_now()))
        db.flush()
        db.add(Save(user_id=uid, post_id=pid, created_at=_now()))
        with pytest.raises(IntegrityError):
            db.flush()

    def test_different_users_can_save_same_post(self, db):
        uid1 = _make_user(db, "save_userC")
        uid2 = _make_user(db, "save_userD")
        pid = _make_post(db, uid1)
        db.add(Save(user_id=uid1, post_id=pid, created_at=_now()))
        db.add(Save(user_id=uid2, post_id=pid, created_at=_now()))
        db.flush()  # must not raise


# ---------------------------------------------------------------------------
# 9. OutboxEvent basic insertion
# ---------------------------------------------------------------------------


class TestOutboxEvent:
    def test_outbox_event_inserts_with_defaults(self, db):
        event = OutboxEvent(
            event_type="post.media_process_requested",
            aggregate_type="post",
            aggregate_id=999,
            payload_json={"post_id": 999, "media_id": 1},
        )
        db.add(event)
        db.flush()
        db.refresh(event)
        assert event.id is not None
        assert event.status == "pending"
        assert event.attempts == 0
        assert event.locked_at is None
        assert event.locked_by is None
        assert event.lease_expires_at is None
        assert event.completed_at is None


# ---------------------------------------------------------------------------
# 10. State check constraints reject invalid values
# ---------------------------------------------------------------------------


class TestStateConstraints:
    def test_invalid_idempotency_state_raises_integrity_error(self, db):
        uid = _make_user(db, "invalid_idempotency_state_user")
        db.add(
            PostCreateIdempotencyKey(
                user_id=uid,
                idempotency_key="invalid-state-key",
                request_hash="a" * 64,
                state="not-a-state",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()

    def test_invalid_outbox_status_raises_integrity_error(self, db):
        db.add(
            OutboxEvent(
                event_type="post.media_process_requested",
                aggregate_type="post",
                aggregate_id=1,
                status="not-a-status",
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
