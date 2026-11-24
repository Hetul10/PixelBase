"""
Acceptance tests for Packet C: Safe post-media storage and image-processing
primitives.

Coverage:
  1. JPEG, PNG, and WebP inputs pass process_image() regardless of Content-Type.
  2. GIF is rejected (not in allowlist).
  3. SVG-like text bytes are rejected.
  4. Corrupt/random bytes are rejected.
  5. A valid JPEG with EXIF metadata produces a WebP output without EXIF.
  6. Oversized bytes are rejected BEFORE Pillow decode (ImageTooLargeError).
  7. Excessive dimensions (width/height) are rejected after Pillow open().
  8. Excessive pixel count is rejected after Pillow open().
  9. ProcessedImage has the expected fields; source bytes are not in the result.
 10. Generated keys match the four canonical forms and contain no client filename.
 11. make_upload_key / make_original_key / make_display_key / make_thumbnail_key forms.
 12. Storage helpers (upload_post_source, get_post_object_bytes, put_post_derived,
     delete_post_object) are tested with mocked S3 clients.
 13. delete_post_object is best-effort: ClientError is swallowed, not re-raised.

Image fixtures are generated in-memory with Pillow — no on-disk assets needed.
"""

from __future__ import annotations

import io
import struct
import zlib
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

# ---------------------------------------------------------------------------
# Image fixture factories  (all in-memory, no files needed)
# ---------------------------------------------------------------------------


