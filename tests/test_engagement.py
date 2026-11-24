"""
Acceptance tests for Packet G: Likes, flat comments, and private saves API.

Coverage:
  1. Missing authentication returns 401 for all 8 engagement routes.
  2. Duplicate like/save PUT creates one relation, one counter increment, and
     (for like) one post.liked outbox event; save never leaks save_count.
  3. Delete of nonexistent like/save leaves PostStats unchanged and returns 200
     with current state ({liked: false, like_count} / {saved: false}).
  4. Comments accept 1 and 1,000 characters, trim outer whitespace, reject blank/
     all-whitespace and 1,001-character bodies with 422, increment comment_count,
     and enqueue comment.created.
  5. Comment listing is newest-first with stable cursor pagination and excludes
     soft-deleted comments; invalid cursor returns 422 "Invalid cursor".
  6. Comment deletion is author-only (non-author gets 404), soft-deletes once,
     decrements comment_count once, and returns 404 on a second delete.
  7. Viewers (including the author) cannot like, comment on, or save a
     processing, failed, or deleted post (404).
  8. Saved list (/api/v1/me/saved) returns only caller's saves, excludes deleted/
     non-published posts, uses canonical PostRead shape (no save_count/keys), and
     paginates stably.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.activity.models import OutboxEvent
from app.core.database import Base, get_db
from app.main import app
from app.posts.models import Post, PostMedia, PostStats
from app.social.engagement_service import EVENT_COMMENT_CREATED, EVENT_POST_LIKED
from app.social.models import Comment, Like, Save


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
        yield client, TestingSessionLocal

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


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _seed_post(
    SessionLocal,
    *,
    author_id: int,
    status: str = "published",
    deleted: bool = False,
    created_at: datetime | None = None,
) -> int:
    with SessionLocal() as db:
        post = Post(
            author_id=author_id,
            kind="photo",
            caption="Sample",
            status="deleted" if deleted else status,
            created_at=created_at or datetime.now(timezone.utc),
            deleted_at=datetime.now(timezone.utc) if deleted else None,
        )
        db.add(post)
        db.flush()
        db.add(PostStats(post_id=post.id))
        if status == "published" and not deleted:
            db.add(
                PostMedia(
                    post_id=post.id,
                    position=0,
                    media_type="image",
                    display_key=f"posts/{post.id}/1/display.webp",
                    thumbnail_key=f"posts/{post.id}/1/thumb.webp",
                    width=800,
                    height=600,
                    status="ready",
                )
            )
        db.commit()
        return post.id


class TestAuthRequired:
    def test_unauthenticated_requests_return_401(self, api_env):
        client, _ = api_env
        assert client.put("/api/v1/posts/1/like").status_code == 401
        assert client.delete("/api/v1/posts/1/like").status_code == 401
        assert client.post("/api/v1/posts/1/comments", json={"body": "hi"}).status_code == 401
        assert client.get("/api/v1/posts/1/comments").status_code == 401
        assert client.delete("/api/v1/comments/1").status_code == 401
        assert client.put("/api/v1/posts/1/save").status_code == 401
        assert client.delete("/api/v1/posts/1/save").status_code == 401
        assert client.get("/api/v1/me/saved").status_code == 401


class TestLikesAndSaves:
    def test_duplicate_like_and_unlike_keep_exact_counts_and_outbox(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "like_author")
        viewer_id, viewer_token = _register_and_login(client, "like_viewer")
        post_id = _seed_post(SessionLocal, author_id=author_id)
        h = _headers(viewer_token)

        # Delete nonexistent like -> 200, count stays 0.
        r0 = client.delete(f"/api/v1/posts/{post_id}/like", headers=h)
        assert r0.status_code == 200
        assert r0.json() == {"liked": False, "like_count": 0}

        # First like -> 200, count=1, one outbox event.
        r1 = client.put(f"/api/v1/posts/{post_id}/like", headers=h)
        assert r1.status_code == 200
        assert r1.json() == {"liked": True, "like_count": 1}

        # Duplicate like -> count stays 1, still only one Like row and one outbox event.
        r2 = client.put(f"/api/v1/posts/{post_id}/like", headers=h)
        assert r2.status_code == 200
        assert r2.json() == {"liked": True, "like_count": 1}

        with SessionLocal() as db:
            assert len(db.scalars(select(Like)).all()) == 1
            assert db.get(PostStats, post_id).like_count == 1
            events = db.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == EVENT_POST_LIKED)
            ).all()
            assert len(events) == 1
            assert events[0].payload_json == {"user_id": viewer_id, "post_id": post_id}

        # First unlike -> count=0; second unlike -> count stays 0.
        u1 = client.delete(f"/api/v1/posts/{post_id}/like", headers=h)
        assert u1.status_code == 200
        assert u1.json() == {"liked": False, "like_count": 0}

        u2 = client.delete(f"/api/v1/posts/{post_id}/like", headers=h)
        assert u2.status_code == 200
        assert u2.json() == {"liked": False, "like_count": 0}

    def test_duplicate_save_and_unsave_keep_internal_count_and_hide_save_count(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "save_author")
        _, viewer_token = _register_and_login(client, "save_viewer")
        post_id = _seed_post(SessionLocal, author_id=author_id)
        h = _headers(viewer_token)

        # Delete nonexistent save -> 200, internal save_count stays 0.
        d0 = client.delete(f"/api/v1/posts/{post_id}/save", headers=h)
        assert d0.status_code == 200
        assert d0.json() == {"saved": False}

        s1 = client.put(f"/api/v1/posts/{post_id}/save", headers=h)
        s2 = client.put(f"/api/v1/posts/{post_id}/save", headers=h)
        assert s1.status_code == 200
        assert s2.status_code == 200
        assert s1.json() == {"saved": True}
        assert "save_count" not in s1.text

        with SessionLocal() as db:
            assert len(db.scalars(select(Save)).all()) == 1
            assert db.get(PostStats, post_id).save_count == 1

        d1 = client.delete(f"/api/v1/posts/{post_id}/save", headers=h)
        d2 = client.delete(f"/api/v1/posts/{post_id}/save", headers=h)
        assert d1.status_code == 200
        assert d2.status_code == 200
        assert d1.json() == {"saved": False}

        with SessionLocal() as db:
            assert db.scalars(select(Save)).all() == []
            assert db.get(PostStats, post_id).save_count == 0


class TestComments:
    def test_comment_body_boundaries(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "c_author")
        _, viewer_token = _register_and_login(client, "c_viewer")
        post_id = _seed_post(SessionLocal, author_id=author_id)
        h = _headers(viewer_token)

        # Reject empty, whitespace-only, and 1001 chars.
        for bad in ("", "   \n\t  ", "x" * 1001):
            r = client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": bad})
            assert r.status_code == 422

        # Accept 1 char (with outer whitespace trimmed) and 1000 chars.
        r1 = client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "  a  "})
        r2 = client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "b" * 1000})
        assert r1.status_code == 201
        assert r1.json()["body"] == "a"
        assert "email" not in r1.text
        assert r2.status_code == 201
        assert len(r2.json()["body"]) == 1000

        with SessionLocal() as db:
            assert db.get(PostStats, post_id).comment_count == 2
            events = db.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == EVENT_COMMENT_CREATED)
            ).all()
            assert len(events) == 2

    def test_comment_pagination_and_author_only_soft_delete(self, api_env):
        client, SessionLocal = api_env
        author_id, author_token = _register_and_login(client, "cm_author")
        _, commenter_token = _register_and_login(client, "cm_user")
        _, other_token = _register_and_login(client, "cm_other")
        post_id = _seed_post(SessionLocal, author_id=author_id)

        shared_dt = datetime(2026, 11, 24, 16, 0, 0, tzinfo=timezone.utc)
        older_dt = datetime(2026, 11, 24, 15, 0, 0, tzinfo=timezone.utc)
        with SessionLocal() as db:
            c1 = Comment(post_id=post_id, author_id=author_id, body="oldest", created_at=older_dt)
            c2 = Comment(post_id=post_id, author_id=author_id, body="mid", created_at=shared_dt)
            c3 = Comment(post_id=post_id, author_id=author_id, body="newest", created_at=shared_dt)
            db.add_all([c1, c2, c3])
            db.get(PostStats, post_id).comment_count = 3
            db.commit()
            ids = [c1.id, c2.id, c3.id]

        # Paginate newest-first across shared timestamp -> [c3, c2, c1].
        collected: list[int] = []
        cursor = None
        for _ in range(5):
            url = f"/api/v1/posts/{post_id}/comments?limit=1"
            if cursor:
                url += f"&cursor={cursor}"
            resp = client.get(url, headers=_headers(other_token))
            assert resp.status_code == 200
            page = resp.json()
            collected.extend(item["id"] for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert collected == [ids[2], ids[1], ids[0]]

        # Invalid cursor -> 422 "Invalid cursor".
        bad_cur = client.get(
            f"/api/v1/posts/{post_id}/comments?cursor=not-a-valid-cursor",
            headers=_headers(other_token),
        )
        assert bad_cur.status_code == 422
        assert bad_cur.json()["detail"] == "Invalid cursor"

        # Non-author (including post author if different from comment author) cannot delete.
        created = client.post(
            f"/api/v1/posts/{post_id}/comments",
            headers=_headers(commenter_token),
            json={"body": "mine"},
        )
        assert created.status_code == 201
        mine_id = created.json()["id"]

        assert client.delete(f"/api/v1/comments/{mine_id}", headers=_headers(other_token)).status_code == 404
        assert client.delete(f"/api/v1/comments/{mine_id}", headers=_headers(author_token)).status_code == 404

        # Author deletes comment -> 204, count decremented once, hidden from listing.
        del1 = client.delete(f"/api/v1/comments/{mine_id}", headers=_headers(commenter_token))
        assert del1.status_code == 204
        assert del1.content == b""

        # Second delete returns 404 and leaves count unchanged.
        del2 = client.delete(f"/api/v1/comments/{mine_id}", headers=_headers(commenter_token))
        assert del2.status_code == 404

        with SessionLocal() as db:
            assert db.get(PostStats, post_id).comment_count == 3

        listed_ids = [
            item["id"]
            for item in client.get(f"/api/v1/posts/{post_id}/comments", headers=_headers(other_token)).json()["items"]
        ]
        assert mine_id not in listed_ids


class TestNonPublishedPostProtectionAndSavedList:
    @pytest.mark.parametrize(
        "status,deleted",
        [("processing", False), ("failed", False), ("published", True)],
    )
    def test_cannot_interact_with_non_published_or_deleted_post(
        self, api_env, status, deleted
    ):
        client, SessionLocal = api_env
        author_id, author_token = _register_and_login(client, "np_author")
        _, viewer_token = _register_and_login(client, "np_viewer")
        post_id = _seed_post(SessionLocal, author_id=author_id, status=status, deleted=deleted)

        for tok in (author_token, viewer_token):
            h = _headers(tok)
            assert client.put(f"/api/v1/posts/{post_id}/like", headers=h).status_code == 404
            assert client.delete(f"/api/v1/posts/{post_id}/like", headers=h).status_code == 404
            assert client.post(f"/api/v1/posts/{post_id}/comments", headers=h, json={"body": "hi"}).status_code == 404
            assert client.get(f"/api/v1/posts/{post_id}/comments", headers=h).status_code == 404
            assert client.put(f"/api/v1/posts/{post_id}/save", headers=h).status_code == 404
            assert client.delete(f"/api/v1/posts/{post_id}/save", headers=h).status_code == 404

    def test_saved_list_is_private_excludes_non_published_and_paginates(self, api_env):
        client, SessionLocal = api_env
        author_id, _ = _register_and_login(client, "sl_author")
        user_a_id, token_a = _register_and_login(client, "sl_user_a")
        _, token_b = _register_and_login(client, "sl_user_b")

        t_old = datetime(2026, 11, 24, 10, 0, 0, tzinfo=timezone.utc)
        t_shared = datetime(2026, 11, 24, 11, 0, 0, tzinfo=timezone.utc)
        p_old = _seed_post(SessionLocal, author_id=author_id, created_at=t_old)
        p_s1 = _seed_post(SessionLocal, author_id=author_id, created_at=t_shared)
        p_s2 = _seed_post(SessionLocal, author_id=author_id, created_at=t_shared)
        p_proc = _seed_post(SessionLocal, author_id=author_id, status="processing")
        p_del = _seed_post(SessionLocal, author_id=author_id, deleted=True)

        # User A saves all 5 (simulating posts that later became processing/deleted too).
        with SessionLocal() as db:
            for pid in (p_old, p_s1, p_s2, p_proc, p_del):
                db.add(Save(user_id=user_a_id, post_id=pid, created_at=datetime.now(timezone.utc)))
            db.commit()

        # User B's saved list is completely empty.
        b_resp = client.get("/api/v1/me/saved", headers=_headers(token_b))
        assert b_resp.status_code == 200
        assert b_resp.json() == {"items": [], "next_cursor": None}

        # User A's saved list excludes processing/deleted, hides secrets, paginates stably.
        collected: list[int] = []
        cursor = None
        for _ in range(5):
            url = "/api/v1/me/saved?limit=1"
            if cursor:
                url += f"&cursor={cursor}"
            resp = client.get(url, headers=_headers(token_a))
            assert resp.status_code == 200
            for forbidden in ("save_count", "original_key", "display_key", "thumbnail_key"):
                assert forbidden not in resp.text
            page = resp.json()
            for item in page["items"]:
                assert item["viewer"]["saved"] is True
                collected.append(item["id"])
            cursor = page["next_cursor"]
            if cursor is None:
                break

        assert collected == [p_s2, p_s1, p_old]

        bad_cur = client.get("/api/v1/me/saved?cursor=bad", headers=_headers(token_a))
        assert bad_cur.status_code == 422
        assert bad_cur.json()["detail"] == "Invalid cursor"
