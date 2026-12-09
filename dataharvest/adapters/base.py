"""Base adapter abstractions for website-specific data extraction."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from dataharvest.config import SiteConfig
from dataharvest.fetchers.base import FetchOutcome


@dataclass(slots=True)
class RawExtractedRecord:
    """Raw extracted record prior to normalization, Pydantic validation, and deduplication."""

    site_id: str
    source_url: str
    fields: dict[str, Any]
    extracted_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    http_status: int = 200
    rendered_via_js: bool = False


@dataclass(slots=True)
class ParseResult:
    """Output of a WebsiteExtractionAdapter.parse() invocation."""

    records: list[RawExtractedRecord] = field(default_factory=list)
    next_urls: list[str] = field(default_factory=list)
    needs_js_render: bool = False


class WebsiteExtractionAdapter(ABC):
    """Abstract base class for all website-specific extraction adapters."""

    def __init__(self, site_config: SiteConfig) -> None:
        self.site_config = site_config

    @abstractmethod
    def parse(self, outcome: FetchOutcome) -> ParseResult:
        """Extract raw records and next/detail pagination URLs from a FetchOutcome."""
