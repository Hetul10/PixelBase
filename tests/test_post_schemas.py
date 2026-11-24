"""
Acceptance tests for Packet B: Shared API schemas, cursors, and post read assembly.

Coverage:
  1. Cursor round-trips with a timezone-aware timestamp and an integer ID.
  2. Malformed cursors (bad base64, bad JSON, missing keys, naive timestamp,
     non-integer id) all raise InvalidCursor.
  3. serialize_post() never emits original_key, thumbnail_key, display_key,
     save_count, or idempotency data.
  4. A viewer sees their own liked/saved/follows_author flags; a different
     viewer sees their own independent flags.
  5. Non-author cannot load a processing/failed/deleted post via
     get_visible_post_or_404().
  6. Author CAN load their own processing/failed post.
  7. Deleted posts are 404 for everyone, including the author.
  8. build_post_page() returns a correct next_cursor at the page boundary and
     never duplicates or omits the boundary row when two posts share created_at.
  9. PostRead schema never exposes save_count or storage keys.
 10. PostCounts only contains likes and comments (not saves).
 11. get_post_page_query() respects the cursor predicate.
 12. schema validation: CommentCreate rejects empty / too-long bodies.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base

# Import all models so Base.metadata is complete.
from app.users import models as _user_models  # noqa: F401
from app.posts import models as _post_models  # noqa: F401
from app.social import models as _social_models  # noqa: F401
from app.activity import models as _activity_models  # noqa: F401

from app.posts.models import Post, PostMedia, PostStats
from app.social.models import Follow, Like, Save
from app.users.models import User

from app.posts.query import (
    InvalidCursor,
    build_post_page,
    decode_cursor,
    encode_cursor,
    get_post_page_query,
    get_visible_post_or_404,
    serialize_post,
)
from app.posts.schemas import (
    CommentCreate,
    LikeState,
    PostAuthor,
    PostCounts,
    PostMediaRead,
    PostPage,
    PostRead,
    PostViewerState,
    RelationshipState,
    SaveState,
)


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine():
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
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    yield session
    session.rollback()
    session.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _make_user(db, username: str, email: str | None = None) -> User:
    u = User(
        email=email or f"{username}@example.com",
        username=username,
        hashed_password="hashed",
        avatar_url=f"/api/v1/profile/avatar/{username}.jpg",
    )
    db.add(u)
    db.flush()
    return u


def _make_post(
    db,
    author: User,
    status: str = "published",
    created_at: datetime | None = None,
) -> Post:
    p = Post(
        author_id=author.id,
        kind="photo",
        status=status,
        caption="Test caption",
        created_at=created_at or _now(),
    )
    db.add(p)
    db.flush()
    return p


def _make_media(db, post: Post, status: str = "ready") -> PostMedia:
    m = PostMedia(
        post_id=post.id,
        position=0,
        media_type="image",
        status=status,
        display_key=f"posts/{post.id}/1/display.webp",
        thumbnail_key=f"posts/{post.id}/1/thumb.webp",
        width=1080,
        height=1350,
    )
    db.add(m)
    db.flush()
    return m


def _make_stats(db, post: Post, likes: int = 0, comments: int = 0, saves: int = 0) -> PostStats:
    s = PostStats(post_id=post.id, like_count=likes, comment_count=comments, save_count=saves)
    db.add(s)
    db.flush()
    return s


# ---------------------------------------------------------------------------
# 1 & 2. Cursor encode / decode
# ---------------------------------------------------------------------------


class TestCursorCodec:
    def test_round_trip_utc(self):
        dt = datetime(2026, 11, 24, 10, 30, 0, tzinfo=timezone.utc)
        encoded = encode_cursor(dt, 42)
        decoded_dt, decoded_id = decode_cursor(encoded)
        assert decoded_id == 42
        # The decoded datetime must be timezone-aware and represent the same instant.
        assert decoded_dt.tzinfo is not None
        assert decoded_dt.utctimetuple() == dt.utctimetuple()

    def test_round_trip_with_offset(self):
        from datetime import timedelta
        tz_plus5 = timezone(timedelta(hours=5, minutes=30))
        dt = datetime(2026, 11, 24, 15, 30, 0, tzinfo=tz_plus5)
        encoded = encode_cursor(dt, 7)
        decoded_dt, decoded_id = decode_cursor(encoded)
        assert decoded_id == 7
        assert decoded_dt.tzinfo is not None

    def test_encode_requires_aware_datetime(self):
        naive = datetime(2026, 1, 1)
        with pytest.raises(ValueError):
            encode_cursor(naive, 1)

    def test_bad_base64_raises_invalid_cursor(self):
        with pytest.raises(InvalidCursor):
            decode_cursor("!!!not_base64!!!")

    def test_bad_json_raises_invalid_cursor(self):
        import base64
        bad = base64.urlsafe_b64encode(b"not json at all").rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(bad)

    def test_missing_created_at_key(self):
        import base64, json
        payload = json.dumps({"id": 1}).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    def test_missing_id_key(self):
        import base64, json
        payload = json.dumps({"created_at": "2026-01-01T00:00:00+00:00"}).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    def test_naive_created_at_raises_invalid_cursor(self):
        import base64, json
        payload = json.dumps({"created_at": "2026-01-01T00:00:00", "id": 1}).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    def test_non_integer_id_raises_invalid_cursor(self):
        import base64, json
        payload = json.dumps({"created_at": "2026-01-01T00:00:00+00:00", "id": "abc"}).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    @pytest.mark.parametrize("bad_id", [True, False, 1.5, 0, -1, "1"])
    def test_rejects_bool_float_non_positive_or_string_id(self, bad_id):
        import base64, json
        payload = json.dumps({"created_at": "2026-01-01T00:00:00+00:00", "id": bad_id}).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    def test_non_dict_json_raises_invalid_cursor(self):
        import base64, json
        payload = json.dumps([1, 2, 3]).encode()
        encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            decode_cursor(encoded)

    def test_empty_string_raises_invalid_cursor(self):
        with pytest.raises(InvalidCursor):
            decode_cursor("")

    def test_cursor_is_url_safe(self):
        """Encoded cursor must not contain +, /, or = (URL-unsafe chars)."""
        dt = datetime(2026, 11, 24, 10, 30, 0, tzinfo=timezone.utc)
        encoded = encode_cursor(dt, 99999)
        assert "+" not in encoded
        assert "/" not in encoded
        assert "=" not in encoded


# ---------------------------------------------------------------------------
# 3. serialize_post never leaks storage keys or save_count
# ---------------------------------------------------------------------------


class TestSerializePostNeverLeaksSecrets:
    def test_no_storage_keys_in_response(self, db):
        author = _make_user(db, "leaktest_author")
        post = _make_post(db, author)
        _make_media(db, post, status="ready")
        _make_stats(db, post, saves=99)  # save_count must NOT appear in output

        result = serialize_post(db, post, viewer_id=None)
        result_json = result.model_dump_json()

        for forbidden in ("original_key", "display_key", "thumbnail_key", "save_count"):
            assert forbidden not in result_json, f"'{forbidden}' must not appear in PostRead JSON"

    def test_media_urls_are_application_routes_not_storage(self, db):
        author = _make_user(db, "url_test_author")
        post = _make_post(db, author)
        media = _make_media(db, post, status="ready")
        _make_stats(db, post)

        result = serialize_post(db, post, viewer_id=None)
        assert result.media, "Expected at least one ready media item"
        for m in result.media:
            assert m.display_url.startswith("/api/v1/media/posts/")
            assert m.thumbnail_url.startswith("/api/v1/media/posts/")
            # Must not contain raw storage bucket keys
            assert "display.webp" not in m.display_url or m.display_url.startswith("/api/v1")
            assert "thumb.webp" not in m.thumbnail_url or m.thumbnail_url.startswith("/api/v1")

    def test_counts_has_no_save_count_field(self, db):
        author = _make_user(db, "counts_test_author")
        post = _make_post(db, author)
        _make_stats(db, post, saves=50)

        result = serialize_post(db, post, viewer_id=None)
        counts_dict = result.counts.model_dump()
        assert "save_count" not in counts_dict
        assert "saves" not in counts_dict
        assert "likes" in counts_dict
        assert "comments" in counts_dict

    def test_non_ready_media_excluded(self, db):
        """Only 'ready' media items appear; uploaded/processing/failed must not."""
        author = _make_user(db, "media_status_author")
        post = _make_post(db, author)
        # Add a not-ready media row alongside a ready one.
        db.add(PostMedia(post_id=post.id, position=0, media_type="image", status="uploaded"))
        ready_media = PostMedia(post_id=post.id, position=1, media_type="image", status="ready",
                                 width=800, height=600)
        db.add(ready_media)
        db.flush()
        _make_stats(db, post)

        result = serialize_post(db, post, viewer_id=None)
        assert len(result.media) == 1
        assert result.media[0].position == 1

    def test_no_idempotency_data_in_response(self, db):
        author = _make_user(db, "idem_test_author")
        post = _make_post(db, author)
        _make_stats(db, post)

        result = serialize_post(db, post, viewer_id=None)
        result_json = result.model_dump_json()
        for forbidden in ("idempotency_key", "request_hash", "response_json", "expires_at"):
            assert forbidden not in result_json


# ---------------------------------------------------------------------------
# 4. Viewer flags are per-viewer, not shared
# ---------------------------------------------------------------------------


class TestViewerFlags:
    def _setup(self, db):
        author = _make_user(db, "vf_author")
        viewer_a = _make_user(db, "vf_viewer_a")
        viewer_b = _make_user(db, "vf_viewer_b")
        post = _make_post(db, author)
        _make_stats(db, post, likes=2, saves=1)
        _make_media(db, post)

        # viewer_a: likes the post and follows the author
        db.add(Like(user_id=viewer_a.id, post_id=post.id, created_at=_now()))
        db.add(Follow(follower_id=viewer_a.id, following_id=author.id, created_at=_now()))
        # viewer_b: saves the post, does NOT like or follow
        db.add(Save(user_id=viewer_b.id, post_id=post.id, created_at=_now()))
        db.flush()
        return author, viewer_a, viewer_b, post

    def test_viewer_a_sees_own_flags(self, db):
        author, viewer_a, viewer_b, post = self._setup(db)
        result = serialize_post(db, post, viewer_id=viewer_a.id)
        assert result.viewer.liked is True
        assert result.viewer.saved is False
        assert result.viewer.follows_author is True

    def test_viewer_b_sees_own_flags(self, db):
        author, viewer_a, viewer_b, post = self._setup(db)
        result = serialize_post(db, post, viewer_id=viewer_b.id)
        assert result.viewer.liked is False
        assert result.viewer.saved is True
        assert result.viewer.follows_author is False

    def test_anonymous_viewer_has_all_false_flags(self, db):
        author, viewer_a, viewer_b, post = self._setup(db)
        result = serialize_post(db, post, viewer_id=None)
        assert result.viewer.liked is False
        assert result.viewer.saved is False
        assert result.viewer.follows_author is False


# ---------------------------------------------------------------------------
# 5, 6, 7. get_visible_post_or_404 visibility rules
# ---------------------------------------------------------------------------


class TestPostVisibility:
    def test_published_post_visible_to_non_author(self, db):
        author = _make_user(db, "vis_author_1")
        viewer = _make_user(db, "vis_viewer_1")
        post = _make_post(db, author, status="published")
        # Must not raise.
        result = get_visible_post_or_404(db, post.id, viewer_id=viewer.id)
        assert result.id == post.id

    def test_published_post_visible_to_anonymous(self, db):
        author = _make_user(db, "vis_author_2")
        post = _make_post(db, author, status="published")
        result = get_visible_post_or_404(db, post.id, viewer_id=None)
        assert result.id == post.id

    def test_processing_post_visible_to_author(self, db):
        author = _make_user(db, "vis_author_3")
        post = _make_post(db, author, status="processing")
        result = get_visible_post_or_404(db, post.id, viewer_id=author.id)
        assert result.id == post.id

    def test_processing_post_404_for_non_author(self, db):
        author = _make_user(db, "vis_author_4")
        viewer = _make_user(db, "vis_viewer_4")
        post = _make_post(db, author, status="processing")
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(db, post.id, viewer_id=viewer.id)
        assert exc_info.value.status_code == 404

    def test_failed_post_visible_to_author(self, db):
        author = _make_user(db, "vis_author_5")
        post = _make_post(db, author, status="failed")
        result = get_visible_post_or_404(db, post.id, viewer_id=author.id)
        assert result.id == post.id

    def test_failed_post_404_for_non_author(self, db):
        author = _make_user(db, "vis_author_6")
        viewer = _make_user(db, "vis_viewer_6")
        post = _make_post(db, author, status="failed")
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(db, post.id, viewer_id=viewer.id)
        assert exc_info.value.status_code == 404

    def test_deleted_post_404_for_author(self, db):
        """Author cannot see their own deleted post."""
        author = _make_user(db, "vis_author_7")
        post = _make_post(db, author, status="deleted")
        post.deleted_at = _now()
        db.flush()
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(db, post.id, viewer_id=author.id)
        assert exc_info.value.status_code == 404

    def test_deleted_post_404_for_non_author(self, db):
        author = _make_user(db, "vis_author_8")
        viewer = _make_user(db, "vis_viewer_8")
        post = _make_post(db, author, status="deleted")
        post.deleted_at = _now()
        db.flush()
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(db, post.id, viewer_id=viewer.id)
        assert exc_info.value.status_code == 404

    def test_nonexistent_post_404(self, db):
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(db, post_id=999999, viewer_id=None)
        assert exc_info.value.status_code == 404

    def test_processing_post_404_with_include_author_private_false(self, db):
        """include_author_private=False forces 404 even for the author (used by social write routes)."""
        author = _make_user(db, "vis_author_9")
        post = _make_post(db, author, status="processing")
        with pytest.raises(HTTPException) as exc_info:
            get_visible_post_or_404(
                db, post.id, viewer_id=author.id, include_author_private=False
            )
        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# 8. build_post_page — cursor pagination and boundary correctness
# ---------------------------------------------------------------------------


class TestBuildPostPage:
    def test_empty_list_returns_empty_page(self, db):
        result = build_post_page(db, posts=[], viewer_id=None, limit=10)
        assert result.items == []
        assert result.next_cursor is None

    def test_page_with_fewer_posts_than_limit_has_no_cursor(self, db):
        author = _make_user(db, "page_author_1")
        posts = [_make_post(db, author) for _ in range(3)]
        for p in posts:
            _make_stats(db, p)

        result = build_post_page(db, posts=posts, viewer_id=None, limit=10)
        assert len(result.items) == 3
        assert result.next_cursor is None

    def test_page_at_limit_has_next_cursor(self, db):
        author = _make_user(db, "page_author_2")
        # Fetch limit+1 posts to signal "has more".
        posts = [_make_post(db, author) for _ in range(6)]
        for p in posts:
            _make_stats(db, p)

        result = build_post_page(db, posts=posts, viewer_id=None, limit=5)
        assert len(result.items) == 5
        assert result.next_cursor is not None
        # Next cursor must decode successfully.
        dt, cursor_id = decode_cursor(result.next_cursor)
        assert cursor_id == result.items[-1].id

    def test_no_duplicate_at_boundary_with_same_created_at(self, db):
        """
        When two posts share the same created_at, the cursor must exclude
        the already-seen ID without duplicating or omitting either post.
        """
        author = _make_user(db, "page_author_3")
        shared_dt = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

        # Create two posts with the same created_at.
        p1 = _make_post(db, author, created_at=shared_dt)
        p2 = _make_post(db, author, created_at=shared_dt)
        for p in [p1, p2]:
            _make_stats(db, p)
        db.flush()

        # Simulate: page 1 fetches p2 (higher id comes first in DESC order),
        # page 2 should fetch p1 without duplication.
        # Order: p2 (higher id, same dt), p1 (lower id).
        ordered = sorted([p1, p2], key=lambda p: (p.created_at, p.id), reverse=True)

        # Page 1: limit=1, fetch 2 posts → has_next=True, shows ordered[0].
        page1 = build_post_page(db, posts=ordered, viewer_id=None, limit=1)
        assert len(page1.items) == 1
        assert page1.next_cursor is not None
        cursor_dt, cursor_id = decode_cursor(page1.next_cursor)
        assert cursor_id == page1.items[0].id

        # The boundary cursor must exclude the returned post but include the other.
        stmt = get_post_page_query(
            author_id=author.id,
            viewer_id=author.id,
            cursor_dt=cursor_dt,
            cursor_id=cursor_id,
            include_non_published=True,
        )
        from sqlalchemy import create_engine as _ce
        # Use the existing db session.
        from sqlalchemy.orm import Session as _Sess
        next_posts = db.scalars(stmt).all()
        assert any(p.id == ordered[1].id for p in next_posts), (
            "The second post must appear in the next page query"
        )
        assert not any(p.id == ordered[0].id for p in next_posts), (
            "The first post must NOT re-appear after cursor"
        )

    def test_viewer_flags_batched_in_page(self, db):
        """Viewer flags work correctly across a page of mixed liked/saved posts."""
        author = _make_user(db, "batch_author")
        viewer = _make_user(db, "batch_viewer")
        p1 = _make_post(db, author)
        p2 = _make_post(db, author)
        _make_stats(db, p1)
        _make_stats(db, p2)

        # viewer likes p1, saves p2.
        db.add(Like(user_id=viewer.id, post_id=p1.id, created_at=_now()))
        db.add(Save(user_id=viewer.id, post_id=p2.id, created_at=_now()))
        db.add(Follow(follower_id=viewer.id, following_id=author.id, created_at=_now()))
        db.flush()

        result = build_post_page(db, posts=[p1, p2], viewer_id=viewer.id, limit=10)
        by_id = {item.id: item for item in result.items}

        assert by_id[p1.id].viewer.liked is True
        assert by_id[p1.id].viewer.saved is False
        assert by_id[p1.id].viewer.follows_author is True

        assert by_id[p2.id].viewer.liked is False
        assert by_id[p2.id].viewer.saved is True
        assert by_id[p2.id].viewer.follows_author is True


# ---------------------------------------------------------------------------
# 9 & 10. Schema field completeness / exclusions
# ---------------------------------------------------------------------------


class TestSchemaFields:
    def test_post_read_has_expected_fields(self):
        fields = PostRead.model_fields
        for required in ("id", "kind", "status", "caption", "location_name",
                         "author", "media", "counts", "viewer", "created_at"):
            assert required in fields

    def test_post_counts_has_no_save_count_field(self):
        counts = PostCounts(likes=5, comments=3)
        d = counts.model_dump()
        assert "save_count" not in d
        assert "saves" not in d

    def test_post_read_model_does_not_have_save_count(self):
        fields = PostRead.model_fields
        assert "save_count" not in fields

    def test_save_state_has_no_save_count(self):
        s = SaveState(saved=True)
        d = s.model_dump()
        assert "save_count" not in d

    def test_like_state_has_like_count(self):
        ls = LikeState(liked=True, like_count=42)
        assert ls.like_count == 42

    def test_relationship_state_has_follower_count(self):
        rs = RelationshipState(following=True, follower_count=100)
        assert rs.follower_count == 100


# ---------------------------------------------------------------------------
# 11. get_post_page_query cursor predicate
# ---------------------------------------------------------------------------


class TestGetPostPageQuery:
    def test_no_cursor_returns_all_published(self, db):
        author = _make_user(db, "qry_author_1")
        p1 = _make_post(db, author, status="published")
        p2 = _make_post(db, author, status="processing")  # excluded
        stmt = get_post_page_query(author_id=author.id)
        results = db.scalars(stmt).all()
        ids = [p.id for p in results]
        assert p1.id in ids
        assert p2.id not in ids

    def test_include_non_published_includes_processing_for_author(self, db):
        author = _make_user(db, "qry_author_2")
        p1 = _make_post(db, author, status="published")
        p2 = _make_post(db, author, status="processing")
        stmt = get_post_page_query(
            author_id=author.id,
            viewer_id=author.id,
            include_non_published=True,
        )
        results = db.scalars(stmt).all()
        ids = [p.id for p in results]
        assert p1.id in ids
        assert p2.id in ids

    def test_include_non_published_ignored_for_non_author_or_anonymous(self, db):
        """Even if a caller passes include_non_published=True, non-authors only see published."""
        author = _make_user(db, "qry_author_2b")
        other = _make_user(db, "qry_viewer_2b")
        p1 = _make_post(db, author, status="published")
        p2 = _make_post(db, author, status="processing")

        for vid in (None, other.id):
            stmt = get_post_page_query(
                author_id=author.id,
                viewer_id=vid,
                include_non_published=True,
            )
            ids = [p.id for p in db.scalars(stmt).all()]
            assert p1.id in ids
            assert p2.id not in ids

    def test_deleted_always_excluded(self, db):
        author = _make_user(db, "qry_author_3")
        p1 = _make_post(db, author, status="deleted")
        p1.deleted_at = _now()
        db.flush()
        stmt = get_post_page_query(
            author_id=author.id,
            viewer_id=author.id,
            include_non_published=True,
        )
        results = db.scalars(stmt).all()
        assert not any(p.id == p1.id for p in results)

    def test_partial_cursor_raises_value_error(self):
        with pytest.raises(ValueError):
            get_post_page_query(cursor_dt=datetime(2026, 1, 1, tzinfo=timezone.utc))
        with pytest.raises(ValueError):
            get_post_page_query(cursor_id=10)

    def test_cursor_excludes_already_seen_posts(self, db):
        author = _make_user(db, "qry_author_4")
        # Create posts at distinct times.
        t1 = datetime(2026, 1, 3, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 2, tzinfo=timezone.utc)
        t3 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        p1 = _make_post(db, author, created_at=t1)
        p2 = _make_post(db, author, created_at=t2)
        p3 = _make_post(db, author, created_at=t3)

        # Cursor set at p2 means next page should return only p3.
        stmt = get_post_page_query(
            author_id=author.id,
            viewer_id=author.id,
            cursor_dt=t2,
            cursor_id=p2.id,
            include_non_published=True,
        )
        results = db.scalars(stmt).all()
        ids = [p.id for p in results]
        assert p3.id in ids
        assert p2.id not in ids
        assert p1.id not in ids

    def test_ordering_is_created_at_desc_id_desc(self, db):
        author = _make_user(db, "qry_author_5")
        t = datetime(2026, 1, 1, tzinfo=timezone.utc)
        p1 = _make_post(db, author, created_at=t)
        p2 = _make_post(db, author, created_at=t)
        # p2.id > p1.id; DESC order means p2 first.
        stmt = get_post_page_query(
            author_id=author.id,
            viewer_id=author.id,
            include_non_published=True,
        )
        results = db.scalars(stmt).all()
        ids = [p.id for p in results]
        p1_idx = ids.index(p1.id)
        p2_idx = ids.index(p2.id)
        assert p2_idx < p1_idx, "Higher ID should come first when created_at is equal"


# ---------------------------------------------------------------------------
# 12. CommentCreate validation
# ---------------------------------------------------------------------------


class TestCommentCreateValidation:
    def test_accepts_one_character(self):
        c = CommentCreate(body="x")
        assert c.body == "x"

    def test_accepts_max_length(self):
        c = CommentCreate(body="a" * 1000)
        assert len(c.body) == 1000

    def test_rejects_empty_string(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            CommentCreate(body="")

    def test_rejects_over_max_length(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            CommentCreate(body="a" * 1001)
