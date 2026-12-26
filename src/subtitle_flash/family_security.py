"""FAM-04: shared local-service security baseline for the desktop projects."""
from __future__ import annotations

import json
from typing import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
MAX_BODY_BYTES = 0  # endpoint-specific limits stay in each project


def _origin_matches(origin: str, host: str) -> bool:
    if not origin or not host:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return parsed.netloc.lower() == host.lower()


class LocalSecurityMiddleware:
    """Reject cross-site writes and add conservative headers to every response.

    Requests from CLI/tests without an ``Origin`` header remain allowed; browser
    writes must either match ``Host`` or be listed explicitly in
    ``allowed_origins``.
    """

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str] = ()) -> None:
        self.app = app
        self.allowed_origins = {item.rstrip("/") for item in allowed_origins}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        method = str(scope.get("method", "GET")).upper()
        if method not in SAFE_METHODS:
            origin = (headers.get("origin") or "").rstrip("/")
            host = headers.get("host", "")
            cross_site = headers.get("sec-fetch-site", "").lower() == "cross-site"
            if cross_site or (origin and origin not in self.allowed_origins and not _origin_matches(origin, host)):
                body = json.dumps(
                    {"detail": {"code": "CROSS_ORIGIN_BLOCKED", "message": "跨源写操作已被拒绝"}},
                    ensure_ascii=False,
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(body)).encode("ascii")),
                            *[(key.lower().encode("latin-1"), value.encode("latin-1")) for key, value in SECURITY_HEADERS.items()],
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                mutable = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    mutable.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def install_local_security(app: ASGIApp, allowed_origins: Iterable[str] = ()) -> None:
    app.add_middleware(LocalSecurityMiddleware, allowed_origins=tuple(allowed_origins))


__all__ = ["LocalSecurityMiddleware", "SECURITY_HEADERS", "install_local_security"]
