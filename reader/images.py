"""Decode and validate bounded JPEG input without modifying the original bytes."""
from dataclasses import dataclass
import hashlib
import base64
import binascii
import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_BASE64_JPEG_CHARS = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_IMAGE_DIMENSION = 4096
MAX_IMAGE_PIXELS = 4_000_000


@dataclass
class ImageError(Exception):
    code: str
    detail: str
    status: int


@dataclass(frozen=True)
class VerifiedJpeg:
    data: bytes
    digest: str
    width: int
    height: int

    @property
    def headers(self) -> dict[str, str]:
        return {"ETag": f'"{self.digest}"',
                "X-WMR-Image-Width": str(self.width),
                "X-WMR-Image-Height": str(self.height)}


def verify_jpeg(data: bytes) -> VerifiedJpeg:
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError("image_size", "JPEG exceeds the 5 MiB limit", 413)
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ImageError("image_invalid", "Image is not a complete JPEG", 422)
    try:
        # Validate structure, then explicitly decode the complete pixel data.
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            width, height = image.size
            if (not 1 <= width <= MAX_IMAGE_DIMENSION or not 1 <= height <= MAX_IMAGE_DIMENSION
                    or width * height > MAX_IMAGE_PIXELS):
                raise ImageError("image_dimensions", "JPEG dimensions exceed the supported limit", 422)
            image.verify()
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            image.load()
            orientation = image.getexif().get(274, 1)
            if type(orientation) is not int or not 1 <= orientation <= 8:
                raise ImageError("image_invalid", "JPEG has an invalid EXIF orientation", 422)
            # Browser previews honor EXIF orientation. Use exactly Pillow's
            # upright convention before later user rotation/geometry; this
            # changes only the decoded buffer, never the stored raw JPEG.
            ImageOps.exif_transpose(image, in_place=True)
            width, height = image.size
    except Image.DecompressionBombError:
        raise ImageError("image_dimensions", "JPEG dimensions exceed the supported limit", 422) from None
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise ImageError("image_invalid", "JPEG could not be decoded", 422) from None
    return VerifiedJpeg(data, hashlib.sha256(data).hexdigest(), width, height)

def decode_reference_base64(value) -> VerifiedJpeg:
    """Bound encoded and decoded bytes independently before image decoding."""
    if not isinstance(value, str) or not value:
        raise ImageError("image_invalid", "Reference must be raw JPEG base64", 422)
    if len(value) > MAX_BASE64_JPEG_CHARS:
        raise ImageError("image_size", "JPEG exceeds the 5 MiB limit", 413)
    if not value.isascii() or len(value) % 4:
        raise ImageError("image_invalid", "Reference must be valid JPEG base64", 422)
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ImageError("image_invalid", "Reference must be valid JPEG base64", 422) from None
    return verify_jpeg(data)
