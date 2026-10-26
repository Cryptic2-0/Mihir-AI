"""CAS boundary tests use only an in-process HTTP transport, never live CAS."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.core import auth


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
def protected_client(cas_settings, cas_response):
    app = FastAPI()
    app.add_middleware(auth.CASAuthMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_headers=["*"], allow_methods=["*"])

    @app.api_route("/api/v1/data", methods=["GET", "POST"])
    @app.get("/v1/ready")
    def data(principal=Depends(auth.get_principal)):
        return {"username": principal.username, "role": principal.role}

    @app.get("/health")
    @app.get("/v1/health")
    def health():
        return {"status": "ok"}

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("role", ["ADMIN", "SUPER_ADMIN"])
def test_trusted_profile_controls_role_and_identity(protected_client, cas_response, role):
    reply, calls = cas_response
    reply["body"]["roleKey"] = role
    response = protected_client.post("/api/v1/data", headers={"Authorization": "Bearer opaque-token"},
                                     json={"reviewer": "forged", "role": "SUPER_ADMIN"})
    assert response.status_code == 200
    assert response.json() == {"username": "EMP_VERIFIED", "role": role}
    assert calls[0].headers["X-USER-AUTH"] == "opaque-token"
    assert str(calls[0].url) == "https://cas.example.invalid/v1/profile/me"


@pytest.mark.parametrize("role", ["DIRECTOR", "HO", "AGM", "ADMIN_SUPPORT", "EMPLOYEE", "admin", None, ["ADMIN"]])
def test_non_admin_denied(protected_client, cas_response, role):
    cas_response[0]["body"]["roleKey"] = role
    assert protected_client.get("/api/v1/data", headers={"Authorization": "Bearer token"}).status_code == 403


@pytest.mark.parametrize("header", [None, "", "Basic token", "Bearer", "Bearer token extra"])
def test_missing_or_malformed_token(protected_client, cas_response, header):
    response = protected_client.get("/api/v1/data", headers={} if header is None else {"Authorization": header})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert not cas_response[1]


@pytest.mark.parametrize("url", ["", "http://cas.invalid/v1/profile/me", "https://cas.invalid/other",
                                  "https://user:secret@cas.invalid/v1/profile/me"])
def test_bad_or_missing_config_fails_closed(protected_client, cas_settings, cas_response, url):
    cas_settings.cas_profile_url = url
    assert protected_client.get("/api/v1/data", headers={"Authorization": "Bearer token"}).status_code == 503
    assert not cas_response[1]


@pytest.mark.parametrize("status, expected", [(401, 401), (403, 401), (500, 503), (429, 503), (302, 503)])
def test_cas_failures_and_redirects_fail_closed(protected_client, cas_response, status, expected):
    cas_response[0].update(status=status, headers={"Location": "https://elsewhere.invalid/v1/profile/me"})
    assert protected_client.get("/api/v1/data", headers={"Authorization": "Bearer token"}).status_code == expected
    assert len(cas_response[1]) == 1


def test_cas_timeout_is_unavailable(protected_client, cas_response):
    cas_response[0]["error"] = httpx.ReadTimeout("unavailable")
    assert protected_client.get("/api/v1/data", headers={"Authorization": "Bearer token"}).status_code == 503


@pytest.mark.parametrize("body", [{}, [], {"username": "", "roleKey": "ADMIN"}, {"username": 1, "roleKey": "ADMIN"}])
def test_malformed_profile_cannot_authenticate(protected_client, cas_response, body):
    cas_response[0]["body"] = body
    assert protected_client.get("/api/v1/data", headers={"Authorization": "Bearer token"}).status_code == 503


def test_only_minimal_liveness_is_public(protected_client, cas_response):
    for path in ("/health", "/v1/health"):
        assert protected_client.get(path).status_code == 200
    for path in ("/health?deep=true", "/v1/ready", "/api/v1/unknown", "/v1/unknown"):
        assert protected_client.get(path).status_code == 401
    assert not cas_response[1]


def test_cors_preflight_and_errors(protected_client):
    response = protected_client.options("/api/v1/data", headers={
        "Origin": "https://console.invalid", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization",
    })
    assert response.status_code == 200
    denied = protected_client.get("/api/v1/data", headers={"Origin": "https://console.invalid"})
    assert denied.status_code == 401
    assert denied.headers["access-control-allow-origin"] == "*"


def test_main_application_installs_authentication():
    from app.main import create_app

    app = create_app()
    assert any(middleware.cls is auth.CASAuthMiddleware for middleware in app.user_middleware)


def test_mounted_api_keeps_the_same_auth_boundary(protected_client):
    parent = FastAPI()
    parent.mount("/service", protected_client.app)
    with TestClient(parent) as client:
        assert client.get("/service/api/v1/data").status_code == 401
        response = client.get("/service/api/v1/data", headers={"Authorization": "Bearer token"})
        assert response.status_code == 200
        assert response.json()["username"] == "EMP_VERIFIED"
