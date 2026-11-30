"""
End-to-end and operational hardening tests for Packet I.

Coverage:
  1. Full Phase 1 end-to-end journey with mocked storage:
       register two users -> create post -> run worker once -> confirm public
       read + WebP media delivery -> follow/like/comment/save from second user ->
       verify counters & viewer state -> paginate -> delete post -> run cleanup
       worker -> confirm invisibility and deleted objects.
  2. Concurrent/repeated idempotency test proving repeated follow/like/save
     requests preserve exactly one relation row and accurate counters.
  3. Per-process rate limiter: normal requests succeed below threshold; breach
     returns HTTP 429 with clear detail across post create, follow, like, comment,
     and save.
  4. Structured action logs emitted for post create/delete, follow, like, comment,
     save, and worker success/failure without leaking tokens, captions, image
     bytes, original filenames, or storage credentials.
  5. `python scripts/run-worker.py --once` exits cleanly with no work.
"""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.activity.models import OutboxEvent
from app.activity.worker import run_worker
from app.core.database import Base, get_db
from app.core.rate_limit import rate_limiter
from app.main import app
from app.posts.models import Post, PostMedia, PostStats
from app.social.follow_service import follow_user
from app.social.engagement_service import like_post, save_post
from app.social.models import Follow, Like, Save, UserStats
from app.users.models import User


def _make_jpeg_bytes(width: int = 120, height: int = 90) -> bytes:
    img = Image.new("RGB", (width, height), color=(30, 140, 210))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture()
def e2e_env(monkeypatch):
    from app.core.config import settings

    rate_limiter.reset()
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
    monkeypatch.setattr("app.main.seed_default_avatars", lambda: None)

    with TestClient(app) as client:
        yield client, test_engine, TestingSessionLocal

    rate_limiter.reset()
    app.dependency_overrides.clear()
    Base.metadata.drop_all(test_engine)
    test_engine.dispose()


def _register_and_login(client: TestClient, username: str) -> tuple[int, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"{username}@example.com",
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


def _headers(token: str, idem_key: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}"}
    if idem_key is not None:
        h["Idempotency-Key"] = idem_key
    return h


def _install_fake_storage(monkeypatch) -> dict[str, bytes]:
    import app.posts.media_router as mr
    import app.posts.processing_service as ps
    import app.posts.service as post_svc

    objects: dict[str, bytes] = {}

    def upload_source(upload_uuid: str, data: bytes) -> str:
        key = f"uploads/{upload_uuid}/source"
        objects[key] = data
        return key

    def get_bytes(key: str, *, max_bytes: int | None = None) -> bytes:
        if key not in objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return objects[key]

    def put_derived(key: str, data: bytes) -> None:
        objects[key] = data

    def read_obj(key: str):
        if key not in objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(objects[key]), "ContentType": "image/webp"}

    def delete_obj(key: str) -> None:
        objects.pop(key, None)

    monkeypatch.setattr(post_svc, "upload_post_source", upload_source)
    monkeypatch.setattr(post_svc, "delete_post_object", delete_obj)
    monkeypatch.setattr(ps, "get_post_object_bytes", get_bytes)
    monkeypatch.setattr(ps, "put_post_derived", put_derived)
    monkeypatch.setattr(ps, "delete_post_object", delete_obj)
    monkeypatch.setattr(ps, "delete_object", delete_obj)
    monkeypatch.setattr(mr, "read_object", read_obj)
    return objects


