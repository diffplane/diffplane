"""Every response carries the browser security headers; HSTS only over HTTPS."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from core import security_headers
from core.settings import settings


def _client():
    app = FastAPI()
    security_headers.install(app)
    app.get("/ok")(lambda: {"ok": True})
    app.get("/own")(lambda: JSONResponse({}, headers={"X-Frame-Options": "SAMEORIGIN"}))
    return TestClient(app)


def test_headers_on_every_response(monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", False)
    c = _client()
    for path, status in (("/ok", 200), ("/missing", 404)):
        r = c.get(path)
        assert r.status_code == status
        for name, value in security_headers.SECURITY_HEADERS.items():
            assert r.headers[name] == value
        assert "strict-transport-security" not in r.headers
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_a_route_may_set_its_own_value(monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", False)
    assert _client().get("/own").headers["x-frame-options"] == "SAMEORIGIN"


def test_hsts_when_served_over_https(monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    assert _client().get("/ok").headers["strict-transport-security"] == security_headers.HSTS
