"""Re-encode untrusted raster images as bounded, metadata-free PNG."""

from __future__ import annotations

import hashlib
import warnings
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
_SUPPORTED_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
_INVALID = "image must be a valid PNG, JPEG, or WebP"


class ImageSanitizationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SanitizedImage:
    payload: bytes
    sha256: str
    width: int
    height: int
    media_type: str = "image/png"


def sanitize_image(
    payload: bytes,
    *,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_pixels: int = MAX_IMAGE_PIXELS,
) -> SanitizedImage:
    if not payload:
        raise ImageSanitizationError("image is empty")
    if len(payload) > max_bytes:
        raise ImageSanitizationError("image exceeds the 10 MiB upload limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(payload)) as probe:
                if (probe.format or "").upper() not in _SUPPORTED_FORMATS:
                    raise ImageSanitizationError(_INVALID)
                width, height = probe.size
                if width < 1 or height < 1 or width * height > max_pixels:
                    raise ImageSanitizationError("image exceeds the 40 million pixel limit")
                if getattr(probe, "n_frames", 1) != 1:
                    raise ImageSanitizationError("animated images are not supported")
                probe.verify()

            with Image.open(BytesIO(payload)) as decoded:
                if getattr(decoded, "n_frames", 1) != 1:
                    raise ImageSanitizationError("animated images are not supported")
                oriented = ImageOps.exif_transpose(decoded)
                oriented.load()
                has_alpha = "A" in oriented.getbands() or "transparency" in decoded.info
                safe = oriented.convert("RGBA" if has_alpha else "RGB")
                output = BytesIO()
                safe.save(output, format="PNG", optimize=True)
    except ImageSanitizationError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        UnidentifiedImageError,
        ValueError,
    ) as error:
        raise ImageSanitizationError(_INVALID) from error

    sanitized = output.getvalue()
    return SanitizedImage(sanitized, hashlib.sha256(sanitized).hexdigest(), safe.width, safe.height)