class TestPhase1EndToEnd:
    def test_complete_phase1_social_lifecycle(self, e2e_env, monkeypatch, caplog):
        client, test_engine, SessionLocal = e2e_env
        objects = _install_fake_storage(monkeypatch)
        caplog.set_level(logging.INFO, logger="pixelbase.actions")

        # 1. Register two users.
        alice_id, alice_token = _register_and_login(client, "alice")
        bob_id, bob_token = _register_and_login(client, "bob")
        assert client.get("/api/v1/profile/stats").status_code == 401
        assert client.get("/api/v1/profile/stats", headers=_headers(alice_token)).json() == {
            "post_count": 0,
            "follower_count": 0,
            "following_count": 0,
        }

        # 2. Alice uploads a valid photo post (202 processing).
        secret_caption = "SECRET_CAPTION_TEXT_12345"
        secret_filename = "private_iphone_photo_999.jpg"
        r_create1 = client.post(
            "/api/v1/posts",
            headers=_headers(alice_token, "e2e-post-1"),
            files={"file": (secret_filename, _make_jpeg_bytes(), "image/jpeg")},
            data={"caption": secret_caption, "location_name": "Kyoto"},
        )
        assert r_create1.status_code == 202
        post1_id = r_create1.json()["id"]
        assert r_create1.json()["status"] == "processing"
        assert client.get("/api/v1/profile/stats", headers=_headers(alice_token)).json()["post_count"] == 0
        # Bob cannot see processing post.
        assert client.get(f"/api/v1/posts/{post1_id}", headers=_headers(bob_token)).status_code == 404

        # 3. Run worker once -> post1 becomes published with WebP variants.
        assert run_worker(once=True, engine_override=test_engine, session_factory=SessionLocal) == 1

        r_pub = client.get(f"/api/v1/posts/{post1_id}", headers=_headers(bob_token))
        assert r_pub.status_code == 200
        pub_data = r_pub.json()
        assert pub_data["status"] == "published"
        assert len(pub_data["media"]) == 1
        display_url = pub_data["media"][0]["display_url"]
        thumb_url = pub_data["media"][0]["thumbnail_url"]
        assert display_url.startswith("/api/v1/media/posts/")
        assert client.get(display_url).status_code == 200
        assert client.get(thumb_url).status_code == 200
        assert client.get(display_url.rsplit("/", 1)[0] + "/original").status_code == 404

        # 4. Bob follows Alice, likes, comments, and saves post1.
        r_follow = client.post("/api/v1/users/alice/follow", headers=_headers(bob_token))
        assert r_follow.status_code == 200
        assert r_follow.json() == {"following": True, "follower_count": 1}
        assert client.get("/api/v1/profile/stats", headers=_headers(alice_token)).json() == {
            "post_count": 1,
            "follower_count": 1,
            "following_count": 0,
        }
        assert client.get("/api/v1/profile/stats", headers=_headers(bob_token)).json() == {
            "post_count": 0,
            "follower_count": 0,
            "following_count": 1,
        }

        r_like = client.put(f"/api/v1/posts/{post1_id}/like", headers=_headers(bob_token))
        assert r_like.status_code == 200
        assert r_like.json() == {"liked": True, "like_count": 1}

        r_comment = client.post(
            f"/api/v1/posts/{post1_id}/comments",
            headers=_headers(bob_token),
            json={"body": "Great photo!"},
        )
        assert r_comment.status_code == 201

        r_save = client.put(f"/api/v1/posts/{post1_id}/save", headers=_headers(bob_token))
        assert r_save.status_code == 200
        assert r_save.json() == {"saved": True}

        # Verify counters and viewer booleans on GET.
        r_after = client.get(f"/api/v1/posts/{post1_id}", headers=_headers(bob_token)).json()
        assert r_after["counts"] == {"likes": 1, "comments": 1}
        assert r_after["viewer"] == {"liked": True, "saved": True, "follows_author": True}
        assert "save_count" not in r_after["counts"]

        # 5. Create and publish a second post for Alice, then paginate profile & saved.
        r_create2 = client.post(
            "/api/v1/posts",
            headers=_headers(alice_token, "e2e-post-2"),
            files={"file": ("second.jpg", _make_jpeg_bytes(), "image/jpeg")},
            data={"caption": "Second"},
        )
        assert r_create2.status_code == 202
        post2_id = r_create2.json()["id"]
        assert run_worker(once=True, engine_override=test_engine, session_factory=SessionLocal) == 1
        assert client.put(f"/api/v1/posts/{post2_id}/save", headers=_headers(bob_token)).status_code == 200

        p1 = client.get("/api/v1/users/alice/posts?limit=1", headers=_headers(bob_token)).json()
        assert len(p1["items"]) == 1
        assert p1["next_cursor"] is not None
        p2 = client.get(
            f"/api/v1/users/alice/posts?limit=1&cursor={p1['next_cursor']}",
            headers=_headers(bob_token),
        ).json()
        assert {p1["items"][0]["id"], p2["items"][0]["id"]} == {post1_id, post2_id}

        saved_p1 = client.get("/api/v1/me/saved?limit=1", headers=_headers(bob_token)).json()
        assert saved_p1["next_cursor"] is not None

        # 6. Alice deletes post1 -> immediately invisible, then cleanup worker deletes media.
        assert client.delete(f"/api/v1/posts/{post1_id}", headers=_headers(alice_token)).status_code == 204
        assert client.get(f"/api/v1/posts/{post1_id}", headers=_headers(bob_token)).status_code == 404
        assert client.get(display_url).status_code == 404

        # Saved list omits deleted post1 immediately.
        saved_after = client.get("/api/v1/me/saved", headers=_headers(bob_token)).json()
        assert [item["id"] for item in saved_after["items"]] == [post2_id]

        # Run cleanup worker until queue drains (processes post.media_cleanup_requested).
        processed_cleanup = run_worker(
            once=False,
            poll_interval_seconds=0.01,
            max_iterations=2,
            engine_override=test_engine,
            session_factory=SessionLocal,
        )
        assert processed_cleanup >= 1

        with SessionLocal() as db:
            alice_stats = db.get(UserStats, alice_id)
            assert alice_stats.post_count == 1
            media1 = db.scalar(select(PostMedia).where(PostMedia.post_id == post1_id))
            assert media1.status == "deleted"
            assert media1.display_key not in objects
            assert media1.thumbnail_key not in objects

        # 7. Verify structured action logs emitted without sensitive values.
        action_records = [
            json.loads(rec.getMessage())
            for rec in caplog.records
            if rec.name == "pixelbase.actions"
        ]
        actions_seen = {rec["action"] for rec in action_records}
        for expected_action in (
            "post.create",
            "post.delete",
            "follow.create",
            "post.like",
            "comment.create",
            "post.save",
            "worker.media_process",
            "worker.media_cleanup",
        ):
            assert expected_action in actions_seen

        all_log_text = "\n".join(rec.getMessage() for rec in caplog.records)
        assert secret_caption not in all_log_text
        assert secret_filename not in all_log_text
        assert alice_token not in all_log_text
        assert bob_token not in all_log_text
        assert "minioadmin" not in all_log_text


