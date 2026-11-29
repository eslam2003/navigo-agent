"""app/api: security headers, CORS closed, body-size limit, no docs in production."""

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.core.config import get_settings


@pytest.fixture
def client_for(monkeypatch):
    def make(env="production", **extra):
        monkeypatch.setenv("APP_ENV", env)
        for k, v in extra.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        app = create_app()
        return TestClient(app)

    yield make
    get_settings.cache_clear()


def test_security_headers_and_no_server_header(client_for):
    r = client_for().get("/healthz")
    assert r.status_code == 200
    h = r.headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert "default-src 'none'" in h["content-security-policy"]
    assert h["strict-transport-security"].startswith("max-age=")
    assert "server" not in h


def test_no_docs_in_production_but_in_local(client_for):
    prod = client_for("production")
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert prod.get(path).status_code == 404
    assert client_for("local").get("/docs").status_code == 200


def test_cors_closed_by_default(client_for):
    r = client_for().get("/healthz", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    pre = client_for().options(
        "/healthz",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in pre.headers


def test_cors_allows_only_listed_origins(client_for):
    c = client_for(API_CORS_ORIGINS='["https://admin.navigo.example"]')
    ok = c.get("/healthz", headers={"Origin": "https://admin.navigo.example"})
    assert ok.headers["access-control-allow-origin"] == "https://admin.navigo.example"
    bad = c.get("/healthz", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_request_body_limit(monkeypatch):
    from fastapi import Request

    monkeypatch.setenv("API_MAX_BODY_BYTES", "1024")
    get_settings.cache_clear()
    app = create_app()

    @app.post("/echo")
    async def echo(request: Request) -> dict:
        return {"n": len(await request.body())}

    c = TestClient(app)
    assert c.post("/echo", content=b"x" * 500).json() == {"n": 500}
    r = c.post("/echo", content=b"x" * 2048)
    assert r.status_code == 413 and r.headers["x-frame-options"] == "DENY"

    def chunks():  # no Content-Length: the streamed body is counted
        yield b"x" * 800
        yield b"x" * 800

    assert c.post("/echo", content=chunks()).status_code == 413
    get_settings.cache_clear()
