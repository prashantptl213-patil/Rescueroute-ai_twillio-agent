"""Defensive HTTP response headers (pure ASGI).

A header the endpoint set itself is kept: the location-sharing page has its
own strict Content-Security-Policy, for example. Interactive API docs (only
outside production) load their assets from a CDN, so they get no CSP here.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

BASE_HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
    b"x-frame-options": b"DENY",
    b"cross-origin-opener-policy": b"same-origin",
    # Only the location-sharing page asks for the position; nothing needs camera or microphone.
    b"permissions-policy": b"geolocation=(self), camera=(), microphone=(), payment=()",
}
API_CSP = b"default-src 'none'; frame-ancestors 'none'"
NO_STORE_PREFIXES = ("/api/", "/l/", "/voice/", "/sms/")
DOCS_PATHS = ("/docs", "/openapi.json")


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                extra = dict(BASE_HEADERS)
                if not path.startswith(DOCS_PATHS):
                    extra[b"content-security-policy"] = API_CSP
                if path.startswith(NO_STORE_PREFIXES):
                    extra[b"cache-control"] = b"no-store"
                if self.hsts:
                    extra[b"strict-transport-security"] = b"max-age=31536000; includeSubDomains"
                headers.extend((name, value) for name, value in extra.items() if name not in present)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
