"""CAS on the approvals, and only there. In-process HTTP transport, never live CAS.

A CAS administrator (ADMIN or SUPER_ADMIN) is required to DECIDE something about a
photo: approve or uphold a review, reopen one, tick or cross a pair, or take the
tick off. Everything else runs as it did before 26 October -- the feeder reads the
CRM's visits from its database, the queues need no login, and the console's other
screens are open to any employee it signs in.
"""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.core import auth

# Every route a person decides a photo on, and nothing else.
APPROVAL_ROUTES = {
    ("POST", "/api/v1/review/{image_id}"),
    ("POST", "/api/v1/review/{image_id}/reopen"),
    ("POST", "/api/v1/compare/{comparison_id}/approve"),
    ("DELETE", "/api/v1/compare/{comparison_id}/approve"),
}


@pytest.fixture
def cas_settings(monkeypatch):
    settings = SimpleNamespace(
        cas_profile_url="https://cas.example.invalid/v1/profile/me",
        cas_timeout_seconds=1, cas_ca_bundle=None,
    )
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    return settings


@pytest.fixture
def cas_response(monkeypatch):
    requests = []
    reply = {"status": 200, "body": {"username": "EMP_VERIFIED", "roleKey": "ADMIN"}}

    def handle(request):
        requests.append(request)
        if "error" in reply:
            raise reply["error"]
        return httpx.Response(reply["status"], json=reply["body"], headers=reply.get("headers"))

    client = httpx.AsyncClient
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **kwargs: client(
        **kwargs, transport=httpx.MockTransport(handle),
    ))
    return reply, requests


@pytest.fixture
def approval_client(cas_settings, cas_response):
    """One approval route and one ordinary route, wired the way the real ones are."""
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_headers=["*"], allow_methods=["*"])

    @app.post("/api/v1/approve")
    def approve(principal=Depends(auth.get_principal)):
        return {"username": principal.username, "role": principal.role}

    @app.get("/api/v1/data")
    def data():
        return {"status": "ok"}

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("role", ["ADMIN", "SUPER_ADMIN"])
def test_trusted_profile_controls_role_and_identity(approval_client, cas_response, role):
    reply, calls = cas_response
    reply["body"]["roleKey"] = role
    response = approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer opaque-token"},
                                    json={"reviewer": "forged", "role": "SUPER_ADMIN"})
    assert response.status_code == 200
    assert response.json() == {"username": "EMP_VERIFIED", "role": role}
    assert calls[0].headers["X-USER-AUTH"] == "opaque-token"
    assert str(calls[0].url) == "https://cas.example.invalid/v1/profile/me"


@pytest.mark.parametrize("role", ["DIRECTOR", "HO", "AGM", "ADMIN_SUPPORT", "EMPLOYEE", "admin", None, ["ADMIN"]])
def test_non_admin_cannot_approve(approval_client, cas_response, role):
    cas_response[0]["body"]["roleKey"] = role
    assert approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer token"}).status_code == 403


@pytest.mark.parametrize("header", [None, "", "Basic token", "Bearer", "Bearer token extra"])
def test_missing_or_malformed_token(approval_client, cas_response, header):
    response = approval_client.post("/api/v1/approve",
                                    headers={} if header is None else {"Authorization": header})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert not cas_response[1]


@pytest.mark.parametrize("url", ["", "http://cas.invalid/v1/profile/me", "https://cas.invalid/other",
                                  "https://user:secret@cas.invalid/v1/profile/me"])
def test_bad_or_missing_config_fails_closed(approval_client, cas_settings, cas_response, url):
    cas_settings.cas_profile_url = url
    assert approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer token"}).status_code == 503
    assert not cas_response[1]


@pytest.mark.parametrize("status, expected", [(401, 401), (403, 401), (421, 401), (500, 503), (429, 503), (302, 503)])
def test_cas_failures_and_redirects_fail_closed(approval_client, cas_response, status, expected):
    """421 is what stage CAS actually answers for a bad or expired token ("Invalid
    token", code 1001, checked 27 October): a login problem, not CAS being down."""
    cas_response[0].update(status=status, headers={"Location": "https://elsewhere.invalid/v1/profile/me"})
    assert approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer token"}).status_code == expected
    assert len(cas_response[1]) == 1


def test_cas_timeout_is_unavailable(approval_client, cas_response):
    cas_response[0]["error"] = httpx.ReadTimeout("unavailable")
    assert approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer token"}).status_code == 503


@pytest.mark.parametrize("body", [{}, [], {"username": "", "roleKey": "ADMIN"}, {"username": 1, "roleKey": "ADMIN"}])
def test_malformed_profile_cannot_authenticate(approval_client, cas_response, body):
    cas_response[0]["body"] = body
    assert approval_client.post("/api/v1/approve", headers={"Authorization": "Bearer token"}).status_code == 503


def test_a_route_that_decides_nothing_asks_for_no_login(approval_client, cas_settings, cas_response):
    """Not even when CAS is unconfigured: only an approval needs it."""
    cas_settings.cas_profile_url = ""
    assert approval_client.get("/api/v1/data").status_code == 200
    assert not cas_response[1]


def test_a_refused_approval_still_carries_cors_headers(approval_client):
    denied = approval_client.post("/api/v1/approve", headers={"Origin": "https://console.invalid"})
    assert denied.status_code == 401
    assert denied.headers["access-control-allow-origin"] == "*"


def _routes_needing_a_login(routes, prefix=""):
    """(method, path) of every route in the real app that asks for the principal."""
    def calls(dependant):
        for dependency in dependant.dependencies:
            yield dependency.call
            yield from calls(dependency)

    found = set()
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            context = getattr(route, "include_context", None)
            found |= _routes_needing_a_login(included.routes, prefix + (getattr(context, "prefix", "") or ""))
        elif hasattr(route, "dependant") and any(c is auth.get_principal for c in calls(route.dependant)):
            found |= {(method, prefix + route.path) for method in route.methods}
    return found


def test_exactly_the_approvals_need_a_cas_administrator():
    """The feeder, the queues, intake from the CRM app and every screen that only
    reads run without a login. A route added later that decides something about a
    photo belongs in APPROVAL_ROUTES, and nothing else does."""
    from app.main import create_app

    app = create_app()
    assert _routes_needing_a_login(app.routes) == APPROVAL_ROUTES
    assert not any("CAS" in getattr(m.cls, "__name__", "") for m in app.user_middleware)
