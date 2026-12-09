"""Asynchronous connection-reusing HTTPX fetcher with ETag/Last-Modified conditional requests."""

from __future__ import annotations

import time

import httpx

from dataharvest.discovery import detect_access_restriction
from dataharvest.fetchers.base import (
    FetchOutcome,
    PermanentFetchError,
    PolicyBlockedFetchError,
    TransientFetchError,
    parse_retry_after,
)


class HTTPXFetcher:
    """Lightweight async HTTP fetcher reusing persistent connection pools."""

    def __init__(
        self,
        user_agent: str,
        max_connections: int = 128,
        max_keepalive_connections: int = 64,
        default_timeout_s: float = 15.0,
    ) -> None:
        self.user_agent = user_agent
        self._client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(default_timeout_s),
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=30.0,
            ),
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
        )

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch(
        self,
        url: str,
        timeout_s: float = 15.0,
        extra_headers: dict[str, str] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FetchOutcome:
        headers: dict[str, str] = dict(extra_headers or {})
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        started = time.perf_counter()
        try:
            resp = await self._client.get(url, headers=headers, timeout=timeout_s)
        except httpx.TimeoutException as exc:
            raise TransientFetchError("TIMEOUT", f"Request timed out for {url}: {exc}") from exc
        except httpx.TransportError as exc:
            raise TransientFetchError("NETWORK_ERROR", f"Network interruption for {url}: {exc}") from exc

        latency_ms = (time.perf_counter() - started) * 1000.0
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        retry_after = parse_retry_after(resp_headers.get("retry-after"))

        if resp.status_code == 304:
            return FetchOutcome(
                url=url,
                final_url=str(resp.url),
                status_code=304,
                body_text="",
                headers=resp_headers,
                latency_ms=latency_ms,
                not_modified=True,
                etag=resp_headers.get("etag") or etag,
                last_modified=resp_headers.get("last-modified") or last_modified,
            )

        body_text = resp.text
        restriction = detect_access_restriction(resp.status_code, body_text, resp_headers)
        if restriction is not None:
            raise PolicyBlockedFetchError(
                restriction,
                f"Access policy / anti-bot restriction ({restriction}) at {url}",
                status_code=resp.status_code,
            )

        if resp.status_code == 429:
            raise TransientFetchError(
                "HTTP_429_RATE_LIMITED",
                f"Rate limited (429) at {url}",
                status_code=429,
                retry_after_s=retry_after,
            )

        if resp.status_code in (408, 500, 502, 503, 504):
            raise TransientFetchError(
                f"HTTP_{resp.status_code}",
                f"Transient server error ({resp.status_code}) at {url}",
                status_code=resp.status_code,
                retry_after_s=retry_after,
            )

        if 400 <= resp.status_code < 500:
            raise PermanentFetchError(
                f"HTTP_{resp.status_code}",
                f"Permanent client error ({resp.status_code}) at {url}",
                status_code=resp.status_code,
            )

        return FetchOutcome(
            url=url,
            final_url=str(resp.url),
            status_code=resp.status_code,
            body_text=body_text,
            headers=resp_headers,
            latency_ms=latency_ms,
            not_modified=False,
            etag=resp_headers.get("etag"),
            last_modified=resp_headers.get("last-modified"),
            rendered_via_js=False,
            retry_after_s=retry_after,
        )
