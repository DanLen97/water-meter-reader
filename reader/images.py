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

def likely_camera_row_discontinuity(reference: VerifiedJpeg, observation: VerifiedJpeg) -> bool:
    """Conservative retry hint for a decoded JPEG with an abrupt sensor-row defect.

    This does not certify image quality or registration. A global illumination
    change or normal motion alone is not a seam: require previously matching
    texture, a shared abrupt step across separated columns and persistence.
    The two raw sensor canvases, not rotated/cropped wheel pixels, are compared.
    """
    import numpy as np
    if (reference.width,reference.height)!=(observation.width,observation.height):
        return False
    def reduced(jpeg):
        with Image.open(io.BytesIO(jpeg.data),formats=["JPEG"]) as img:
            if min(img.size)<80:return None
            return np.asarray(img.convert("RGB").resize((160,120),Image.Resampling.BOX),
                              dtype=np.float32).mean(axis=2)
    a,b=reduced(reference),reduced(observation)
    if a is None or b is None:return False
    # Four independently sampled quarters; allow one to be dark background.
    d=(b-a).reshape(120,4,40).mean(axis=2)
    absolute=np.abs(b-a).reshape(120,4,40).mean(axis=2)
    for y in range(8,108):
        before=d[y-6:y].mean(axis=0)
        after=d[y+1:y+7].mean(axis=0)
        later=d[y+7:y+12].mean(axis=0)
        boundary=d[y+1:y+3].mean(axis=0)-d[y-2:y].mean(axis=0)
        matching=absolute[y-6:y].mean(axis=0)<=12
        for sign in (-1,1):
            votes=(matching & (np.abs(before)<=10) & (sign*(after-before)>=25)
                   & (sign*(later-before)>=22) & (sign*boundary>=22))
            if int(votes.sum())>=3:return True
    return False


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
