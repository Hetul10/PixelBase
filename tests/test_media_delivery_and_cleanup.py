"""
Acceptance tests for Packet H: Application media delivery and deletion cleanup worker.

Coverage:
  1. GET /api/v1/media/posts/{post_id}/{media_id}/{variant} streams WebP bytes
     with Content-Type image/webp for display and thumbnail variants of a
     published, non-deleted post with ready media.
  2. Returns 404 without leaking storage details for:
       - unknown variants, 'original', arbitrary path segments
       - missing post, missing media, media belonging to another post
       - processing, failed, or soft-deleted posts
       - non-ready media (uploaded, processing, failed, deleted)
       - missing object in storage (ClientError)
     Never returns redirects or MinIO/bucket/key strings.
  3. Cleanup worker handles post.media_cleanup_requested:
       - validates aggregate_type, aggregate_id, and payload_json
       - deletes all non-null original/display/thumbnail keys across all
         PostMedia rows for the deleted post, deduplicating repeated keys
       - marks PostMedia rows 'deleted' and completes the outbox event atomically
       - retains DB rows (no hard delete)
  4. Duplicate cleanup events / already-deleted media complete as safe no-ops
     without failing or touching other posts.
  5. Failed object deletion triggers Packet D's bounded retry/backoff and lease
     clearing rather than completing the event; deleted post remains invisible
     and media remains non-deleted while retrying, and becomes terminal 'failed'
     at max attempts without restoring the post.
  6. Worker processes both post.media_process_requested and
     post.media_cleanup_requested in sequence.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.activity.models import OutboxEvent
from app.activity.service import enqueue_event
from app.activity.worker import SUPPORTED_EVENT_TYPES, run_once, run_worker
from app.core.database import Base, get_db
from app.core.storage import make_display_key, make_thumbnail_key, make_upload_key
from app.main import app
from app.posts.models import Post, PostMedia, PostStats
from app.posts.processing_service import (
    EVENT_MEDIA_CLEANUP_REQUESTED,
    EVENT_MEDIA_PROCESS_REQUESTED,
)
from app.social.models import UserStats
from app.users.models import User


@pytest.fixture()
def api_env(monkeypatch):
    from app.core.config import settings

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(test_engine)

    def override_get_db():
        with TestingSessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(
        "app.main.settings",
        settings.model_copy(update={"database_startup_check": False}),
    )

    with TestClient(app) as client:
        yield client, test_engine, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(test_engine)
    test_engine.dispose()


def _make_webp_bytes(color=(10, 180, 90)) -> bytes:
    img = Image.new("RGB", (40, 40), color=color)
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    return buf.getvalue()


def _make_jpeg_bytes(color=(200, 50, 20)) -> bytes:
    img = Image.new("RGB", (80, 60), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _create_user(SessionLocal, username: str) -> int:
    with SessionLocal() as db:
        u = User(
            email=f"{username}@example.com",
            username=username,
            hashed_password="hashed-password",
        )
        db.add(u)
        db.commit()
        return u.id


def _create_post_with_media(
    SessionLocal,
    *,
    author_id: int,
    post_status: str = "published",
    deleted: bool = False,
    media_status: str = "ready",
    original_key: str | None = "posts/1/1/original.jpg",
    display_key: str | None = "posts/1/1/display.webp",
    thumbnail_key: str | None = "posts/1/1/thumb.webp",
) -> tuple[int, int]:
    with SessionLocal() as db:
        post = Post(
            author_id=author_id,
            kind="photo",
            status="deleted" if deleted else post_status,
            deleted_at=datetime.now(timezone.utc) if deleted else None,
        )
        db.add(post)
        db.flush()
        db.add(PostStats(post_id=post.id))
        media = PostMedia(
            post_id=post.id,
            position=0,
            media_type="image",
            original_key=original_key,
            display_key=display_key,
            thumbnail_key=thumbnail_key,
            width=800,
            height=600,
            status=media_status,
        )
        db.add(media)
        db.commit()
        return post.id, media.id


# ---------------------------------------------------------------------------
# 1 & 2. Media delivery endpoint tests
# ---------------------------------------------------------------------------


class TestMediaDeliveryEndpoint:
    def test_streams_display_and_thumbnail_webp_without_auth_or_redirects(
        self, api_env, monkeypatch
    ):
        client, _, SessionLocal = api_env
        import app.posts.media_router as mr

        author_id = _create_user(SessionLocal, "media_owner")
        post_id, media_id = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            display_key="posts/1/1/display.webp",
            thumbnail_key="posts/1/1/thumb.webp",
        )

        display_bytes = _make_webp_bytes((10, 20, 30))
        thumb_bytes = _make_webp_bytes((40, 50, 60))
        store = {
            "posts/1/1/display.webp": display_bytes,
            "posts/1/1/thumb.webp": thumb_bytes,
        }

        def fake_read_object(key: str):
            if key not in store:
                raise ClientError(
                    {"Error": {"Code": "NoSuchKey", "Message": "pixelbase missing"}},
                    "GetObject",
                )
            return {"Body": io.BytesIO(store[key]), "ContentType": "image/webp"}

        monkeypatch.setattr(mr, "read_object", fake_read_object)

        r_disp = client.get(
            f"/api/v1/media/posts/{post_id}/{media_id}/display",
            follow_redirects=False,
        )
        assert r_disp.status_code == 200
        assert r_disp.headers["content-type"].startswith("image/webp")
        assert "location" not in r_disp.headers
        assert r_disp.content == display_bytes

        r_thumb = client.get(
            f"/api/v1/media/posts/{post_id}/{media_id}/thumbnail",
            follow_redirects=False,
        )
        assert r_thumb.status_code == 200
        assert r_thumb.headers["content-type"].startswith("image/webp")
        assert "location" not in r_thumb.headers
        assert r_thumb.content == thumb_bytes

    def test_returns_404_for_unknown_variant_original_and_arbitrary_paths(
        self, api_env, monkeypatch
    ):
        client, _, SessionLocal = api_env
        import app.posts.media_router as mr

        author_id = _create_user(SessionLocal, "variant_owner")
        post_id, media_id = _create_post_with_media(SessionLocal, author_id=author_id)
        monkeypatch.setattr(
            mr,
            "read_object",
            lambda _k: (_ for _ in ()).throw(AssertionError("storage must not be read")),
        )

        for bad_variant in ("original", "original.jpg", "raw", "thumb", "display.webp"):
            r = client.get(f"/api/v1/media/posts/{post_id}/{media_id}/{bad_variant}")
            assert r.status_code == 404
            assert "posts/" not in r.text
            assert "minio" not in r.text.lower()

        # Arbitrary deeper paths must also 404.
        r_nested = client.get(f"/api/v1/media/posts/{post_id}/{media_id}/display/extra")
        assert r_nested.status_code == 404

    @pytest.mark.parametrize(
        "post_status,deleted,media_status",
        [
            ("processing", False, "ready"),
            ("failed", False, "ready"),
            ("published", True, "ready"),
            ("published", False, "uploaded"),
            ("published", False, "processing"),
            ("published", False, "failed"),
            ("published", False, "deleted"),
        ],
    )
    def test_returns_404_for_non_published_deleted_or_non_ready_states(
        self, api_env, monkeypatch, post_status, deleted, media_status
    ):
        client, _, SessionLocal = api_env
        import app.posts.media_router as mr

        author_id = _create_user(SessionLocal, f"state_{post_status}_{deleted}_{media_status}")
        post_id, media_id = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            post_status=post_status,
            deleted=deleted,
            media_status=media_status,
        )
        monkeypatch.setattr(
            mr,
            "read_object",
            lambda _k: (_ for _ in ()).throw(AssertionError("storage must not be read")),
        )

        assert client.get(f"/api/v1/media/posts/{post_id}/{media_id}/display").status_code == 404
        assert client.get(f"/api/v1/media/posts/{post_id}/{media_id}/thumbnail").status_code == 404

    def test_returns_404_for_cross_post_media_and_missing_storage_object_without_leaks(
        self, api_env, monkeypatch
    ):
        client, _, SessionLocal = api_env
        import app.posts.media_router as mr

        author_id = _create_user(SessionLocal, "mismatch_owner")
        p1, _ = _create_post_with_media(SessionLocal, author_id=author_id)
        _, m2 = _create_post_with_media(SessionLocal, author_id=author_id)

        # Media belonging to a different post -> 404.
        assert client.get(f"/api/v1/media/posts/{p1}/{m2}/display").status_code == 404
        # Missing post / media -> 404.
        assert client.get("/api/v1/media/posts/99999/99999/display").status_code == 404

        # Missing object in MinIO -> 404 with no storage detail leaked.
        def missing_read(_key: str):
            raise ClientError(
                {
                    "Error": {
                        "Code": "NoSuchKey",
                        "Message": "Bucket pixelbase key posts/1/1/display.webp missing",
                    }
                },
                "GetObject",
            )

        monkeypatch.setattr(mr, "read_object", missing_read)
        p_ok, m_ok = _create_post_with_media(SessionLocal, author_id=author_id)
        resp = client.get(f"/api/v1/media/posts/{p_ok}/{m_ok}/display")
        assert resp.status_code == 404
        assert "NoSuchKey" not in resp.text
        assert "pixelbase" not in resp.text
        assert "posts/" not in resp.text


# ---------------------------------------------------------------------------
# 3-6. Cleanup worker tests
# ---------------------------------------------------------------------------


class TestMediaCleanupWorker:
    def test_cleanup_requires_both_soft_delete_markers(self, api_env, monkeypatch):
        _, _, SessionLocal = api_env
        import app.posts.processing_service as ps

        deleted_keys: list[str] = []
        monkeypatch.setattr(ps, "delete_object", lambda key: deleted_keys.append(key))

        author_id = _create_user(SessionLocal, "inconsistent_cleanup")
        post_id, media_id = _create_post_with_media(SessionLocal, author_id=author_id)
        with SessionLocal() as db:
            # A partial/corrupt deletion state is not eligible for cleanup.
            post = db.get(Post, post_id)
            post.deleted_at = datetime.now(timezone.utc)
            event = enqueue_event(
                db, EVENT_MEDIA_CLEANUP_REQUESTED, "post", post_id, {"post_id": post_id}
            )
            db.commit()
            event_id = event.id

        assert run_once(session_factory=SessionLocal, worker_id="cleanup-w1") is True
        assert deleted_keys == []
        with SessionLocal() as db:
            assert db.get(OutboxEvent, event_id).status == "failed"
            assert db.get(PostMedia, media_id).status == "ready"

    def test_cleanup_deletes_all_keys_marks_media_deleted_and_preserves_other_posts(
        self, api_env, monkeypatch
    ):
        _, _, SessionLocal = api_env
        import app.posts.processing_service as ps

        assert EVENT_MEDIA_CLEANUP_REQUESTED in SUPPORTED_EVENT_TYPES

        deleted_calls: list[str] = []
        monkeypatch.setattr(ps, "delete_object", lambda key: deleted_calls.append(key))

        author_id = _create_user(SessionLocal, "cleanup_owner")
        del_post_id, del_media_id = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            deleted=True,
            media_status="ready",
            original_key="uploads/temp-1/source",
            display_key="posts/10/10/display.webp",
            thumbnail_key="posts/10/10/thumb.webp",
        )
        other_post_id, other_media_id = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            post_status="published",
            media_status="ready",
            original_key="posts/11/11/original.jpg",
            display_key="posts/11/11/display.webp",
            thumbnail_key="posts/11/11/thumb.webp",
        )

        # Add a second media row sharing a duplicate key + a None key to verify deduplication & null-skipping.
        with SessionLocal() as db:
            m2 = PostMedia(
                post_id=del_post_id,
                position=1,
                media_type="image",
                original_key=None,
                display_key="posts/10/10/display.webp",  # duplicate key
                thumbnail_key="posts/10/20/thumb.webp",
                status="uploaded",
            )
            db.add(m2)
            ev = enqueue_event(
                db,
                EVENT_MEDIA_CLEANUP_REQUESTED,
                "post",
                del_post_id,
                {"post_id": del_post_id},
            )
            db.commit()
            m2_id, ev_id = m2.id, ev.id

        assert run_once(session_factory=SessionLocal, worker_id="clean-w1") is True

        assert deleted_calls == [
            "uploads/temp-1/source",
            "posts/10/10/display.webp",
            "posts/10/10/thumb.webp",
            "posts/10/20/thumb.webp",
        ]

        with SessionLocal() as db:
            # Rows retained (not hard-deleted), media marked deleted, post stays deleted.
            assert db.get(Post, del_post_id).status == "deleted"
            assert db.get(PostMedia, del_media_id).status == "deleted"
            assert db.get(PostMedia, m2_id).status == "deleted"
            ev_row = db.get(OutboxEvent, ev_id)
            assert ev_row.status == "completed"
            assert ev_row.locked_by is None
            assert ev_row.lease_expires_at is None

            # Unrelated post and its media remain untouched.
            assert db.get(Post, other_post_id).status == "published"
            assert db.get(PostMedia, other_media_id).status == "ready"

    def test_duplicate_cleanup_event_is_safe_noop(self, api_env, monkeypatch):
        _, _, SessionLocal = api_env
        import app.posts.processing_service as ps

        delete_calls: list[str] = []
        monkeypatch.setattr(ps, "delete_object", lambda key: delete_calls.append(key))

        author_id = _create_user(SessionLocal, "dup_cleanup")
        post_id, _ = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            deleted=True,
            media_status="ready",
            original_key="uploads/u1/source",
            display_key="posts/1/1/display.webp",
            thumbnail_key="posts/1/1/thumb.webp",
        )

        with SessionLocal() as db:
            ev1 = enqueue_event(
                db, EVENT_MEDIA_CLEANUP_REQUESTED, "post", post_id, {"post_id": post_id}
            )
            ev2 = enqueue_event(
                db, EVENT_MEDIA_CLEANUP_REQUESTED, "post", post_id, {"post_id": post_id}
            )
            db.commit()
            ev1_id, ev2_id = ev1.id, ev2.id

        assert run_once(session_factory=SessionLocal, worker_id="w1") is True
        first_delete_count = len(delete_calls)
        assert first_delete_count == 3

        assert run_once(session_factory=SessionLocal, worker_id="w2") is True
        assert len(delete_calls) == first_delete_count

        with SessionLocal() as db:
            assert db.get(OutboxEvent, ev1_id).status == "completed"
            assert db.get(OutboxEvent, ev2_id).status == "completed"

    def test_failed_deletion_retries_with_backoff_then_fails_and_keeps_post_invisible(
        self, api_env, monkeypatch
    ):
        client, _, SessionLocal = api_env
        import app.activity.service as svc_mod
        import app.posts.processing_service as ps

        monkeypatch.setattr(svc_mod.settings, "post_worker_max_attempts", 2)
        monkeypatch.setattr(ps.settings, "post_worker_max_attempts", 2)
        monkeypatch.setattr(svc_mod.settings, "post_worker_backoff_initial_seconds", 5)

        def failing_delete(_key: str):
            raise ClientError(
                {"Error": {"Code": "InternalError", "Message": "MinIO outage"}},
                "DeleteObject",
            )

        monkeypatch.setattr(ps, "delete_object", failing_delete)

        author_id = _create_user(SessionLocal, "retry_cleanup")
        post_id, media_id = _create_post_with_media(
            SessionLocal,
            author_id=author_id,
            deleted=True,
            media_status="ready",
            original_key=None,
            display_key="posts/77/77/display.webp",
            thumbnail_key="posts/77/77/thumb.webp",
        )

        t0 = datetime(2026, 11, 25, 1, 0, 0, tzinfo=timezone.utc)
        with SessionLocal() as db:
            ev = enqueue_event(
                db, EVENT_MEDIA_CLEANUP_REQUESTED, "post", post_id, {"post_id": post_id}, available_at=t0
            )
            db.commit()
            ev_id = ev.id

        # Attempt 1 -> retryable backoff, media NOT marked deleted, post still deleted & invisible.
        assert run_once(session_factory=SessionLocal, worker_id="w1", now=t0) is True
        with SessionLocal() as db:
            ev_row = db.get(OutboxEvent, ev_id)
            assert ev_row.status == "pending"
            assert ev_row.attempts == 1
            assert ev_row.locked_by is None
            assert ev_row.lease_expires_at is None
            assert ev_row.last_error == "StorageClientError: InternalError"
            assert ev_row.available_at.replace(tzinfo=timezone.utc) == t0 + timedelta(seconds=5)
            assert db.get(Post, post_id).status == "deleted"
            assert db.get(PostMedia, media_id).status == "ready"

        assert client.get(f"/api/v1/media/posts/{post_id}/{media_id}/display").status_code == 404

        # Attempt 2 (max_attempts=2) -> terminal failed, post still deleted & invisible.
        t1 = t0 + timedelta(seconds=5)
        assert run_once(session_factory=SessionLocal, worker_id="w1", now=t1) is True
        with SessionLocal() as db:
            ev_row = db.get(OutboxEvent, ev_id)
            assert ev_row.status == "failed"
            assert ev_row.attempts == 2
            assert ev_row.locked_by is None
            assert db.get(Post, post_id).status == "deleted"
            assert db.get(PostMedia, media_id).status == "ready"

        assert client.get(f"/api/v1/media/posts/{post_id}/{media_id}/display").status_code == 404

    def test_worker_processes_both_media_process_and_cleanup_events(self, api_env, monkeypatch):
        _, test_engine, SessionLocal = api_env
        import app.posts.processing_service as ps

        author_id = _create_user(SessionLocal, "mixed_worker")
        source_key = make_upload_key("mixed-uuid-1")
        jpeg_bytes = _make_jpeg_bytes()
        store: dict[str, bytes] = {source_key: jpeg_bytes}

        def fake_get_bytes(key: str, *, max_bytes: int | None = None) -> bytes:
            return store[key]

        def fake_put_derived(key: str, data: bytes) -> None:
            store[key] = data

        def fake_delete_object(key: str) -> None:
            store.pop(key, None)

        monkeypatch.setattr(ps, "get_post_object_bytes", fake_get_bytes)
        monkeypatch.setattr(ps, "put_post_derived", fake_put_derived)
        monkeypatch.setattr(ps, "delete_post_object", lambda k: store.pop(k, None))
        monkeypatch.setattr(ps, "delete_object", fake_delete_object)

        with SessionLocal() as db:
            db.add(UserStats(user_id=author_id, post_count=0))
            p_proc = Post(author_id=author_id, kind="photo", status="processing")
            p_del = Post(
                author_id=author_id,
                kind="photo",
                status="deleted",
                deleted_at=datetime.now(timezone.utc),
            )
            db.add_all([p_proc, p_del])
            db.flush()

            m_proc = PostMedia(
                post_id=p_proc.id,
                position=0,
                media_type="image",
                original_key=source_key,
                status="uploaded",
            )
            m_del = PostMedia(
                post_id=p_del.id,
                position=0,
                media_type="image",
                display_key=make_display_key(p_del.id, 99),
                thumbnail_key=make_thumbnail_key(p_del.id, 99),
                status="ready",
            )
            db.add_all([m_proc, m_del])
            db.flush()

            store[m_del.display_key] = _make_webp_bytes()
            store[m_del.thumbnail_key] = _make_webp_bytes()

            enqueue_event(
                db,
                EVENT_MEDIA_PROCESS_REQUESTED,
                "post",
                p_proc.id,
                {"post_id": p_proc.id, "media_id": m_proc.id},
            )
            enqueue_event(
                db,
                EVENT_MEDIA_CLEANUP_REQUESTED,
                "post",
                p_del.id,
                {"post_id": p_del.id},
            )
            db.commit()
            p_proc_id, m_proc_id = p_proc.id, m_proc.id
            p_del_id, m_del_id = p_del.id, m_del.id
            del_disp_key, del_thumb_key = m_del.display_key, m_del.thumbnail_key

        processed = run_worker(
            once=False,
            poll_interval_seconds=0.01,
            max_iterations=3,
            engine_override=test_engine,
            session_factory=SessionLocal,
            worker_id="both-worker",
        )
        assert processed == 2

        with SessionLocal() as db:
            assert db.get(Post, p_proc_id).status == "published"
            assert db.get(PostMedia, m_proc_id).status == "ready"
            assert db.get(UserStats, author_id).post_count == 1

            assert db.get(Post, p_del_id).status == "deleted"
            assert db.get(PostMedia, m_del_id).status == "deleted"
            assert del_disp_key not in store
            assert del_thumb_key not in store

            events = db.scalars(select(OutboxEvent)).all()
            assert all(e.status == "completed" for e in events)

    def test_delete_during_processing_discards_late_derived_variants(self, api_env, monkeypatch):
        _, _, SessionLocal = api_env
        import app.posts.processing_service as ps

        author_id = _create_user(SessionLocal, "delete_during_processing")
        source_key = make_upload_key("delete-race-upload")
        store: dict[str, bytes] = {source_key: _make_jpeg_bytes()}

        def fake_get_bytes(key: str, *, max_bytes: int | None = None) -> bytes:
            return store[key]

        post_id: int

        def fake_put_derived(key: str, data: bytes) -> None:
            store[key] = data
            if key.endswith("thumb.webp"):
                # Simulate deletion after variant writes but before publish commit.
                with SessionLocal() as db:
                    post = db.get(Post, post_id)
                    post.status = "deleted"
                    post.deleted_at = datetime.now(timezone.utc)
                    db.commit()

        monkeypatch.setattr(ps, "get_post_object_bytes", fake_get_bytes)
        monkeypatch.setattr(ps, "put_post_derived", fake_put_derived)
        monkeypatch.setattr(ps, "delete_post_object", lambda key: store.pop(key, None))

        with SessionLocal() as db:
            db.add(UserStats(user_id=author_id, post_count=0))
            post = Post(author_id=author_id, kind="photo", status="processing")
            db.add(post)
            db.flush()
            post_id = post.id
            media = PostMedia(
                post_id=post_id,
                position=0,
                media_type="image",
                original_key=source_key,
                status="uploaded",
            )
            db.add(media)
            db.flush()
            event = enqueue_event(
                db,
                EVENT_MEDIA_PROCESS_REQUESTED,
                "post",
                post_id,
                {"post_id": post_id, "media_id": media.id},
            )
            db.commit()
            media_id, event_id = media.id, event.id

        assert run_once(session_factory=SessionLocal, worker_id="media-w1") is True
        assert make_display_key(post_id, media_id) not in store
        assert make_thumbnail_key(post_id, media_id) not in store
        with SessionLocal() as db:
            assert db.get(Post, post_id).status == "deleted"
            assert db.get(OutboxEvent, event_id).status == "completed"
