"""End-to-end asynchronous extraction pipeline orchestrator."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dataharvest.adapters.base import WebsiteExtractionAdapter
from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import PlatformConfig, SiteConfig
from dataharvest.discovery import DiscoveryManager
from dataharvest.fetchers.base import (
    PermanentFetchError,
    PolicyBlockedFetchError,
    TransientFetchError,
)
from dataharvest.fetchers.httpx_fetcher import HTTPXFetcher
from dataharvest.fetchers.playwright_fetcher import PlaywrightFetcher
from dataharvest.fetchers.scrapy_runner import run_scrapy_crawl_async
from dataharvest.logging_utils import close_structured_logger, get_structured_logger, log_event
from dataharvest.queue import JobCompletion, PersistentJobQueue, QueuedJob
from dataharvest.scheduler import ExtractionScheduler
from dataharvest.storage import StorageEngine
from dataharvest.validation import CanonicalExtractedRecord, process_and_validate_record


@dataclass(slots=True)
class PipelineRunSummary:
    run_id: str
    final_status: str
    elapsed_s: float
    pages_attempted: int
    pages_succeeded: int
    pages_failed: int
    pages_policy_blocked: int
    pages_not_modified: int
    records_inserted: int
    records_updated: int
    records_rejected: int
    duplicates_skipped: int
    cross_url_duplicates: int
    js_renders_used: int
    latencies_ms: list[float] = field(default_factory=list)
    structure_warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _SingleJobResult:
    site_id: str
    url: str
    depth: int
    attempted: int = 0
    succeeded: int = 0
    failed_permanent: int = 0
    policy_blocked: int = 0
    not_modified: int = 0
    js_rendered: int = 0
    latency_ms: float | None = None
    completion: JobCompletion | None = None
    records: list[CanonicalExtractedRecord] = field(default_factory=list)
    discovered_urls: list[str] = field(default_factory=list)


class ExtractionPipeline:
    """Production extraction engine coordinating discovery, queue, fetchers, adapters, validation, and WAL storage."""

    def __init__(self, config: PlatformConfig) -> None:
        self.config = config
        self.logger = get_structured_logger("dataharvest.pipeline", log_dir=config.log_dir)
        self.storage = StorageEngine(config.db_path)
        self.queue = PersistentJobQueue(config.db_path)
        self.discovery = DiscoveryManager(user_agent=config.user_agent)
        self.scheduler = ExtractionScheduler(global_max_concurrency=config.global_max_concurrency)
        self.httpx_fetcher = HTTPXFetcher(
            user_agent=config.user_agent,
            max_connections=max(64, config.global_max_concurrency * 2),
            max_keepalive_connections=max(32, config.global_max_concurrency),
        )
        self.playwright_fetcher = PlaywrightFetcher(user_agent=config.user_agent, pool_size=4)

        self._sites_by_id: dict[str, SiteConfig] = {}
        self._adapters: dict[str, WebsiteExtractionAdapter] = {}
        for site in config.sites:
            self._sites_by_id[site.site_id] = site
            self._adapters[site.site_id] = AdapterRegistry.create(site)
            self.scheduler.register_site(
                site_id=site.site_id,
                rate_limit_rps=site.rate_limit_rps,
                max_concurrency=site.max_concurrency,
            )

    async def close(self) -> None:
        await self.playwright_fetcher.close()
        await self.httpx_fetcher.close()
        self.queue.close()
        self.storage.close()
        close_structured_logger(self.logger)

    async def run(
        self,
        run_id: str | None = None,
        resume: bool = True,
        incremental: bool = True,
        exit_on_pause: bool = False,
        max_jobs_limit: int | None = None,
    ) -> PipelineRunSummary:
        """Execute or resume a crawl run across all enabled sites."""
        active_run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        self.storage.save_site_configs(self.config.sites)
        self.storage.create_or_resume_run(active_run_id)

        recovered = self.queue.recover_stale_leases(active_run_id, force_all=True)
        if recovered > 0:
            log_event(
                self.logger,
                logging.INFO,
                "Recovered stale in-progress jobs from prior crash/interruption",
                run_id=active_run_id,
                recovered_jobs=recovered,
            )

        enabled_sites = [s for s in self.config.sites if s.enabled]
        existing_counts = self.queue.get_status_counts(active_run_id)
        total_existing_jobs = sum(existing_counts.values())

        scrapy_sites = [s for s in enabled_sites if s.fetcher_type == "scrapy"]
        async_sites = [s for s in enabled_sites if s.fetcher_type != "scrapy"]

        if not resume or total_existing_jobs == 0:
            for site in async_sites:
                await self._seed_site_discovery(active_run_id, site)

        latencies_sample: list[float] = []
        site_page_counters: dict[str, int] = {s.site_id: 0 for s in enabled_sites}
        site_record_counters: dict[str, int] = {s.site_id: 0 for s in enabled_sites}
        existing_ckpts = self.storage.load_checkpoints(active_run_id)
        for sid, ckpt in existing_ckpts.items():
            site_page_counters[sid] = int(ckpt.get("pages_processed", 0))
            site_record_counters[sid] = int(ckpt.get("records_saved", 0))

        # Execute Scrapy-configured sites if starting fresh
        if scrapy_sites and total_existing_jobs == 0:
            for site in scrapy_sites:
                await self._execute_scrapy_site(active_run_id, site, site_page_counters, site_record_counters)

        jobs_processed_this_invocation = 0
        lease_batch_size = max(64, min(self.config.db_batch_size, self.config.global_max_concurrency * 4))
        consecutive_empty_pages: dict[str, int] = {s.site_id: 0 for s in enabled_sites}
        consecutive_invalid_batches: dict[str, int] = {s.site_id: 0 for s in enabled_sites}

        while True:
            if not self._has_sufficient_disk_space():
                warn_msg = "INSUFFICIENT_DISK_SPACE:Storage drive fell below safe free-space threshold."
                self.storage.record_structure_warning(active_run_id, warn_msg)
                self.storage.send_control_signal(active_run_id, "PAUSE")
                log_event(self.logger, logging.ERROR, "Paused extraction due to low disk space", run_id=active_run_id)
                if exit_on_pause:
                    break

            signal = self.storage.get_control_signal(active_run_id)
            if signal == "STOP":
                self.storage.update_run_metrics(active_run_id, status="STOPPED", finished=True)
                log_event(self.logger, logging.INFO, "Run stopped by control signal", run_id=active_run_id)
                break

            if signal == "PAUSE":
                self.storage.update_run_metrics(active_run_id, status="PAUSED")
                if exit_on_pause:
                    break
                await asyncio.sleep(0.25)
                continue

            remaining_allowance = (
                (max_jobs_limit - jobs_processed_this_invocation)
                if max_jobs_limit is not None
                else lease_batch_size
            )
            if remaining_allowance <= 0:
                break

            batch_start = time.perf_counter()
            leased_jobs = self.queue.lease_batch(
                run_id=active_run_id,
                batch_size=min(lease_batch_size, remaining_allowance),
            )

            if not leased_jobs:
                retry_delay = self.queue.next_retry_wake_delay(active_run_id)
                if retry_delay is not None:
                    await asyncio.sleep(min(retry_delay, 1.0))
                    continue
                if not self.queue.has_remaining_work(active_run_id):
                    self.storage.update_run_metrics(active_run_id, status="COMPLETED", finished=True)
                    break
                await asyncio.sleep(0.05)
                continue

            results = await asyncio.gather(
                *[self._process_job(job, incremental=incremental) for job in leased_jobs]
            )
            jobs_processed_this_invocation += len(leased_jobs)

            completions: list[JobCompletion] = []
            batch_records: list[CanonicalExtractedRecord] = []
            discovered_by_site: dict[tuple[str, int], list[str]] = {}

            b_attempted = 0
            b_succeeded = 0
            b_failed = 0
            b_blocked = 0
            b_not_mod = 0
            b_js = 0
            last_url_by_site: dict[str, str] = {}

            for res in results:
                b_attempted += res.attempted
                b_succeeded += res.succeeded
                b_failed += res.failed_permanent
                b_blocked += res.policy_blocked
                b_not_mod += res.not_modified
                b_js += res.js_rendered
                if res.latency_ms is not None and len(latencies_sample) < 100_000:
                    latencies_sample.append(res.latency_ms)
                if res.completion is not None:
                    completions.append(res.completion)
                    site_page_counters[res.site_id] = site_page_counters.get(res.site_id, 0) + 1
                    last_url_by_site[res.site_id] = res.url
                    if not res.not_modified and not res.records and not res.discovered_urls:
                        consecutive_empty_pages[res.site_id] = consecutive_empty_pages.get(res.site_id, 0) + 1
                        if consecutive_empty_pages[res.site_id] >= self.config.empty_page_warning_threshold:
                            self._flag_structure_change(
                                active_run_id,
                                res.site_id,
                                f"STRUCTURE_EMPTY_PAGES:{res.site_id}:{consecutive_empty_pages[res.site_id]}",
                            )
                    elif res.records:
                        consecutive_empty_pages[res.site_id] = 0
                        valid_in_page = sum(1 for r in res.records if r.is_valid)
                        if valid_in_page == 0:
                            consecutive_invalid_batches[res.site_id] = consecutive_invalid_batches.get(res.site_id, 0) + len(res.records)
                            if consecutive_invalid_batches[res.site_id] >= 15:
                                self._flag_structure_change(
                                    active_run_id,
                                    res.site_id,
                                    f"STRUCTURE_VALIDATION_DRIFT:{res.site_id}:{consecutive_invalid_batches[res.site_id]}",
                                )
                        else:
                            consecutive_invalid_batches[res.site_id] = 0
                if res.records:
                    batch_records.extend(res.records)
                if res.discovered_urls:
                    discovered_by_site.setdefault((res.site_id, res.depth + 1), []).extend(res.discovered_urls)

            if completions:
                self.queue.complete_many(completions)

            for (sid, next_depth), urls in discovered_by_site.items():
                site_cfg = self._sites_by_id.get(sid)
                base_u = site_cfg.base_url if site_cfg else None
                self.queue.enqueue_many(
                    run_id=active_run_id,
                    site_id=sid,
                    urls=urls,
                    base_url=base_u,
                    priority=10,
                    depth=next_depth,
                )

            write_stats = self.storage.write_processed_batch(batch_records, run_id=active_run_id)
            for rec in batch_records:
                if rec.is_valid:
                    site_record_counters[rec.site_id] = site_record_counters.get(rec.site_id, 0) + 1

            batch_elapsed = time.perf_counter() - batch_start
            self.storage.update_run_metrics(
                active_run_id,
                add_elapsed_s=batch_elapsed,
                pages_attempted=b_attempted,
                pages_succeeded=b_succeeded,
                pages_failed=b_failed,
                pages_policy_blocked=b_blocked,
                pages_not_modified=b_not_mod,
                records_inserted=write_stats.inserted,
                records_updated=write_stats.updated,
                records_rejected=write_stats.rejected,
                duplicates_skipped=write_stats.duplicates_skipped,
                cross_url_duplicates=write_stats.cross_url_duplicates,
                js_renders_used=b_js,
            )

            for sid, l_url in last_url_by_site.items():
                self.storage.save_checkpoint(
                    run_id=active_run_id,
                    site_id=sid,
                    pages_processed=site_page_counters.get(sid, 0),
                    records_saved=site_record_counters.get(sid, 0),
                    last_url=l_url,
                    state={"adaptive_rps": self.scheduler.get_limiter(sid).current_rps},
                )

        run_row = self.storage.get_run(active_run_id) or {}
        return PipelineRunSummary(
            run_id=active_run_id,
            final_status=str(run_row.get("status", "UNKNOWN")),
            elapsed_s=float(run_row.get("active_elapsed_s", 0.0)),
            pages_attempted=int(run_row.get("pages_attempted", 0)),
            pages_succeeded=int(run_row.get("pages_succeeded", 0)),
            pages_failed=int(run_row.get("pages_failed", 0)),
            pages_policy_blocked=int(run_row.get("pages_policy_blocked", 0)),
            pages_not_modified=int(run_row.get("pages_not_modified", 0)),
            records_inserted=int(run_row.get("records_inserted", 0)),
            records_updated=int(run_row.get("records_updated", 0)),
            records_rejected=int(run_row.get("records_rejected", 0)),
            duplicates_skipped=int(run_row.get("duplicates_skipped", 0)),
            cross_url_duplicates=int(run_row.get("cross_url_duplicates", 0)),
            js_renders_used=int(run_row.get("js_renders_used", 0)),
            latencies_ms=latencies_sample,
            structure_warnings=self.storage.get_structure_warnings(active_run_id),
        )

    def _has_sufficient_disk_space(self) -> bool:
        if self.config.min_free_disk_mb <= 0:
            return True
        try:
            target_dir = Path(self.config.db_path).resolve().parent
            target_dir.mkdir(parents=True, exist_ok=True)
            free_mb = shutil.disk_usage(target_dir).free / (1024 * 1024)
            return free_mb >= self.config.min_free_disk_mb
        except OSError:
            return True

    def _flag_structure_change(self, run_id: str, site_id: str, warning_code: str) -> None:
        self.storage.record_structure_warning(run_id, warning_code)
        log_event(
            self.logger,
            logging.WARNING,
            "Potential website structure change or broken adapter detected",
            run_id=run_id,
            site_id=site_id,
            warning=warning_code,
        )
        if self.config.pause_on_broken_adapter:
            self.storage.send_control_signal(run_id, "PAUSE")

    async def _seed_site_discovery(self, run_id: str, site: SiteConfig) -> None:
        seed_list = list(site.seed_urls)
        if site.sitemap_url:
            sitemap_urls = await self.discovery.discover_sitemap_urls(
                site.sitemap_url,
                client=self.httpx_fetcher.client,
            )
            seed_list.extend(sitemap_urls)
        enqueued = self.queue.enqueue_many(
            run_id=run_id,
            site_id=site.site_id,
            urls=seed_list,
            base_url=site.base_url,
            priority=10,
            depth=0,
        )
        log_event(
            self.logger,
            logging.INFO,
            "Seeded discovery URLs for site",
            run_id=run_id,
            site_id=site.site_id,
            enqueued_count=enqueued,
        )

    async def _execute_scrapy_site(
        self,
        run_id: str,
        site: SiteConfig,
        site_page_counters: dict[str, int],
        site_record_counters: dict[str, int],
    ) -> None:
        started = time.perf_counter()
        raw_records, blocked_events = await run_scrapy_crawl_async(
            site_config=site,
            user_agent=self.config.user_agent,
        )
        processed = [process_and_validate_record(r, site) for r in raw_records]
        stats = self.storage.write_processed_batch(processed, run_id=run_id)
        unique_pages = len({r.source_url for r in raw_records})
        elapsed = time.perf_counter() - started

        site_page_counters[site.site_id] = site_page_counters.get(site.site_id, 0) + unique_pages
        site_record_counters[site.site_id] = site_record_counters.get(site.site_id, 0) + stats.inserted + stats.updated

        self.storage.update_run_metrics(
            run_id,
            add_elapsed_s=elapsed,
            pages_attempted=unique_pages + len(blocked_events),
            pages_succeeded=unique_pages,
            pages_policy_blocked=len(blocked_events),
            records_inserted=stats.inserted,
            records_updated=stats.updated,
            records_rejected=stats.rejected,
            duplicates_skipped=stats.duplicates_skipped,
            cross_url_duplicates=stats.cross_url_duplicates,
        )
        self.storage.save_checkpoint(
            run_id=run_id,
            site_id=site.site_id,
            pages_processed=site_page_counters[site.site_id],
            records_saved=site_record_counters[site.site_id],
        )

    async def _process_job(self, job: QueuedJob, incremental: bool = True) -> _SingleJobResult:
        res = _SingleJobResult(site_id=job.site_id, url=job.url, depth=job.depth, attempted=1)
        site_cfg = self._sites_by_id.get(job.site_id)
        if site_cfg is None:
            self.queue.fail_or_retry(
                job,
                error_type="MISSING_SITE_CONFIG",
                error_message=f"Site {job.site_id} not found",
                retryable=False,
                max_retries=0,
            )
            res.failed_permanent = 1
            return res

        limiter = self.scheduler.get_limiter(site_cfg.site_id)
        adapter = self._adapters[site_cfg.site_id]

        async with self.scheduler.global_semaphore, limiter.semaphore:
            allowed, block_reason, crawl_delay = await self.discovery.check_url_allowed(
                job.url,
                client=self.httpx_fetcher.client,
                respect_robots_txt=site_cfg.respect_robots_txt,
            )
            limiter.apply_robots_crawl_delay(crawl_delay)
            if not allowed:
                self.queue.fail_or_retry(
                    job,
                    error_type=block_reason or "ROBOTS_DISALLOWED",
                    error_message=f"Blocked by robots.txt policy: {job.url}",
                    retryable=False,
                    policy_blocked=True,
                )
                res.policy_blocked = 1
                log_event(
                    self.logger,
                    logging.WARNING,
                    "URL blocked by robots.txt policy",
                    run_id=job.run_id,
                    site_id=job.site_id,
                    url=job.url,
                    reason=block_reason,
                )
                return res

            await limiter.acquire()

            try:
                if site_cfg.fetcher_type == "playwright_always":
                    outcome = await self.playwright_fetcher.fetch(
                        job.url,
                        wait_for_selector=site_cfg.wait_for_selector,
                        timeout_s=site_cfg.request_timeout_s,
                    )
                    res.js_rendered = 1
                else:
                    outcome = await self.httpx_fetcher.fetch(
                        job.url,
                        timeout_s=site_cfg.request_timeout_s,
                        extra_headers=site_cfg.headers,
                        etag=job.etag if incremental else None,
                        last_modified=job.last_modified if incremental else None,
                    )

                res.latency_ms = outcome.latency_ms
                await limiter.record_success(outcome.latency_ms)

                if outcome.not_modified:
                    res.succeeded = 1
                    res.not_modified = 1
                    res.completion = JobCompletion(
                        job_id=job.job_id,
                        url=job.url,
                        site_id=job.site_id,
                        http_status=304,
                        latency_ms=outcome.latency_ms,
                        records_extracted=0,
                        not_modified=True,
                        etag=outcome.etag,
                        last_modified=outcome.last_modified,
                    )
                    return res

                parsed = adapter.parse(outcome)

                if parsed.needs_js_render and (
                    site_cfg.fetcher_type in ("playwright_auto", "playwright_always")
                    or site_cfg.adapter_type == "js_spa"
                ):
                    js_outcome = await self.playwright_fetcher.fetch(
                        job.url,
                        wait_for_selector=site_cfg.wait_for_selector,
                        timeout_s=site_cfg.request_timeout_s,
                    )
                    res.js_rendered = 1
                    res.latency_ms = outcome.latency_ms + js_outcome.latency_ms
                    parsed = adapter.parse(js_outcome)
                    outcome = js_outcome

                canonical_records = [process_and_validate_record(raw, site_cfg) for raw in parsed.records]
                res.records = canonical_records
                res.discovered_urls = parsed.next_urls
                res.succeeded = 1
                res.completion = JobCompletion(
                    job_id=job.job_id,
                    url=job.url,
                    site_id=job.site_id,
                    http_status=outcome.status_code,
                    latency_ms=res.latency_ms or outcome.latency_ms,
                    records_extracted=len(canonical_records),
                    not_modified=False,
                    etag=outcome.etag,
                    last_modified=outcome.last_modified,
                )
                return res

            except PolicyBlockedFetchError as exc:
                self.queue.fail_or_retry(
                    job,
                    error_type=exc.error_type,
                    error_message=exc.message,
                    http_status=exc.status_code,
                    retryable=False,
                    policy_blocked=True,
                )
                res.policy_blocked = 1
                log_event(
                    self.logger,
                    logging.WARNING,
                    "Access restriction encountered; halting URL without bypass",
                    run_id=job.run_id,
                    site_id=job.site_id,
                    url=job.url,
                    error_type=exc.error_type,
                    http_status=exc.status_code,
                )
                return res

            except TransientFetchError as exc:
                if exc.status_code in (429, 503):
                    await limiter.record_throttle(exc.retry_after_s)
                next_state = self.queue.fail_or_retry(
                    job,
                    error_type=exc.error_type,
                    error_message=exc.message,
                    http_status=exc.status_code,
                    retryable=True,
                    max_retries=site_cfg.max_retries,
                    retry_after_s=exc.retry_after_s,
                )
                if next_state == "FAILED_PERMANENT":
                    res.failed_permanent = 1
                log_event(
                    self.logger,
                    logging.WARNING,
                    "Transient fetch error handled",
                    run_id=job.run_id,
                    site_id=job.site_id,
                    url=job.url,
                    attempt=job.attempt_count,
                    next_state=next_state,
                    error_type=exc.error_type,
                    http_status=exc.status_code,
                )
                return res

            except PermanentFetchError as exc:
                self.queue.fail_or_retry(
                    job,
                    error_type=exc.error_type,
                    error_message=exc.message,
                    http_status=exc.status_code,
                    retryable=False,
                    max_retries=site_cfg.max_retries,
                )
                res.failed_permanent = 1
                log_event(
                    self.logger,
                    logging.ERROR,
                    "Permanent fetch/parse error quarantined to failed-page queue",
                    run_id=job.run_id,
                    site_id=job.site_id,
                    url=job.url,
                    error_type=exc.error_type,
                    http_status=exc.status_code,
                )
                return res

            except Exception as exc:
                next_state = self.queue.fail_or_retry(
                    job,
                    error_type="UNEXPECTED_WORKER_ERROR",
                    error_message=str(exc),
                    retryable=True,
                    max_retries=site_cfg.max_retries,
                )
                if next_state == "FAILED_PERMANENT":
                    res.failed_permanent = 1
                log_event(
                    self.logger,
                    logging.ERROR,
                    "Unexpected worker exception",
                    run_id=job.run_id,
                    site_id=job.site_id,
                    url=job.url,
                    next_state=next_state,
                    error=str(exc),
                )
                return res
