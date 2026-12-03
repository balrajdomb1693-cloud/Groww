"""ASGI middleware: request correlation, body limits, and rate limiting."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import deque

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.observability import log_event, request_id_var

MAX_BODY_BYTES = 2 * 1024
_REQUEST_ID_RE = re.compile(r"[^A-Za-z0-9_.:-]")


class _BodyTooLarge(Exception):
    """Internal signal used to abort a request whose body exceeds the limit."""


def _json_response(status: int, detail: str) -> tuple[list[tuple[bytes, bytes]], bytes]:
    body = json.dumps({"detail": detail}, separators=(",", ":")).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    return headers, body


class BodySizeLimitMiddleware:
    """Reject request bodies larger than ``max_bytes`` with a ``400``.

    ``Content-Length`` is checked first for the normal JSON path, then the
    actual stream is counted so chunked uploads cannot bypass the limit.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    if int(value) > self.max_bytes:
                        await self._reject(send)
                        return
                except ValueError:
                    pass
                break

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLarge:
            if not response_started:
                await self._reject(send)

    async def _reject(self, send: Send) -> None:
        headers, body = _json_response(400, "Request body too large")
        await send(
            {"type": "http.response.start", "status": 400, "headers": headers}
        )
        await send({"type": "http.response.body", "body": body})


class RequestContextMiddleware:
    """Attach a request id, echo it, and log one structured access event."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {name.lower(): value for name, value in scope.get("headers", [])}
        supplied = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = _REQUEST_ID_RE.sub("", supplied)[:64] or uuid.uuid4().hex[:16]

        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                response_headers = MutableHeaders(scope=message)
                response_headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            log_event(
                "request",
                method=scope.get("method", ""),
                route=scope.get("path", ""),
                status=status,
                ms=int((time.perf_counter() - started) * 1000),
            )
            request_id_var.reset(token)


class RateLimiter:
    """In-memory fixed-window limiter keyed by client IP.

    The demo is single-process, so a process-local limiter is sufficient. A
    production deployment behind multiple workers should move this to Redis.
    """

    def __init__(self, limit: int, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True

        now = time.monotonic()
        cutoff = now - self.window_s
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
