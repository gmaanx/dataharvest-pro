"""Configurable Static HTML and Paginated HTML extraction adapter (Selectolax + BeautifulSoup)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from selectolax.lexbor import LexborHTMLParser, LexborNode

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.config import FieldRule, SiteConfig
from dataharvest.discovery import canonicalize_url
from dataharvest.fetchers.base import FetchOutcome


class ConfigurableHtmlAdapter(WebsiteExtractionAdapter):
    """Extracts structured records and pagination links from static or paginated HTML documents."""

    def __init__(self, site_config: SiteConfig) -> None:
        super().__init__(site_config)

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        if not outcome.body_text:
            return ParseResult()

        if self.site_config.parser_engine == "bs4":
            return self._parse_with_bs4(outcome)
        return self._parse_with_selectolax(outcome)

    def _parse_with_selectolax(self, outcome: FetchOutcome) -> ParseResult:
        tree = LexborHTMLParser(outcome.body_text)
        records: list[RawExtractedRecord] = []
        next_urls: list[str] = []

        if self.site_config.detail_link_selector:
            for link_node in tree.css(self.site_config.detail_link_selector):
                href = link_node.attributes.get(self.site_config.detail_link_attribute)
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))

        containers: list[LexborNode]
        if self.site_config.item_container_selector:
            containers = tree.css(self.site_config.item_container_selector)
        elif self.site_config.fields:
            root = tree.body or tree.root
            containers = [root] if root is not None else []
        else:
            containers = []

        for node in containers:
            extracted_fields: dict[str, Any] = {}
            any_non_null = False
            for rule in self.site_config.fields:
                val = _extract_selectolax_field(node, rule)
                extracted_fields[rule.name] = val
                if val is not None and val != "":
                    any_non_null = True
            if any_non_null:
                records.append(
                    RawExtractedRecord(
                        site_id=self.site_config.site_id,
                        source_url=outcome.final_url,
                        fields=extracted_fields,
                        http_status=outcome.status_code,
                        rendered_via_js=outcome.rendered_via_js,
                    )
                )

        pag = self.site_config.pagination
        if pag.mode == "next_selector" and pag.next_selector:
            for a_node in tree.css(pag.next_selector):
                href = a_node.attributes.get(pag.next_attribute)
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))
        elif pag.mode == "page_param" and records:
            next_page_url = _increment_page_param(outcome.final_url, pag.page_param, pag.max_pages)
            if next_page_url:
                next_urls.append(next_page_url)

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))

    def _parse_with_bs4(self, outcome: FetchOutcome) -> ParseResult:
        soup = BeautifulSoup(outcome.body_text, "html.parser")
        records: list[RawExtractedRecord] = []
        next_urls: list[str] = []

        if self.site_config.detail_link_selector:
            for link_el in soup.select(self.site_config.detail_link_selector):
                href = link_el.get(self.site_config.detail_link_attribute)
                if isinstance(href, str) and href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))

        if self.site_config.item_container_selector:
            containers = soup.select(self.site_config.item_container_selector)
        elif self.site_config.fields:
            containers = [soup]
        else:
            containers = []

        for el in containers:
            extracted_fields: dict[str, Any] = {}
            any_non_null = False
            for rule in self.site_config.fields:
                val = _extract_bs4_field(el, rule)
                extracted_fields[rule.name] = val
                if val is not None and val != "":
                    any_non_null = True
            if any_non_null:
                records.append(
                    RawExtractedRecord(
                        site_id=self.site_config.site_id,
                        source_url=outcome.final_url,
                        fields=extracted_fields,
                        http_status=outcome.status_code,
                        rendered_via_js=outcome.rendered_via_js,
                    )
                )

        pag = self.site_config.pagination
        if pag.mode == "next_selector" and pag.next_selector:
            for a_el in soup.select(pag.next_selector):
                href = a_el.get(pag.next_attribute)
                if isinstance(href, str) and href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))
        elif pag.mode == "page_param" and records:
            next_page_url = _increment_page_param(outcome.final_url, pag.page_param, pag.max_pages)
            if next_page_url:
                next_urls.append(next_page_url)

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))


def _extract_selectolax_field(container: LexborNode, rule: FieldRule) -> str | None:
    target = container.css_first(rule.selector) if rule.selector else container
    if target is None:
        return None
    if rule.attribute:
        val = target.attributes.get(rule.attribute)
        return val if val is not None else None
    text = target.text(separator=" ", strip=True)
    return text if text != "" else None


def _extract_bs4_field(container: Any, rule: FieldRule) -> str | None:
    target = container.select_one(rule.selector) if rule.selector else container
    if target is None:
        return None
    if rule.attribute:
        val = target.get(rule.attribute)
        if isinstance(val, list):
            return " ".join(str(x) for x in val) if val else None
        return str(val) if val is not None else None
    text = target.get_text(" ", strip=True)
    return text if text != "" else None


def _increment_page_param(url: str, page_param: str, max_pages: int) -> str | None:
    parts = urlsplit(url)
    qs = parse_qs(parts.query, keep_blank_values=True)
    current_vals = qs.get(page_param, ["1"])
    try:
        current_page = int(current_vals[0])
    except (ValueError, IndexError):
        current_page = 1
    next_page = current_page + 1
    if next_page > max_pages:
        return None
    qs[page_param] = [str(next_page)]
    flat_pairs = [(k, v) for k, vals in sorted(qs.items()) for v in vals]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(flat_pairs), ""))
