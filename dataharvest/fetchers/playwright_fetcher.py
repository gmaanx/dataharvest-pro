"""Pooled Playwright fetcher invoked strictly when JavaScript DOM rendering is necessary."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from dataharvest.discovery import detect_access_restriction
from dataharvest.fetchers.base import (
    FetchOutcome,
    PermanentFetchError,
    PolicyBlockedFetchError,
    TransientFetchError,
    parse_retry_after,
)


_BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font"})


class PlaywrightFetcher:
    """Lazy-initialized headless Chromium pool that blocks heavy media assets for fast JS hydration."""

    def __init__(self, user_agent: str, pool_size: int = 4) -> None:
        self.user_agent = user_agent
        self.pool_size = max(1, pool_size)
        self._init_lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page_pool: asyncio.Queue[Any] | None = None

    async def _ensure_started(self) -> None:
        if self._browser is not None:
            return
        async with self._init_lock:
            if self._browser is not None:
                return
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=True)
            self._context = await self._browser.new_context(
                user_agent=self.user_agent,
                java_script_enabled=True,
            )
            await self._context.route("**/*", self._route_interceptor)
            self._page_pool = asyncio.Queue()
            for _ in range(self.pool_size):
                page = await self._context.new_page()
                await self._page_pool.put(page)

    @staticmethod
    async def _route_interceptor(route: Any) -> None:
        if route.request.resource_type in _BLOCKED_RESOURCE_TYPES:
            await route.abort()
        else:
            await route.continue_()

    async def close(self) -> None:
        async with self._init_lock:
            if self._context is not None:
                await self._context.close()
                self._context = None
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
            self._page_pool = None

    async def fetch(
        self,
        url: str,
        wait_for_selector: str | None = None,
        timeout_s: float = 15.0,
    ) -> FetchOutcome:
        await self._ensure_started()
        assert self._page_pool is not None
        page = await self._page_pool.get()
        started = time.perf_counter()
        timeout_ms = int(timeout_s * 1000)

        try:
            try:
                response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as exc:
                msg = str(exc)
                if "Timeout" in msg or "ERR_" in msg:
                    raise TransientFetchError("PLAYWRIGHT_NAVIGATION_ERROR", f"JS navigation failed for {url}: {msg}") from exc
                raise TransientFetchError("PLAYWRIGHT_ERROR", f"Browser error for {url}: {msg}") from exc

            status_code = response.status if response is not None else 200
            resp_headers = {k.lower(): v for k, v in (response.headers.items() if response else [])}
            retry_after = parse_retry_after(resp_headers.get("retry-after"))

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
                    f"Server error ({status_code}) at {url}",
                    status_code=status_code,
                    retry_after_s=retry_after,
                )

            initial_html = await page.content()
            restriction = detect_access_restriction(status_code, initial_html, resp_headers)
            if restriction is not None:
                raise PolicyBlockedFetchError(
                    restriction,
                    f"Access policy / anti-bot restriction ({restriction}) at {url}",
                    status_code=status_code,
                )

            if 400 <= status_code < 500:
                raise PermanentFetchError(
                    f"HTTP_{status_code}",
                    f"Client error ({status_code}) at {url}",
                    status_code=status_code,
                )

            if wait_for_selector:
                try:
                    await page.wait_for_selector(wait_for_selector, timeout=min(timeout_ms, 8000))
                except Exception as exc:
                    raise TransientFetchError(
                        "JS_HYDRATION_TIMEOUT",
                        f"Timed out waiting for selector {wait_for_selector!r} on {url}: {exc}",
                        status_code=status_code,
                    ) from exc

            rendered_html = await page.content()
            post_restriction = detect_access_restriction(status_code, rendered_html, resp_headers)
            if post_restriction is not None:
                raise PolicyBlockedFetchError(
                    post_restriction,
                    f"Access policy / anti-bot restriction ({post_restriction}) at {url}",
                    status_code=status_code,
                )

            latency_ms = (time.perf_counter() - started) * 1000.0
            return FetchOutcome(
                url=url,
                final_url=page.url,
                status_code=status_code,
                body_text=rendered_html,
                headers=resp_headers,
                latency_ms=latency_ms,
                rendered_via_js=True,
            )
        finally:
            await self._page_pool.put(page)
