"""
Storage primitives for PixelBase.

Existing helpers (upload_object, delete_object, copy_object, read_object,
seed_default_avatars) are unchanged.

Packet C additions
------------------
Key-generation helpers (four canonical forms only):
  make_upload_key(upload_uuid)                       -> uploads/{uuid}/source
  make_original_key(post_id, media_id, extension)   -> posts/{id}/{id}/original.{ext}
  make_display_key(post_id, media_id)                -> posts/{id}/{id}/display.webp
  make_thumbnail_key(post_id, media_id)              -> posts/{id}/{id}/thumb.webp

Storage helpers for post media:
  upload_post_source(upload_uuid, data)       -> key
  get_post_object_bytes(key)                  -> bytes
  put_post_derived(key, data)                 -> None
  delete_post_object(key)                     -> None   (best-effort)
  generate_upload_uuid()                      -> str

Rules:
  - Keys are always server-generated; never accept a client-supplied filename
    or path component.
  - "defaults/" prefix is still protected from deletion by the base helper.
  - Functions do not log bucket names, credentials, or key contents.
"""

from __future__ import annotations

import io
import logging
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings

logger = logging.getLogger("pixelbase.storage")

_seed_attempted = False


# ---------------------------------------------------------------------------
# Internal client factory  (unchanged from original)
# ---------------------------------------------------------------------------


def client():
    return boto3.client(
        "s3",
        endpoint_url=settings.minio_endpoint,
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key,
        region_name="us-east-1",
        config=Config(connect_timeout=1, read_timeout=1, retries={"max_attempts": 0}),
    )


def ensure_bucket(storage) -> None:
    try:
        storage.head_bucket(Bucket=settings.minio_bucket)
    except ClientError:
        storage.create_bucket(Bucket=settings.minio_bucket)


# ---------------------------------------------------------------------------
# Original helpers  (preserved exactly)
# ---------------------------------------------------------------------------


def upload_object(key: str, contents: bytes, content_type: str) -> None:
    storage = client()
    ensure_bucket(storage)
    storage.put_object(Bucket=settings.minio_bucket, Key=key, Body=contents, ContentType=content_type)


def delete_object(key: str) -> None:
    if key.startswith("defaults/"):
        return
    client().delete_object(Bucket=settings.minio_bucket, Key=key)


def copy_object(source_key: str, destination_key: str) -> None:
    storage = client()
    ensure_bucket(storage)
    storage.copy_object(
        Bucket=settings.minio_bucket,
        CopySource={"Bucket": settings.minio_bucket, "Key": source_key},
        Key=destination_key,
    )


def read_object(key: str):
    return client().get_object(Bucket=settings.minio_bucket, Key=key)


def seed_default_avatars() -> None:
    storage = client()
    ensure_bucket(storage)
    assets = __import__("pathlib").Path(__file__).resolve().parents[1] / "assets" / "default_avatars"
    for asset in assets.glob("*.svg"):
        key = f"defaults/{asset.name}"
        try:
            storage.head_object(Bucket=settings.minio_bucket, Key=key)
        except ClientError:
            storage.put_object(
                Bucket=settings.minio_bucket,
                Key=key,
                Body=asset.read_bytes(),
                ContentType="image/svg+xml",
            )


# ---------------------------------------------------------------------------
# Packet C: Key-generation helpers
# ---------------------------------------------------------------------------


def generate_upload_uuid() -> str:
    """Return a new random UUID string for a temporary upload slot."""
    return str(uuid.uuid4())


def make_upload_key(upload_uuid: str) -> str:
    """
    Temporary source key for an in-progress upload.
    Form: uploads/{upload_uuid}/source
    The upload_uuid must be a server-generated value; never accept a
    client-provided string here.
    """
    return f"uploads/{upload_uuid}/source"


_ALLOWED_ORIGINAL_EXTENSIONS = frozenset({"jpg", "png", "webp"})


class StorageObjectTooLargeError(ValueError):
    """Raised when a stored object exceeds the configured maximum byte limit."""


def make_original_key(post_id: int, media_id: int, extension: str) -> str:
    """
    Permanent original-file key.
    Form: posts/{post_id}/{media_id}/original.{extension}
    extension must be one of 'jpg', 'png', or 'webp' (optional leading dot).
    """
    ext = extension.lstrip(".").lower()
    if ext not in _ALLOWED_ORIGINAL_EXTENSIONS:
        raise ValueError(
            f"Unsupported original extension {extension!r}; must be one of jpg, png, webp"
        )
    return f"posts/{post_id}/{media_id}/original.{ext}"


def make_display_key(post_id: int, media_id: int) -> str:
    """
    Display-variant key.
    Form: posts/{post_id}/{media_id}/display.webp
    """
    return f"posts/{post_id}/{media_id}/display.webp"


def make_thumbnail_key(post_id: int, media_id: int) -> str:
    """
    Thumbnail-variant key.
    Form: posts/{post_id}/{media_id}/thumb.webp
    """
    return f"posts/{post_id}/{media_id}/thumb.webp"


# ---------------------------------------------------------------------------
# Packet C: Post-media storage helpers
# ---------------------------------------------------------------------------


def upload_post_source(upload_uuid: str, data: bytes) -> str:
    """
    Write raw upload bytes to the temporary source key and return that key.

    The key is derived entirely from the server-generated upload_uuid; the
    caller must never pass a client-supplied filename or path.

    Raises botocore.exceptions.ClientError on storage failure.
    """
    key = make_upload_key(upload_uuid)
    upload_object(key, data, "application/octet-stream")
    logger.info("Uploaded post source object size=%d", len(data))
    return key


def get_post_object_bytes(key: str, *, max_bytes: int | None = None) -> bytes:
    """
    Download and return the bytes of a private post object by its
    server-recorded key, bounded by *max_bytes* (defaults to
    ``settings.post_max_upload_bytes``).

    Reads at most ``limit + 1`` bytes and always closes the response body in a
    ``finally`` block to prevent worker memory pressure and leaked connections.

    Never accepts a user-provided key; callers must pass only keys that were
    previously persisted in the database by the application.

    Raises:
        StorageObjectTooLargeError  – if the object exceeds the byte limit.
        botocore.exceptions.ClientError – if the object is missing or unreachable.
    """
    limit = settings.post_max_upload_bytes if max_bytes is None else max_bytes
    response = read_object(key)
    body = response["Body"]
    try:
        data = body.read(limit + 1)
    finally:
        body.close()

    if len(data) > limit:
        raise StorageObjectTooLargeError(
            f"Stored object exceeds maximum allowed size of {limit} bytes"
        )
    return data


def put_post_derived(key: str, data: bytes) -> None:
    """
    Write a derived (display or thumbnail) WebP object by its server-generated
    key.  The key must be one produced by make_display_key() or
    make_thumbnail_key().

    Raises botocore.exceptions.ClientError on storage failure.
    """
    upload_object(key, data, "image/webp")
    logger.info("Wrote derived post object key_suffix=%s size=%d", key.split("/")[-1], len(data))


def delete_post_object(key: str) -> None:
    """
    Best-effort deletion of a post-media object.

    Swallows ClientError so the caller can continue cleanup after partial
    failures.  Logs the error at WARNING level without exposing the full key
    or bucket name.
    """
    try:
        delete_object(key)
        logger.info("Deleted post object")
    except ClientError as exc:
        logger.warning(
            "Best-effort object deletion failed: %s",
            type(exc).__name__,
        )
