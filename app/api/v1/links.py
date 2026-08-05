"""Builds the public links returned by the API."""
from typing import Optional

from fastapi import Request

from app.config import get_settings


def image_url(request: Request, image_id: str) -> str:
    """Absolute URL at which an image's bytes can be fetched.

    Prefers PUBLIC_BASE_URL when set, since behind a proxy the request's own
    host/scheme is the internal one and would produce unreachable links.
    """
    base = get_settings().public_base_url
    if base:
        return f"{base.rstrip('/')}/api/v1/images/{image_id}/file"
    return str(request.url_for("get_image_file", image_id=image_id))


def image_url_if_stored(request: Request, image_id: str, stored: bool) -> Optional[str]:
    """Only hand out a link when the bytes are actually there to serve."""
    return image_url(request, image_id) if stored else None


def viewable_url(request: Request, image_id: str, source_url: Optional[str], stored: bool) -> Optional[str]:
    """Where this image can actually be fetched.

    The main API does not keep a copy of what it downloads, so for anything it
    ingested the answer is the link it came from -- that is the whole reason the
    URL is recorded. The local file route is the fallback, for images that were
    uploaded (or ingested while STORE_IMAGE_FILES was on) and therefore do have
    bytes on our disk. `None` when neither exists.
    """
    if source_url:
        return source_url
    return image_url_if_stored(request, image_id, stored)
