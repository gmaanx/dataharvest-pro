"""Structured JSON logging with automatic credential and secret redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


_SECRET_KEY_PATTERN = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|private[_-]?key|client[_-]?secret|credential)",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_PRIVATE_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL)


def redact_sensitive(value: Any) -> Any:
    """Recursively redact sensitive fields and bearer/private-key strings."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if _SECRET_KEY_PATTERN.search(str(k)):
                sanitized[str(k)] = "***REDACTED***"
            else:
                sanitized[str(k)] = redact_sensitive(v)
        return sanitized
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, str):
        text = _BEARER_PATTERN.sub(r"\1***REDACTED***", value)
        text = _PRIVATE_KEY_BLOCK.sub("***REDACTED_PRIVATE_KEY***", text)
        return text
    return value


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line structured JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive(record.getMessage()),
        }
        extra_data = getattr(record, "structured", None)
        if isinstance(extra_data, dict):
            payload.update(redact_sensitive(extra_data))
        if record.exc_info:
            payload["exception"] = redact_sensitive(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def get_structured_logger(name: str = "dataharvest", log_dir: str | Path | None = None) -> logging.Logger:
    """Return a configured logger writing structured JSON to file and console."""
    logger = logging.getLogger(name)
    desired_dir = str(Path(log_dir).resolve()) if log_dir is not None else None
    if getattr(logger, "_dataharvest_configured", False) and getattr(logger, "_dataharvest_log_dir", None) == desired_dir:
        return logger

    for existing_handler in list(logger.handlers):
        logger.removeHandler(existing_handler)
        try:
            existing_handler.close()
        except Exception:
            pass

    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = StructuredJsonFormatter()

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_dir is not None:
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path / "dataharvest.jsonl", encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    setattr(logger, "_dataharvest_configured", True)
    setattr(logger, "_dataharvest_log_dir", desired_dir)
    return logger


def close_structured_logger(logger: logging.Logger) -> None:
    """Flush and close all handlers attached to a structured logger (important on Windows)."""
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.flush()
            handler.close()
        except Exception:
            pass
    setattr(logger, "_dataharvest_configured", False)
    setattr(logger, "_dataharvest_log_dir", None)


def log_event(logger: logging.Logger, level: int, message: str, **fields: Any) -> None:
    """Emit a structured log record with extra contextual key-value fields."""
    logger.log(level, message, extra={"structured": fields})
