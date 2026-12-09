"""JavaScript-rendered SPA adapter that triggers Playwright strictly when static HTML lacks hydrated content."""

from __future__ import annotations

import re

from dataharvest.adapters.base import ParseResult, WebsiteExtractionAdapter
from dataharvest.adapters.configurable_html import ConfigurableHtmlAdapter
from dataharvest.config import SiteConfig
from dataharvest.fetchers.base import FetchOutcome


_JS_SHELL_MARKERS = re.compile(
    r'(id=["\'](app|root|__next|spa-root)["\']|data-ssr=["\']false["\']|window\.__INITIAL_STATE__|enable javascript)',
    re.IGNORECASE,
)


class JsSpaAdapter(WebsiteExtractionAdapter):
    """Attempts lightweight HTML parsing first; requests Playwright hydration only when necessary."""

    def __init__(self, site_config: SiteConfig) -> None:
        super().__init__(site_config)
        self._html_delegate = ConfigurableHtmlAdapter(site_config)

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        parsed = self._html_delegate.parse(outcome)
        if parsed.records or outcome.rendered_via_js:
            return parsed

        body = outcome.body_text or ""
        if self.site_config.wait_for_selector or _JS_SHELL_MARKERS.search(body):
            return ParseResult(records=[], next_urls=[], needs_js_render=True)
        return parsed
