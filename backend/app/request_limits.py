"""Request body size limits, applied before the body is read.

Every request body is capped. A request that says it is bigger than its route allows
(``Content-Length``) is refused before any of it is read; a body without a length, or one
that keeps coming past its stated length, is counted as it arrives and stopped at the cap.
Either way the answer is 413.

Caps follow what each route needs. Uploads sent as base64 JSON get room for their encoded
size (4/3 of the file) plus the rest of the request:

- job photos and signatures: 8 MB files (``field_models.MAX_ATTACHMENT_BYTES``)
- company logo: 2 MB files (``company_profile.LOGO_MAX_UPLOAD_BYTES``)
- customer and call imports: 3 MB files (``data_import.MAX_FILE_BYTES``)

Sign-in, password reset, email confirmation and invite routes take small forms only.
Everything else takes ordinary JSON.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from fastapi import FastAPI, HTTPException

KIB = 1024
MIB = 1024 * KIB

DEFAULT_LIMIT = 1 * MIB
SMALL_FORM_LIMIT = 64 * KIB

_COMPANY = r"^/api/v1/companies/[^/]+"

# (methods, path pattern, limit). The first match wins; anything else gets DEFAULT_LIMIT.
ROUTE_LIMITS: tuple[tuple[frozenset[str], re.Pattern[str], int], ...] = (
    (frozenset({"POST"}), re.compile(_COMPANY + r"/jobs/[^/]+/attachments/?$"), 12 * MIB),
    (frozenset({"PUT"}), re.compile(_COMPANY + r"/branding/logo/?$"), 3 * MIB),
    (
        frozenset({"POST"}),
        re.compile(_COMPANY + r"/(customers|calls)/import(/read|/preview)?/?$"),
        5 * MIB,
    ),
    (frozenset(), re.compile(r"^/api/v1/(auth|invites)(/|$)"), SMALL_FORM_LIMIT),
    # The website tow-request form: a few short fields.
    (frozenset(), re.compile(r"^/api/v1/public(/|$)"), 16 * KIB),
)

TOO_LARGE_DETAIL = "The request is too large."

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def limit_for(method: str, path: str) -> int:
    """The body cap, in bytes, for a request to ``path`` with ``method``."""
    for methods, pattern, limit in ROUTE_LIMITS:
        if (not methods or method in methods) and pattern.search(path):
            return limit
    return DEFAULT_LIMIT


class BodyTooLarge(HTTPException):
    """Raised while the body is being read, so the route's body parsing passes it on as 413
    (FastAPI turns other errors raised there into a 400)."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail=TOO_LARGE_DETAIL)


async def _send_413(send: Send) -> None:
    body = b'{"detail":"' + TOO_LARGE_DETAIL.encode() + b'"}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestBodyLimit:
    """ASGI middleware enforcing ``limit_for`` on every HTTP request body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope.get("method", "GET"), scope.get("path", ""))
        declared: str | None = None
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                declared = value.decode("latin-1").strip()
                break
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            await _send_413(send)
            return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BodyTooLarge:
            # Raised outside a route's body parsing (which answers 413 itself).
            if started:
                raise
            await _send_413(send)


def install_request_limits(app: FastAPI) -> None:
    app.add_middleware(RequestBodyLimit)