class TestConcurrentIdempotency:
    def test_repeated_concurrent_follow_like_save_preserve_exact_rows_and_counters(
        self, tmp_path
    ):
        db_file = tmp_path / "concurrent.db"
        conc_engine = create_engine(
            f"sqlite:///{db_file.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        Base.metadata.create_all(conc_engine)
        ConcSession = sessionmaker(bind=conc_engine, autoflush=False, autocommit=False)

        with ConcSession() as db:
            author = User(email="ca@example.com", username="c_author", hashed_password="h")
            actor = User(email="cb@example.com", username="c_actor", hashed_password="h")
            db.add_all([author, actor])
            db.flush()
            post = Post(author_id=author.id, kind="photo", status="published")
            db.add(post)
            db.flush()
            db.add(PostStats(post_id=post.id))
            db.commit()
            author_id, actor_id, post_id = author.id, actor.id, post.id

        def do_follow(_):
            with ConcSession() as db:
                u = db.get(User, actor_id)
                follow_user(db, current_user=u, username="c_author")

        def do_like(_):
            with ConcSession() as db:
                u = db.get(User, actor_id)
                like_post(db, post_id=post_id, current_user=u)

        def do_save(_):
            with ConcSession() as db:
                u = db.get(User, actor_id)
                save_post(db, post_id=post_id, current_user=u)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(do_follow, range(6)))
            list(pool.map(do_like, range(6)))
            list(pool.map(do_save, range(6)))

        with ConcSession() as db:
            assert len(db.scalars(select(Follow)).all()) == 1
            assert len(db.scalars(select(Like)).all()) == 1
            assert len(db.scalars(select(Save)).all()) == 1
            assert db.get(UserStats, author_id).follower_count == 1
            assert db.get(UserStats, actor_id).following_count == 1
            ps = db.get(PostStats, post_id)
            assert ps.like_count == 1
            assert ps.save_count == 1

        conc_engine.dispose()


