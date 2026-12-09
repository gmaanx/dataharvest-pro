"""Configurable JSON REST API extraction adapter with dot-path resolution and cursor/page pagination."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.discovery import canonicalize_url
from dataharvest.fetchers.base import FetchOutcome, PermanentFetchError


def resolve_dot_path(payload: Any, path: str | None) -> Any:
    """Traverse nested dicts/lists via dot notation (e.g. 'data.items' or 'pricing.amount')."""
    if not path:
        return payload
    current = payload
    for part in path.split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            idx = int(part)
            current = current[idx] if 0 <= idx < len(current) else None
        else:
            return None
    return current


class JsonApiAdapter(WebsiteExtractionAdapter):
    """Extracts structured records and cursor/next-page URLs from JSON API endpoints."""

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        if not outcome.body_text:
            return ParseResult()
        try:
            payload = json.loads(outcome.body_text)
        except json.JSONDecodeError as exc:
            raise PermanentFetchError("INVALID_JSON", f"Malformed JSON at {outcome.final_url}: {exc}") from exc

        raw_items = resolve_dot_path(payload, self.site_config.item_container_selector)
        if isinstance(raw_items, dict):
            items_list = [raw_items]
        elif isinstance(raw_items, list):
            items_list = raw_items
        else:
            items_list = []

        records: list[RawExtractedRecord] = []
        for item in items_list:
            if not isinstance(item, dict):
                continue
            extracted: dict[str, Any] = {}
            any_non_null = False
            for rule in self.site_config.fields:
                val = resolve_dot_path(item, rule.selector or rule.name)
                if val == "":
                    val = None
                extracted[rule.name] = val
                if val is not None:
                    any_non_null = True
            if any_non_null:
                records.append(
                    RawExtractedRecord(
                        site_id=self.site_config.site_id,
                        source_url=outcome.final_url,
                        fields=extracted,
                        http_status=outcome.status_code,
                        rendered_via_js=False,
                    )
                )

        next_urls: list[str] = []
        pag = self.site_config.pagination
        if pag.mode == "json_cursor" and pag.json_next_path:
            next_token = resolve_dot_path(payload, pag.json_next_path)
            if isinstance(next_token, str) and next_token.strip():
                token = next_token.strip()
                if token.startswith("http://") or token.startswith("https://") or token.startswith("/"):
                    next_urls.append(canonicalize_url(token, outcome.final_url))
                else:
                    next_urls.append(_set_query_param(outcome.final_url, pag.cursor_param, token))
        elif pag.mode == "page_param" and records:
            parts = urlsplit(outcome.final_url)
            qs = parse_qs(parts.query, keep_blank_values=True)
            try:
                cur_page = int(qs.get(pag.page_param, ["1"])[0])
            except (ValueError, IndexError):
                cur_page = 1
            if cur_page + 1 <= pag.max_pages:
                next_urls.append(_set_query_param(outcome.final_url, pag.page_param, str(cur_page + 1)))

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))


def _set_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    qs = parse_qs(parts.query, keep_blank_values=True)
    qs[key] = [value]
    flat = [(k, v) for k, vals in sorted(qs.items()) for v in vals]
    return canonicalize_url(urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(flat), "")))
