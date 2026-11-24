"""
Public application-layer media delivery endpoint (Packet H).

Route:
  GET /api/v1/media/posts/{post_id}/{media_id}/{variant}

Security and lifecycle rules:
- Only ``display`` and ``thumbnail`` variants are accepted; everything else
  (including ``original`` or arbitrary paths) returns HTTP 404.
- Only ``published``, non-deleted posts with ``ready`` PostMedia rows are
  served.
- Resolves only the server-recorded ``display_key`` or ``thumbnail_key`` from
  the database; never accepts a client-supplied storage key.
- Streams bytes with ``image/webp`` and never redirects to MinIO or exposes
  bucket names, object keys, or storage error details.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.storage import read_object
from app.posts.models import Post, PostMedia

logger = logging.getLogger("pixelbase.media.delivery")

router = APIRouter(prefix="/api/v1/media", tags=["media"])

_ALLOWED_VARIANTS = frozenset({"display", "thumbnail"})
_STREAM_CHUNK_BYTES = 65_536


def _iter_storage_body(body) -> Iterator[bytes]:
    """Stream chunks from a storage response body and always close it."""
    try:
        while True:
            chunk = body.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        close_fn = getattr(body, "close", None)
        if callable(close_fn):
            close_fn()


@router.get("/posts/{post_id}/{media_id}/{variant}")
def get_post_media(
    post_id: int,
    media_id: int,
    variant: str,
    db: Session = Depends(get_db),
):
    if variant not in _ALLOWED_VARIANTS:
        raise HTTPException(status_code=404, detail="Media not found")

    post = db.get(Post, post_id)
    if post is None or post.deleted_at is not None or post.status != "published":
        raise HTTPException(status_code=404, detail="Media not found")

    media = db.get(PostMedia, media_id)
    if media is None or media.post_id != post_id or media.status != "ready":
        raise HTTPException(status_code=404, detail="Media not found")

    object_key = media.display_key if variant == "display" else media.thumbnail_key
    if not object_key:
        raise HTTPException(status_code=404, detail="Media not found")

    try:
        stored = read_object(object_key)
        body = stored["Body"]
    except (BotoCoreError, ClientError, KeyError, OSError) as exc:
        logger.warning(
            "Media read failed post_id=%d media_id=%d variant=%s error=%s",
            post_id,
            media_id,
            variant,
            type(exc).__name__,
        )
        raise HTTPException(status_code=404, detail="Media not found") from exc

    return StreamingResponse(_iter_storage_body(body), media_type="image/webp")
