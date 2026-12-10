"""Website discovery, URL canonicalization, sitemap parsing, and robots.txt/policy compliance."""

from __future__ import annotations

import asyncio
import re
import urllib.robotparser
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import httpx

from dataharvest.services.pii_guard import evaluate_source_pii_policy


_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
    }
)

_COMBINED_CAPTCHA_RE = re.compile(
    r"g-recaptcha|cf-turnstile|h-captcha|verify you are human|complete the security check|<title>\s*just a moment\.\.\.\s*</title>|captcha-delivery\.com",
    re.IGNORECASE,
)
_ALREADY_CANONICAL_URL_RE = re.compile(r"^https?://[a-z0-9.\-]+(?::(?!80/|443/)\d+)?/[^\s?#]*$")


def canonicalize_url(url: str, base_url: str | None = None) -> str:
    """Resolve relative links, strip tracking params/fragments, and normalize query order."""
    if _ALREADY_CANONICAL_URL_RE.match(url):
        return url
    resolved = urljoin(base_url, url.strip()) if base_url else url.strip()
    parts = urlsplit(resolved)
    scheme = parts.scheme.lower() or "http"
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = parts.path or "/"
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    filtered_query.sort(key=lambda pair: (pair[0], pair[1]))
    encoded_query = urlencode(filtered_query, doseq=True)
    return urlunsplit((scheme, netloc, path, encoded_query, ""))


def extract_origin(url: str) -> str:
    """Return scheme://netloc for a URL."""
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def detect_access_restriction(
    status_code: int,
    body_text: str,
    headers: dict[str, str] | None = None,
) -> str | None:
    """Detect authentication walls, 403 blocks, or CAPTCHA challenges.

    DataHarvest Pro NEVER attempts to bypass authentication, CAPTCHAs, or anti-bot challenges.
    """
    if status_code == 401:
        return "HTTP_401_AUTHENTICATION_REQUIRED"
    if status_code == 403:
        if body_text and _COMBINED_CAPTCHA_RE.search(body_text[:16384]):
            return "CAPTCHA_OR_ANTIBOT_CHALLENGE"
        return "HTTP_403_FORBIDDEN"

    if headers:
        cf_mit = headers.get("cf-mitigated") or headers.get("Cf-Mitigated")
        if cf_mit and "challenge" in cf_mit.lower():
            return "CAPTCHA_OR_ANTIBOT_CHALLENGE"

    if body_text and status_code in (200, 429, 503):
        if _COMBINED_CAPTCHA_RE.search(body_text[:16384]):
            return "CAPTCHA_OR_ANTIBOT_CHALLENGE"
    return None


@dataclass(slots=True)
class RobotsPolicy:
    origin: str
    parser: urllib.robotparser.RobotFileParser
    disallow_all: bool = False
    has_disallow_rules: bool = True
    crawl_delay_s: float | None = None


