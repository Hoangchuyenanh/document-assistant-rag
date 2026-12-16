"""Structured (JSON-lines) logging with secret redaction.

Redaction happens twice (defence in depth):
1. RedactingFilter on the application logger rewrites each record before any handler sees it,
   so test capture handlers and third-party handlers also receive redacted text.
2. JsonFormatter redacts the fully rendered line, which also covers uvicorn/httpx records.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

from app.security import redact, redact_value

LOGGER_NAME = "document_assistant"

# Attributes present on every LogRecord; anything else came from `extra=`.
_STANDARD_ATTRS = set(
    vars(logging.LogRecord("x", logging.INFO, __file__, 0, "", None, None)).keys()
) | {"message", "asctime", "taskName"}


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        for key, value in list(vars(record).items()):
            if key not in _STANDARD_ATTRS:
                setattr(record, key, redact_value(value))
        if record.exc_info and record.exc_info[1] is not None:
            # Keep the exception type for debugging but never its (possibly secret) message.
            exc_type = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            record.msg = f"{record.msg} [{exc_type}]"
            record.exc_info = None
            record.exc_text = None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
        return redact(json.dumps(payload, default=str, ensure_ascii=False))


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Idempotently attach one JSON stdout handler and the redacting filter."""
    logger = get_logger()
    logger.setLevel(level)
    if not any(isinstance(f, RedactingFilter) for f in logger.filters):
        logger.addFilter(RedactingFilter())
    if not any(getattr(h, "_document_assistant", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        handler._document_assistant = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    # Third-party loggers may echo request URLs or headers; make sure they are redacted too.
    for name in ("httpx", "httpcore", "uvicorn.error"):
        third_party = logging.getLogger(name)
        if not any(isinstance(f, RedactingFilter) for f in third_party.filters):
            third_party.addFilter(RedactingFilter())
    return logger
