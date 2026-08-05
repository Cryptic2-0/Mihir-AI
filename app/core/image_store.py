"""Binary storage for image files.

Pinecone stores vectors and metadata only (and caps metadata well below image
size), so the bytes have to live somewhere else. This module keeps them on
local disk behind a small interface, so an S3/GCS backend can replace it
without touching the rest of the app.
"""
import abc
import hashlib
import logging
import mimetypes
import re
from pathlib import Path
from typing import Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

# Image ids become filenames, so the character set is deliberately tight:
# no dots (which would make the extension lookup ambiguous), no separators,
# no traversal sequences.
IMAGE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

# Explicit map rather than mimetypes.guess_extension, which is registry-driven
# on Windows and returns surprises like ".jpe" for image/jpeg.
MIME_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
}


class InvalidImageIdError(ValueError):
    """Raised when an image id would not be safe to use as a filename."""


def validate_image_id(image_id: str) -> str:
    if not IMAGE_ID_PATTERN.match(image_id or ""):
        raise InvalidImageIdError(
            "image_id must be 1-128 characters of letters, digits, underscore "
            "or hyphen, and start with a letter or digit"
        )
    return image_id


def content_id(data: bytes, prefix: str = "img") -> str:
    """Derive a stable id from the image bytes, so re-uploads deduplicate."""
    return f"{prefix}-{hashlib.sha256(data).hexdigest()[:32]}"


def extension_for(mime_type: str) -> str:
    if mime_type in MIME_EXTENSIONS:
        return MIME_EXTENSIONS[mime_type]
    guessed = mimetypes.guess_extension(mime_type or "")
    return guessed if guessed else ".bin"


class ImageStore(abc.ABC):
    @abc.abstractmethod
    def save(self, image_id: str, data: bytes, mime_type: str) -> str:
        """Persist the bytes and return the stored filename."""

    @abc.abstractmethod
    def path_for(self, image_id: str) -> Optional[Path]:
        """Return the on-disk path for an id, or None if not stored."""

    @abc.abstractmethod
    def delete(self, image_id: str) -> bool:
        """Remove the file. Returns True if something was deleted."""

    @abc.abstractmethod
    def clear(self) -> int:
        """Remove every stored file. Returns how many were deleted."""

    @abc.abstractmethod
    def exists(self, image_id: str) -> bool:
        pass


class LocalImageStore(ImageStore):
    """Stores images as flat files under a single directory."""

    def __init__(self, root: Optional[str] = None):
        settings = get_settings()
        self.root = Path(root or settings.image_storage_path).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _guard(self, path: Path) -> Path:
        """Defence in depth: never operate outside the storage root."""
        resolved = path.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise InvalidImageIdError("Resolved path escapes the image storage root")
        return resolved

    def save(self, image_id, data, mime_type):
        validate_image_id(image_id)
        # Replacing an existing image may change its format, so clear old files first.
        self.delete(image_id)
        filename = f"{image_id}{extension_for(mime_type)}"
        path = self._guard(self.root / filename)
        path.write_bytes(data)
        return filename

    def path_for(self, image_id):
        try:
            validate_image_id(image_id)
        except InvalidImageIdError:
            return None
        # The id cannot contain "." or glob metacharacters, so this is unambiguous.
        matches = sorted(self.root.glob(f"{image_id}.*"))
        if not matches:
            return None
        return self._guard(matches[0])

    def delete(self, image_id):
        path = self.path_for(image_id)
        if path is None or not path.exists():
            return False
        path.unlink()
        return True

    def clear(self):
        """Delete every image file directly under the root.

        Only files whose extension this store knows how to write are removed,
        and only at the top level -- the storage directory may hold notes or
        sub-folders that are not ours to delete.
        """
        suffixes = set(MIME_EXTENSIONS.values())
        deleted = 0
        for path in self.root.iterdir():
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            self._guard(path).unlink()
            deleted += 1
        return deleted

    def exists(self, image_id):
        return self.path_for(image_id) is not None


_image_store: Optional[ImageStore] = None


def get_image_store() -> ImageStore:
    global _image_store
    if _image_store is None:
        _image_store = LocalImageStore()
    return _image_store


def reset_image_store() -> None:
    """Drop the cached store. Used by tests."""
    global _image_store
    _image_store = None
