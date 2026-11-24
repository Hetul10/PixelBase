"""
Image validation and normalisation primitives for post media.

This module is **pure and storage-agnostic**.  It accepts raw bytes/streams
and returns a small value object — it never talks to MinIO, the database, or
any other external service.  Call it from the outbox worker (Packet D), never
directly from an HTTP route handler.

Public interface (frozen by Packet C)
--------------------------------------

process_image(data: bytes) -> ProcessedImage
    Validates, decodes, normalises, and re-encodes a photo upload.

    Raises:
        ImageValidationError  – the caller should return HTTP 415 / 422
                                (bad content type / invalid input).
        ImageTooLargeError    – the caller should return HTTP 413.

ProcessedImage (dataclass)
    .source_format : str           – "jpeg", "png", or "webp"
    .width         : int           – width of the original after open()
    .height        : int           – height of the original after open()
    .display_bytes : bytes         – re-encoded display WebP (no EXIF)
    .thumbnail_bytes: bytes        – re-encoded thumbnail WebP (no EXIF)

Configuration knobs (all in app.core.config.settings)
------------------------------------------------------
    post_max_upload_bytes        – rejected before any Pillow decode
    post_max_width               – rejected after Pillow open()
    post_max_height              – rejected after Pillow open()
    post_max_pixels              – rejected after Pillow open()
    post_display_max_side        – longest side of display WebP output
    post_thumbnail_max_side      – longest side of thumbnail WebP output

Security notes
--------------
- Magic-byte check + Pillow verify/load; never trust Content-Type or filename.
- Allowlist: JPEG, PNG, WebP only.  GIF, SVG, PDF, HTML → ImageValidationError.
- Decompression-bomb protection: Pillow raises DecompressionBombError for
  images exceeding PIL.Image.MAX_IMAGE_PIXELS (default ~178 MP).  We also
  enforce our own configurable pixel ceiling beforehand.
- EXIF is stripped by converting to RGB and saving a fresh WebP without
  copying any metadata dictionary.
- Source bytes are never stored in the return value or logged.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError
from PIL.Image import DecompressionBombError

from app.core.config import settings

logger = logging.getLogger("pixelbase.media")

# ---------------------------------------------------------------------------
# Magic-byte signatures for the allowlisted formats
# ---------------------------------------------------------------------------

# (prefix, format_name)
_MAGIC_BYTES: list[tuple[bytes, str]] = [
    (b"\xff\xd8\xff", "jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"RIFF", "webp"),   # WebP starts with RIFF....WEBP; we check the RIFF header here
    # and verify "WEBP" at byte 8 during Pillow open.
]

_ALLOWED_PIL_FORMATS = {"JPEG", "PNG", "WEBP"}


# ---------------------------------------------------------------------------
# Exception hierarchy
# ---------------------------------------------------------------------------


class ImageValidationError(Exception):
    """
    Raised when the input is not a valid, accepted image.

    Routes should convert this to HTTP 415 (unsupported format) or 422
    (invalid content).  The message is safe to log but must not be forwarded
    verbatim to the client (use a generic response detail instead).
    """


class ImageTooLargeError(ImageValidationError):
    """
    Raised when the input exceeds a configured byte/dimension/pixel limit.

    Routes should convert this to HTTP 413.
    """


# ---------------------------------------------------------------------------
# Return value
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    """
    Result of a successful process_image() call.

    Fields
    ------
    source_format   : one of "jpeg", "png", "webp"
    width           : pixel width of the source image
    height          : pixel height of the source image
    display_bytes   : WebP-encoded display variant (no EXIF)
    thumbnail_bytes : WebP-encoded thumbnail variant (no EXIF)
    """

    source_format: str
    width: int
    height: int
    display_bytes: bytes
    thumbnail_bytes: bytes


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _detect_format(data: bytes) -> str:
    """
    Return a normalised format name from magic bytes, or raise
    ImageValidationError for unknown / disallowed formats.
    """
    for magic, fmt in _MAGIC_BYTES:
        if data[:len(magic)] == magic:
            if fmt == "webp":
                # Also check that bytes 8–11 spell "WEBP".
                if len(data) >= 12 and data[8:12] == b"WEBP":
                    return "webp"
                # RIFF but not WEBP (could be AVI, WAV, etc.)
                raise ImageValidationError("RIFF container is not WebP")
            return fmt
    raise ImageValidationError(
        "Unrecognised file format; only JPEG, PNG, and WebP are accepted"
    )


def _thumbnail_size(width: int, height: int, max_side: int) -> tuple[int, int]:
    """
    Return (new_width, new_height) that fits within max_side while
    preserving the aspect ratio.  If both dimensions are already within
    max_side, the original size is returned unchanged.
    """
    if width <= max_side and height <= max_side:
        return width, height
    ratio = min(max_side / width, max_side / height)
    return max(1, int(width * ratio)), max(1, int(height * ratio))


def _encode_webp(img: Image.Image, max_side: int) -> bytes:
    """
    Resize *img* to fit within max_side (preserving aspect ratio), convert to
    RGBA (if the source has an alpha channel) or RGB, strip all metadata, and
    encode as WebP.  Returns the raw bytes.

    Transparency is preserved: a transparent PNG stays transparent in WebP
    rather than being composited against black.  EXIF and all other metadata
    are dropped by never passing exif=/info= to save().

    The image object is NOT modified in place; we work on a fresh resize to
    avoid side effects.
    """
    w, h = _thumbnail_size(img.width, img.height, max_side)
    resized = img.resize((w, h), Image.LANCZOS)

    # Preserve alpha when present; convert palette/other modes explicitly.
    has_alpha = resized.mode in ("RGBA", "LA", "PA") or (
        resized.mode == "P" and "transparency" in resized.info
    )
    target_mode = "RGBA" if has_alpha else "RGB"
    converted = resized.convert(target_mode)

    buf = io.BytesIO()
    # Explicitly do NOT pass exif= or info= to prevent metadata leakage.
    converted.save(buf, format="WEBP", quality=85, method=4)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def process_image(data: bytes) -> ProcessedImage:
    """
    Validate, decode, and normalise a photo upload.

    Parameters
    ----------
    data :
        Raw bytes of the uploaded file.  Must NOT exceed
        ``settings.post_max_upload_bytes`` before this function is called;
        this function enforces the limit as a defence-in-depth check.

    Returns
    -------
    ProcessedImage
        Contains source format, dimensions, and re-encoded WebP variants.
        Source bytes are never stored in the return value.

    Raises
    ------
    ImageTooLargeError
        • Input bytes exceed post_max_upload_bytes.
        • Decoded width or height exceeds post_max_width / post_max_height.
        • Decoded total pixel count exceeds post_max_pixels.
    ImageValidationError
        • Format not in {JPEG, PNG, WebP}.
        • File is corrupt or cannot be decoded by Pillow.
        • Decompression bomb detected.
    """
    # 1. Byte-size check (before any decoding).
    if len(data) > settings.post_max_upload_bytes:
        raise ImageTooLargeError(
            f"Upload exceeds maximum size of {settings.post_max_upload_bytes} bytes"
        )

    # 2. Magic-byte allowlist check.
    source_format = _detect_format(data)

    # 3. Open header only — does NOT decode all pixels yet.
    #    This lets us read width/height and enforce dimension limits before
    #    committing to verify() or a full pixel decode (defence against
    #    decompression bombs and large-dimension attacks).
    try:
        with Image.open(io.BytesIO(data)) as header_img:
            # Reject formats not in our allowlist (e.g. GIF arrives here as "GIF").
            if header_img.format not in _ALLOWED_PIL_FORMATS:
                raise ImageValidationError(
                    f"Format {header_img.format!r} is not accepted; use JPEG, PNG, or WebP"
                )

            # Read dimensions from the header (cheap — no pixel decode yet).
            width, height = header_img.size

            # 4. Dimension limits — enforced BEFORE verify() or full pixel decode.
            if width > settings.post_max_width or height > settings.post_max_height:
                raise ImageTooLargeError(
                    f"Image dimensions {width}×{height} exceed the maximum "
                    f"{settings.post_max_width}×{settings.post_max_height}"
                )

            total_pixels = width * height
            if total_pixels > settings.post_max_pixels:
                raise ImageTooLargeError(
                    f"Image has {total_pixels:,} pixels which exceeds the limit of "
                    f"{settings.post_max_pixels:,}"
                )

            # Verify structural integrity before decoding pixels.
            header_img.verify()

    except DecompressionBombError as exc:
        raise ImageValidationError("Decompression bomb detected") from exc
    except UnidentifiedImageError as exc:
        raise ImageValidationError("Cannot identify image file") from exc
    except ImageValidationError:
        raise
    except Exception as exc:
        raise ImageValidationError(f"Image decode failed: {type(exc).__name__}") from exc

    # 5. Reopen after verify() and perform full pixel decode + WebP encoding.
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            # 6. Generate display and thumbnail WebP variants (EXIF-stripped).
            display_bytes = _encode_webp(img, settings.post_display_max_side)
            thumbnail_bytes = _encode_webp(img, settings.post_thumbnail_max_side)
    except DecompressionBombError as exc:
        raise ImageValidationError("Decompression bomb detected") from exc
    except ImageValidationError:
        raise
    except Exception as exc:
        raise ImageValidationError(f"Image decode failed: {type(exc).__name__}") from exc

    logger.info(
        "Processed image format=%s width=%d height=%d "
        "display_bytes=%d thumbnail_bytes=%d",
        source_format,
        width,
        height,
        len(display_bytes),
        len(thumbnail_bytes),
    )

    return ProcessedImage(
        source_format=source_format,
        width=width,
        height=height,
        display_bytes=display_bytes,
        thumbnail_bytes=thumbnail_bytes,
    )
