"""Base types and exception hierarchy for page and API fetchers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


@dataclass(slots=True)
class FetchOutcome:
    """Normalized HTTP or rendered DOM response returned by any fetcher."""

    url: str
    final_url: str
    status_code: int
    body_text: str
    headers: dict[str, str] = field(default_factory=dict)
    latency_ms: float = 0.0
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None
    rendered_via_js: bool = False
    retry_after_s: float | None = None


class FetchError(RuntimeError):
    """Base class for all fetch errors."""

    def __init__(
        self,
        error_type: str,
        message: str,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.status_code = status_code
        self.retry_after_s = retry_after_s


class PolicyBlockedFetchError(FetchError):
    """Raised on robots.txt disallow, HTTP 401/403, or CAPTCHA gates (never retried or bypassed)."""


class TransientFetchError(FetchError):
    """Raised on network interruptions, timeouts, HTTP 429, or HTTP 5xx (safe to retry with backoff)."""


class PermanentFetchError(FetchError):
    """Raised on non-retryable HTTP 4xx errors such as 404 or 410."""


def parse_retry_after(raw_header: str | None) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date)."""
    if not raw_header:
        return None
    cleaned = raw_header.strip()
    try:
        seconds = float(cleaned)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None
