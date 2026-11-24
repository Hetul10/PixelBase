"""
Cursor codec, canonical post visibility lookup, and post serialiser.

All functions in this module are **read-only** — they perform SELECTs only
and never commit, flush, or mutate any row.

Public API (imported by later packets)
---------------------------------------
  encode_cursor(created_at, id)  -> str
  decode_cursor(value)           -> tuple[datetime, int]
  InvalidCursor                  – exception type; routes convert it to HTTP 422

  get_visible_post_or_404(db, post_id, viewer_id, include_author_private)
      Returns a Post ORM instance or raises HTTPException(404).
      Visibility rules:
        - deleted posts  → 404 for everyone (including author)
        - published posts → visible to all
        - processing/failed posts → visible to their author only;
          other viewers receive 404 (not 403, per spec)

  serialize_post(db, post, viewer_id) -> PostRead
      Assembles the canonical PostRead from a Post ORM row.
      Fetches ready media, stats, and viewer booleans in batch queries —
      never one query per field.

  build_post_page(db, posts, viewer_id, limit) -> PostPage
      Serialises a list of Post rows into a PostPage, computing viewer state
      with batched queries for the whole page at once.

  get_post_page_query(author_id, cursor_dt, cursor_id, include_non_published)
      Returns a SQLAlchemy Select for a profile-post or saved-post page.

Cursor contract (frozen)
------------------------
  JSON payload: {"created_at": "<ISO-8601 with timezone>", "id": <int>}
  Encoded with URL-safe base64 (no padding).
  Ordering: created_at DESC, id DESC.
  Next-page predicate:
      (created_at < cursor.created_at)
      OR (created_at = cursor.created_at AND id < cursor.id)
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.posts.models import Post, PostMedia, PostStats
from app.posts.schemas import (
    PostAuthor,
    PostCounts,
    PostMediaRead,
    PostPage,
    PostRead,
    PostViewerState,
)
from app.social.models import Follow, Like, Save
from app.users.models import User


# ---------------------------------------------------------------------------
# Cursor helpers
# ---------------------------------------------------------------------------


class InvalidCursor(Exception):
    """
    Raised by decode_cursor() for any invalid cursor value.
    Routes must catch this and return HTTP 422 with detail "Invalid cursor".
    """


def encode_cursor(created_at: datetime, post_id: int) -> str:
    """
    Encode a cursor from a timezone-aware datetime and an integer ID.

    The result is URL-safe base64 (no padding) so it is safe to place in a
    query string without further encoding.
    """
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware")
    payload = json.dumps(
        {"created_at": created_at.isoformat(), "id": post_id},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode()


def decode_cursor(value: str) -> tuple[datetime, int]:
    """
    Decode a cursor string produced by encode_cursor().

    Raises InvalidCursor for any of:
      - bad base64
      - invalid JSON
      - missing "created_at" or "id" keys
      - non-ISO-8601 or timezone-naive created_at
      - non-integer id
    """
    # 1. Base64 decode — restore padding.
    try:
        padding = 4 - len(value) % 4
        padded = value + ("=" * (padding % 4))
        raw = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise InvalidCursor("bad base64") from exc

    # 2. JSON decode.
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvalidCursor("invalid JSON") from exc

    # 3. Required keys.
    if not isinstance(data, dict) or "created_at" not in data or "id" not in data:
        raise InvalidCursor("missing keys")

    # 4. Parse created_at as a timezone-aware datetime.
    try:
        dt = datetime.fromisoformat(data["created_at"])
    except (ValueError, TypeError) as exc:
        raise InvalidCursor("invalid created_at") from exc
    if dt.tzinfo is None:
        raise InvalidCursor("created_at must be timezone-aware")

    # 5. Parse id strictly as a positive integer (rejects bool, float, strings).
    raw_id = data["id"]
    if type(raw_id) is not int or raw_id <= 0:
        raise InvalidCursor("id must be a positive integer")
    cursor_id = raw_id

    return dt, cursor_id


# ---------------------------------------------------------------------------
# Post visibility lookup
# ---------------------------------------------------------------------------


def get_visible_post_or_404(
    db: Session,
    post_id: int,
    viewer_id: int | None,
    *,
    include_author_private: bool = True,
) -> Post:
    """
    Return a Post ORM row if visible to viewer_id, else raise HTTP 404.

    Visibility contract (frozen):
      - deleted posts        → 404 for everyone, including the author
      - published posts      → visible to all authenticated and unauthenticated viewers
      - processing/failed    → visible to their author only (viewer_id == post.author_id)
                               All other viewers get 404, not 403.
      - draft                → treated same as processing (author-only)

    Parameters
    ----------
    include_author_private :
        When True (default), the author may see their own processing/failed post.
        Set to False when a route must enforce published-only visibility even for
        the author (e.g. social-write endpoints that require a published target).
    """
    post: Post | None = db.get(Post, post_id)

    if post is None or post.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Post not found")

    if post.status == "published":
        return post

    # Non-published, non-deleted post.
    if include_author_private and viewer_id is not None and post.author_id == viewer_id:
        return post

    raise HTTPException(status_code=404, detail="Post not found")


# ---------------------------------------------------------------------------
# Media URL builder  (application-layer route, never a raw storage URL)
# ---------------------------------------------------------------------------

_MEDIA_BASE = "/api/v1/media/posts"


def _display_url(post_id: int, media_id: int) -> str:
    return f"{_MEDIA_BASE}/{post_id}/{media_id}/display"


def _thumbnail_url(post_id: int, media_id: int) -> str:
    return f"{_MEDIA_BASE}/{post_id}/{media_id}/thumbnail"


# ---------------------------------------------------------------------------
# Single-post serialiser
# ---------------------------------------------------------------------------


def serialize_post(db: Session, post: Post, viewer_id: int | None) -> PostRead:
    """
    Build a PostRead from a Post ORM row.

    Queries issued (all in this function, never per-field):
      1. SELECT user WHERE id = post.author_id
      2. SELECT post_media WHERE post_id = post.id AND status = 'ready' ORDER BY position
      3. SELECT post_stats WHERE post_id = post.id
      4. If viewer_id is set:
           SELECT 1 FROM likes WHERE user_id=? AND post_id=?
           SELECT 1 FROM saves WHERE user_id=? AND post_id=?
           SELECT 1 FROM follows WHERE follower_id=? AND following_id=?

    For list pages use build_post_page() which batches queries 4 across
    all posts in the page.
    """
    # 1. Author.
    author: User = db.get(User, post.author_id)  # type: ignore[assignment]
    author_schema = PostAuthor(
        id=author.id,
        username=author.username,
        avatar_url=author.avatar_url,
    )

    # 2. Ready media only — never expose original/display/thumbnail *keys*.
    media_rows = db.scalars(
        select(PostMedia)
        .where(PostMedia.post_id == post.id, PostMedia.status == "ready")
        .order_by(PostMedia.position)
    ).all()
    media_list = [
        PostMediaRead(
            position=m.position,
            display_url=_display_url(post.id, m.id),
            thumbnail_url=_thumbnail_url(post.id, m.id),
            width=m.width,
            height=m.height,
        )
        for m in media_rows
    ]

    # 3. Stats.
    stats: PostStats | None = db.get(PostStats, post.id)
    counts = PostCounts(
        likes=stats.like_count if stats else 0,
        comments=stats.comment_count if stats else 0,
        # save_count intentionally NOT included
    )

    # 4. Viewer state (single-post path: individual queries are acceptable).
    if viewer_id is not None:
        liked = db.scalar(
            select(Like).where(Like.user_id == viewer_id, Like.post_id == post.id)
        ) is not None
        saved = db.scalar(
            select(Save).where(Save.user_id == viewer_id, Save.post_id == post.id)
        ) is not None
        follows_author = db.scalar(
            select(Follow).where(
                Follow.follower_id == viewer_id,
                Follow.following_id == post.author_id,
            )
        ) is not None
    else:
        liked = False
        saved = False
        follows_author = False

    viewer = PostViewerState(liked=liked, saved=saved, follows_author=follows_author)

    return PostRead(
        id=post.id,
        kind=post.kind,
        status=post.status,
        caption=post.caption,
        location_name=post.location_name,
        author=author_schema,
        media=media_list,
        counts=counts,
        viewer=viewer,
        created_at=post.created_at,
    )


# ---------------------------------------------------------------------------
# Batch viewer-state helper  (used by build_post_page)
# ---------------------------------------------------------------------------


def _batch_viewer_state(
    db: Session,
    post_ids: list[int],
    author_ids: list[int],
    viewer_id: int,
) -> tuple[set[int], set[int], set[int]]:
    """
    Return three sets for a viewer across a page of posts:
      liked_ids   – post_ids the viewer has liked
      saved_ids   – post_ids the viewer has saved
      followed_author_ids – author_ids the viewer follows

    Three queries total for the whole page, regardless of page size.
    """
    liked_ids: set[int] = set()
    saved_ids: set[int] = set()
    followed_author_ids: set[int] = set()

    if not post_ids:
        return liked_ids, saved_ids, followed_author_ids

    # Liked posts on this page.
    liked_rows = db.execute(
        select(Like.post_id).where(
            Like.user_id == viewer_id,
            Like.post_id.in_(post_ids),
        )
    ).scalars().all()
    liked_ids = set(liked_rows)

    # Saved posts on this page.
    saved_rows = db.execute(
        select(Save.post_id).where(
            Save.user_id == viewer_id,
            Save.post_id.in_(post_ids),
        )
    ).scalars().all()
    saved_ids = set(saved_rows)

    # Followed authors on this page.
    unique_author_ids = list(set(author_ids))
    if unique_author_ids:
        followed_rows = db.execute(
            select(Follow.following_id).where(
                Follow.follower_id == viewer_id,
                Follow.following_id.in_(unique_author_ids),
            )
        ).scalars().all()
        followed_author_ids = set(followed_rows)

    return liked_ids, saved_ids, followed_author_ids


# ---------------------------------------------------------------------------
# Page builder  (N+1 safe)
# ---------------------------------------------------------------------------


def build_post_page(
    db: Session,
    posts: list[Post],
    viewer_id: int | None,
    limit: int,
) -> PostPage:
    """
    Serialise a list of Post ORM rows into a PostPage.

    Batches all viewer-state queries across the page (3 queries for the full
    page regardless of its size).  Author and stats lookups are also batched.

    The *limit* parameter is used to determine whether a next_cursor exists:
    if len(posts) > limit, there is a next page and the last item is excluded
    from the response.  Callers must fetch limit+1 rows.
    """
    if not posts:
        return PostPage(items=[], next_cursor=None)

    has_next = len(posts) > limit
    page_posts = posts[:limit] if has_next else posts

    post_ids = [p.id for p in page_posts]
    author_ids = [p.author_id for p in page_posts]

    # Batch author lookup.
    author_rows = db.scalars(
        select(User).where(User.id.in_(list(set(author_ids))))
    ).all()
    authors: dict[int, User] = {u.id: u for u in author_rows}

    # Batch ready media lookup.
    media_rows = db.scalars(
        select(PostMedia)
        .where(PostMedia.post_id.in_(post_ids), PostMedia.status == "ready")
        .order_by(PostMedia.post_id, PostMedia.position)
    ).all()
    media_by_post: dict[int, list[PostMedia]] = {}
    for m in media_rows:
        media_by_post.setdefault(m.post_id, []).append(m)

    # Batch stats lookup.
    stats_rows = db.scalars(
        select(PostStats).where(PostStats.post_id.in_(post_ids))
    ).all()
    stats_by_post: dict[int, PostStats] = {s.post_id: s for s in stats_rows}

    # Batch viewer-state lookup.
    if viewer_id is not None:
        liked_ids, saved_ids, followed_author_ids = _batch_viewer_state(
            db, post_ids, author_ids, viewer_id
        )
    else:
        liked_ids, saved_ids, followed_author_ids = set(), set(), set()

    # Assemble PostRead objects.
    items: list[PostRead] = []
    for post in page_posts:
        author = authors.get(post.author_id)
        author_schema = PostAuthor(
            id=author.id if author else post.author_id,
            username=author.username if author else "",
            avatar_url=author.avatar_url if author else None,
        )

        post_media = media_by_post.get(post.id, [])
        media_list = [
            PostMediaRead(
                position=m.position,
                display_url=_display_url(post.id, m.id),
                thumbnail_url=_thumbnail_url(post.id, m.id),
                width=m.width,
                height=m.height,
            )
            for m in post_media
        ]

        stats = stats_by_post.get(post.id)
        counts = PostCounts(
            likes=stats.like_count if stats else 0,
            comments=stats.comment_count if stats else 0,
        )

        viewer = PostViewerState(
            liked=post.id in liked_ids,
            saved=post.id in saved_ids,
            follows_author=post.author_id in followed_author_ids,
        )

        items.append(
            PostRead(
                id=post.id,
                kind=post.kind,
                status=post.status,
                caption=post.caption,
                location_name=post.location_name,
                author=author_schema,
                media=media_list,
                counts=counts,
                viewer=viewer,
                created_at=post.created_at,
            )
        )

    # Next-page cursor from the last item included.
    next_cursor: str | None = None
    if has_next and items:
        last = items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return PostPage(items=items, next_cursor=next_cursor)


# ---------------------------------------------------------------------------
# Profile / saved-post page query builder
# ---------------------------------------------------------------------------


def get_post_page_query(
    *,
    author_id: int | None = None,
    viewer_id: int | None = None,
    cursor_dt: datetime | None = None,
    cursor_id: int | None = None,
    include_non_published: bool = False,
    post_ids_in: list[int] | None = None,
):
    """
    Return a SQLAlchemy Select for a profile-post or saved-post page.

    Parameters
    ----------
    author_id :
        Filter to posts by this author (profile page).
    viewer_id :
        ID of the authenticated viewer (or None for anonymous).  Required to
        match *author_id* when *include_non_published* is True.
    cursor_dt, cursor_id :
        Cursor pagination bounds.  Must be supplied together; supplying only
        one raises ValueError.
    include_non_published :
        When True AND ``viewer_id is not None and viewer_id == author_id``,
        include processing/failed posts (author viewing own profile).
        Otherwise strictly enforces published-only visibility (fail-closed).
    post_ids_in :
        If provided, restrict results to these post IDs (used for saved-post
        queries where the join to saves has already been done by the caller).

    Returns a Select ordered by (created_at DESC, id DESC).
    """
    if (cursor_dt is None) != (cursor_id is None):
        raise ValueError("cursor_dt and cursor_id must be provided together")

    stmt = select(Post).where(Post.deleted_at.is_(None))

    # Fail-closed: non-published posts are ONLY visible to their own author.
    can_view_private = (
        include_non_published
        and author_id is not None
        and viewer_id is not None
        and viewer_id == author_id
    )
    if not can_view_private:
        stmt = stmt.where(Post.status == "published")
    else:
        # Author can see their own processing/failed posts; never deleted.
        stmt = stmt.where(Post.status.in_(["published", "processing", "failed"]))

    if author_id is not None:
        stmt = stmt.where(Post.author_id == author_id)

    if post_ids_in is not None:
        stmt = stmt.where(Post.id.in_(post_ids_in))

    if cursor_dt is not None and cursor_id is not None:
        stmt = stmt.where(
            or_(
                Post.created_at < cursor_dt,
                and_(Post.created_at == cursor_dt, Post.id < cursor_id),
            )
        )

    stmt = stmt.order_by(Post.created_at.desc(), Post.id.desc())
    return stmt
