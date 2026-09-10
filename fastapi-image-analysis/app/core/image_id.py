"""What an image is called, and how that name is derived.

This service does not keep the bytes. Every image it indexes came from an S3
link, that link is recorded on the vector and in the URL log, and the link is
the copy -- so there is nothing on this disk to name a file after and nothing to
serve. What is left of the old storage module is the naming itself, which is
still needed everywhere: an id is a hash of the image's own content, which is
what makes the same photograph arriving from two different links deduplicate to
one vector, and is the whole mechanism the duplicate check rests on.

The character set stays tight even though ids are no longer filenames. They are
still interpolated into vector ids, log keys and URL paths, and "letters, digits,
underscore and hyphen" is a cheap invariant to keep rather than to re-establish
at each of those boundaries.
"""
import hashlib
import re

IMAGE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

__all__ = [
    "IMAGE_ID_PATTERN",
    "InvalidImageIdError",
    "content_id",
    "validate_image_id",
]


class InvalidImageIdError(ValueError):
    """Raised when an image id is not one this service will accept."""


def validate_image_id(image_id: str) -> str:
    if not IMAGE_ID_PATTERN.match(image_id or ""):
        raise InvalidImageIdError(
            "image_id must be 1-128 characters of letters, digits, underscore "
            "or hyphen, and start with a letter or digit"
        )
    return image_id


def content_id(data: bytes, prefix: str = "img") -> str:
    """Derive a stable id from the image bytes, so the same picture is one row."""
    return f"{prefix}-{hashlib.sha256(data).hexdigest()[:32]}"
