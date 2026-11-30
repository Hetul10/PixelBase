"""
Acceptance tests for Packet D: Durable outbox repository and worker command.

Coverage:
  1. Valid queued post transitions processing/uploaded -> published/ready with
     deterministic display + thumbnail keys, dimensions, and UserStats.post_count == 1.
  2. Re-running or duplicating the same event is a no-op and never increments
     UserStats.post_count twice or rewrites storage objects.
  3. Bad source (ImageValidationError, StorageObjectTooLargeError, ImageTooLargeError)
     retries with bounded exponential backoff, clears lease, stores sanitized
     last_error, becomes terminal 'failed' after post_worker_max_attempts, and
     remains invisible to public queries (404 / omitted from lists).
  4. Concurrent/repeated event claims cannot process the same event twice;
     PostgreSQL claim statement compiles with FOR UPDATE SKIP LOCKED.
  5. Expired worker lease (lease_expires_at <= now) is reclaimed and completed
     by a later worker; stale worker cannot commit after losing its lease.
  6. Deleted post during/before processing is never resurrected to published.
  7. Transaction boundary: DB session is not held open while downloading/processing.
  8. Worker startup checks check_database_connection() and aborts on failure;
     unhandled future event types (follow.created, post.liked) are tolerated;
     scripts/run-worker.py --once exits cleanly with no work and has no FastAPI dep.
"""

from __future__ import annotations

import io
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base

# Populate Base.metadata with all models.
from app.users import models as _user_models  # noqa: F401
from app.posts import models as _post_models  # noqa: F401
from app.social import models as _social_models  # noqa: F401
from app.activity import models as _activity_models  # noqa: F401

from app.activity.models import OutboxEvent
from app.activity.service import (
    build_claim_query,
    claim_next_event,
    compute_backoff_seconds,
    enqueue_event,
    mark_event_completed,
    renew_event_lease,
    sanitize_error,
)
from app.activity.worker import run_once, run_worker
from app.core.storage import (
    StorageObjectTooLargeError,
    make_display_key,
    make_thumbnail_key,
    make_upload_key,
)
from app.posts.models import Post, PostMedia, PostStats
from app.posts.processing_service import EVENT_MEDIA_PROCESS_REQUESTED
from app.posts.query import get_post_page_query, get_visible_post_or_404
from app.social.models import UserStats
from app.users.models import User


