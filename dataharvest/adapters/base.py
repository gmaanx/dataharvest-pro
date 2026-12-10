"""Base adapter abstractions for extensible, resumable website-specific data extraction."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from dataharvest.config import SiteConfig
from dataharvest.fetchers.base import FetchOutcome

if TYPE_CHECKING:
    import httpx
    from dataharvest.discovery import DiscoveryManager


@dataclass(slots=True)
class RawExtractedRecord:
    """Raw extracted record prior to normalization, Pydantic validation, and deduplication."""

    site_id: str
    source_url: str
    fields: dict[str, Any]
    extracted_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    http_status: int = 200
    rendered_via_js: bool = False
    failed_fields: set[str] = field(default_factory=set)


@dataclass(slots=True)
class ParseResult:
    """Output of a WebsiteExtractionAdapter.parse() invocation."""

    records: list[RawExtractedRecord] = field(default_factory=list)
    next_urls: list[str] = field(default_factory=list)
    needs_js_render: bool = False
    structure_warning: str | None = None


class WebsiteExtractionAdapter(ABC):
    """Extensible contract for independent source adapters.

    Adding a 4th+ source adapter requires only subclassing WebsiteExtractionAdapter
    and registering it in AdapterRegistry — zero changes to ExtractionPipeline or storage.
    """

    def __init__(self, site_config: SiteConfig) -> None:
        self.site_config = site_config
        self._checkpoint_state: dict[str, Any] = {}
        self._error_counts: dict[str, int] = {}

    @property
    def access_limits(self) -> dict[str, Any]:
        """Return configurable rate, concurrency, timeout, and robots.txt rules for this source."""
        return {
            "rate_limit_rps": self.site_config.rate_limit_rps,
            "max_concurrency": self.site_config.max_concurrency,
            "request_timeout_s": self.site_config.request_timeout_s,
            "respect_robots_txt": self.site_config.respect_robots_txt,
        }

    async def discover_initial_urls(
        self,
        discovery: DiscoveryManager,
        http_client: httpx.AsyncClient,
    ) -> list[str]:
        """Discover seed and sitemap entry URLs for this source."""
        seeds = list(self.site_config.seed_urls)
        if self.site_config.sitemap_url:
            sitemap_urls = await discovery.discover_sitemap_urls(
                self.site_config.sitemap_url,
                client=http_client,
            )
            seeds.extend(sitemap_urls)
        return seeds

    @abstractmethod
    def parse(self, outcome: FetchOutcome) -> ParseResult:
        """Extract raw records and next/detail pagination URLs from a FetchOutcome."""

    def post_process_record(self, raw_record: RawExtractedRecord) -> RawExtractedRecord:
        """Optional adapter-specific enrichment or field cleanup hook prior to schema validation."""
        return raw_record

    def detect_structure_change(self, outcome: FetchOutcome, parsed: ParseResult) -> str | None:
        """Return an adapter-specific structure warning code if expected DOM/JSON landmarks vanished."""
        return parsed.structure_warning

    def record_source_error(self, error_type: str) -> None:
        """Track independent per-adapter error statistics."""
        self._error_counts[error_type] = self._error_counts.get(error_type, 0) + 1

    def get_error_summary(self) -> dict[str, int]:
        return dict(self._error_counts)

    def serialize_checkpoint(self) -> dict[str, Any]:
        """Return resumable adapter-specific state persisted inside SQLite checkpoints."""
        return dict(self._checkpoint_state)

    def restore_checkpoint(self, state: dict[str, Any]) -> None:
        """Restore adapter-specific state when resuming an interrupted run."""
        if isinstance(state, dict):
            self._checkpoint_state.update(state)
