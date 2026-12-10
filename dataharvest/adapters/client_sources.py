"""Three independent source adapters producing the client's exact 14-column profile schema.

Adapters implemented:
1. SourceAlphaDirectoryAdapter (source_alpha_directory):
   HTML directory cards & profile detail pages parsed via Selectolax Lexbor, supporting
   next-link pagination, detail-link discovery, DOM structure-change detection, independent
   error counters, and resumable checkpoint cursors.
2. SourceBetaApiAdapter (source_beta_api):
   REST JSON API adapter supporting cursor pagination and individual profile endpoints,
   nested metric traversal, unavailable-metric preservation, JSON schema-drift detection,
   independent error reporting, and cursor checkpoint persistence.
3. SourceGammaHybridAdapter (source_gamma_hybrid):
   Sitemap-discovered hybrid HTML + JSON-LD profile adapter combining DOM attributes with
   embedded <script type="application/ld+json"> social telemetry, marking failed_fields cleanly
   if embedded JSON-LD is malformed without losing valid DOM fields or fabricating counts.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.discovery import canonicalize_url
from dataharvest.fetchers.base import FetchOutcome, PermanentFetchError


def _attr_or_text(node: LexborNode | None, attr: str | None = None) -> str | None:
    if node is None:
        return None
    if attr:
        val = node.attributes.get(attr)
        return val.strip() if isinstance(val, str) and val.strip() else None
    txt = node.text(separator=" ", strip=True)
    return txt if txt != "" else None


def _set_url_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    qs = parse_qs(parts.query, keep_blank_values=True)
    qs[key] = [value]
    flat = [(k, v) for k, vals in sorted(qs.items()) for v in vals]
    return canonicalize_url(urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(flat), "")))


class SourceAlphaDirectoryAdapter(WebsiteExtractionAdapter):
    """Source 1: Paginated HTML Directory & Profile Detail Adapter."""

    SOURCE_DEFAULT_LABEL = "Alpha Directory (Synthetic)"

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        if not outcome.body_text or not outcome.body_text.strip():
            self.record_source_error("EMPTY_BODY")
            return ParseResult(structure_warning="ALPHA_EMPTY_RESPONSE")

        tree = LexborHTMLParser(outcome.body_text)
        dir_root = tree.css_first("section#alpha-directory")
        detail_root = tree.css_first("article#alpha-profile-detail")

        if dir_root is None and detail_root is None:
            self.record_source_error("STRUCTURE_DRIFT")
            return ParseResult(structure_warning="ALPHA_STRUCTURE_DRIFT")

        records: list[RawExtractedRecord] = []
        next_urls: list[str] = []

        if detail_root is not None:
            rec = self._extract_alpha_node(detail_root, outcome)
            if rec is not None:
                records.append(rec)

        if dir_root is not None:
            for card in dir_root.css("article.alpha-card"):
                rec = self._extract_alpha_node(card, outcome)
                if rec is not None:
                    records.append(rec)

            for detail_a in dir_root.css("a.alpha-detail-link"):
                href = detail_a.attributes.get("href")
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))

            next_sel = self.site_config.pagination.next_selector or "a.alpha-next"
            for next_a in tree.css(next_sel):
                href = next_a.attributes.get("href")
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))

        self._checkpoint_state["pages_parsed"] = int(self._checkpoint_state.get("pages_parsed", 0)) + 1
        self._checkpoint_state["records_emitted"] = int(self._checkpoint_state.get("records_emitted", 0)) + len(records)
        self._checkpoint_state["last_url"] = outcome.final_url

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))

    def _extract_alpha_node(self, node: LexborNode, outcome: FetchOutcome) -> RawExtractedRecord | None:
        profile_href = _attr_or_text(node.css_first("a.alpha-profile-url"), "href")
        profile_url = (
            canonicalize_url(profile_href, outcome.final_url)
            if (profile_href and not profile_href.lower().startswith("javascript:"))
            else (profile_href or outcome.final_url)
        )

        source_label = _attr_or_text(node, "data-source") or self.site_config.name or self.SOURCE_DEFAULT_LABEL
        name_val = _attr_or_text(node.css_first(".alpha-name"))
        city_val = _attr_or_text(node.css_first(".alpha-city"))
        email_val = _attr_or_text(node.css_first("a.alpha-email"), "href") or _attr_or_text(
            node.css_first(".alpha-email")
        )
        phone_val = _attr_or_text(node.css_first(".alpha-phone"))
        web_val = _attr_or_text(node.css_first("a.alpha-website"), "href")
        of_link = _attr_or_text(node.css_first("a.alpha-of-link"), "href")
        of_likes = _attr_or_text(node.css_first(".alpha-of-likes"))
        ig_link = _attr_or_text(node.css_first("a.alpha-ig-link"), "href")
        ig_followers = _attr_or_text(node.css_first(".alpha-ig-followers"))
        other_social = _attr_or_text(node.css_first(".alpha-other-social"))
        other_data = _attr_or_text(node.css_first(".alpha-other-data"))
        date_scraped = _attr_or_text(node.css_first("time.alpha-scraped-at"), "datetime") or _attr_or_text(
            node.css_first(".alpha-scraped-at")
        )

        fields: dict[str, Any] = {
            "Source Website": source_label,
            "City": city_val,
            "Profile URL": profile_url,
            "Name": name_val,
            "Email": email_val,
            "Phone Number": phone_val,
            "Personal Website": web_val,
            "OnlyFans Link": of_link,
            "OnlyFans Likes": of_likes,
            "Instagram Link": ig_link,
            "Instagram Followers": ig_followers,
            "Other Social Links": other_social,
            "Other Profile Data": other_data,
            "Date Scraped": date_scraped,
        }
        return RawExtractedRecord(
            site_id=self.site_config.site_id,
            source_url=outcome.final_url,
            fields=fields,
            http_status=outcome.status_code,
            rendered_via_js=outcome.rendered_via_js,
        )


class SourceBetaApiAdapter(WebsiteExtractionAdapter):
    """Source 2: Cursor-Paginated REST JSON API Adapter."""

    SOURCE_DEFAULT_LABEL = "Beta Creator API (Synthetic)"

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        if not outcome.body_text or not outcome.body_text.strip():
            self.record_source_error("EMPTY_BODY")
            return ParseResult(structure_warning="BETA_EMPTY_RESPONSE")

        try:
            payload = json.loads(outcome.body_text)
        except json.JSONDecodeError as exc:
            self.record_source_error("MALFORMED_JSON")
            raise PermanentFetchError("INVALID_JSON", f"Malformed JSON at {outcome.final_url}: {exc}") from exc

        if not isinstance(payload, dict) or "data" not in payload or not isinstance(payload.get("data"), dict):
            self.record_source_error("STRUCTURE_DRIFT")
            return ParseResult(structure_warning="BETA_JSON_SCHEMA_DRIFT")

        data_obj: dict[str, Any] = payload["data"]
        raw_profiles: list[dict[str, Any]] = []
        if isinstance(data_obj.get("profiles"), list):
            raw_profiles.extend(p for p in data_obj["profiles"] if isinstance(p, dict))
        if isinstance(data_obj.get("profile"), dict):
            raw_profiles.append(data_obj["profile"])

        records: list[RawExtractedRecord] = []
        for item in raw_profiles:
            contact = item.get("contact") if isinstance(item.get("contact"), dict) else {}
            metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
            socials = item.get("socials") if isinstance(item.get("socials"), dict) else {}

            raw_profile_url = item.get("profile_url")
            if isinstance(raw_profile_url, str) and raw_profile_url and not raw_profile_url.lower().startswith("javascript:"):
                profile_url: Any = canonicalize_url(raw_profile_url, outcome.final_url)
            else:
                profile_url = raw_profile_url

            other_socials_raw = socials.get("other_links")
            if isinstance(other_socials_raw, list):
                other_socials_val = " | ".join(str(x).strip() for x in other_socials_raw if str(x).strip()) or None
            else:
                other_socials_val = other_socials_raw

            fields: dict[str, Any] = {
                "Source Website": item.get("source_website") or self.site_config.name or self.SOURCE_DEFAULT_LABEL,
                "City": item.get("city"),
                "Profile URL": profile_url,
                "Name": item.get("display_name"),
                "Email": contact.get("email"),
                "Phone Number": contact.get("phone"),
                "Personal Website": contact.get("website"),
                "OnlyFans Link": socials.get("onlyfans_url"),
                "OnlyFans Likes": metrics.get("onlyfans_likes"),
                "Instagram Link": socials.get("instagram_url"),
                "Instagram Followers": metrics.get("instagram_followers"),
                "Other Social Links": other_socials_val,
                "Other Profile Data": item.get("bio_summary"),
                "Date Scraped": item.get("scraped_at"),
            }
            records.append(
                RawExtractedRecord(
                    site_id=self.site_config.site_id,
                    source_url=outcome.final_url,
                    fields=fields,
                    http_status=outcome.status_code,
                    rendered_via_js=False,
                )
            )

        next_urls: list[str] = []
        if isinstance(data_obj.get("detail_urls"), list):
            for d_url in data_obj["detail_urls"]:
                if isinstance(d_url, str) and d_url.strip():
                    next_urls.append(canonicalize_url(d_url.strip(), outcome.final_url))

        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        next_cursor = meta.get("next_cursor")
        if next_cursor is not None and str(next_cursor).strip() != "":
            cursor_str = str(next_cursor).strip()
            self._checkpoint_state["last_cursor"] = cursor_str
            if cursor_str.startswith(("http://", "https://", "/")):
                next_urls.append(canonicalize_url(cursor_str, outcome.final_url))
            else:
                cursor_param = self.site_config.pagination.cursor_param or "cursor"
                next_urls.append(_set_url_param(outcome.final_url, cursor_param, cursor_str))

        self._checkpoint_state["pages_parsed"] = int(self._checkpoint_state.get("pages_parsed", 0)) + 1
        self._checkpoint_state["records_emitted"] = int(self._checkpoint_state.get("records_emitted", 0)) + len(records)

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))


class SourceGammaHybridAdapter(WebsiteExtractionAdapter):
    """Source 3: Sitemap & Hybrid HTML + Embedded JSON-LD Profile Adapter."""

    SOURCE_DEFAULT_LABEL = "Gamma Showcase (Synthetic)"
    _JSONLD_SOCIAL_FIELDS = frozenset(
        {"OnlyFans Link", "OnlyFans Likes", "Instagram Link", "Instagram Followers"}
    )

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        if not outcome.body_text or not outcome.body_text.strip():
            self.record_source_error("EMPTY_BODY")
            return ParseResult(structure_warning="GAMMA_EMPTY_RESPONSE")

        tree = LexborHTMLParser(outcome.body_text)
        profile_node = tree.css_first("main#gamma-profile")
        showcase_node = tree.css_first("section#gamma-showcase")

        if profile_node is None and showcase_node is None:
            self.record_source_error("STRUCTURE_DRIFT")
            return ParseResult(structure_warning="GAMMA_STRUCTURE_DRIFT")

        records: list[RawExtractedRecord] = []
        next_urls: list[str] = []

        if profile_node is not None:
            records.append(self._extract_gamma_unit(profile_node, outcome))

        if showcase_node is not None:
            for unit in showcase_node.css("div.gamma-item"):
                records.append(self._extract_gamma_unit(unit, outcome))
            for link_a in showcase_node.css("a.gamma-profile-link"):
                href = link_a.attributes.get("href")
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))
            for next_a in tree.css("a.gamma-next"):
                href = next_a.attributes.get("href")
                if href:
                    next_urls.append(canonicalize_url(href, outcome.final_url))

        self._checkpoint_state["pages_parsed"] = int(self._checkpoint_state.get("pages_parsed", 0)) + 1
        self._checkpoint_state["records_emitted"] = int(self._checkpoint_state.get("records_emitted", 0)) + len(records)
        self._checkpoint_state["last_url"] = outcome.final_url

        return ParseResult(records=records, next_urls=list(dict.fromkeys(next_urls)))

    def _extract_gamma_unit(self, container: LexborNode, outcome: FetchOutcome) -> RawExtractedRecord:
        canonical_href = _attr_or_text(container.css_first("a.gamma-canonical"), "href")
        if canonical_href and not canonical_href.lower().startswith("javascript:"):
            profile_url = canonicalize_url(canonical_href, outcome.final_url)
        else:
            profile_url = canonical_href or outcome.final_url

        source_label = _attr_or_text(container, "data-source") or self.site_config.name or self.SOURCE_DEFAULT_LABEL
        name_val = _attr_or_text(container.css_first(".gamma-name"))
        city_val = _attr_or_text(container.css_first(".gamma-city"))
        email_val = _attr_or_text(container.css_first("a.gamma-email"), "href") or _attr_or_text(
            container.css_first(".gamma-email")
        )
        phone_val = _attr_or_text(container.css_first(".gamma-phone"))
        web_val = _attr_or_text(container.css_first("a.gamma-web"), "href")
        other_social = _attr_or_text(container.css_first(".gamma-other-social"))
        other_data = _attr_or_text(container.css_first(".gamma-other-data"))
        date_scraped = _attr_or_text(container.css_first("meta.gamma-scraped"), "content") or _attr_or_text(
            container.css_first(".gamma-scraped")
        )

        of_link: Any = None
        of_likes: Any = None
        ig_link: Any = None
        ig_followers: Any = None
        failed_fields: set[str] = set()

        ld_node = container.css_first("script.gamma-social-jsonld")
        if ld_node is not None:
            raw_ld = ld_node.text(strip=True)
            if raw_ld:
                try:
                    ld_obj = json.loads(raw_ld)
                    if isinstance(ld_obj, dict):
                        of_obj = ld_obj.get("onlyfans") if isinstance(ld_obj.get("onlyfans"), dict) else {}
                        ig_obj = ld_obj.get("instagram") if isinstance(ld_obj.get("instagram"), dict) else {}
                        of_link = of_obj.get("url")
                        of_likes = of_obj.get("likes")
                        ig_link = ig_obj.get("url")
                        ig_followers = ig_obj.get("followers")
                    else:
                        self.record_source_error("MALFORMED_JSONLD")
                        failed_fields.update(self._JSONLD_SOCIAL_FIELDS)
                except json.JSONDecodeError:
                    self.record_source_error("MALFORMED_JSONLD")
                    failed_fields.update(self._JSONLD_SOCIAL_FIELDS)

        fields: dict[str, Any] = {
            "Source Website": source_label,
            "City": city_val,
            "Profile URL": profile_url,
            "Name": name_val,
            "Email": email_val,
            "Phone Number": phone_val,
            "Personal Website": web_val,
            "OnlyFans Link": of_link,
            "OnlyFans Likes": of_likes,
            "Instagram Link": ig_link,
            "Instagram Followers": ig_followers,
            "Other Social Links": other_social,
            "Other Profile Data": other_data,
            "Date Scraped": date_scraped,
        }
        return RawExtractedRecord(
            site_id=self.site_config.site_id,
            source_url=outcome.final_url,
            fields=fields,
            http_status=outcome.status_code,
            rendered_via_js=outcome.rendered_via_js,
            failed_fields=failed_fields,
        )
