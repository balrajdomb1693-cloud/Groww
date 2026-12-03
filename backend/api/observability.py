"""Structured JSON logging and request correlation.

Every API request gets a request id (``X-Request-ID`` is honoured when the
caller supplies one). The id travels in a ``ContextVar`` so pipeline log lines
emitted from worker threads inherit it.

The logger never receives the question text. Callers pass only derived values
such as chunk IDs, intent, status, and timings, which keeps rejected PII out of
both stdout and log files.
"""

from __future__ import annotations

import contextvars
import json
import logging
from datetime import datetime, timezone

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)

_LOGGER = logging.getLogger("api")

# Extra record attributes promoted into the JSON object.
_EXTRA_KEYS: tuple[str, ...] = (
    "route",
    "method",
    "status",
    "ms",
    "stage",
    "mode",
    "refused",
    "scheme",
    "intent",
    "chunk_ids",
    "timings",
    "client",
    "error_type",
    "question_chars",
)

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    """Render log records as one-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", record.getMessage()),
        }

        request_id = request_id_var.get()
        if request_id and request_id != "-":
            payload["req_id"] = request_id

        for key in _EXTRA_KEYS:
            if hasattr(record, key):
                value = getattr(record, key)
                if value is not None:
                    payload[key] = value

        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))


def configure_logging(level: int = logging.INFO) -> None:
    """Install the JSON formatter once per process."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler._groww_json = True  # type: ignore[attr-defined]

    root = logging.getLogger()
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)

    _CONFIGURED = True


def log_event(event: str, *, level: int = logging.INFO, **fields: object) -> None:
    """Emit one structured event. ``fields`` become top-level JSON keys."""
    exc_info = fields.pop("exc_info", None)
    _LOGGER.log(
        level,
        event,
        extra={"event": event, **fields},
        exc_info=exc_info,
    )