# ---------------------------------------------------------------------------
# Helpers & in-memory SQLite fixture
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(width: int = 120, height: int = 90) -> bytes:
    img = Image.new("RGB", (width, height), color=(20, 120, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture()
def db_setup():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield engine, SessionFactory
    Base.metadata.drop_all(engine)
    engine.dispose()


class FakeStorage:
    """In-memory object store for worker tests."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_calls: list[str] = []
        self.delete_calls: list[str] = []

    def get_bytes(self, key: str, *, max_bytes: int | None = None) -> bytes:
        data = self.objects.get(key)
        if data is None:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": f"Missing {key}"}},
                "GetObject",
            )
        if max_bytes is not None and len(data) > max_bytes:
            raise StorageObjectTooLargeError("too large")
        return data

    def put_derived(self, key: str, data: bytes) -> None:
        self.put_calls.append(key)
        self.objects[key] = data

    def delete(self, key: str) -> None:
        self.delete_calls.append(key)
        self.objects.pop(key, None)


def _seed_processing_post(
    SessionFactory,
    *,
    username: str = "maya",
    caption: str = "Secret user caption",
    source_key: str | None = None,
    create_user_stats: bool = True,
    available_at: datetime | None = None,
) -> tuple[int, int, int, int, str]:
    key = source_key or make_upload_key(f"uuid-{username}")
    with SessionFactory() as db:
        user = User(
            email=f"{username}@example.com",
            username=username,
            hashed_password="hashed",
        )
        db.add(user)
        db.flush()

        if create_user_stats:
            db.add(UserStats(user_id=user.id))

        post = Post(
            author_id=user.id,
            kind="photo",
            caption=caption,
            status="processing",
        )
        db.add(post)
        db.flush()

        db.add(PostStats(post_id=post.id))

        media = PostMedia(
            post_id=post.id,
            position=0,
            media_type="image",
            original_key=key,
            status="uploaded",
        )
        db.add(media)
        db.flush()

        event = enqueue_event(
            db,
            EVENT_MEDIA_PROCESS_REQUESTED,
            "post",
            post.id,
            {"post_id": post.id, "media_id": media.id},
            available_at=available_at,
        )
        db.flush()
        ids = (user.id, post.id, media.id, event.id, key)
        db.commit()
    return ids


def _patch_storage(monkeypatch, storage: FakeStorage):
    import app.posts.processing_service as ps

    monkeypatch.setattr(ps, "get_post_object_bytes", storage.get_bytes)
    monkeypatch.setattr(ps, "put_post_derived", storage.put_derived)
    monkeypatch.setattr(ps, "delete_post_object", storage.delete)


# ---------------------------------------------------------------------------
# 1. Happy path: processing/uploaded -> published/ready
# ---------------------------------------------------------------------------


class TestHappyPathProcessing:
    def test_valid_queued_post_transitions_to_published_and_ready(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        user_id, post_id, media_id, event_id, source_key = _seed_processing_post(SessionFactory)
        storage.objects[source_key] = _make_jpeg_bytes(width=160, height=120)

        claimed = run_once(session_factory=SessionFactory, worker_id="worker-1")
        assert claimed is True

        expected_display = make_display_key(post_id, media_id)
        expected_thumb = make_thumbnail_key(post_id, media_id)
        assert expected_display in storage.objects
        assert expected_thumb in storage.objects
        assert storage.objects[expected_display][:4] == b"RIFF"
        assert storage.objects[expected_thumb][:4] == b"RIFF"

        with SessionFactory() as db:
            post = db.get(Post, post_id)
            media = db.get(PostMedia, media_id)
            stats = db.get(UserStats, user_id)
            event = db.get(OutboxEvent, event_id)

            assert post.status == "published"
            assert media.status == "ready"
            assert media.original_key is None
            assert media.display_key == expected_display
            assert media.thumbnail_key == expected_thumb
            assert media.width == 160
            assert media.height == 120
            assert stats.post_count == 1
            assert event.status == "completed"
            assert event.last_error is None
            assert event.completed_at is not None
            assert event.locked_at is None
            assert event.locked_by is None
            assert event.lease_expires_at is None
            assert event.attempts == 1

        # Temporary upload key is discarded from storage after commit.
        assert source_key in storage.delete_calls
        assert source_key not in storage.objects

        # Next run_once finds no remaining work.
        assert run_once(session_factory=SessionFactory, worker_id="worker-1") is False

    def test_creates_user_stats_row_if_absent(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        user_id, post_id, _, _, source_key = _seed_processing_post(
            SessionFactory, username="nostats", create_user_stats=False
        )
        storage.objects[source_key] = _make_jpeg_bytes()

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True

        with SessionFactory() as db:
            stats = db.get(UserStats, user_id)
            assert stats is not None
            assert stats.post_count == 1


# ---------------------------------------------------------------------------
# 2. Idempotency: duplicate event does not increment post_count twice
# ---------------------------------------------------------------------------


class TestDuplicateEventIdempotency:
    def test_duplicate_event_is_noop_and_does_not_increment_post_count(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        user_id, post_id, media_id, _, source_key = _seed_processing_post(SessionFactory)
        storage.objects[source_key] = _make_jpeg_bytes()

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True
        put_count_after_first = len(storage.put_calls)

        # Enqueue a duplicate event for the already-published post.
        with SessionFactory() as db:
            dup = enqueue_event(
                db,
                EVENT_MEDIA_PROCESS_REQUESTED,
                "post",
                post_id,
                {"post_id": post_id, "media_id": media_id},
            )
            db.commit()
            dup_id = dup.id

        assert run_once(session_factory=SessionFactory, worker_id="w2") is True

        assert len(storage.put_calls) == put_count_after_first
        with SessionFactory() as db:
            stats = db.get(UserStats, user_id)
            dup_event = db.get(OutboxEvent, dup_id)
            assert stats.post_count == 1
            assert dup_event.status == "completed"
            assert dup_event.locked_by is None
            assert dup_event.lease_expires_at is None


# ---------------------------------------------------------------------------
# 3. Retries, sanitized errors, terminal failure & public invisibility
# ---------------------------------------------------------------------------


class TestRetriesAndTerminalFailure:
    def test_bad_source_retries_with_backoff_then_fails_terminally(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        import app.activity.service as svc_mod
        import app.posts.processing_service as ps_mod

        monkeypatch.setattr(svc_mod.settings, "post_worker_max_attempts", 3)
        monkeypatch.setattr(ps_mod.settings, "post_worker_max_attempts", 3)
        monkeypatch.setattr(svc_mod.settings, "post_worker_backoff_initial_seconds", 5)
        monkeypatch.setattr(svc_mod.settings, "post_worker_backoff_cap_seconds", 60)

        t0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
        user_id, post_id, media_id, event_id, source_key = _seed_processing_post(
            SessionFactory, caption="TOP_SECRET_CAPTION", available_at=t0
        )
        # Corrupt non-image bytes.
        storage.objects[source_key] = b"<svg>not allowed</svg>"

        # Attempt 1 -> retryable failure (5s backoff).
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t0) is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            post = db.get(Post, post_id)
            assert ev.status == "pending"
            assert ev.attempts == 1
            assert ev.locked_at is None
            assert ev.locked_by is None
            assert ev.lease_expires_at is None
            assert ev.last_error == "ImageValidationError: invalid or unsupported image"
            assert ev.available_at.replace(tzinfo=timezone.utc) == t0 + timedelta(seconds=5)
            assert post.status == "processing"

        # Before backoff expires, nothing is claimed.
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t0 + timedelta(seconds=4)) is False

        # Attempt 2 -> retryable failure (10s backoff).
        t1 = t0 + timedelta(seconds=5)
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t1) is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "pending"
            assert ev.attempts == 2
            assert ev.available_at.replace(tzinfo=timezone.utc) == t1 + timedelta(seconds=10)
            assert db.get(Post, post_id).status == "processing"

        # Attempt 3 (max_attempts=3) -> terminal failure.
        t2 = t1 + timedelta(seconds=10)
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t2) is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            post = db.get(Post, post_id)
            media = db.get(PostMedia, media_id)
            stats = db.get(UserStats, user_id)

            assert ev.status == "failed"
            assert ev.attempts == 3
            assert ev.locked_at is None
            assert ev.locked_by is None
            assert ev.lease_expires_at is None
            assert ev.last_error is not None
            assert "TOP_SECRET_CAPTION" not in ev.last_error
            assert source_key not in ev.last_error
            assert post.status == "failed"
            assert media.status == "failed"
            assert stats.post_count == 0

            # Public read & list queries must exclude the failed post.
            other_user = User(email="other@example.com", username="other", hashed_password="h")
            db.add(other_user)
            db.flush()

            with pytest.raises(HTTPException) as exc_info:
                get_visible_post_or_404(db, post_id, viewer_id=other_user.id)
            assert exc_info.value.status_code == 404

            visible_rows = db.scalars(
                get_post_page_query(author_id=user_id, viewer_id=other_user.id)
            ).all()
            assert visible_rows == []

        # Temporary upload key cleaned best-effort on final failure.
        assert source_key in storage.delete_calls

        # Failed event is not reclaimed.
        assert run_once(session_factory=SessionFactory, worker_id="w2", now=t2 + timedelta(hours=1)) is False

    def test_storage_object_too_large_is_controlled_failure(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        import app.posts.processing_service as ps_mod
        import app.activity.service as svc_mod

        monkeypatch.setattr(svc_mod.settings, "post_worker_max_attempts", 1)
        monkeypatch.setattr(ps_mod.settings, "post_worker_max_attempts", 1)

        def raise_too_large(_key: str):
            raise StorageObjectTooLargeError("object > 10MB")

        monkeypatch.setattr(ps_mod, "get_post_object_bytes", raise_too_large)
        monkeypatch.setattr(ps_mod, "delete_post_object", lambda _k: None)

        _, post_id, media_id, event_id, _ = _seed_processing_post(SessionFactory, username="largeuser")

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True

        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "failed"
            assert "StorageObjectTooLargeError" in (ev.last_error or "")
            assert db.get(Post, post_id).status == "failed"
            assert db.get(PostMedia, media_id).status == "failed"

    def test_sanitize_error_strips_credentials_keys_and_captions(self):
        assert sanitize_error("ClientError postgresql://admin:secretpass@host/db uploads/abc/source") == (
            "ClientError [redacted-url] [redacted-key]"
        )
        assert compute_backoff_seconds(1) == 5
        assert compute_backoff_seconds(2) == 10
        assert compute_backoff_seconds(3) == 20
        assert compute_backoff_seconds(20) == 300


# ---------------------------------------------------------------------------
# 4. Claim exclusivity & PostgreSQL FOR UPDATE SKIP LOCKED
# ---------------------------------------------------------------------------


class TestClaimLockingAndExclusivity:
    def test_event_claim_cannot_be_claimed_twice(self, db_setup):
        _, SessionFactory = db_setup
        _seed_processing_post(SessionFactory, username="claim1")

        with SessionFactory() as db1:
            ev1 = claim_next_event(db1, worker_id="worker-a")
        with SessionFactory() as db2:
            ev2 = claim_next_event(db2, worker_id="worker-b")

        assert ev1 is not None
        assert ev1.status == "processing"
        assert ev1.locked_by == "worker-a"
        assert ev2 is None

    def test_concurrent_claims_return_single_winner(self, db_setup):
        _, SessionFactory = db_setup
        _seed_processing_post(SessionFactory, username="raceuser")

        def try_claim(wid: str):
            with SessionFactory() as db:
                ev = claim_next_event(db, worker_id=wid)
                return ev.id if ev is not None else None

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(try_claim, ["w1", "w2", "w3", "w4"]))

        winners = [r for r in results if r is not None]
        assert len(winners) == 1

    def test_postgresql_claim_query_uses_for_update_skip_locked(self):
        stmt = build_claim_query(
            now=datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc),
            for_update_skip_locked=True,
        )
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE SKIP LOCKED" in compiled


# ---------------------------------------------------------------------------
# 5. Lease expiration, renewal, and stale-worker protection
# ---------------------------------------------------------------------------


class TestLeaseReclaimAndRenewal:
    def test_expired_lease_is_reclaimed_and_completed(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        t0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc)
        user_id, post_id, media_id, event_id, source_key = _seed_processing_post(
            SessionFactory, username="leaseuser", available_at=t0
        )
        storage.objects[source_key] = _make_jpeg_bytes()

        # Worker A claims with a 30s lease and then "crashes".
        with SessionFactory() as db:
            ev = claim_next_event(db, worker_id="worker-a", lease_seconds=30, now=t0)
            assert ev is not None
            assert ev.attempts == 1

        # Before expiry (t0 + 15s): worker B gets nothing.
        with SessionFactory() as db:
            assert claim_next_event(db, worker_id="worker-b", now=t0 + timedelta(seconds=15)) is None

        # At expiry (t0 + 30s): worker B reclaims and completes the job.
        t_reclaim = t0 + timedelta(seconds=30)
        assert run_once(session_factory=SessionFactory, worker_id="worker-b", now=t_reclaim) is True

        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "completed"
            assert ev.attempts == 2
            assert ev.locked_by is None
            assert db.get(Post, post_id).status == "published"
            assert db.get(PostMedia, media_id).status == "ready"
            assert db.get(UserStats, user_id).post_count == 1

        # Stale worker A cannot complete or renew after losing the lease.
        with SessionFactory() as db:
            assert renew_event_lease(db, event_id=event_id, worker_id="worker-a", now=t_reclaim) is False
            assert mark_event_completed(db, event_id=event_id, worker_id="worker-a", now=t_reclaim) is False

    def test_renew_event_lease_succeeds_only_for_holder(self, db_setup):
        _, SessionFactory = db_setup
        t0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc)
        _, _, _, event_id, _ = _seed_processing_post(SessionFactory, username="renewuser", available_at=t0)

        with SessionFactory() as db:
            claim_next_event(db, worker_id="holder", lease_seconds=30, now=t0)

        with SessionFactory() as db:
            assert renew_event_lease(db, event_id=event_id, worker_id="intruder", lease_seconds=60, now=t0) is False
            assert renew_event_lease(db, event_id=event_id, worker_id="holder", lease_seconds=60, now=t0) is True
            ev = db.get(OutboxEvent, event_id)
            assert ev.lease_expires_at.replace(tzinfo=timezone.utc) == t0 + timedelta(seconds=60)


# ---------------------------------------------------------------------------
# 6. Soft-deleted post protection & no open transaction during processing
# ---------------------------------------------------------------------------


class TestSafetyInvariants:
    def test_deleted_post_is_never_published(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        user_id, post_id, media_id, event_id, source_key = _seed_processing_post(
            SessionFactory, username="deluser"
        )
        storage.objects[source_key] = _make_jpeg_bytes()

        with SessionFactory() as db:
            post = db.get(Post, post_id)
            post.status = "deleted"
            post.deleted_at = datetime.now(timezone.utc)
            db.commit()

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True

        with SessionFactory() as db:
            assert db.get(Post, post_id).status == "deleted"
            assert db.get(PostMedia, media_id).status == "uploaded"
            assert db.get(UserStats, user_id).post_count == 0
            assert db.get(OutboxEvent, event_id).status == "completed"
            assert storage.put_calls == []

    def test_no_db_transaction_held_open_during_media_processing(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _, post_id, _, _, source_key = _seed_processing_post(SessionFactory, username="txuser")
        storage.objects[source_key] = _make_jpeg_bytes()

        active_transactions_during_io: list[bool] = []

        def tracked_get_bytes(key: str, *, max_bytes: int | None = None) -> bytes:
            # Inspect the session factory isn't inside an active claim session:
            # verify the event is already committed as 'processing' in a fresh session.
            with SessionFactory() as probe_db:
                ev = probe_db.scalar(
                    select(OutboxEvent).where(OutboxEvent.aggregate_id == post_id)
                )
                active_transactions_during_io.append(ev is not None and ev.status == "processing")
            return storage.get_bytes(key, max_bytes=max_bytes)

        import app.posts.processing_service as ps_mod

        monkeypatch.setattr(ps_mod, "get_post_object_bytes", tracked_get_bytes)
        monkeypatch.setattr(ps_mod, "put_post_derived", storage.put_derived)
        monkeypatch.setattr(ps_mod, "delete_post_object", storage.delete)

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True
        assert active_transactions_during_io == [True]


# ---------------------------------------------------------------------------
# 7. Worker startup readiness, unhandled event tolerance, and CLI script
# ---------------------------------------------------------------------------


class TestWorkerRunnerAndCLI:
    def test_run_worker_calls_check_database_connection_before_polling(self, db_setup):
        engine, SessionFactory = db_setup

        with patch.object(engine, "connect", side_effect=OperationalError("fail", None, None)):
            with pytest.raises(RuntimeError):
                run_worker(once=True, engine_override=engine, session_factory=SessionFactory)

    def test_unhandled_event_types_are_tolerated(self, db_setup, monkeypatch):
        engine, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        with SessionFactory() as db:
            follow_ev = enqueue_event(db, "follow.created", "user", 1, {"follower_id": 1, "following_id": 2})
            like_ev = enqueue_event(db, "post.liked", "post", 99, {"user_id": 1, "post_id": 99})
            db.commit()
            follow_id, like_id = follow_ev.id, like_ev.id

        # Worker skips unsupported events cleanly.
        assert run_worker(once=True, engine_override=engine, session_factory=SessionFactory) == 0

        # Enqueue a media event behind them and confirm it IS processed.
        _, post_id, _, _, source_key = _seed_processing_post(SessionFactory, username="mixed")
        storage.objects[source_key] = _make_jpeg_bytes()

        assert run_worker(once=True, engine_override=engine, session_factory=SessionFactory) == 1

        with SessionFactory() as db:
            assert db.get(Post, post_id).status == "published"
            assert db.get(OutboxEvent, follow_id).status == "pending"
            assert db.get(OutboxEvent, like_id).status == "pending"

    def test_run_worker_cli_once_exits_cleanly_with_no_work(self, tmp_path):
        db_file = tmp_path / "worker_cli.db"
        db_url = f"sqlite:///{db_file.as_posix()}"

        cli_engine = create_engine(db_url)
        Base.metadata.create_all(cli_engine)
        cli_engine.dispose()

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "run-worker.py"
        env = dict(**__import__("os").environ)
        env["DATABASE_URL"] = db_url

        proc = subprocess.run(
            [sys.executable, str(script_path), "--once"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr

    def test_run_worker_script_has_no_fastapi_dependency(self):
        import ast

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "run-worker.py"
        tree = ast.parse(script_path.read_text(encoding="utf-8"))
        imported_modules: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)

        for mod in imported_modules:
            assert not mod.startswith("fastapi")
            assert mod != "app.main"

    def test_payload_key_mismatch_fails_without_reading_payload_key(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        _, post_id, media_id, event_id, source_key = _seed_processing_post(
            SessionFactory, username="tamperuser"
        )
        storage.objects[source_key] = _make_jpeg_bytes()
        storage.objects["uploads/evil/source"] = _make_jpeg_bytes()

        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            ev.payload_json = {
                "post_id": post_id,
                "media_id": media_id,
                "source_key": "uploads/evil/source",
            }
            db.commit()

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "failed"
            assert db.get(Post, post_id).status == "failed"
            assert db.get(PostMedia, media_id).status == "failed"
            assert storage.put_calls == []

    def test_run_worker_polling_mode_drains_and_stops(self, db_setup, monkeypatch):
        import threading

        engine, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        _, post_id, _, _, source_key = _seed_processing_post(SessionFactory, username="polluser")
        storage.objects[source_key] = _make_jpeg_bytes()

        stop_event = threading.Event()
        processed = run_worker(
            once=False,
            poll_interval_seconds=0.01,
            max_iterations=2,
            engine_override=engine,
            session_factory=SessionFactory,
            stop_event=stop_event,
        )
        assert processed == 1
        with SessionFactory() as db:
            assert db.get(Post, post_id).status == "published"


class TestPacketDHardening:
    def test_successful_retry_clears_stale_last_error(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        t0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
        _, post_id, _, event_id, source_key = _seed_processing_post(
            SessionFactory, username="retryclear", available_at=t0
        )

        # Attempt 1 fails because source object is missing -> sets last_error.
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t0) is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "pending"
            assert ev.last_error is not None

        # Attempt 2 succeeds -> last_error must be cleared.
        storage.objects[source_key] = _make_jpeg_bytes()
        t1 = t0 + timedelta(seconds=10)
        assert run_once(session_factory=SessionFactory, worker_id="w1", now=t1) is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "completed"
            assert ev.last_error is None
            assert db.get(Post, post_id).status == "published"

    def test_unexpected_aggregate_type_fails_without_processing(self, db_setup, monkeypatch):
        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)

        _, post_id, _, event_id, source_key = _seed_processing_post(SessionFactory, username="aggtype")
        storage.objects[source_key] = _make_jpeg_bytes()

        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            ev.aggregate_type = "user"
            db.commit()

        assert run_once(session_factory=SessionFactory, worker_id="w1") is True
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "failed"
            assert db.get(Post, post_id).status == "processing"
            assert storage.put_calls == []

    def test_unexpected_bug_logs_distinctly_and_fails_without_retrying(self, db_setup, monkeypatch, caplog):
        import app.posts.processing_service as ps_mod
        import app.activity.service as svc_mod

        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)
        monkeypatch.setattr(svc_mod.settings, "post_worker_max_attempts", 5)
        monkeypatch.setattr(ps_mod.settings, "post_worker_max_attempts", 5)

        def buggy_process(_raw: bytes):
            raise TypeError("simulated bug")

        monkeypatch.setattr(ps_mod, "process_image", buggy_process)

        _, post_id, media_id, event_id, source_key = _seed_processing_post(SessionFactory, username="buguser")
        storage.objects[source_key] = _make_jpeg_bytes()

        with caplog.at_level("ERROR", logger="pixelbase.posts.processing"):
            assert run_once(session_factory=SessionFactory, worker_id="w1") is True

        assert any("Unexpected error during media processing" in rec.message for rec in caplog.records)
        with SessionFactory() as db:
            ev = db.get(OutboxEvent, event_id)
            assert ev.status == "failed"
            assert ev.attempts == 1
            assert "UnexpectedProcessingError" in (ev.last_error or "")
            assert db.get(Post, post_id).status == "failed"
            assert db.get(PostMedia, media_id).status == "failed"

    def test_lease_heartbeat_renews_lease_during_slow_processing(self, db_setup, monkeypatch):
        import time
        import app.posts.processing_service as ps_mod
        from app.posts.media import process_image as real_process_image

        _, SessionFactory = db_setup
        storage = FakeStorage()
        _patch_storage(monkeypatch, storage)
        monkeypatch.setattr(ps_mod.settings, "post_worker_lease_seconds", 1)

        _, post_id, _, event_id, source_key = _seed_processing_post(SessionFactory, username="slowuser")
        storage.objects[source_key] = _make_jpeg_bytes()

        observed_expiries: list[datetime] = []

        def slow_process(raw: bytes):
            with SessionFactory() as probe:
                ev0 = probe.get(OutboxEvent, event_id)
                observed_expiries.append(ev0.lease_expires_at)
            time.sleep(0.55)
            with SessionFactory() as probe:
                ev1 = probe.get(OutboxEvent, event_id)
                observed_expiries.append(ev1.lease_expires_at)
            return real_process_image(raw)

        monkeypatch.setattr(ps_mod, "process_image", slow_process)

        assert run_once(session_factory=SessionFactory, worker_id="slow-worker") is True
        assert len(observed_expiries) == 2
        assert observed_expiries[1] > observed_expiries[0]
        with SessionFactory() as db:
            assert db.get(Post, post_id).status == "published"
