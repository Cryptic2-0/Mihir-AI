"""Download image bytes from a URL.

The main API accepts a picture either as an upload or as a link (the visit
selfies live in S3, so a link is what the calling system already has). Uploads
are handled by `app.core.uploads`; this is the other half.

Fetching a caller-supplied URL means the server makes a request on the caller's
behalf, so the host is checked before every hop: scheme, an optional allow-list,
and -- unless switched off -- a rejection of any address that is not globally
routable, which is what stops a request for `http://169.254.169.254/` or
`http://localhost:8000/` from being answered out of the internal network.
"""
import asyncio
import io
import ipaddress
import logging
import socket
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from PIL import Image
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.uploads import UploadValidationError

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 64 * 1024

# Only the formats the image store knows how to write back out. Anything else
# is refused here rather than saved under a ".bin" that no browser will render.
_PIL_FORMAT_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
}


class ImageFetchError(UploadValidationError):
    """Raised when a URL could not be turned into usable image bytes.

    Subclasses `UploadValidationError` so a caller that already handles a bad
    upload handles a bad link the same way: both are the client's problem, and
    both are a 400.
    """


def parse_urls(raw: Optional[str]) -> List[str]:
    """Split the `urls` form field into a list.

    Accepts a JSON array, or the looser thing people actually paste: URLs
    separated by commas, newlines or spaces. A URL never contains any of those
    unescaped, so the split is unambiguous.
    """
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        import json

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            raise ImageFetchError("urls looked like a JSON array but would not parse") from None
        if not isinstance(parsed, list) or not all(isinstance(u, str) for u in parsed):
            raise ImageFetchError("urls as JSON must be an array of strings")
        return [u.strip() for u in parsed if u.strip()]

    for separator in (",", "\n", "\r", "\t"):
        text = text.replace(separator, " ")
    return [part for part in text.split(" ") if part]


def sniff_mime(data: bytes) -> str:
    """Decide the MIME type from the bytes themselves.

    S3 hands a lot of these objects back as `binary/octet-stream`, so the
    declared header cannot be trusted to name the format.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
    except Exception:
        raise ImageFetchError("The downloaded bytes are not a readable image") from None
    mime = _PIL_FORMAT_MIME.get(fmt)
    if mime is None:
        raise ImageFetchError(f"Unsupported image format '{fmt or 'unknown'}'")
    return mime


def _resolve_and_guard(host: str, block_private: bool = True) -> List[str]:
    """Resolve once and return only the addresses that were checked."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ImageFetchError(f"Could not resolve host '{host}'") from None

    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if block_private and not address.is_global:
            raise ImageFetchError(
                f"Refusing to fetch '{host}': it resolves to the non-public address {address}"
            )
        if str(address) not in addresses:
            addresses.append(str(address))
    if not addresses:
        raise ImageFetchError(f"Could not resolve host '{host}'")
    return addresses


