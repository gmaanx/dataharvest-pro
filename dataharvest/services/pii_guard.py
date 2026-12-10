"""Safeguards preventing unauthorized automated collection of sensitive personal information (PII)."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


# Reserved synthetic & loopback hosts strictly permitted for local testing
_LOCAL_OR_SYNTHETIC_SUFFIXES = (
    "localhost",
    "127.0.0.1",
    "::1",
    ".example.invalid",
    ".example.org",
    ".example.com",
    ".example",
    ".local",
)

# Hosts representing personal adult-service directories or restricted social platforms
# whose public access policies / privacy risks prohibit unauthenticated automated PII harvesting.
_UNAUTHORIZED_SENSITIVE_PII_HOSTS: dict[str, str] = {
    "tryst.link": (
        "Personal adult-worker directory whose robots.txt disallows all non-search crawlers (Disallow: /) "
        "and contains sensitive individual contact details."
    ),
    "eros.com": (
        "Personal adult-service directory protected by Cloudflare with disallowed search/contact/query routes "
        "and sensitive individual PII."
    ),
    "eurogirlsescort.com": (
        "Personal adult-service directory containing sensitive individual contact details protected by Cloudflare "
        "and strict Crawl-delay constraints."
    ),
    "onlyfans.com": (
        "Creator platform protected by Cloudflare whose robots.txt disallows /*/likes and restricts automated "
        "personal profile scraping."
    ),
    "instagram.com": (
        "Social platform whose robots.txt and Automated Data Collection Terms explicitly prohibit automated "
        "collection without express written permission / official Meta Graph API authorization."
    ),
}


@dataclass(frozen=True, slots=True)
class PiiPolicyDecision:
    allowed: bool
    code: str | None = None
    reason: str | None = None
    hostname: str = ""


def _extract_hostname(url: str) -> str:
    raw = url.strip()
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").strip().lower()
    return host


def is_local_or_synthetic_host(hostname: str) -> bool:
    if not hostname:
        return False
    if hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    return any(hostname.endswith(sfx) for sfx in _LOCAL_OR_SYNTHETIC_SUFFIXES if sfx.startswith("."))


def evaluate_source_pii_policy(url: str) -> PiiPolicyDecision:
    """Block unauthorized live collection from sensitive personal directories or restricted social platforms."""
    host = _extract_hostname(url)
    if not host:
        return PiiPolicyDecision(
            allowed=False,
            code="INVALID_SOURCE_HOST",
            reason="URL does not contain a valid hostname.",
            hostname="",
        )

    if is_local_or_synthetic_host(host):
        return PiiPolicyDecision(allowed=True, hostname=host)

    for blocked_domain, explanation in _UNAUTHORIZED_SENSITIVE_PII_HOSTS.items():
        if host == blocked_domain or host.endswith("." + blocked_domain):
            return PiiPolicyDecision(
                allowed=False,
                code="POLICY_UNAUTHORIZED_SENSITIVE_PII_SOURCE",
                reason=f"Blocked unauthorized collection from {blocked_domain}: {explanation}",
                hostname=host,
            )

    return PiiPolicyDecision(allowed=True, hostname=host)
