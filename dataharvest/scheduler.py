"""Adaptive per-domain rate limiter, concurrency semaphores, and pause/resume/stop scheduling."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field


@dataclass
class AdaptiveDomainLimiter:
    """Token-bucket + AIMD adaptive rate limiter honoring site limits and robots.txt Crawl-delay."""

    site_id: str
    configured_max_rps: float
    max_concurrency: int
    min_rps: float = 0.5
    current_rps: float = field(init=False)
    effective_ceiling_rps: float = field(init=False)
    tokens: float = field(init=False)
    last_refill: float = field(init=False)
    cooldown_until: float = field(default=0.0, init=False)
    semaphore: asyncio.Semaphore = field(init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    def __post_init__(self) -> None:
        self.effective_ceiling_rps = max(self.min_rps, self.configured_max_rps)
        self.current_rps = self.effective_ceiling_rps
        self.tokens = min(self.effective_ceiling_rps, max(1.0, float(self.max_concurrency)))
        self.last_refill = time.monotonic()
        self.semaphore = asyncio.Semaphore(self.max_concurrency)

    def apply_robots_crawl_delay(self, crawl_delay_s: float | None) -> None:
        """Bound maximum request rate by robots.txt Crawl-delay if advertised."""
        if crawl_delay_s is not None and crawl_delay_s > 0:
            robots_rps = 1.0 / crawl_delay_s
            self.effective_ceiling_rps = max(0.1, min(self.configured_max_rps, robots_rps))
            self.current_rps = min(self.current_rps, self.effective_ceiling_rps)

    async def acquire(self) -> None:
        """Wait for cooldown and token availability."""
        if self.current_rps >= 5_000.0 and self.cooldown_until == 0.0:
            return
        while True:
            wait_time = 0.0
            async with self._lock:
                now = time.monotonic()
                if now < self.cooldown_until:
                    wait_time = self.cooldown_until - now
                else:
                    if self.cooldown_until > 0.0:
                        self.cooldown_until = 0.0
                    elapsed = max(0.0, now - self.last_refill)
                    burst_cap = max(1.0, min(self.current_rps, float(self.max_concurrency)))
                    self.tokens = min(burst_cap, self.tokens + elapsed * self.current_rps)
                    self.last_refill = now
                    if self.tokens >= 1.0:
                        self.tokens -= 1.0
                        return
                    wait_time = (1.0 - self.tokens) / max(0.05, self.current_rps)
            if wait_time > 0:
                await asyncio.sleep(min(wait_time, 1.0))

    async def record_success(self, latency_ms: float) -> None:
        """Additive increase back toward effective ceiling when target responds cleanly."""
        if self.current_rps >= self.effective_ceiling_rps:
            return
        async with self._lock:
            if latency_ms < 2500.0 and self.current_rps < self.effective_ceiling_rps:
                step = max(0.2, self.effective_ceiling_rps * 0.05)
                self.current_rps = min(self.effective_ceiling_rps, self.current_rps + step)

    async def record_throttle(self, retry_after_s: float | None = None) -> None:
        """Multiplicative decrease on HTTP 429 / 503 and apply server Retry-After cooldown."""
        async with self._lock:
            floor = min(self.min_rps, self.effective_ceiling_rps)
            self.current_rps = max(floor, self.current_rps * 0.5)
            self.tokens = 0.0
            pause_s = retry_after_s if (retry_after_s is not None and retry_after_s > 0) else 0.5
            self.cooldown_until = max(self.cooldown_until, time.monotonic() + pause_s)


class ExtractionScheduler:
    """Coordinates global concurrency, per-site adaptive rate limits, and pause/stop state."""

    def __init__(self, global_max_concurrency: int = 64) -> None:
        self.global_semaphore = asyncio.Semaphore(global_max_concurrency)
        self._limiters: dict[str, AdaptiveDomainLimiter] = {}

    def register_site(self, site_id: str, rate_limit_rps: float, max_concurrency: int) -> AdaptiveDomainLimiter:
        limiter = AdaptiveDomainLimiter(
            site_id=site_id,
            configured_max_rps=rate_limit_rps,
            max_concurrency=max_concurrency,
        )
        self._limiters[site_id] = limiter
        return limiter

    def get_limiter(self, site_id: str) -> AdaptiveDomainLimiter:
        if site_id not in self._limiters:
            return self.register_site(site_id, rate_limit_rps=25.0, max_concurrency=16)
        return self._limiters[site_id]

    def snapshot_rates(self) -> dict[str, float]:
        return {site_id: round(lim.current_rps, 2) for site_id, lim in self._limiters.items()}