class _PinnedTransport(httpx.AsyncBaseTransport):
    """Connect to checked numeric addresses, retaining the URL's HTTP/TLS host.

    HTTPX/httpcore's `sni_hostname` extension controls both SNI and certificate
    hostname verification. Host stays on the original request. Keepalive is
    disabled so different names sharing an IP never reuse one another's TLS
    connection after the URL host is replaced with that IP.
    """

    def __init__(self, verify, block_private: bool):
        self._block_private = block_private
        self._transport = httpx.AsyncHTTPTransport(
            verify=verify, trust_env=False,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = guard_url(str(request.url))
        addresses = await run_in_threadpool(_resolve_and_guard, host, self._block_private)
        for index, address in enumerate(addresses):
            pinned = httpx.Request(
                request.method, request.url.copy_with(host=address),
                headers=request.headers, stream=request.stream,
                extensions={**request.extensions, "sni_hostname": request.url.raw_host.decode("ascii")},
            )
            try:
                return await self._transport.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(addresses) - 1:
                    raise
        raise ImageFetchError(f"Could not resolve host '{host}'")  # defensive

    async def aclose(self) -> None:
        await self._transport.aclose()


def guard_url(url: str) -> str:
    """Validate one URL before it is requested. Returns the host."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ImageFetchError(
            f"Unsupported URL scheme '{parsed.scheme or 'none'}': only http and https are fetched"
        )
    host = parsed.hostname
    if not host:
        raise ImageFetchError(f"URL has no host: {url}")

    settings = get_settings()
    allowed = [h.strip().lower() for h in (settings.image_fetch_allowed_hosts or "").split(",") if h.strip()]
    if allowed:
        lowered = host.lower()
        if not any(lowered == entry or lowered.endswith("." + entry) for entry in allowed):
            raise ImageFetchError(f"Host '{host}' is not in IMAGE_FETCH_ALLOWED_HOSTS")

    return host


def _decoy_photo(url: str) -> Optional[Tuple[bytes, str]]:
    """The bytes behind a `decoy://` link, or None if it is not one.

    Imported inside the function: `decoy_db` reaches the record database, and
    this module is used by paths that have none configured.
    """
    try:
        from app.core.decoy_db import photo_dh_id
    except Exception:  # pragma: no cover - the record layer is optional
        return None
    dh_id = photo_dh_id(url)
    if dh_id is None:
        return _crm_decoy_photo(url)
    from app.core.decoy_db import get_decoy_store

    data, mime = get_decoy_store().photo(dh_id)
    if not data:
        raise ImageFetchError(
            f"Decoy upload {dh_id} was filed as a file, but its photograph is no longer stored."
        )
    return data, (mime or "image/jpeg")


def _crm_decoy_photo(url: str) -> Optional[Tuple[bytes, str]]:
    """The bytes behind a decoy the Decoy screen filed into the CRM, or None.

    Its CRM row links to this service's own photo route, and the bytes are on our
    row (`app/core/decoy_crm.py`) -- read from there for the reason `decoy://` is.
    Only the exact link that store wrote; a cheap pattern test first, so an S3
    link never reaches the database.
    """
    try:
        from app.core.decoy_crm import get_decoy_crm_store, upload_id_of
    except Exception:  # pragma: no cover - the record layer is optional
        return None
    if upload_id_of(url) is None:
        return None
    return get_decoy_crm_store().photo_for_link(url)


async def fetch_image(url: str) -> Tuple[bytes, str]:
    """Fetch within one deadline covering DNS, connections and the whole body."""
    settings = get_settings()
    try:
        async with asyncio.timeout(settings.image_fetch_timeout_seconds):
            return await _fetch_image(url, settings)
    except TimeoutError:
        # Do not include signed URLs or underlying network exception text.
        raise ImageFetchError("Could not download the image: timeout") from None


async def _fetch_image(url: str, settings) -> Tuple[bytes, str]:
    """Download an image and return (bytes, mime_type).

    Redirects are followed by hand rather than by httpx, because each new
    location is a new host that has to pass the same checks -- an allow-listed
    URL that 302s to `http://127.0.0.1/` must not be followed.
    """
    max_bytes = settings.max_upload_bytes
    verify = settings.ssl_ca_bundle or settings.ssl_verify

    current = (url or "").strip()
    if not current:
        raise ImageFetchError("Empty URL")

    # A decoy filed as a FILE rather than a link. Read straight out of the row
    # instead of over HTTP: the alternative is this service fetching itself on
    # loopback, which the private-address guard below exists to refuse -- and
    # relaxing that guard so one feature can reach itself would give every
    # caller-supplied URL the same reach. See `app/core/decoy_db.py`.
    local = await run_in_threadpool(_decoy_photo, current)
    if local is not None:
        return local

    # Loading trust roots reads files and builds the SSL context synchronously.
    transport = await run_in_threadpool(_PinnedTransport, verify, settings.image_fetch_block_private)
    async with httpx.AsyncClient(
        timeout=settings.image_fetch_timeout_seconds, follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as client:
        for _ in range(settings.image_fetch_max_redirects + 1):
            declared = ""
            chunks: List[bytes] = []
            total = 0
            redirect_to: Optional[str] = None
            try:
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise ImageFetchError(f"{current} redirected without a Location header")
                        redirect_to = str(response.url.join(location))
                    elif response.status_code != 200:
                        raise ImageFetchError(f"{current} returned HTTP {response.status_code}")
                    else:
                        declared = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                        async for chunk in response.aiter_bytes(_CHUNK_SIZE):
                            total += len(chunk)
                            if total > max_bytes:
                                raise ImageFetchError(
                                    f"{current} exceeds the maximum download size of "
                                    f"{max_bytes // (1024 * 1024)} MB"
                                )
                            chunks.append(chunk)
            except httpx.HTTPError as exc:
                # Never echo the exception text: a URL may carry a signed query.
                raise ImageFetchError(
                    f"Could not download the image: {type(exc).__name__}"
                ) from None

            if redirect_to is not None:
                current = redirect_to
                continue

            if total == 0:
                raise ImageFetchError(f"{current} returned an empty body")

            data = b"".join(chunks)
            # The declared type only wins when it names a format we can store;
            # otherwise the bytes decide.
            mime_type = declared if declared in _PIL_FORMAT_MIME.values() else sniff_mime(data)
            return data, mime_type

    raise ImageFetchError(f"Too many redirects fetching {url}")
