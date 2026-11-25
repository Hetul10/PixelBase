"""
Acceptance tests for Packet I counter reconciliation.

Coverage:
  1. Dry-run reconcile_counters(db, apply=False) reports drift in UserStats
     (post_count, follower_count, following_count) and PostStats (like_count,
     comment_count excluding soft-deleted comments, save_count) without altering
     any database values.
  2. Missing UserStats row with non-zero activity is reported and repaired when
     apply=True; idle users with zero activity and no row are not flagged.
  3. apply=True repairs all drifted counters accurately, and a follow-up scan
     reports zero drift.
  4. CLI `scripts/reconcile-counters.py` dry-run reports drift without changing
     counts, and `--apply` repairs deliberately corrupted stats.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base

# Ensure all models are registered in Base.metadata.
from app.users import models as _user_models  # noqa: F401
from app.posts import models as _post_models  # noqa: F401
from app.social import models as _social_models  # noqa: F401
from app.activity import models as _activity_models  # noqa: F401

from app.posts.models import Post, PostStats
from app.posts.reconcile import reconcile_counters
from app.social.models import Comment, Follow, Like, Save, UserStats
from app.users.models import User


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with Session() as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def _seed_corrupted_state(db) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    alice = User(email="alice@example.com", username="alice", hashed_password="h")
    bob = User(email="bob@example.com", username="bob", hashed_password="h")
    idle = User(email="idle@example.com", username="idle", hashed_password="h")
    db.add_all([alice, bob, idle])
    db.flush()

    # Alice has 1 published, 1 processing, 1 deleted post -> expected post_count = 1.
    p_pub = Post(author_id=alice.id, kind="photo", status="published", created_at=now)
    p_proc = Post(author_id=alice.id, kind="photo", status="processing", created_at=now)
    p_del = Post(
        author_id=alice.id,
        kind="photo",
        status="deleted",
        created_at=now,
        deleted_at=now,
    )
    db.add_all([p_pub, p_proc, p_del])
    db.flush()

    # Bob follows Alice -> Alice follower_count=1, Bob following_count=1.
    db.add(Follow(follower_id=bob.id, following_id=alice.id, created_at=now))

    # Bob likes & saves p_pub, adds 1 active + 1 soft-deleted comment ->
    # expected like_count=1, comment_count=1, save_count=1.
    db.add(Like(user_id=bob.id, post_id=p_pub.id, created_at=now))
    db.add(Save(user_id=bob.id, post_id=p_pub.id, created_at=now))
    db.add(Comment(post_id=p_pub.id, author_id=bob.id, body="active", created_at=now))
    db.add(
        Comment(
            post_id=p_pub.id,
            author_id=bob.id,
            body="deleted",
            created_at=now,
            deleted_at=now,
        )
    )

    # Deliberately corrupt Alice's UserStats & p_pub's PostStats; omit Bob's UserStats.
    db.add(UserStats(user_id=alice.id, post_count=99, follower_count=0, following_count=5))
    db.add(PostStats(post_id=p_pub.id, like_count=0, comment_count=10, save_count=7))
    db.commit()

    return {"alice_id": alice.id, "bob_id": bob.id, "idle_id": idle.id, "post_id": p_pub.id}


class TestReconcileCounters:
    def test_dry_run_reports_drift_without_mutating_rows(self, db_session):
        ids = _seed_corrupted_state(db_session)

        report = reconcile_counters(db_session, apply=False)
        assert report.applied is False
        assert report.has_drift is True
        assert report.users_repaired == 0
        assert report.posts_repaired == 0

        user_diff_map = {(d.entity_id, d.field): (d.stored, d.expected) for d in report.user_diffs}
        post_diff_map = {(d.entity_id, d.field): (d.stored, d.expected) for d in report.post_diffs}

        assert user_diff_map[(ids["alice_id"], "post_count")] == (99, 1)
        assert user_diff_map[(ids["alice_id"], "follower_count")] == (0, 1)
        assert user_diff_map[(ids["alice_id"], "following_count")] == (5, 0)
        assert user_diff_map[(ids["bob_id"], "following_count")] == (0, 1)
        # Idle user with no UserStats row and zero activity is not flagged.
        assert all(d.entity_id != ids["idle_id"] for d in report.user_diffs)

        assert post_diff_map[(ids["post_id"], "like_count")] == (0, 1)
        assert post_diff_map[(ids["post_id"], "comment_count")] == (10, 1)
        assert post_diff_map[(ids["post_id"], "save_count")] == (7, 1)

        # Stored DB rows remain unchanged after dry-run.
        alice_stats = db_session.get(UserStats, ids["alice_id"])
        post_stats = db_session.get(PostStats, ids["post_id"])
        assert alice_stats.post_count == 99
        assert db_session.get(UserStats, ids["bob_id"]) is None
        assert post_stats.comment_count == 10

    def test_apply_repairs_all_drift_and_subsequent_scan_is_clean(self, db_session):
        ids = _seed_corrupted_state(db_session)

        applied_report = reconcile_counters(db_session, apply=True)
        assert applied_report.applied is True
        assert applied_report.has_drift is True
        assert applied_report.users_repaired == 2
        assert applied_report.posts_repaired == 1

        alice_stats = db_session.get(UserStats, ids["alice_id"])
        bob_stats = db_session.get(UserStats, ids["bob_id"])
        post_stats = db_session.get(PostStats, ids["post_id"])

        assert (alice_stats.post_count, alice_stats.follower_count, alice_stats.following_count) == (1, 1, 0)
        assert (bob_stats.post_count, bob_stats.follower_count, bob_stats.following_count) == (0, 0, 1)
        assert (post_stats.like_count, post_stats.comment_count, post_stats.save_count) == (1, 1, 1)

        clean_report = reconcile_counters(db_session, apply=False)
        assert clean_report.has_drift is False


class TestReconcileCountersCLI:
    def test_cli_dry_run_and_apply(self, tmp_path):
        db_file = tmp_path / "reconcile_cli.db"
        db_url = f"sqlite:///{db_file.as_posix()}"

        cli_engine = create_engine(db_url)
        Base.metadata.create_all(cli_engine)
        Session = sessionmaker(bind=cli_engine, autoflush=False, autocommit=False)
        with Session() as db:
            ids = _seed_corrupted_state(db)
        cli_engine.dispose()

        script_path = Path(__file__).resolve().parents[1] / "scripts" / "reconcile-counters.py"
        env = dict(os.environ)
        env["DATABASE_URL"] = db_url

        # 1. Dry-run reports drift without changing counts.
        dry = subprocess.run(
            [sys.executable, str(script_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert dry.returncode == 0, dry.stderr
        assert "DRIFT" in dry.stdout
        assert "--apply" in dry.stdout

        check_engine = create_engine(db_url)
        CheckSession = sessionmaker(bind=check_engine)
        with CheckSession() as db:
            assert db.get(UserStats, ids["alice_id"]).post_count == 99

        # 2. --apply repairs drifted counts.
        applied = subprocess.run(
            [sys.executable, str(script_path), "--apply"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert applied.returncode == 0, applied.stderr
        assert "Applied repairs" in applied.stdout

        with CheckSession() as db:
            alice_stats = db.get(UserStats, ids["alice_id"])
            post_stats = db.get(PostStats, ids["post_id"])
            assert (alice_stats.post_count, alice_stats.follower_count) == (1, 1)
            assert (post_stats.like_count, post_stats.comment_count, post_stats.save_count) == (1, 1, 1)

        # 3. Subsequent dry-run reports no drift.
        clean = subprocess.run(
            [sys.executable, str(script_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert clean.returncode == 0, clean.stderr
        assert "No counter drift detected." in clean.stdout
        check_engine.dispose()
