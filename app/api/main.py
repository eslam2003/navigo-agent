"""FastAPI service (internal). Secure defaults; real endpoints arrive with Phase 7/8.

    uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000

- Bind to 127.0.0.1 only (behind an HTTPS reverse proxy in production).
- Security headers on every response, CORS closed unless API_CORS_ORIGINS lists origins.
- Request bodies capped at API_MAX_BODY_BYTES (413), checked on Content-Length AND on the
  streamed body (chunked requests have no Content-Length).
- No /docs, /redoc or /openapi.json outside APP_ENV=local; debug is always off.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.startup import enforce_startup

SECURITY_HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer",
    b"content-security-policy": b"default-src 'none'; frame-ancestors 'none'",
    b"permissions-policy": b"geolocation=(), camera=(), microphone=()",
    b"cross-origin-opener-policy": b"same-origin",
    b"cache-control": b"no-store",
}
HSTS = (b"strict-transport-security", b"max-age=63072000; includeSubDomains")


class SecurityMiddleware:
    """Pure ASGI: body-size limit + security headers (no BaseHTTPMiddleware buffering)."""

    def __init__(self, app: ASGIApp, max_body: int, hsts: bool):
        self.app, self.max_body, self.hsts = app, max_body, hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope.get("headers", [])).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_body):
            await self._reject(send)
            return

        received = 0
        too_big = False

        async def limited_receive() -> Message:
            nonlocal received, too_big
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > self.max_body:
                    too_big = True
                    raise ValueError("request body too large")
            return msg

        async def secured_send(msg: Message) -> None:
            if msg["type"] == "http.response.start":
                headers = [h for h in msg.get("headers", []) if h[0] != b"server"]
                headers += list(SECURITY_HEADERS.items())
                if self.hsts:
                    headers.append(HSTS)
                msg = {**msg, "headers": headers}
            await send(msg)

        try:
            await self.app(scope, limited_receive, secured_send)
        except ValueError:
            if not too_big:
                raise
            await self._reject(send)

    async def _reject(self, send: Send) -> None:
        body = b'{"detail":"request body too large"}'
        headers = [(b"content-type", b"application/json"), *SECURITY_HEADERS.items()]
        await send({"type": "http.response.start", "status": 413, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def create_app() -> FastAPI:
    s = get_settings()
    enforce_startup("api", s)
    local = s.app_env == "local"
    app = FastAPI(
        title="NaviGo API",
        debug=False,
        docs_url="/docs" if local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if local else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.api_cors_origins,  # [] = no cross-origin access at all
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(SecurityMiddleware, max_body=s.api_max_body_bytes, hsts=not local)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    return app


app = create_app()
