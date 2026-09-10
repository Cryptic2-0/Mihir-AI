"""Where an image can actually be fetched.

There is one answer, and it is the link the image was ingested from. This
service keeps no bytes -- see app/core/image_id.py -- so it has no file route to
point at and nothing to serve from one. The `source_url` recorded on every
vector and in `image_urls` is the copy.
"""
from typing import Any, Dict, Optional


def viewable_url(metadata: Optional[Dict[str, Any]]) -> Optional[str]:
    """The link a vector was ingested from, or None when it records none.

    `None` rather than a placeholder: a vector written without a source URL is
    one whose picture this service cannot show, and saying so is more use than a
    route that would 404.
    """
    url = (metadata or {}).get("source_url")
    return url.strip() if isinstance(url, str) and url.strip() else None
