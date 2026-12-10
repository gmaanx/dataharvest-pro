"""Assisted website accessibility checking, field discovery, and live sample preview service."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import FieldRule, PaginationRule, SiteConfig
from dataharvest.deduplication import RunDeduplicator
from dataharvest.discovery import DiscoveryManager, canonicalize_url, extract_origin
from dataharvest.fetchers.base import FetchError, PolicyBlockedFetchError
from dataharvest.fetchers.httpx_fetcher import HTTPXFetcher
from dataharvest.fetchers.playwright_fetcher import PlaywrightFetcher
from dataharvest.services.paths import is_playwright_chromium_available
from dataharvest.validation import process_and_validate_record


@dataclass(slots=True)
class WebsiteCheckResult:
    url: str
    canonical_url: str
    status_label: str  # Ready | Checking | Configuration needed | Access restricted | Unavailable
    status_variant: str  # success | amber | error | neutral
    summary: str
    adapter_type: str = "static_html"
    fetcher_type: str = "httpx"
    crawl_delay_s: float | None = None
    requires_js: bool = False
    sitemap_url: str | None = None


@dataclass(slots=True)
class DiscoveredMappingSuggestion:
    adapter_type: str
    fetcher_type: str
    item_container_selector: str | None
    wait_for_selector: str | None
    pagination: PaginationRule
    fields: list[FieldRule]
    sample_count_on_page: int
    explanation: str


@dataclass(slots=True)
class PreviewSampleRow:
    site_id: str
    site_name: str
    source_url: str
    data: dict[str, Any]
    is_valid: bool
    missing_fields: list[str]
    warnings: list[str]
    is_duplicate: bool


@dataclass(slots=True)
class PreviewBatchOutcome:
    rows: list[PreviewSampleRow] = field(default_factory=list)
    detected_columns: list[str] = field(default_factory=list)
    measured_pages_per_sec: float = 0.0
    total_pages_probed: int = 0
    notes: list[str] = field(default_factory=list)


def validate_url_syntax(raw_url: str) -> tuple[bool, str, str]:
    """Validate user-entered URL syntax without making network requests."""
    cleaned = raw_url.strip()
    if not cleaned:
        return False, "", "Enter a website address starting with https:// or http://."
    if "://" not in cleaned:
        cleaned = "https://" + cleaned
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in {"http", "https"}:
        return False, "", "Only standard http:// and https:// website addresses are supported."
    if not parts.netloc or "." not in parts.netloc and not parts.netloc.startswith(("localhost", "127.0.0.1")):
        return False, "", "Please enter a complete website domain name (for example, https://example.com/catalog)."
    return True, canonicalize_url(cleaned), ""


async def check_website_accessibility(
    raw_url: str,
    user_agent: str = "DataHarvestPro/1.0",
) -> WebsiteCheckResult:
    """Check URL formatting, robots.txt access policy, and initial reachability without bypassing restrictions."""
    ok, canon_url, syntax_err = validate_url_syntax(raw_url)
    if not ok:
        return WebsiteCheckResult(
            url=raw_url,
            canonical_url=raw_url,
            status_label="Unavailable",
            status_variant="error",
            summary=syntax_err,
        )

    fetcher = HTTPXFetcher(user_agent=user_agent, max_connections=8, default_timeout_s=10.0)
    discovery = DiscoveryManager(user_agent=user_agent)
    try:
        allowed, reason, crawl_delay = await discovery.check_url_allowed(
            canon_url,
            client=fetcher.client,
            respect_robots_txt=True,
        )
        if not allowed:
            is_pii = reason == "POLICY_UNAUTHORIZED_SENSITIVE_PII_SOURCE"
            return WebsiteCheckResult(
                url=raw_url,
                canonical_url=canon_url,
                status_label="Access restricted",
                status_variant="error",
                summary=(
                    "Blocked by sensitive personal-data (PII) & platform compliance safeguard. "
                    "DataHarvest Pro does not collect unauthorized personal contact directories."
                    if is_pii
                    else "Disallowed by this website's robots.txt policy. DataHarvest Pro respects access rules."
                ),
                crawl_delay_s=crawl_delay,
            )

        if canon_url.lower().endswith(".xml") and "sitemap" in canon_url.lower():
            urls = await discovery.discover_sitemap_urls(canon_url, client=fetcher.client, max_urls=25)
            if urls:
                return WebsiteCheckResult(
                    url=raw_url,
                    canonical_url=canon_url,
                    status_label="Ready",
                    status_variant="success",
                    summary=f"XML sitemap reachable ({len(urls)}+ pages discovered). Configure extraction fields next.",
                    adapter_type="static_html",
                    fetcher_type="httpx",
                    crawl_delay_s=crawl_delay,
                    sitemap_url=canon_url,
                )

        outcome = await fetcher.fetch(canon_url, timeout_s=10.0)
        ctype = outcome.headers.get("content-type", "").lower()

        if "application/json" in ctype or outcome.body_text.lstrip().startswith(("{", "[")):
            return WebsiteCheckResult(
                url=raw_url,
                canonical_url=canon_url,
                status_label="Ready",
                status_variant="success",
                summary="Public JSON API endpoint reachable and permitted by robots.txt.",
                adapter_type="json_api",
                fetcher_type="httpx",
                crawl_delay_s=crawl_delay,
            )

        looks_js_only = bool(
            re.search(r'data-ssr=["\']false["\']|<div id=["\'](app|root|spa-root)["\']>\s*(Loading|\s*)</div>', outcome.body_text, re.I)
        )
        if looks_js_only:
            pw_ok = is_playwright_chromium_available()
            return WebsiteCheckResult(
                url=raw_url,
                canonical_url=canon_url,
                status_label="Ready" if pw_ok else "Configuration needed",
                status_variant="success" if pw_ok else "amber",
                summary=(
                    "JavaScript-rendered page detected; browser rendering will be used automatically."
                    if pw_ok
                    else "JavaScript-rendered page detected, and Playwright Chromium is not installed on this PC."
                ),
                adapter_type="js_spa",
                fetcher_type="playwright_auto",
                crawl_delay_s=crawl_delay,
                requires_js=True,
            )

        has_pagination = bool(re.search(r'rel=["\']next["\']|next-page|pagination|[?&]page=\d+', outcome.body_text + canon_url, re.I))
        return WebsiteCheckResult(
            url=raw_url,
            canonical_url=canon_url,
            status_label="Ready",
            status_variant="success",
            summary="Website reachable and permitted by robots.txt.",
            adapter_type="paginated_html" if has_pagination else "static_html",
            fetcher_type="httpx",
            crawl_delay_s=crawl_delay,
        )

    except PolicyBlockedFetchError:
        return WebsiteCheckResult(
            url=raw_url,
            canonical_url=canon_url,
            status_label="Access restricted",
            status_variant="error",
            summary="Protected by sign-in, HTTP 403, or human verification (CAPTCHA). Cannot be extracted automatically.",
        )
    except FetchError as exc:
        return WebsiteCheckResult(
            url=raw_url,
            canonical_url=canon_url,
            status_label="Unavailable",
            status_variant="error",
            summary=f"Could not load this page ({exc.error_type}). Check the address or try again later.",
        )
    except Exception:
        return WebsiteCheckResult(
            url=raw_url,
            canonical_url=canon_url,
            status_label="Unavailable",
            status_variant="error",
            summary="Website could not be reached. Verify the URL and your network connection.",
        )
    finally:
        await fetcher.close()


async def discover_fields_for_site(
    site: SiteConfig,
    user_agent: str = "DataHarvestPro/1.0",
) -> DiscoveredMappingSuggestion:
    """Inspect a live sample URL to suggest repeating record containers and candidate fields."""
    fetcher = HTTPXFetcher(user_agent=user_agent, max_connections=4, default_timeout_s=12.0)
    pw_fetcher: PlaywrightFetcher | None = None
    discovery = DiscoveryManager(user_agent=user_agent)

    try:
        probe_url = site.seed_urls[0] if site.seed_urls else ""
        if not probe_url and site.sitemap_url:
            s_urls = await discovery.discover_sitemap_urls(site.sitemap_url, client=fetcher.client, max_urls=3)
            probe_url = s_urls[0] if s_urls else site.base_url
        if not probe_url:
            probe_url = site.base_url

        allowed, _, _ = await discovery.check_url_allowed(probe_url, client=fetcher.client, respect_robots_txt=True)
        if not allowed:
            return DiscoveredMappingSuggestion(
                adapter_type=site.adapter_type,
                fetcher_type=site.fetcher_type,
                item_container_selector=site.item_container_selector,
                wait_for_selector=site.wait_for_selector,
                pagination=site.pagination,
                fields=list(site.fields),
                sample_count_on_page=0,
                explanation="Assisted discovery skipped because robots.txt restricts automated access to this URL.",
            )

        outcome = await fetcher.fetch(probe_url, timeout_s=12.0)
        body = outcome.body_text.strip()

        # Case 1: JSON API payload
        if "application/json" in outcome.headers.get("content-type", "").lower() or body.startswith(("{", "[")):
            try:
                parsed_json = json.loads(body)
                return _suggest_from_json_payload(parsed_json)
            except json.JSONDecodeError:
                pass

        # Case 2: Static / Paginated HTML (escalating to Playwright ONLY if static HTML has no repeating elements)
        suggestion = _suggest_from_html(body, adapter_type=site.adapter_type, fetcher_type="httpx")
        if suggestion.sample_count_on_page == 0 and is_playwright_chromium_available():
            pw_fetcher = PlaywrightFetcher(user_agent=user_agent, pool_size=1)
            js_outcome = await pw_fetcher.fetch(probe_url, timeout_s=12.0)
            js_sugg = _suggest_from_html(js_outcome.body_text, adapter_type="js_spa", fetcher_type="playwright_auto")
            if js_sugg.sample_count_on_page > 0:
                js_sugg.wait_for_selector = js_sugg.item_container_selector
                js_sugg.explanation = (
                    f"Detected {js_sugg.sample_count_on_page} client-rendered items per page and suggested {len(js_sugg.fields)} fields."
                )
                return js_sugg

        return suggestion
    except Exception:
        return DiscoveredMappingSuggestion(
            adapter_type=site.adapter_type,
            fetcher_type=site.fetcher_type,
            item_container_selector=site.item_container_selector,
            wait_for_selector=site.wait_for_selector,
            pagination=site.pagination,
            fields=list(site.fields),
            sample_count_on_page=0,
            explanation="Could not auto-detect structure on this page. You can configure fields manually below.",
        )
    finally:
        if pw_fetcher is not None:
            await pw_fetcher.close()
        await fetcher.close()


def _suggest_from_json_payload(payload: Any) -> DiscoveredMappingSuggestion:
    best_path: str | None = None
    best_list: list[dict[str, Any]] = []

    def _walk(node: Any, prefix: str) -> None:
        nonlocal best_path, best_list
        if isinstance(node, list) and node and all(isinstance(x, dict) for x in node[:5]):
            if len(node) > len(best_list):
                best_list = node
                best_path = prefix or None
        elif isinstance(node, dict):
            for k, v in node.items():
                next_p = f"{prefix}.{k}" if prefix else k
                _walk(v, next_p)

    _walk(payload, "")
    fields: list[FieldRule] = []
    if best_list:
        sample = best_list[0]
        flat_pairs = _flatten_json_sample(sample)
        for path_key, val in flat_pairs[:10]:
            clean_name = path_key.split(".")[-1]
            if clean_name == "id":
                clean_name = "external_id"
            ftype = _infer_field_type(clean_name, val)
            fields.append(
                FieldRule(
                    name=clean_name,
                    selector=path_key,
                    field_type=ftype,
                    required=(clean_name in {"external_id", "title", "name"}),
                )
            )

    next_cursor_path: str | None = None
    if isinstance(payload, dict):
        for p_container in ("pagination", "meta", "paging"):
            sub = payload.get(p_container)
            if isinstance(sub, dict):
                for ck in ("next_cursor", "next", "next_url"):
                    if ck in sub:
                        next_cursor_path = f"{p_container}.{ck}"
                        break

    pag = (
        PaginationRule(mode="json_cursor", json_next_path=next_cursor_path, cursor_param="cursor")
        if next_cursor_path
        else PaginationRule(mode="none")
    )
    return DiscoveredMappingSuggestion(
        adapter_type="json_api",
        fetcher_type="httpx",
        item_container_selector=best_path,
        wait_for_selector=None,
        pagination=pag,
        fields=fields,
        sample_count_on_page=len(best_list),
        explanation=(
            f"Detected JSON array '{best_path or 'root'}' with {len(best_list)} items and {len(fields)} suggested fields."
            if best_list
            else "JSON endpoint reached, but no repeating record list was detected automatically."
        ),
    )


def _flatten_json_sample(obj: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for k, v in obj.items():
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.extend(_flatten_json_sample(v, p))
        elif not isinstance(v, list):
            out.append((p, v))
    return out


def _suggest_from_html(html_text: str, adapter_type: str, fetcher_type: str) -> DiscoveredMappingSuggestion:
    tree = LexborHTMLParser(html_text)
    candidate_tags = ("article", "tr", "li", "div")
    selector_counts: Counter[str] = Counter()

    for tag in candidate_tags:
        for node in tree.css(tag):
            cls_attr = (node.attributes.get("class") or "").strip()
            if not cls_attr:
                continue
            first_cls = cls_attr.split()[0]
            if any(skip in first_cls.lower() for skip in ("nav", "header", "footer", "menu", "container", "wrapper")):
                continue
            sel = f"{tag}.{first_cls}"
            if len(node.css("*")) >= 2:
                selector_counts[sel] += 1

    best_container: str | None = None
    best_count = 0
    for sel, cnt in selector_counts.most_common(10):
        if cnt >= 2:
            best_container = sel
            best_count = cnt
            break

    fields: list[FieldRule] = []
    if best_container:
        first_node = tree.css_first(best_container)
        if first_node is not None:
            fields = _extract_child_rules_from_html_node(first_node)

    # Detect pagination next link
    next_sel: str | None = None
    for cand in ("a[rel='next']", "a.next-page", "a.pagination-next", "a#spa-next-link", "a.next"):
        if tree.css_first(cand) is not None:
            next_sel = cand
            break

    effective_adapter = "paginated_html" if (next_sel and adapter_type == "static_html") else adapter_type
    pag = (
        PaginationRule(mode="next_selector", next_selector=next_sel, next_attribute="href")
        if next_sel
        else PaginationRule(mode="none")
    )

    return DiscoveredMappingSuggestion(
        adapter_type=effective_adapter,  # type: ignore[arg-type]
        fetcher_type=fetcher_type,  # type: ignore[arg-type]
        item_container_selector=best_container,
        wait_for_selector=best_container if adapter_type == "js_spa" else None,
        pagination=pag,
        fields=fields,
        sample_count_on_page=best_count,
        explanation=(
            f"Detected {best_count} repeating '{best_container}' items on the sample page and suggested {len(fields)} fields."
            if best_container and fields
            else "No repeating listing pattern was auto-detected. Add selectors manually below."
        ),
    )


def _extract_child_rules_from_html_node(container: LexborNode) -> list[FieldRule]:
    rules: list[FieldRule] = []
    used_names: set[str] = set()

    for child in container.css("*"):
        tag = (child.tag or "").lower()
        if tag in {"tbody", "thead", "ul", "ol", "section"}:
            continue
        cls = (child.attributes.get("class") or "").strip()
        first_cls = cls.split()[0] if cls else ""
        if not first_cls and tag not in {"h1", "h2", "h3", "time", "a"}:
            continue

        sel = f"{tag}.{first_cls}" if first_cls else tag
        attr: str | None = None
        sample_val = child.text(strip=True)

        if tag == "time" and child.attributes.get("datetime"):
            attr = "datetime"
            sample_val = child.attributes.get("datetime") or sample_val
        elif tag == "a" and child.attributes.get("href") and not sample_val:
            attr = "href"
            sample_val = child.attributes.get("href") or ""

        if not sample_val and attr is None:
            continue

        friendly = _guess_field_name(first_cls or tag, sample_val)
        base_friendly = friendly
        suffix = 2
        while friendly in used_names:
            friendly = f"{base_friendly}_{suffix}"
            suffix += 1
        used_names.add(friendly)

        ftype = _infer_field_type(friendly, sample_val)
        rules.append(
            FieldRule(
                name=friendly,
                selector=sel,
                attribute=attr,
                field_type=ftype,
                required=(friendly in {"external_id", "title"}),
                min_value=0.0 if ftype == "float" and "price" in friendly else None,
            )
        )
        if len(rules) >= 10:
            break
    return rules


def _guess_field_name(token: str, sample_val: str) -> str:
    low = token.lower().replace("-", "_")
    for prefix in ("c_", "col_", "spa_", "item_", "ext_"):
        if low.startswith(prefix) and len(low) > len(prefix):
            low = low[len(prefix) :]
    if low in {"id", "sku", "code"}:
        return "external_id"
    if "title" in low or "name" in low or low in {"h1", "h2", "h3"}:
        return "title"
    if "cat" in low:
        return "category"
    if "price" in low or "cost" in low or sample_val.strip().startswith(("$", "USD ")):
        return "price"
    if "rating" in low or "score" in low:
        return "rating"
    if "stock" in low or "avail" in low:
        return "in_stock"
    if "date" in low or low == "time":
        return "published_date"
    return re.sub(r"[^a-z0-9_]", "_", low).strip("_") or "field"


def _infer_field_type(name: str, sample_val: Any) -> Any:
    low = name.lower()
    if isinstance(sample_val, bool) or "stock" in low or "available" in low:
        return "bool"
    if isinstance(sample_val, float) or "price" in low or "rating" in low:
        return "float"
    if isinstance(sample_val, int) and "id" not in low:
        return "int"
    if "date" in low or (isinstance(sample_val, str) and re.match(r"^\d{4}-\d{2}-\d{2}", sample_val.strip())):
        return "iso_date"
    if "url" in low or "link" in low:
        return "url"
    return "str"


async def extract_representative_preview(
    sites: list[SiteConfig],
    max_records_per_site: int = 6,
    user_agent: str = "DataHarvestPro/1.0",
) -> PreviewBatchOutcome:
    """Fetch a small live sample across configured sites without running the full extraction job."""
    outcome = PreviewBatchOutcome()
    enabled_sites = [s for s in sites if s.enabled]
    if not enabled_sites:
        outcome.notes.append("No enabled websites to preview.")
        return outcome

    fetcher = HTTPXFetcher(user_agent=user_agent, max_connections=8, default_timeout_s=12.0)
    pw_fetcher: PlaywrightFetcher | None = None
    discovery = DiscoveryManager(user_agent=user_agent)
    dedup = RunDeduplicator()
    seen_columns: list[str] = []

    started = time.perf_counter()
    pages_probed = 0

    try:
        for site in enabled_sites:
            for f in site.fields:
                if f.name not in seen_columns:
                    seen_columns.append(f.name)

            probe_url = site.seed_urls[0] if site.seed_urls else ""
            if not probe_url and site.sitemap_url:
                s_urls = await discovery.discover_sitemap_urls(site.sitemap_url, client=fetcher.client, max_urls=2)
                probe_url = s_urls[0] if s_urls else ""
            if not probe_url:
                outcome.notes.append(f"{site.name}: No starting page configured.")
                continue

            allowed, _, _ = await discovery.check_url_allowed(
                probe_url,
                client=fetcher.client,
                respect_robots_txt=site.respect_robots_txt,
            )
            if not allowed:
                outcome.notes.append(f"{site.name}: Restricted by robots.txt — skipped.")
                continue

            adapter = AdapterRegistry.create(site)
            fetch_res = await fetcher.fetch(probe_url, timeout_s=site.request_timeout_s, extra_headers=site.headers)
            pages_probed += 1
            parsed = adapter.parse(fetch_res)

            if parsed.needs_js_render and (site.fetcher_type in ("playwright_auto", "playwright_always") or site.adapter_type == "js_spa"):
                if is_playwright_chromium_available():
                    if pw_fetcher is None:
                        pw_fetcher = PlaywrightFetcher(user_agent=user_agent, pool_size=1)
                    js_res = await pw_fetcher.fetch(
                        probe_url,
                        wait_for_selector=site.wait_for_selector,
                        timeout_s=site.request_timeout_s,
                    )
                    parsed = adapter.parse(js_res)
                else:
                    outcome.notes.append(f"{site.name}: Requires Playwright Chromium for JavaScript rendering.")

            if not parsed.records:
                outcome.notes.append(f"{site.name}: 0 sample records matched current field rules on {probe_url}.")
                continue

            for raw in parsed.records[:max_records_per_site]:
                canon = process_and_validate_record(raw, site)
                is_dup = False
                if canon.record_uid:
                    verdict = dedup.classify(canon.record_uid, canon.content_hash, canon.source_url)
                    is_dup = verdict.status in ("EXACT_DUPLICATE", "CROSS_URL_DUPLICATE")

                missing = [f.name for f in site.fields if canon.data.get(f.name) is None]
                warnings = [*canon.validation_errors, *canon.suspicious_flags]
                outcome.rows.append(
                    PreviewSampleRow(
                        site_id=site.site_id,
                        site_name=site.name,
                        source_url=canon.source_url,
                        data=canon.data,
                        is_valid=canon.is_valid,
                        missing_fields=missing,
                        warnings=warnings,
                        is_duplicate=is_dup,
                    )
                )
    finally:
        if pw_fetcher is not None:
            await pw_fetcher.close()
        await fetcher.close()

    elapsed = max(0.001, time.perf_counter() - started)
    outcome.detected_columns = seen_columns
    outcome.total_pages_probed = pages_probed
    outcome.measured_pages_per_sec = round(pages_probed / elapsed, 2) if pages_probed > 0 else 0.0
    return outcome
