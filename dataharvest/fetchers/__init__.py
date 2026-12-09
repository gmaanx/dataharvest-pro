"""Fetcher implementations (HTTPX, Playwright, Scrapy bridge)."""

from dataharvest.fetchers.base import (
    FetchError,
    FetchOutcome,
    PermanentFetchError,
    PolicyBlockedFetchError,
    TransientFetchError,
)

__all__ = [
    "FetchError",
    "FetchOutcome",
    "PermanentFetchError",
    "PolicyBlockedFetchError",
    "TransientFetchError",
]
