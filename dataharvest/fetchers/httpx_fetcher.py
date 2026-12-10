"""Asynchronous connection-reusing HTTP fetcher (HTTPX + C-accelerated aiohttp keep-alive pool) with ETag/304 support."""

from __future__ import annotations

import asyncio
import mimetypes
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
        self.max_connections = max_connections
        self.default_timeout_s = default_timeout_s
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
        self._aio_session = None

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    def _get_aio_session(self):
        if self._aio_session is None or self._aio_session.closed:
            if not mimetypes.inited:
                try:
                    mimetypes.init(files=[])
                except Exception:
                    mimetypes.inited = True
            import aiohttp

            connector = aiohttp.TCPConnector(
                limit=self.max_connections,
                limit_per_host=self.max_connections,
                ttl_dns_cache=300,
                keepalive_timeout=30.0,
            )
            self._aio_session = aiohttp.ClientSession(
                connector=connector,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
            )
        return self._aio_session

    async def close(self) -> None:
        if self._aio_session is not None and not self._aio_session.closed:
            await self._aio_session.close()
            self._aio_session = None
        await self._client.aclose()

    async def fetch(
        self,
        url: str,
        timeout_s: float = 15.0,
        extra_headers: dict[str, str] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FetchOutcome:
        import aiohttp

        headers: dict[str, str] | None = None
        if extra_headers or etag or last_modified:
            headers = dict(extra_headers or {})
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified

        session = self._get_aio_session()
        client_timeout = aiohttp.ClientTimeout(total=timeout_s)
        started = time.perf_counter()
        try:
            async with session.get(url, headers=headers, timeout=client_timeout, allow_redirects=True) as resp:
                status_code = resp.status
                final_url = str(resp.url)
                raw_hdrs = resp.headers
                retry_after = parse_retry_after(raw_hdrs.get("Retry-After"))
                etag_hdr = raw_hdrs.get("ETag")
                lm_hdr = raw_hdrs.get("Last-Modified")

                if status_code == 304:
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    resp_headers = {k.lower(): v for k, v in raw_hdrs.items()}
                    return FetchOutcome(
                        url=url,
                        final_url=final_url,
                        status_code=304,
                        body_text="",
                        headers=resp_headers,
                        latency_ms=latency_ms,
                        not_modified=True,
                        etag=etag_hdr or etag,
                        last_modified=lm_hdr or last_modified,
                    )

                body_text = await resp.text(errors="replace")
                latency_ms = (time.perf_counter() - started) * 1000.0
                cf_mit = raw_hdrs.get("cf-mitigated")
                resp_headers = {"cf-mitigated": cf_mit} if cf_mit else {}
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise TransientFetchError("TIMEOUT", f"Request timed out for {url}: {exc}") from exc
        except (aiohttp.ClientError, OSError) as exc:
            raise TransientFetchError("NETWORK_ERROR", f"Network interruption for {url}: {exc}") from exc

        restriction = detect_access_restriction(status_code, body_text, resp_headers)
        if restriction is not None:
            raise PolicyBlockedFetchError(
                restriction,
                f"Access policy / anti-bot restriction ({restriction}) at {url}",
                status_code=status_code,
            )

        if status_code == 429:
            raise TransientFetchError(
                "HTTP_429_RATE_LIMITED",
                f"Rate limited (429) at {url}",
                status_code=429,
                retry_after_s=retry_after,
            )

        if status_code in (408, 500, 502, 503, 504):
            raise TransientFetchError(
                f"HTTP_{status_code}",
                f"Transient server error ({status_code}) at {url}",
                status_code=status_code,
                retry_after_s=retry_after,
            )

        if 400 <= status_code < 500:
            raise PermanentFetchError(
                f"HTTP_{status_code}",
                f"Permanent client error ({status_code}) at {url}",
                status_code=status_code,
            )

        return FetchOutcome(
            url=url,
            final_url=final_url,
            status_code=status_code,
            body_text=body_text,
            headers=resp_headers,
            latency_ms=latency_ms,
            not_modified=False,
            etag=etag_hdr,
            last_modified=lm_hdr,
            rendered_via_js=False,
            retry_after_s=retry_after,
        )