class TestRateLimiting:
    def test_rate_limit_allows_under_threshold_and_returns_429_on_breach(
        self, e2e_env, monkeypatch
    ):
        client, _, SessionLocal = e2e_env
        _install_fake_storage(monkeypatch)

        import app.core.rate_limit as rl_mod

        monkeypatch.setattr(rl_mod.settings, "rate_limit_post_create_max", 2)
        monkeypatch.setattr(rl_mod.settings, "rate_limit_follow_max", 2)
        monkeypatch.setattr(rl_mod.settings, "rate_limit_like_max", 2)
        monkeypatch.setattr(rl_mod.settings, "rate_limit_comment_max", 2)
        monkeypatch.setattr(rl_mod.settings, "rate_limit_save_max", 2)

        author_id, author_token = _register_and_login(client, "rl_author")
        _, actor_token = _register_and_login(client, "rl_actor")

        with SessionLocal() as db:
            post = Post(author_id=author_id, kind="photo", status="published")
            db.add(post)
            db.flush()
            db.add(PostStats(post_id=post.id))
            db.commit()
            post_id = post.id

        # Post creation: 2 succeed, 3rd returns 429.
        jpeg = _make_jpeg_bytes()
        for idx in range(2):
            r = client.post(
                "/api/v1/posts",
                headers=_headers(author_token, f"rl-k-{idx}"),
                files={"file": ("a.jpg", jpeg, "image/jpeg")},
            )
            assert r.status_code == 202
        r_over = client.post(
            "/api/v1/posts",
            headers=_headers(author_token, "rl-k-over"),
            files={"file": ("a.jpg", jpeg, "image/jpeg")},
        )
        assert r_over.status_code == 429
        assert "rate limit" in r_over.json()["detail"].lower()

        # Follows, likes, comments, saves: 2 succeed, 3rd returns 429.
        h = _headers(actor_token)
        assert client.post("/api/v1/users/rl_author/follow", headers=h).status_code == 200
        assert client.delete("/api/v1/users/rl_author/follow", headers=h).status_code == 204
        assert client.post("/api/v1/users/rl_author/follow", headers=h).status_code == 429

        assert client.put(f"/api/v1/posts/{post_id}/like", headers=h).status_code == 200
        assert client.delete(f"/api/v1/posts/{post_id}/like", headers=h).status_code == 200
        assert client.put(f"/api/v1/posts/{post_id}/like", headers=h).status_code == 429

        assert client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "c1"}).status_code == 201
        assert client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "c2"}).status_code == 201
        assert client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "c3"}).status_code == 429

        assert client.put(f"/api/v1/posts/{post_id}/save", headers=h).status_code == 200
        assert client.delete(f"/api/v1/posts/{post_id}/save", headers=h).status_code == 200
        assert client.put(f"/api/v1/posts/{post_id}/save", headers=h).status_code == 429


class TestWorkerCLISmoke:
    def test_run_worker_once_exits_cleanly_with_no_work(self, tmp_path):
        db_file = tmp_path / "e2e_worker_smoke.db"
        db_url = f"sqlite:///{db_file.as_posix()}"

        cli_engine = create_engine(db_url)
        Base.metadata.create_all(cli_engine)
        cli_engine.dispose()

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "run-worker.py"
        env = dict(os.environ)
        env["DATABASE_URL"] = db_url

        proc = subprocess.run(
            [sys.executable, str(script_path), "--once"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
