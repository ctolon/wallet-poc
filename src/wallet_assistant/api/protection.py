"""Limits on request bodies and security headers. Plain ASGI, so streams pass through untouched."""

from __future__ import annotations

import json
from typing import Any

HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
    (b"cache-control", b"no-store"),
]
API_POLICY = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")


class Protection:
    def __init__(
        self, app: Any, max_body: int, uploads: dict[str, int], headers: dict[str, str] | None = None
    ) -> None:
        self._app, self._max_body, self._uploads = app, max_body, uploads
        self._own = {k.lower().encode(): v.encode() for k, v in (headers or {}).items()}

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        limit = self._uploads.get(scope["path"].rstrip("/"), self._max_body)
        started, refused, received = False, False, 0

        async def limited() -> Any:
            # Counted while it arrives: the length header is optional and the body is read before authentication.
            nonlocal received, refused
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit and not started:
                refused = True
                return {"type": "http.disconnect"}
            return message

        async def guarded(message: Any) -> None:
            nonlocal started
            if refused and not started:
                return  # whatever the application makes of the cut-off body, the answer is 413
            if message["type"] == "http.response.start":
                started = True
                present = {k.lower() for k, _ in message["headers"]}
                standard = HEADERS if scope["path"].startswith("/docs") else [*HEADERS, API_POLICY]
                extra = [(k, v) for k, v in {**dict(standard), **self._own}.items() if v]
                message["headers"] = [*message["headers"], *(h for h in extra if h[0] not in present)]
            await send(message)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        refused = length.isdigit() and int(length) > limit
        if not refused:
            try:
                await self._app(scope, limited, guarded)
            except Exception:
                if not refused:
                    raise
        if refused:
            refused = False
            body = {"type": "about:blank", "title": "payload_too_large", "status": 413, "detail": "the request is too large"}  # fmt: skip
            head = [(b"content-type", b"application/problem+json"), (b"connection", b"close")]
            await guarded({"type": "http.response.start", "status": 413, "headers": head})
            await send({"type": "http.response.body", "body": json.dumps(body).encode()})
