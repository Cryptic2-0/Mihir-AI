"""Who may decide about a photo: a CAS administrator, verified on the server.

**Only the approvals ask.** Approving or upholding a review, reopening one, and
ticking, crossing or clearing a pair on the console are the decisions that let a
photo past the stage gate or close it, and each of those routes takes
`Depends(get_principal)`. Nothing else in the service asks for a login: the
Retail CRM app files its visits into the CRM database as it always has, the feeder
reads them from there, and the queues, the intake endpoints and every screen that
only reads run as they did before 26 October. tests/test_auth.py pins the exact
list of routes.

ADMIN and SUPER_ADMIN only. The console sends its CAS token as `Authorization:
Bearer`; it is checked against this environment's CAS `/v1/profile/me` (sent as
`X-USER-AUTH`), and the role and username come from CAS's answer -- no claim the
caller decoded or typed is trusted. The reviewer recorded on a decision is that
username.

It fails closed: no `CAS_PROFILE_URL` (`py-image-analysis.v1.casProfileUrl`), or
CAS unreachable, is a 503 on the approvals and nothing else.
"""
from dataclasses import dataclass
from functools import lru_cache
import ssl
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.config import Settings, get_settings


ADMIN_ROLES = frozenset({"ADMIN", "SUPER_ADMIN"})


@dataclass(frozen=True)
class CASPrincipal:
    username: str
    role: str


def _profile_url(settings: Settings) -> str:
    url = settings.cas_profile_url.strip()
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "https" and parsed.hostname
            and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment
            and parsed.path.rstrip("/").endswith("/v1/profile/me")
            and parsed.port != 0
        )
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(503, "CAS authentication is not configured")
    return url


@lru_cache(maxsize=4)
def _tls_context(cafile: str | None) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=cafile)


async def authenticate_cas_token(token: str, settings: Settings) -> CASPrincipal:
    """Verify with this environment's configured CAS; never follow redirects."""
    url = _profile_url(settings)
    try:
        verify = await run_in_threadpool(_tls_context, settings.cas_ca_bundle or None)
        async with httpx.AsyncClient(
            timeout=settings.cas_timeout_seconds, verify=verify,
            follow_redirects=False, trust_env=False,
        ) as client:
            response = await client.get(url, headers={"X-USER-AUTH": token})
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise HTTPException(503, "CAS authentication is unavailable") from exc
    # 421 is how stage CAS answers a bad or expired token ("Invalid token", code
    # 1001). A login problem is a 401 here, never "CAS is unavailable".
    if response.status_code in {401, 403, 421}:
        raise HTTPException(401, "Invalid or expired CAS token", headers={"WWW-Authenticate": "Bearer"})
    if response.status_code != 200:
        raise HTTPException(503, "CAS authentication is unavailable")
    try:
        profile = response.json()
        username = profile.get("username") if isinstance(profile, dict) else None
        role = profile.get("roleKey") if isinstance(profile, dict) else None
    except ValueError as exc:
        raise HTTPException(503, "CAS returned an invalid profile") from exc
    if not isinstance(username, str) or not username.strip():
        raise HTTPException(503, "CAS returned an invalid profile")
    if not isinstance(role, str) or role not in ADMIN_ROLES:
        raise HTTPException(403, "Administrator access is required")
    return CASPrincipal(username=username.strip(), role=role)


async def authenticate_request(request: Request) -> CASPrincipal:
    settings = get_settings()
    # A missing deployment setting must not create an unauthenticated mode.
    _profile_url(settings)
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1:
        raise HTTPException(401, "A CAS bearer token is required", headers={"WWW-Authenticate": "Bearer"})
    parts = authorization[0].split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "A CAS bearer token is required", headers={"WWW-Authenticate": "Bearer"})
    return await authenticate_cas_token(parts[1], settings)


async def get_principal(request: Request) -> CASPrincipal:
    """The CAS administrator behind an approval: the dependency every approval
    route takes, and the only place a login is asked for. Verified once per
    request, then kept on `request.state`."""
    principal = getattr(request.state, "principal", None)
    if isinstance(principal, CASPrincipal) and principal.role in ADMIN_ROLES:
        return principal
    principal = await authenticate_request(request)
    request.state.principal = principal
    return principal
