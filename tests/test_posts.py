"""
Acceptance tests for Packet E: Post lifecycle API (create, read, list, delete).

Coverage:
  1. Missing authentication returns 401 for every route.
  2. Valid mocked-storage create returns 202, creates one Post/PostMedia/PostStats/
     UserStats/OutboxEvent/PostCreateIdempotencyKey, never exposes keys/save_count,
     and returns a processing post visible only to its author.
  3. Idempotency:
       - Missing/blank/invalid Idempotency-Key returns 400.
       - Same key + same completed request replays stored 202 verbatim without
         creating extra rows or calling upload_post_source again.
       - Same key + different caption/location/bytes returns 409.
       - Concurrent/existing in-progress claim with same hash returns 409 with
         "Post creation is already in progress" and never uploads a second object.
  4. Storage failure returns 503, removes the in-progress claim so retry works,
     and creates no post/media/outbox record.
  5. DB failure after storage upload attempts best-effort temp object delete and
     cleans up the in-progress claim without leaving a post.
  6. Validation errors: 413 oversized file, 415 unsupported/non-image file,
     422 caption > 2200 or location > 100, 422 invalid cursor ("Invalid cursor").
  7. Public published GET/list matches B's PostRead shape and hides original/keys/save_count;
     processing/failed posts are 404 to non-authors and excluded from non-author lists.
  8. Cursor pagination across shared created_at has no duplicate or omitted boundary row.
  9. Delete is author-only (non-author gets 404), immediately hides the post from
     GET and profile lists, decrements UserStats.post_count only when deleting a
     published post (never below 0), and enqueues one post.media_cleanup_requested.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.activity.models import OutboxEvent
from app.core.database import Base, get_db
from app.main import app
from app.posts.models import Post, PostCreateIdempotencyKey, PostMedia, PostStats
from app.posts.processing_service import EVENT_MEDIA_PROCESS_REQUESTED
from app.posts.service import EVENT_MEDIA_CLEANUP_REQUESTED, IN_PROGRESS_DETAIL
from app.social.models import UserStats
from app.users.models import User


# ---------------------------------------------------------------------------
# Helpers & TestClient fixture with inspectable session factory
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(width: int = 80, height: int = 60, color=(10, 100, 200)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_png_bytes(width: int = 80, height: int = 60) -> bytes:
    img = Image.new("RGB", (width, height), color=(50, 150, 50))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def api_env(monkeypatch):
    """Isolated SQLite TestClient plus direct sessionmaker access for DB assertions."""
    from fastapi.testclient import TestClient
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
        yield client, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(test_engine)
    test_engine.dispose()


def _register_and_login(client, username: str, email: str | None = None) -> tuple[int, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email or f"{username}@example.com",
            "username": username,
            "password": "strong-password-123",
        },
    )
    assert reg.status_code == 201, reg.text
    user_id = reg.json()["id"]

    login = client.post(
        "/api/v1/auth/login",
        data={"username": username, "password": "strong-password-123"},
    )
    assert login.status_code == 200, login.text
    return user_id, login.json()["access_token"]


def _auth_headers(token: str, idem_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idem_key is not None:
        headers["Idempotency-Key"] = idem_key
    return headers


# ---------------------------------------------------------------------------
# 1. Authentication required for every route
# ---------------------------------------------------------------------------


class TestAuthenticationRequired:
    def test_missing_auth_is_401_for_all_routes(self, api_env):
        client, _ = api_env
        jpeg = _make_jpeg_bytes()

        r_create = client.post(
            "/api/v1/posts",
            headers={"Idempotency-Key": "k1"},
            files={"file": ("photo.jpg", jpeg, "image/jpeg")},
        )
        r_get = client.get("/api/v1/posts/1")
        r_list = client.get("/api/v1/users/maya/posts")
        r_del = client.delete("/api/v1/posts/1")

        assert r_create.status_code == 401
        assert r_get.status_code == 401
        assert r_list.status_code == 401
        assert r_del.status_code == 401


# ---------------------------------------------------------------------------
# 2. Valid create (202) and private visibility
# ---------------------------------------------------------------------------


class TestCreatePost:
    def test_valid_create_returns_202_and_creates_expected_records(self, api_env, monkeypatch):
        client, SessionLocal = api_env
        import app.posts.service as svc

        uploaded: list[tuple[str, bytes]] = []

        def fake_upload(upload_uuid: str, data: bytes) -> str:
            key = f"uploads/{upload_uuid}/source"
            uploaded.append((key, data))
            return key

        monkeypatch.setattr(svc, "upload_post_source", fake_upload)

        maya_id, maya_token = _register_and_login(client, "maya")
        bob_id, bob_token = _register_and_login(client, "bob")

        jpeg = _make_jpeg_bytes()
        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(maya_token, "create-1"),
            files={"file": ("vacation.jpg", jpeg, "image/jpeg")},
            data={"caption": "  Sunset over sea  ", "location_name": "  Goa  "},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()

        assert body["kind"] == "photo"
        assert body["status"] == "processing"
        assert body["caption"] == "Sunset over sea"
        assert body["location_name"] == "Goa"
        assert body["author"]["id"] == maya_id
        assert body["author"]["username"] == "maya"
        assert body["media"] == []
        assert body["counts"] == {"likes": 0, "comments": 0}
        assert body["viewer"] == {"liked": False, "saved": False, "follows_author": False}

        # Never leak internal keys or save_count.
        raw_text = resp.text
        for forbidden in ("original_key", "display_key", "thumbnail_key", "save_count", "uploads/"):
            assert forbidden not in raw_text

        assert len(uploaded) == 1
        assert uploaded[0][0].startswith("uploads/")
        assert uploaded[0][1] == jpeg

        post_id = body["id"]
        with SessionLocal() as db:
            posts = db.scalars(select(Post)).all()
            medias = db.scalars(select(PostMedia)).all()
            stats = db.scalars(select(PostStats)).all()
            ustats = db.get(UserStats, maya_id)
            events = db.scalars(select(OutboxEvent)).all()
            idems = db.scalars(select(PostCreateIdempotencyKey)).all()

            assert len(posts) == 1
            assert posts[0].status == "processing"
            assert len(medias) == 1
            assert medias[0].status == "uploaded"
            assert medias[0].position == 0
            assert medias[0].original_key == uploaded[0][0]
            assert len(stats) == 1
            assert ustats is not None
            assert ustats.post_count == 0
            assert len(events) == 1
            assert events[0].event_type == EVENT_MEDIA_PROCESS_REQUESTED
            assert events[0].aggregate_type == "post"
            assert events[0].aggregate_id == post_id
            assert events[0].payload_json == {"post_id": post_id, "media_id": medias[0].id}
            assert len(idems) == 1
            assert idems[0].state == "completed"
            assert idems[0].post_id == post_id
            assert idems[0].response_status == 202

        # Author can GET their processing post; non-author gets 404.
        assert client.get(f"/api/v1/posts/{post_id}", headers=_auth_headers(maya_token)).status_code == 200
        assert client.get(f"/api/v1/posts/{post_id}", headers=_auth_headers(bob_token)).status_code == 404

        # Author sees processing post in own profile list; non-author does not.
        maya_list = client.get("/api/v1/users/maya/posts", headers=_auth_headers(maya_token)).json()
        bob_list = client.get("/api/v1/users/maya/posts", headers=_auth_headers(bob_token)).json()
        assert [p["id"] for p in maya_list["items"]] == [post_id]
        assert bob_list["items"] == []


# ---------------------------------------------------------------------------
# 3. Idempotency handling
# ---------------------------------------------------------------------------


class TestIdempotency:
    def test_missing_or_invalid_idempotency_key_returns_400(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "idem_header")
        jpeg = _make_jpeg_bytes()

        r_missing = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        r_blank = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "   "),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        r_too_long = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "x" * 256),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        r_padded = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, " key "),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )

        assert r_missing.status_code == 400
        assert r_blank.status_code == 400
        assert r_too_long.status_code == 400
        assert r_padded.status_code == 400

    def test_completed_idempotency_replay_returns_original_response_without_extra_rows(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        upload_count = 0

        def fake_upload(upload_uuid: str, data: bytes) -> str:
            nonlocal upload_count
            upload_count += 1
            return f"uploads/{upload_uuid}/source"

        monkeypatch.setattr(svc, "upload_post_source", fake_upload)

        _, token = _register_and_login(client, "idem_replay")
        jpeg = _make_jpeg_bytes()

        first = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "same-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "Hello"},
        )
        second = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "same-key"),
            files={"file": ("different_name.jpg", jpeg, "image/jpeg")},
            data={"caption": "  Hello  "},
        )

        assert first.status_code == 202
        assert second.status_code == 202
        assert second.json() == first.json()
        assert upload_count == 1

        with SessionLocal() as db:
            assert len(db.scalars(select(Post)).all()) == 1
            assert len(db.scalars(select(OutboxEvent)).all()) == 1

    def test_same_key_different_request_returns_409(self, api_env, monkeypatch):
        client, _ = api_env
        import app.posts.service as svc

        monkeypatch.setattr(svc, "upload_post_source", lambda u, d: f"uploads/{u}/source")

        _, token = _register_and_login(client, "idem_conflict")
        jpeg = _make_jpeg_bytes()

        r1 = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "conflict-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "First"},
        )
        r2 = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "conflict-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "Second"},
        )
        r3 = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "conflict-key"),
            files={"file": ("b.png", _make_png_bytes(), "image/png")},
            data={"caption": "First"},
        )

        assert r1.status_code == 202
        assert r2.status_code == 409
        assert r3.status_code == 409

    def test_in_progress_claim_returns_409_and_never_uploads_second_object(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        upload_calls = 0

        def fake_upload(upload_uuid: str, data: bytes) -> str:
            nonlocal upload_calls
            upload_calls += 1
            return f"uploads/{upload_uuid}/source"

        monkeypatch.setattr(svc, "upload_post_source", fake_upload)

        user_id, token = _register_and_login(client, "idem_inflight")
        jpeg = _make_jpeg_bytes()
        req_hash = svc.compute_request_hash(caption="Cap", location_name=None, raw_bytes=jpeg)

        with SessionLocal() as db:
            db.add(
                PostCreateIdempotencyKey(
                    user_id=user_id,
                    idempotency_key="inflight-key",
                    request_hash=req_hash,
                    state="in_progress",
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                )
            )
            db.commit()

        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "inflight-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "Cap"},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == IN_PROGRESS_DETAIL
        assert upload_calls == 0

    def test_failed_key_rejects_different_request_and_allows_matching_retry(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        monkeypatch.setattr(svc, "upload_post_source", lambda u, d: f"uploads/{u}/source")

        user_id, token = _register_and_login(client, "idem_failed")
        jpeg = _make_jpeg_bytes()
        orig_hash = svc.compute_request_hash(caption="Original", location_name=None, raw_bytes=jpeg)

        with SessionLocal() as db:
            db.add(
                PostCreateIdempotencyKey(
                    user_id=user_id,
                    idempotency_key="failed-key",
                    request_hash=orig_hash,
                    state="failed",
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                )
            )
            db.commit()

        # Different caption/image with the failed key must return 409 and create no post.
        r_diff_cap = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "failed-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "Different"},
        )
        r_diff_img = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "failed-key"),
            files={"file": ("b.png", _make_png_bytes(), "image/png")},
            data={"caption": "Original"},
        )
        assert r_diff_cap.status_code == 409
        assert r_diff_img.status_code == 409
        with SessionLocal() as db:
            assert db.scalars(select(Post)).all() == []

        # Exact matching retry reclaims the failed slot and succeeds with 202.
        r_retry = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "failed-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "Original"},
        )
        assert r_retry.status_code == 202
        with SessionLocal() as db:
            assert len(db.scalars(select(Post)).all()) == 1


# ---------------------------------------------------------------------------
# 4. Storage / DB failure rollback & cleanup
# ---------------------------------------------------------------------------


class TestFailureSafety:
    def test_storage_failure_returns_503_creates_no_rows_and_allows_retry(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        def fail_upload(_u: str, _d: bytes) -> str:
            raise ClientError(
                {"Error": {"Code": "ServiceUnavailable", "Message": "MinIO down"}},
                "PutObject",
            )

        monkeypatch.setattr(svc, "upload_post_source", fail_upload)

        _, token = _register_and_login(client, "storage_fail")
        jpeg = _make_jpeg_bytes()

        r_fail = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "retryable-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        assert r_fail.status_code == 503

        with SessionLocal() as db:
            assert db.scalars(select(Post)).all() == []
            assert db.scalars(select(PostMedia)).all() == []
            assert db.scalars(select(OutboxEvent)).all() == []
            assert db.scalars(select(PostCreateIdempotencyKey)).all() == []

        # Retry with the same Idempotency-Key succeeds once storage recovers.
        monkeypatch.setattr(svc, "upload_post_source", lambda u, d: f"uploads/{u}/source")
        r_ok = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "retryable-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        assert r_ok.status_code == 202

    def test_db_failure_after_storage_deletes_temp_object_and_claim(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        deleted_keys: list[str] = []
        monkeypatch.setattr(svc, "upload_post_source", lambda u, d: f"uploads/{u}/source")
        monkeypatch.setattr(svc, "delete_post_object", lambda key: deleted_keys.append(key))
        monkeypatch.setattr(
            svc,
            "enqueue_event",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db failure")),
        )

        _, token = _register_and_login(client, "db_fail")
        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "dbfail-key"),
            files={"file": ("a.jpg", _make_jpeg_bytes(), "image/jpeg")},
        )
        assert resp.status_code == 500
        assert len(deleted_keys) == 1
        assert deleted_keys[0].startswith("uploads/")

        with SessionLocal() as db:
            assert db.scalars(select(Post)).all() == []
            assert db.scalars(select(PostCreateIdempotencyKey)).all() == []

    def test_db_failure_with_storage_cleanup_error_still_returns_500_and_cleans_claim(
        self, api_env, monkeypatch
    ):
        client, SessionLocal = api_env
        import app.posts.service as svc

        monkeypatch.setattr(svc, "upload_post_source", lambda u, d: f"uploads/{u}/source")
        monkeypatch.setattr(
            svc,
            "delete_post_object",
            lambda _key: (_ for _ in ()).throw(RuntimeError("storage delete boom")),
        )
        monkeypatch.setattr(
            svc,
            "enqueue_event",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db failure")),
        )

        _, token = _register_and_login(client, "cleanup_fail")
        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "cleanupfail-key"),
            files={"file": ("a.jpg", _make_jpeg_bytes(), "image/jpeg")},
        )
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Could not create post"

        with SessionLocal() as db:
            assert db.scalars(select(Post)).all() == []
            assert db.scalars(select(PostCreateIdempotencyKey)).all() == []


# ---------------------------------------------------------------------------
# 5. Input validation (413, 415, 422)
# ---------------------------------------------------------------------------


class TestCreateAndListValidation:
    def test_oversized_upload_returns_413(self, api_env, monkeypatch):
        client, _ = api_env
        import app.posts.service as svc

        monkeypatch.setattr(svc.settings, "post_max_upload_bytes", 10)
        _, token = _register_and_login(client, "big_upload")

        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "big-key"),
            files={"file": ("big.jpg", _make_jpeg_bytes(), "image/jpeg")},
        )
        assert resp.status_code == 413

    def test_unsupported_file_returns_415_even_with_fake_mime(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "bad_mime")

        resp = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "svg-key"),
            files={"file": ("fake.jpg", b"<svg></svg>", "image/jpeg")},
        )
        assert resp.status_code == 415

    def test_caption_and_location_limits_return_422(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "bad_text")
        jpeg = _make_jpeg_bytes()

        r_cap = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "cap-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"caption": "a" * 2201},
        )
        r_loc = client.post(
            "/api/v1/posts",
            headers=_auth_headers(token, "loc-key"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
            data={"location_name": "b" * 101},
        )
        assert r_cap.status_code == 422
        assert r_loc.status_code == 422

    def test_invalid_cursor_returns_422_with_exact_detail(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "cursor_user")

        resp = client.get(
            "/api/v1/users/cursor_user/posts?cursor=not-a-valid-cursor",
            headers=_auth_headers(token),
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Invalid cursor"

    def test_list_unknown_user_returns_404(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "existing_user")

        resp = client.get(
            "/api/v1/users/nobody_here/posts",
            headers=_auth_headers(token),
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 6. Public GET, cursor pagination boundary, and delete lifecycle
# ---------------------------------------------------------------------------


class TestReadPaginationAndDelete:
    def test_public_published_get_matches_contract_and_hides_secrets(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "pub_author")
        _, viewer_token = _register_and_login(client, "pub_viewer")

        with SessionLocal() as db:
            post = Post(author_id=author_id, kind="photo", caption="Nice shot", status="published")
            db.add(post)
            db.flush()
            media = PostMedia(
                post_id=post.id,
                position=0,
                media_type="image",
                original_key="posts/1/1/original.jpg",
                display_key=f"posts/{post.id}/1/display.webp",
                thumbnail_key=f"posts/{post.id}/1/thumb.webp",
                width=1080,
                height=1350,
                status="ready",
            )
            db.add(media)
            db.add(PostStats(post_id=post.id, like_count=5, comment_count=2, save_count=99))
            db.commit()
            post_id, media_id = post.id, media.id

        resp = client.get(f"/api/v1/posts/{post_id}", headers=_auth_headers(viewer_token))
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == post_id
        assert data["status"] == "published"
        assert data["counts"] == {"likes": 5, "comments": 2}
        assert data["media"] == [
            {
                "position": 0,
                "display_url": f"/api/v1/media/posts/{post_id}/{media_id}/display",
                "thumbnail_url": f"/api/v1/media/posts/{post_id}/{media_id}/thumbnail",
                "width": 1080,
                "height": 1350,
            }
        ]
        for forbidden in ("original_key", "display_key", "thumbnail_key", "save_count"):
            assert forbidden not in resp.text

    def test_cursor_pagination_shared_created_at_no_duplicates_or_omissions(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "paged_author")
        _, viewer_token = _register_and_login(client, "paged_viewer")

        shared_dt = datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
        older_dt = datetime(2026, 11, 24, 11, 0, 0, tzinfo=timezone.utc)
        created_ids: list[int] = []
        with SessionLocal() as db:
            for ts in (older_dt, shared_dt, shared_dt):
                p = Post(author_id=author_id, kind="photo", status="published", created_at=ts)
                db.add(p)
                db.flush()
                db.add(PostStats(post_id=p.id))
                created_ids.append(p.id)
            db.commit()

        # Ordering is created_at DESC, id DESC -> [created_ids[2], created_ids[1], created_ids[0]]
        expected_order = [created_ids[2], created_ids[1], created_ids[0]]

        collected: list[int] = []
        cursor = None
        for _ in range(5):
            url = "/api/v1/users/paged_author/posts?limit=1"
            if cursor:
                url += f"&cursor={cursor}"
            resp = client.get(url, headers=_auth_headers(viewer_token))
            assert resp.status_code == 200
            page = resp.json()
            collected.extend(item["id"] for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break

        assert collected == expected_order

    def test_delete_is_author_only_hides_immediately_adjusts_count_and_queues_cleanup(
        self, api_env
    ):
        client, SessionLocal = api_env
        author_id, author_token = _register_and_login(client, "del_author")
        _, other_token = _register_and_login(client, "del_other")

        with SessionLocal() as db:
            db.add(UserStats(user_id=author_id, post_count=1))
            pub = Post(author_id=author_id, kind="photo", status="published")
            proc = Post(author_id=author_id, kind="photo", status="processing")
            db.add_all([pub, proc])
            db.flush()
            db.add_all([PostStats(post_id=pub.id), PostStats(post_id=proc.id)])
            db.commit()
            pub_id, proc_id = pub.id, proc.id

        # Non-author cannot delete.
        assert client.delete(f"/api/v1/posts/{pub_id}", headers=_auth_headers(other_token)).status_code == 404
        assert client.delete(f"/api/v1/posts/{proc_id}", headers=_auth_headers(other_token)).status_code == 404

        # Delete published post -> 204, post_count becomes 0, cleanup event queued.
        r_del_pub = client.delete(f"/api/v1/posts/{pub_id}", headers=_auth_headers(author_token))
        assert r_del_pub.status_code == 204
        assert r_del_pub.content == b""

        # Second delete returns 404.
        assert client.delete(f"/api/v1/posts/{pub_id}", headers=_auth_headers(author_token)).status_code == 404

        # Immediately gone from GET and profile list.
        assert client.get(f"/api/v1/posts/{pub_id}", headers=_auth_headers(author_token)).status_code == 404
        assert client.get(f"/api/v1/posts/{pub_id}", headers=_auth_headers(other_token)).status_code == 404
        list_ids = [
            p["id"]
            for p in client.get("/api/v1/users/del_author/posts", headers=_auth_headers(author_token)).json()["items"]
        ]
        assert pub_id not in list_ids

        # Delete processing post -> 204, post_count stays 0 (never clamped negative), cleanup queued.
        r_del_proc = client.delete(f"/api/v1/posts/{proc_id}", headers=_auth_headers(author_token))
        assert r_del_proc.status_code == 204

        with SessionLocal() as db:
            stats = db.get(UserStats, author_id)
            assert stats.post_count == 0
            cleanup_events = db.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == EVENT_MEDIA_CLEANUP_REQUESTED)
            ).all()
            assert {e.aggregate_id for e in cleanup_events} == {pub_id, proc_id}
            for ev in cleanup_events:
                assert ev.aggregate_type == "post"
                assert ev.payload_json == {"post_id": ev.aggregate_id}
