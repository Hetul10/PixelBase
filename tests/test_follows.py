"""
Acceptance tests for Packet F: Follow graph and user statistics API.

Coverage:
  1. Missing authentication returns 401 for all follow/list routes.
  2. Self-follow returns 400 before any DB write.
  3. Missing target username returns 404 for follow, unfollow, followers, following.
  4. Repeated follow creates one Follow row, increments actor following_count and
     target follower_count once, creates missing UserStats rows safely, and enqueues
     exactly one follow.created outbox event.
  5. Repeated unfollow returns 204, decrements both counts once (never below zero),
     and leaves counts unchanged on subsequent unfollows.
  6. Followers and following lists paginate stably with shared created_at tie-breakers
     (created_at DESC, user_id DESC), compute viewer-specific following flags, reject
     invalid cursors with 422 "Invalid cursor", and never expose user email.
  7. Direct duplicate Follow insert fails via database uniqueness constraint.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.activity.models import OutboxEvent
from app.core.database import Base, get_db
from app.main import app
from app.social.follow_service import EVENT_FOLLOW_CREATED
from app.social.models import Follow, UserStats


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
            "email": f"{username}@secret-mail.example",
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


class TestAuthAndErrorCases:
    def test_unauthenticated_requests_return_401(self, api_env):
        client, _ = api_env
        assert client.post("/api/v1/users/alice/follow").status_code == 401
        assert client.delete("/api/v1/users/alice/follow").status_code == 401
        assert client.get("/api/v1/users/alice/followers").status_code == 401
        assert client.get("/api/v1/users/alice/following").status_code == 401

    def test_self_follow_returns_400_without_db_writes(self, api_env):
        client, SessionLocal = api_env
        alice_id, alice_token = _register_and_login(client, "alice")

        resp = client.post("/api/v1/users/alice/follow", headers=_headers(alice_token))
        assert resp.status_code == 400

        with SessionLocal() as db:
            assert db.scalars(select(Follow)).all() == []
            assert db.get(UserStats, alice_id) is None
            assert db.scalars(select(OutboxEvent)).all() == []

    def test_missing_target_returns_404(self, api_env):
        client, _ = api_env
        _, alice_token = _register_and_login(client, "alice")
        h = _headers(alice_token)

        assert client.post("/api/v1/users/ghost/follow", headers=h).status_code == 404
        assert client.delete("/api/v1/users/ghost/follow", headers=h).status_code == 404
        assert client.get("/api/v1/users/ghost/followers", headers=h).status_code == 404
        assert client.get("/api/v1/users/ghost/following", headers=h).status_code == 404


class TestFollowUnfollowIdempotencyAndCounters:
    def test_repeated_follow_and_unfollow_keep_exact_rows_counters_and_outbox(self, api_env):
        client, SessionLocal = api_env
        alice_id, alice_token = _register_and_login(client, "alice")
        bob_id, _ = _register_and_login(client, "bob")

        # First follow creates UserStats for both users and increments once.
        r1 = client.post("/api/v1/users/bob/follow", headers=_headers(alice_token))
        assert r1.status_code == 200
        assert r1.json() == {"following": True, "follower_count": 1}

        # Repeated follow is idempotent: counts and outbox do not duplicate.
        r2 = client.post("/api/v1/users/bob/follow", headers=_headers(alice_token))
        assert r2.status_code == 200
        assert r2.json() == {"following": True, "follower_count": 1}

        with SessionLocal() as db:
            follows = db.scalars(select(Follow)).all()
            assert len(follows) == 1
            assert (follows[0].follower_id, follows[0].following_id) == (alice_id, bob_id)

            alice_stats = db.get(UserStats, alice_id)
            bob_stats = db.get(UserStats, bob_id)
            assert alice_stats.following_count == 1
            assert alice_stats.follower_count == 0
            assert bob_stats.follower_count == 1
            assert bob_stats.following_count == 0

            events = db.scalars(select(OutboxEvent)).all()
            assert len(events) == 1
            assert events[0].event_type == EVENT_FOLLOW_CREATED
            assert events[0].aggregate_type == "user"
            assert events[0].aggregate_id == bob_id
            assert events[0].payload_json == {"follower_id": alice_id, "following_id": bob_id}

        # First unfollow deletes row and decrements both counts to 0.
        u1 = client.delete("/api/v1/users/bob/follow", headers=_headers(alice_token))
        assert u1.status_code == 204
        assert u1.content == b""

        # Repeated unfollow stays 204 and keeps counts at 0 (never negative).
        u2 = client.delete("/api/v1/users/bob/follow", headers=_headers(alice_token))
        assert u2.status_code == 204

        with SessionLocal() as db:
            assert db.scalars(select(Follow)).all() == []
            assert db.get(UserStats, alice_id).following_count == 0
            assert db.get(UserStats, bob_id).follower_count == 0
            assert len(db.scalars(select(OutboxEvent)).all()) == 1


class TestFollowerFollowingPaginationAndPrivacy:
    def test_followers_and_following_paginate_stably_and_never_leak_email(self, api_env):
        client, SessionLocal = api_env
        target_id, target_token = _register_and_login(client, "target")
        u1_id, _ = _register_and_login(client, "user_one")
        u2_id, _ = _register_and_login(client, "user_two")
        u3_id, _ = _register_and_login(client, "user_three")
        viewer_id, viewer_token = _register_and_login(client, "viewer")

        shared_dt = datetime(2026, 11, 24, 15, 0, 0, tzinfo=timezone.utc)
        older_dt = datetime(2026, 11, 24, 14, 0, 0, tzinfo=timezone.utc)

        with SessionLocal() as db:
            # Followers of target: u1 (older), u2 (shared), u3 (shared).
            # Expected DESC order: u3, u2, u1 (higher user ID first on shared timestamp).
            db.add_all(
                [
                    Follow(follower_id=u1_id, following_id=target_id, created_at=older_dt),
                    Follow(follower_id=u2_id, following_id=target_id, created_at=shared_dt),
                    Follow(follower_id=u3_id, following_id=target_id, created_at=shared_dt),
                    # Following of target: u2 (older), u1 (shared), u3 (shared).
                    Follow(follower_id=target_id, following_id=u2_id, created_at=older_dt),
                    Follow(follower_id=target_id, following_id=u1_id, created_at=shared_dt),
                    Follow(follower_id=target_id, following_id=u3_id, created_at=shared_dt),
                    # Viewer follows u2 only.
                    Follow(follower_id=viewer_id, following_id=u2_id, created_at=shared_dt),
                ]
            )
            db.commit()

        # Paginate followers with limit=1
        followers_ids: list[int] = []
        followers_items: list[dict] = []
        cursor = None
        for _ in range(5):
            url = "/api/v1/users/target/followers?limit=1"
            if cursor:
                url += f"&cursor={cursor}"
            resp = client.get(url, headers=_headers(viewer_token))
            assert resp.status_code == 200
            assert "email" not in resp.text
            assert "secret-mail" not in resp.text
            page = resp.json()
            for item in page["items"]:
                assert set(item.keys()) == {"id", "username", "avatar_url", "following"}
                followers_ids.append(item["id"])
                followers_items.append(item)
            cursor = page["next_cursor"]
            if cursor is None:
                break

        assert followers_ids == [u3_id, u2_id, u1_id]
        by_id = {item["id"]: item for item in followers_items}
        assert by_id[u1_id]["following"] is False
        assert by_id[u2_id]["following"] is True
        assert by_id[u3_id]["following"] is False

        # Paginate following with limit=2
        r_f1 = client.get("/api/v1/users/target/following?limit=2", headers=_headers(target_token))
        assert r_f1.status_code == 200
        assert "email" not in r_f1.text
        p1 = r_f1.json()
        assert [i["id"] for i in p1["items"]] == [u3_id, u1_id]
        assert p1["next_cursor"] is not None

        r_f2 = client.get(
            f"/api/v1/users/target/following?limit=2&cursor={p1['next_cursor']}",
            headers=_headers(target_token),
        )
        assert r_f2.status_code == 200
        p2 = r_f2.json()
        assert [i["id"] for i in p2["items"]] == [u2_id]
        assert p2["next_cursor"] is None

    def test_invalid_cursor_returns_422_invalid_cursor(self, api_env):
        client, _ = api_env
        _, token = _register_and_login(client, "alice")

        r1 = client.get(
            "/api/v1/users/alice/followers?cursor=not-a-valid-cursor",
            headers=_headers(token),
        )
        r2 = client.get(
            "/api/v1/users/alice/following?cursor=bad_cursor",
            headers=_headers(token),
        )
        assert r1.status_code == 422
        assert r1.json()["detail"] == "Invalid cursor"
        assert r2.status_code == 422
        assert r2.json()["detail"] == "Invalid cursor"


class TestDatabaseConstraint:
    def test_direct_duplicate_follow_insert_fails_with_integrity_error(self, api_env):
        client, SessionLocal = api_env
        u1_id, _ = _register_and_login(client, "dup_a")
        u2_id, _ = _register_and_login(client, "dup_b")

        with SessionLocal() as db:
            db.add(Follow(follower_id=u1_id, following_id=u2_id, created_at=datetime.now(timezone.utc)))
            db.commit()

            db.add(Follow(follower_id=u1_id, following_id=u2_id, created_at=datetime.now(timezone.utc)))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