class DiscoveryManager:
    """Handles robots.txt caching, Crawl-delay discovery, and XML sitemap expansion."""

    def __init__(self, user_agent: str = "DataHarvestPro/1.0") -> None:
        self.user_agent = user_agent
        self._robots_cache: dict[str, RobotsPolicy] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def get_robots_policy(self, url: str, client: httpx.AsyncClient) -> RobotsPolicy:
        origin = extract_origin(url)
        if origin in self._robots_cache:
            return self._robots_cache[origin]

        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin in self._robots_cache:
                return self._robots_cache[origin]

            robots_url = f"{origin}/robots.txt"
            rp = urllib.robotparser.RobotFileParser()
            rp.set_url(robots_url)
            disallow_all = False
            has_disallow_rules = False
            crawl_delay: float | None = None

            try:
                resp = await client.get(robots_url, headers={"User-Agent": self.user_agent}, timeout=10.0)
                if resp.status_code in (401, 403):
                    disallow_all = True
                    has_disallow_rules = True
                elif 200 <= resp.status_code < 300:
                    lines = resp.text.splitlines()
                    rp.parse(lines)
                    for raw_l in lines:
                        clean_l = raw_l.split("#", 1)[0].strip()
                        if clean_l.lower().startswith("disallow:"):
                            dis_path = clean_l.split(":", 1)[1].strip()
                            if dis_path:
                                has_disallow_rules = True
                                break
                    raw_delay = rp.crawl_delay(self.user_agent) or rp.crawl_delay("*")
                    if raw_delay is not None:
                        crawl_delay = float(raw_delay)
                    else:
                        crawl_delay = _extract_float_crawl_delay(lines, self.user_agent)
                else:
                    rp.parse([])
            except httpx.HTTPError:
                rp.parse([])

            policy = RobotsPolicy(
                origin=origin,
                parser=rp,
                disallow_all=disallow_all,
                has_disallow_rules=has_disallow_rules,
                crawl_delay_s=crawl_delay,
            )
            self._robots_cache[origin] = policy
            return policy

    async def check_url_allowed(
        self,
        url: str,
        client: httpx.AsyncClient,
        respect_robots_txt: bool = True,
        enforce_pii_guard: bool = True,
    ) -> tuple[bool, str | None, float | None]:
        """Return (allowed, block_reason, crawl_delay_s)."""
        if enforce_pii_guard:
            pii_dec = evaluate_source_pii_policy(url)
            if not pii_dec.allowed:
                return False, pii_dec.code or "POLICY_UNAUTHORIZED_SENSITIVE_PII_SOURCE", None
        if not respect_robots_txt:
            return True, None, None
        policy = await self.get_robots_policy(url, client)
        if policy.disallow_all:
            return False, "ROBOTS_TXT_AUTH_RESTRICTED", policy.crawl_delay_s
        if policy.has_disallow_rules and not policy.parser.can_fetch(self.user_agent, url):
            return False, "ROBOTS_TXT_DISALLOWED", policy.crawl_delay_s
        return True, None, policy.crawl_delay_s

    async def discover_sitemap_urls(
        self,
        sitemap_url: str,
        client: httpx.AsyncClient,
        max_urls: int = 250_000,
    ) -> list[str]:
        """Recursively parse XML sitemap and sitemapindex documents."""
        discovered: list[str] = []
        visited_sitemaps: set[str] = set()

        async def _walk(url: str) -> None:
            if url in visited_sitemaps or len(discovered) >= max_urls:
                return
            visited_sitemaps.add(url)
            resp: httpx.Response | None = None
            for attempt in range(4):
                try:
                    resp = await client.get(url, headers={"User-Agent": self.user_agent}, timeout=15.0)
                except httpx.HTTPError:
                    await asyncio.sleep(0.1 * (2 ** attempt))
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    ra = resp.headers.get("Retry-After")
                    delay = float(ra) if (ra and ra.replace(".", "", 1).isdigit()) else (0.1 * (2 ** attempt))
                    await asyncio.sleep(min(delay, 5.0))
                    continue
                break
            if resp is None or resp.status_code != 200:
                return
            try:
                root = ET.fromstring(resp.text)
            except ET.ParseError:
                return

            tag_name = _local_xml_name(root.tag)
            if tag_name == "sitemapindex":
                child_sitemaps: list[str] = []
                for elem in root:
                    if _local_xml_name(elem.tag) == "sitemap":
                        loc = _find_child_text(elem, "loc")
                        if loc:
                            child_sitemaps.append(canonicalize_url(loc, url))
                for child_url in child_sitemaps:
                    await _walk(child_url)
            elif tag_name == "urlset":
                for elem in root:
                    if len(discovered) >= max_urls:
                        break
                    if _local_xml_name(elem.tag) == "url":
                        loc = _find_child_text(elem, "loc")
                        if loc:
                            discovered.append(canonicalize_url(loc, url))

        await _walk(canonicalize_url(sitemap_url))
        return discovered


def _local_xml_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _find_child_text(elem: ET.Element, target_local_name: str) -> str | None:
    for child in elem:
        if _local_xml_name(child.tag) == target_local_name and child.text:
            return child.text.strip()
    return None


def _extract_float_crawl_delay(lines: list[str], user_agent: str) -> float | None:
    """Fallback parser for fractional Crawl-delay directives (stdlib robotparser truncates/skips floats)."""
    ua_lower = user_agent.lower()
    active_agents: list[str] = []
    wildcard_delay: float | None = None
    specific_delay: float | None = None

    for raw_line in lines:
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = [part.strip() for part in line.split(":", 1)]
        k_low = key.lower()
        if k_low == "user-agent":
            active_agents = [val.lower()]
        elif k_low == "crawl-delay":
            try:
                parsed_delay = float(val)
            except ValueError:
                continue
            if parsed_delay <= 0:
                continue
            for agent in active_agents:
                if agent == "*":
                    wildcard_delay = parsed_delay
                elif agent in ua_lower:
                    specific_delay = parsed_delay
    return specific_delay if specific_delay is not None else wildcard_delay
