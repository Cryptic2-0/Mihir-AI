"""Validation helpers for uploaded image files."""
import io
import json
from typing import Any, Dict, Tuple

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError

from app.config import get_settings

_CHUNK_SIZE = 64 * 1024


class UploadValidationError(ValueError):
    """Raised when an upload is missing, oversized, or not a usable image."""


async def read_upload(file: UploadFile) -> bytes:
    """Read an upload in chunks, aborting once the configured size cap is passed.

    Reading chunk-by-chunk means an oversized upload is rejected without ever
    materialising the whole body in memory.
    """
    max_bytes = get_settings().max_upload_bytes
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadValidationError(
                f"File exceeds the maximum upload size of {max_bytes // (1024 * 1024)} MB"
            )
        chunks.append(chunk)

    if total == 0:
        raise UploadValidationError("Empty file")
    return b"".join(chunks)


def validate_image(data: bytes) -> Tuple[int, int]:
    """Confirm the bytes decode as an image within the resolution cap.

    Returns (width, height). Only the image header is parsed, so this stays
    cheap even for large files.
    """
    settings = get_settings()
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise UploadValidationError("File is not a readable image") from None

    limit = settings.max_image_dimension
    if width > limit or height > limit:
        raise UploadValidationError(
            f"Image resolution {width}x{height} exceeds the maximum of {limit}x{limit}"
        )
    return width, height


def sanitize_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce metadata into the scalar types ChromaDB accepts.

    ChromaDB stores only str/int/float/bool. Nested objects and arrays are
    JSON-encoded rather than rejected, so callers keep the value (and can still
    filter on an exact match); None values are dropped.
    """
    clean: Dict[str, Any] = {}
    for key, value in metadata.items():
        if value is None:
            continue
        if isinstance(value, bool) or isinstance(value, (str, int, float)):
            clean[str(key)] = value
        else:
            clean[str(key)] = json.dumps(value, separators=(",", ":"), sort_keys=True)
    return clean