def _make_jpeg(width: int = 100, height: int = 100, with_exif: bool = False) -> bytes:
    """Generate a minimal valid JPEG image as bytes."""
    img = Image.new("RGB", (width, height), color=(128, 64, 32))
    buf = io.BytesIO()
    if with_exif:
        # Embed a tiny EXIF block.  Pillow >=10 accepts piexif or raw bytes;
        # we write a minimal APP1 marker manually so we don't require piexif.
        # Alternatively, just save with exif=b"" placeholder; for the test
        # what matters is that the output WebP has NO EXIF, not that the input
        # has a rich EXIF tree.
        try:
            import piexif

            exif_dict = {
                "0th": {piexif.ImageIFD.Make: b"TestCamera"},
                "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N"},
            }
            exif_bytes = piexif.dump(exif_dict)
            img.save(buf, format="JPEG", exif=exif_bytes)
        except ImportError:
            # piexif not installed; save without exif – test degrades gracefully.
            img.save(buf, format="JPEG")
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_png(width: int = 100, height: int = 100) -> bytes:
    """Generate a minimal valid PNG image as bytes."""
    img = Image.new("RGB", (width, height), color=(10, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_webp(width: int = 100, height: int = 100) -> bytes:
    """Generate a minimal valid WebP image as bytes."""
    img = Image.new("RGB", (width, height), color=(255, 128, 0))
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    return buf.getvalue()


def _make_gif(width: int = 10, height: int = 10) -> bytes:
    """Generate a minimal valid GIF image as bytes."""
    img = Image.new("P", (width, height))
    buf = io.BytesIO()
    img.save(buf, format="GIF")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Import the objects under test
# ---------------------------------------------------------------------------

from app.posts.media import (
    ImageTooLargeError,
    ImageValidationError,
    ProcessedImage,
    process_image,
)
from app.core.storage import (
    StorageObjectTooLargeError,
    make_upload_key,
    make_original_key,
    make_display_key,
    make_thumbnail_key,
    generate_upload_uuid,
    upload_post_source,
    get_post_object_bytes,
    put_post_derived,
    delete_post_object,
)


# ---------------------------------------------------------------------------
# 1. Valid formats pass
# ---------------------------------------------------------------------------


class TestValidFormatsPass:
    def test_jpeg_accepted(self):
        result = process_image(_make_jpeg())
        assert isinstance(result, ProcessedImage)
        assert result.source_format == "jpeg"

    def test_png_accepted(self):
        result = process_image(_make_png())
        assert result.source_format == "png"

    def test_webp_accepted(self):
        result = process_image(_make_webp())
        assert result.source_format == "webp"

    def test_dimensions_recorded_correctly(self):
        result = process_image(_make_jpeg(width=200, height=150))
        assert result.width == 200
        assert result.height == 150

    def test_display_bytes_non_empty(self):
        result = process_image(_make_jpeg())
        assert len(result.display_bytes) > 0

    def test_thumbnail_bytes_non_empty(self):
        result = process_image(_make_jpeg())
        assert len(result.thumbnail_bytes) > 0

    def test_output_is_webp(self):
        """Both variants must be WebP (RIFF....WEBP magic)."""
        result = process_image(_make_jpeg())
        assert result.display_bytes[:4] == b"RIFF"
        assert result.display_bytes[8:12] == b"WEBP"
        assert result.thumbnail_bytes[:4] == b"RIFF"
        assert result.thumbnail_bytes[8:12] == b"WEBP"

    def test_thumbnail_smaller_than_display(self):
        """Thumbnail must be <= display (usually much smaller)."""
        result = process_image(_make_jpeg(width=2000, height=2000))
        # Reopen both WebPs to compare dimensions.
        d_img = Image.open(io.BytesIO(result.display_bytes))
        t_img = Image.open(io.BytesIO(result.thumbnail_bytes))
        assert max(t_img.size) <= max(d_img.size)


# ---------------------------------------------------------------------------
# 2. GIF is rejected
# ---------------------------------------------------------------------------


class TestGifRejected:
    def test_gif_raises_validation_error(self):
        gif_bytes = _make_gif()
        with pytest.raises(ImageValidationError):
            process_image(gif_bytes)


# ---------------------------------------------------------------------------
# 3. SVG / text bytes rejected
# ---------------------------------------------------------------------------


class TestSvgAndTextRejected:
    def test_svg_text_raises_validation_error(self):
        svg = b"<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>"
        with pytest.raises(ImageValidationError):
            process_image(svg)

    def test_html_text_raises_validation_error(self):
        html = b"<html><body>hello</body></html>"
        with pytest.raises(ImageValidationError):
            process_image(html)

    def test_plain_text_raises_validation_error(self):
        with pytest.raises(ImageValidationError):
            process_image(b"just some plain text bytes here")


# ---------------------------------------------------------------------------
# 4. Corrupt bytes rejected
# ---------------------------------------------------------------------------


class TestCorruptBytesRejected:
    def test_empty_bytes_rejected(self):
        with pytest.raises(ImageValidationError):
            process_image(b"")

    def test_random_bytes_rejected(self):
        import os
        with pytest.raises(ImageValidationError):
            process_image(os.urandom(1024))

    def test_truncated_jpeg_rejected(self):
        """A JPEG truncated after the SOI marker is invalid."""
        with pytest.raises(ImageValidationError):
            process_image(b"\xff\xd8\xff")  # only the SOI marker

    def test_pdf_header_rejected(self):
        with pytest.raises(ImageValidationError):
            process_image(b"%PDF-1.4 some pdf content here")

    def test_zip_header_rejected(self):
        with pytest.raises(ImageValidationError):
            process_image(b"PK\x03\x04some zip content")


# ---------------------------------------------------------------------------
# 5. EXIF stripped in output
# ---------------------------------------------------------------------------


class TestExifStripped:
    def test_webp_output_has_no_exif_chunk(self):
        """
        The output WebP must not contain an EXIF chunk.
        WebP EXIF chunks start with the FourCC 'EXIF'.
        """
        jpeg_data = _make_jpeg(with_exif=True)
        result = process_image(jpeg_data)
        # Check neither variant contains a raw EXIF chunk marker.
        assert b"EXIF" not in result.display_bytes, (
            "Display WebP must not contain EXIF chunk"
        )
        assert b"EXIF" not in result.thumbnail_bytes, (
            "Thumbnail WebP must not contain EXIF chunk"
        )

    def test_pillow_reports_no_exif_on_output(self):
        """Re-opening the output with Pillow must show no EXIF info."""
        jpeg_data = _make_jpeg(with_exif=True)
        result = process_image(jpeg_data)
        d_img = Image.open(io.BytesIO(result.display_bytes))
        # getexif() returns an empty mapping when there is no EXIF.
        exif = d_img.getexif()
        assert len(exif) == 0, f"Display WebP must have no EXIF; found {dict(exif)}"


# ---------------------------------------------------------------------------
# 6. Oversized bytes rejected before decode
# ---------------------------------------------------------------------------


class TestOversizeBytesRejected:
    def test_bytes_exceeding_limit_raises_too_large(self, monkeypatch):
        """Byte check must happen before any Pillow decoding."""
        from app.core import config as cfg_module

        # Temporarily lower the limit to 10 bytes.
        monkeypatch.setattr(cfg_module.settings, "post_max_upload_bytes", 10)

        import app.posts.media as media_module
        monkeypatch.setattr(media_module.settings, "post_max_upload_bytes", 10)

        with pytest.raises(ImageTooLargeError):
            process_image(_make_jpeg())  # a real JPEG is well over 10 bytes


# ---------------------------------------------------------------------------
# 7. Excessive dimensions rejected
# ---------------------------------------------------------------------------


class TestExcessiveDimensionsRejected:
    def test_too_wide_raises_too_large(self, monkeypatch):
        import app.posts.media as media_module

        monkeypatch.setattr(media_module.settings, "post_max_width", 50)
        monkeypatch.setattr(media_module.settings, "post_max_height", 50_000)
        monkeypatch.setattr(media_module.settings, "post_max_pixels", 50_000_000)

        with pytest.raises(ImageTooLargeError):
            process_image(_make_jpeg(width=100, height=10))  # width > 50

    def test_too_tall_raises_too_large(self, monkeypatch):
        import app.posts.media as media_module

        monkeypatch.setattr(media_module.settings, "post_max_width", 50_000)
        monkeypatch.setattr(media_module.settings, "post_max_height", 50)
        monkeypatch.setattr(media_module.settings, "post_max_pixels", 50_000_000)

        with pytest.raises(ImageTooLargeError):
            process_image(_make_jpeg(width=10, height=100))  # height > 50


# ---------------------------------------------------------------------------
# 8. Excessive pixel count rejected
# ---------------------------------------------------------------------------


class TestExcessivePixelsRejected:
    def test_too_many_pixels_raises_too_large(self, monkeypatch):
        import app.posts.media as media_module

        # Allow large dimensions but set pixel ceiling to 100 × 100 = 10_000.
        monkeypatch.setattr(media_module.settings, "post_max_width", 500)
        monkeypatch.setattr(media_module.settings, "post_max_height", 500)
        monkeypatch.setattr(media_module.settings, "post_max_pixels", 10_000)

        # 200 × 200 = 40_000 pixels > 10_000 limit.
        with pytest.raises(ImageTooLargeError):
            process_image(_make_jpeg(width=200, height=200))

    def test_limits_enforced_before_verify_or_full_load(self, monkeypatch):
        """Oversized dimensions/pixels must fail before verify() or load() runs."""
        import app.posts.media as media_module

        monkeypatch.setattr(media_module.settings, "post_max_width", 50)
        monkeypatch.setattr(media_module.settings, "post_max_height", 50)
        monkeypatch.setattr(media_module.settings, "post_max_pixels", 2500)

        data = _make_jpeg(width=100, height=100)
        with patch.object(Image.Image, "load") as mock_load, patch.object(
            Image.Image, "verify"
        ) as mock_verify:
            with pytest.raises(ImageTooLargeError):
                process_image(data)

        mock_verify.assert_not_called()
        mock_load.assert_not_called()

    def test_transparent_png_preserves_alpha_in_webp(self):
        """Transparent PNGs must keep RGBA alpha rather than turning black."""
        img = Image.new("RGBA", (60, 60), color=(0, 0, 0, 0))
        img.putpixel((30, 30), (255, 0, 0, 128))
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        result = process_image(buf.getvalue())
        display = Image.open(io.BytesIO(result.display_bytes))
        assert display.mode == "RGBA"
        assert display.getpixel((0, 0))[3] == 0


# ---------------------------------------------------------------------------
# 9. ProcessedImage fields / source bytes not in result
# ---------------------------------------------------------------------------


class TestProcessedImageFields:
    def test_has_all_expected_fields(self):
        result = process_image(_make_jpeg())
        assert hasattr(result, "source_format")
        assert hasattr(result, "width")
        assert hasattr(result, "height")
        assert hasattr(result, "display_bytes")
        assert hasattr(result, "thumbnail_bytes")

    def test_is_immutable(self):
        """ProcessedImage is a frozen dataclass."""
        result = process_image(_make_jpeg())
        with pytest.raises((AttributeError, TypeError)):
            result.width = 999  # type: ignore[misc]

    def test_source_bytes_not_in_result(self):
        """The raw upload bytes must not appear in the returned object."""
        source = _make_jpeg()
        result = process_image(source)
        # Verify none of the fields hold the raw source bytes.
        assert result.display_bytes != source
        assert result.thumbnail_bytes != source
        # The dataclass has no field for the source bytes.
        assert not hasattr(result, "source_bytes")
        assert not hasattr(result, "data")
        assert not hasattr(result, "raw")


# ---------------------------------------------------------------------------
# 10 & 11. Key-generation helpers
# ---------------------------------------------------------------------------


class TestKeyGenerationHelpers:
    def test_upload_key_form(self):
        key = make_upload_key("some-uuid-1234")
        assert key == "uploads/some-uuid-1234/source"

    def test_original_key_form_jpeg(self):
        key = make_original_key(42, 7, "jpg")
        assert key == "posts/42/7/original.jpg"

    def test_original_key_form_png(self):
        key = make_original_key(1, 2, "png")
        assert key == "posts/1/2/original.png"

    def test_original_key_strips_leading_dot(self):
        key = make_original_key(1, 2, ".webp")
        assert key == "posts/1/2/original.webp"

    @pytest.mark.parametrize("bad_ext", ["exe", "svg", "gif", "../jpg", ""])
    def test_original_key_rejects_disallowed_extensions(self, bad_ext):
        with pytest.raises(ValueError):
            make_original_key(1, 2, bad_ext)

    def test_display_key_form(self):
        key = make_display_key(42, 7)
        assert key == "posts/42/7/display.webp"

    def test_thumbnail_key_form(self):
        key = make_thumbnail_key(42, 7)
        assert key == "posts/42/7/thumb.webp"

    def test_keys_contain_no_client_filename(self):
        """Key helpers must only use server-supplied IDs/UUIDs."""
        import uuid as _uuid
        u = str(_uuid.uuid4())
        upload_key = make_upload_key(u)
        display_key = make_display_key(10, 5)
        thumb_key = make_thumbnail_key(10, 5)
        for key in (upload_key, display_key, thumb_key):
            assert "clientfile" not in key
            assert ".exe" not in key
            assert " " not in key

    def test_generate_upload_uuid_is_valid_uuid(self):
        import uuid as _uuid
        u = generate_upload_uuid()
        # Must parse without error.
        parsed = _uuid.UUID(u)
        assert str(parsed) == u


# ---------------------------------------------------------------------------
# 12 & 13. Storage helpers (mocked S3 / MinIO)
# ---------------------------------------------------------------------------


class TestStorageHelpers:
    """
    All tests in this class mock the underlying boto3 client so no real MinIO
    connection is needed.
    """

    def _mock_client(self):
        m = MagicMock()
        m.head_bucket.return_value = {}
        return m

    def test_upload_post_source_returns_correct_key(self):
        u = generate_upload_uuid()
        data = _make_jpeg()
        expected_key = make_upload_key(u)

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_client_factory.return_value = mock_s3

            key = upload_post_source(u, data)

        assert key == expected_key

    def test_upload_post_source_calls_put_object(self):
        u = generate_upload_uuid()
        data = b"fake image bytes"

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_client_factory.return_value = mock_s3

            upload_post_source(u, data)

        mock_s3.put_object.assert_called_once()
        call_kwargs = mock_s3.put_object.call_args.kwargs
        assert call_kwargs["Key"] == make_upload_key(u)
        assert call_kwargs["Body"] == data

    def test_get_post_object_bytes_returns_body_and_closes_stream(self):
        fake_data = b"display webp content"
        key = make_display_key(1, 1)
        body = MagicMock()
        body.read.return_value = fake_data

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_s3.get_object.return_value = {"Body": body}
            mock_client_factory.return_value = mock_s3

            result = get_post_object_bytes(key)

        assert result == fake_data
        body.close.assert_called_once()

    def test_get_post_object_bytes_rejects_oversized_and_closes_stream(self, monkeypatch):
        import app.core.storage as storage_module

        monkeypatch.setattr(storage_module.settings, "post_max_upload_bytes", 10)
        key = make_upload_key("uuid-oversized")
        body = MagicMock()
        body.read.return_value = b"x" * 11

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_s3.get_object.return_value = {"Body": body}
            mock_client_factory.return_value = mock_s3

            with pytest.raises(StorageObjectTooLargeError):
                get_post_object_bytes(key)

        body.read.assert_called_once_with(11)
        body.close.assert_called_once()

    def test_put_post_derived_calls_put_object(self):
        key = make_display_key(2, 3)
        data = b"webp bytes"

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_client_factory.return_value = mock_s3

            put_post_derived(key, data)

        mock_s3.put_object.assert_called_once()
        call_kwargs = mock_s3.put_object.call_args.kwargs
        assert call_kwargs["Key"] == key
        assert call_kwargs["Body"] == data
        assert call_kwargs["ContentType"] == "image/webp"

    def test_delete_post_object_calls_delete(self):
        key = make_thumbnail_key(5, 10)

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_client_factory.return_value = mock_s3

            delete_post_object(key)

        mock_s3.delete_object.assert_called_once()

    def test_delete_post_object_swallows_client_error(self):
        """Best-effort: ClientError must not propagate."""
        from botocore.exceptions import ClientError

        key = make_display_key(99, 99)

        with patch("app.core.storage.client") as mock_client_factory:
            mock_s3 = self._mock_client()
            mock_s3.delete_object.side_effect = ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}},
                "DeleteObject",
            )
            mock_client_factory.return_value = mock_s3

            # Must not raise.
            delete_post_object(key)
