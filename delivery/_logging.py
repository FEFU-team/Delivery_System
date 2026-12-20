"""Structured JSON logging and per-request correlation ID helpers."""

import json
import logging
import sys
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any, TextIO

CONTEXT_FIELDS = (
    "order_id",
    "courier_id",
    "shift_id",
    "zone_id",
    "event_id",
    "code",
    "method",
    "path",
    "status_code",
    "duration_ms",
)

_request_id_var: ContextVar[str | None] = ContextVar(
    "request_id", default=None
)


def get_request_id() -> str | None:
    return _request_id_var.get()


def set_request_id(request_id: str) -> Token[str | None]:
    return _request_id_var.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    _request_id_var.reset(token)


class JsonLogFormatter(logging.Formatter):
    """Render log records as single-line JSON with request context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id is not None:
            payload["request_id"] = request_id
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class _DeliveryJsonHandler(logging.StreamHandler[TextIO]):
    """Marker handler subclass for idempotent delivery logging setup."""


def configure_logging(level: int = logging.INFO) -> None:
    """Configure stdout JSON logging idempotently for the delivery package."""
    logger = logging.getLogger("delivery")
    logger.setLevel(level)
    if any(
        isinstance(handler, _DeliveryJsonHandler)
        for handler in logger.handlers
    ):
        return
    handler = _DeliveryJsonHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    logger.propagate = False
