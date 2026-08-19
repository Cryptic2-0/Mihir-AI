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
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

# Image ids become filenames, so the character set is deliberately tight:
# no dots (which would make the extension lookup ambiguous), no separators,
# no traversal sequences.
IMAGE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

# Saves of one id are serialised through these -- see LocalImageStore.save. A
# fixed set of stripes rather than a lock per id: an id is a content hash and a
# full corpus has tens of thousands of them, so a dict keyed by id would be a
# lock table that only ever grows.
_SAVE_LOCK_STRIPES = tuple(threading.Lock() for _ in range(64))
_REPLACE_ATTEMPTS = 5


def _save_lock(image_id: str) -> threading.Lock:
    digest = hashlib.blake2b(image_id.encode("utf-8"), digest_size=2).digest()
    return _SAVE_LOCK_STRIPES[int.from_bytes(digest, "big") % len(_SAVE_LOCK_STRIPES)]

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
        filename = f"{image_id}{extension_for(mime_type)}"
        path = self._guard(self.root / filename)

        # Written beside the target under a unique name and renamed over it,
        # rather than opened in place. Two saves of the same id genuinely race:
        # an id is derived from the content hash, so one photograph submitted
        # twice in a batch is two concurrent writers of one path. Opened in
        # place that is a torn file on POSIX and an outright sharing violation
        # on Windows -- "the process cannot access the file because it is being
        # used by another process" -- which lost one of the two copies.
        #
        # The temp name uses a dash, not a dot: `path_for` globs `<id>.*`, and a
        # dotted temp would be matched and served as if it were the image.
        temp = self._guard(self.root / f"{image_id}-{uuid.uuid4().hex}.part")
        # Serialised per id, because on Windows `os.replace` is not enough on its
        # own: two threads renaming onto one destination is `[WinError 5] Access
        # is denied`, not a last-writer-wins. The lock is striped rather than one
        # per id -- a dict keyed by id would grow a lock per image for a corpus
        # of 59,000 -- so unrelated ids occasionally share one, which costs a
        # little contention and nothing else.
        with _save_lock(image_id):
            try:
                temp.write_bytes(data)
                # Atomic on POSIX; on Windows the one rename that replaces an
                # existing file rather than refusing. Retried because another
                # *process* on the same directory is still outside the lock, and
                # a virus scanner holding the destination open for a moment
                # looks identical.
                for attempt in range(_REPLACE_ATTEMPTS):
                    try:
                        os.replace(temp, path)
                        break
                    except PermissionError:
                        if attempt == _REPLACE_ATTEMPTS - 1:
                            raise
                        time.sleep(0.02 * (attempt + 1))
            except BaseException:
                temp.unlink(missing_ok=True)
                raise

        # Replacing an image may change its format, so drop any copy left under
        # a different extension. After the rename, never before it: `delete`
        # resolves through the same glob and would take the new file with it.
        for stale in sorted(self.root.glob(f"{image_id}.*")):
            if stale.name != filename and stale.suffix.lower() in set(MIME_EXTENSIONS.values()):
                try:
                    self._guard(stale).unlink()
                except OSError:  # pragma: no cover - another thread got there first
                    pass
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
