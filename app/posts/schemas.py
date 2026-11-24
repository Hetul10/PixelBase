"""
Pydantic schemas for the Phase 1 posts API.

Frozen by Packet B.  Later packets (D, E, F, G) import these; do not rename
any public field without coordinating across all packets.

Hierarchy
---------
  PostAuthor          – author sub-object (id, username, avatar_url)
  PostMediaRead       – one ready media item (position, display_url, thumbnail_url, width, height)
  PostCounts          – public counter sub-object (likes, comments)   — save_count EXCLUDED
  PostViewerState     – viewer-specific booleans (liked, saved, follows_author)
  PostRead            – canonical full post response
  PostPage            – cursor-paginated list of PostRead items

  CommentCreate       – request body for POST /posts/{id}/comments
  CommentRead         – response for one comment

  RelationshipState   – follow response  { following, follower_count }
  LikeState           – like response    { liked, like_count }
  SaveState           – save response    { saved }             — never includes save_count

  PostCreateRequest   – NOT a form model (the router handles multipart);
                        this captures the validated text fields only.

Do not include: original_key, display_key, thumbnail_key, save_count,
PostCreateIdempotencyKey data, or raw MinIO/S3 URLs.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Author sub-object
# ---------------------------------------------------------------------------


class PostAuthor(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    avatar_url: str | None


# ---------------------------------------------------------------------------
# Media sub-object (only ready, generated variants)
# ---------------------------------------------------------------------------


class PostMediaRead(BaseModel):
    """
    One ready image item in the post response.

    display_url and thumbnail_url are application-layer routes
    (e.g. /api/v1/media/posts/{post_id}/{media_id}/display).
    Raw storage keys are NEVER included here.
    """

    model_config = ConfigDict(from_attributes=True)

    position: int
    display_url: str
    thumbnail_url: str
    width: int | None = None
    height: int | None = None


# ---------------------------------------------------------------------------
# Counter sub-object  (save_count is intentionally absent)
# ---------------------------------------------------------------------------


class PostCounts(BaseModel):
    likes: int
    comments: int


# ---------------------------------------------------------------------------
# Viewer-state sub-object
# ---------------------------------------------------------------------------


class PostViewerState(BaseModel):
    liked: bool
    saved: bool
    follows_author: bool


# ---------------------------------------------------------------------------
# Full post read response  (the frozen public shape)
# ---------------------------------------------------------------------------


class PostRead(BaseModel):
    """
    Canonical post read response.  Matches the shape in the design document.

    Fields that MUST NOT appear: original_key, display_key, thumbnail_key,
    save_count, idempotency data, raw storage URLs, email.
    """

    id: int
    kind: str
    status: str
    caption: str | None
    location_name: str | None
    author: PostAuthor
    media: list[PostMediaRead]
    counts: PostCounts
    viewer: PostViewerState
    created_at: datetime


# ---------------------------------------------------------------------------
# Cursor-paginated list response
# ---------------------------------------------------------------------------


class PostPage(BaseModel):
    items: list[PostRead]
    next_cursor: str | None


# ---------------------------------------------------------------------------
# Comment schemas
# ---------------------------------------------------------------------------


class CommentCreate(BaseModel):
    """Request body for POST /posts/{id}/comments."""

    body: str = Field(min_length=1, max_length=1000)


class CommentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    post_id: int
    author: PostAuthor
    body: str
    created_at: datetime


class CommentPage(BaseModel):
    items: list[CommentRead]
    next_cursor: str | None


# ---------------------------------------------------------------------------
# Social relationship state responses
# ---------------------------------------------------------------------------


class RelationshipState(BaseModel):
    """Response for follow / unfollow.  Returned on PUT; DELETE returns 204."""

    following: bool
    follower_count: int


class LikeState(BaseModel):
    """Response for PUT/DELETE /posts/{id}/like."""

    liked: bool
    like_count: int


class SaveState(BaseModel):
    """Response for PUT/DELETE /posts/{id}/save.  save_count is NEVER included."""

    saved: bool


# ---------------------------------------------------------------------------
# User summary  (for follower/following list items)
# ---------------------------------------------------------------------------


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    avatar_url: str | None
    following: bool = False  # viewer-specific; populated by query helpers


class UserSummaryPage(BaseModel):
    items: list[UserSummary]
    next_cursor: str | None


# ---------------------------------------------------------------------------
# Post create text fields  (router receives multipart; this validates text)
# ---------------------------------------------------------------------------


class PostCreateMeta(BaseModel):
    """
    Validated text fields extracted from a multipart post-creation request.
    The router normalises both fields before constructing this object.
    """

    caption: str | None = Field(default=None, max_length=2200)
    location_name: str | None = Field(default=None, max_length=100)
