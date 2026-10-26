"""Server-side CAS verification and the console's administrator boundary.

CAS ProfileController validates X-USER-AUTH and returns AccountMeDto directly.
No claim decoded from a caller's JWT is an authorization input here.
"""
from dataclasses import dataclass
from functools import lru_cache
import ssl
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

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
    if response.status_code in {401, 403}:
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


def get_principal(request: Request) -> CASPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, CASPrincipal) or principal.role not in ADMIN_ROLES:
        raise HTTPException(401, "Verified administrator identity is required")
    return principal


class CASAuthMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        path = scope["path"]
        root_path = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        # CORS preflight has no credentials and performs no application action.
        preflight = (
            request.method == "OPTIONS" and "origin" in request.headers
            and "access-control-request-method" in request.headers
        )
        liveness = request.method in {"GET", "HEAD"} and (
            path == "/v1/health" or (path == "/health" and not request.url.query)
        )
        protected = (
            path == "/api" or path.startswith("/api/")
            or path == "/v1" or path.startswith("/v1/") or path == "/health"
        )
        if protected and not liveness and not preflight:
            try:
                request.state.principal = await authenticate_request(request)
            except HTTPException as exc:
                await JSONResponse(
                    {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers,
                )(scope, receive, send)
                return
        await self.app(scope, receive, send)
