"""Scrapy spider runner bridging configurable SiteConfig adapters with Scrapy's CrawlerProcess."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import scrapy
from scrapy.crawler import CrawlerProcess

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import SiteConfig
from dataharvest.discovery import detect_access_restriction
from dataharvest.fetchers.base import FetchOutcome


class ConfigurableDataHarvestSpider(scrapy.Spider):
    """Scrapy Spider executing any DataHarvest WebsiteExtractionAdapter."""

    name = "dataharvest_configurable_spider"

    def __init__(
        self,
        site_config: SiteConfig,
        output_jsonl: Path,
        max_pages: int | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.site_config = site_config
        self.adapter = AdapterRegistry.create(site_config)
        self.output_jsonl = output_jsonl
        self.max_pages = max_pages
        self.pages_processed = 0
        self.start_urls = list(site_config.seed_urls)

    def start_requests(self):  # type: ignore[override]
        for url in self.start_urls:
            yield scrapy.Request(url=url, headers=self.site_config.headers, callback=self.parse)

    def parse(self, response: scrapy.http.Response, **kwargs: Any):  # type: ignore[override]
        if self.max_pages is not None and self.pages_processed >= self.max_pages:
            return
        self.pages_processed += 1

        body_text = response.text
        headers = {
            k.decode("latin1").lower(): b",".join(vals).decode("latin1")
            for k, vals in response.headers.items()
        }
        restriction = detect_access_restriction(response.status, body_text, headers)
        if restriction is not None:
            self._append_jsonl(
                {
                    "kind": "policy_blocked",
                    "url": response.url,
                    "status_code": response.status,
                    "reason": restriction,
                }
            )
            return

        outcome = FetchOutcome(
            url=response.url,
            final_url=response.url,
            status_code=response.status,
            body_text=body_text,
            headers=headers,
        )
        parsed = self.adapter.parse(outcome)

        for rec in parsed.records:
            self._append_jsonl(
                {
                    "kind": "record",
                    "site_id": rec.site_id,
                    "source_url": rec.source_url,
                    "extracted_at": rec.extracted_at,
                    "http_status": rec.http_status,
                    "fields": rec.fields,
                }
            )

        for next_url in parsed.next_urls:
            if self.max_pages is None or self.pages_processed < self.max_pages:
                yield scrapy.Request(
                    url=next_url,
                    headers=self.site_config.headers,
                    callback=self.parse,
                )

    def _append_jsonl(self, obj: dict[str, Any]) -> None:
        with self.output_jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _run_crawler_process(config_json_path: str, output_jsonl_path: str, user_agent: str, max_pages: int | None) -> None:
    site_cfg = SiteConfig.model_validate_json(Path(config_json_path).read_text(encoding="utf-8"))
    delay = max(0.0, 1.0 / site_cfg.rate_limit_rps) if site_cfg.rate_limit_rps < 100 else 0.0
    settings = {
        "USER_AGENT": user_agent,
        "ROBOTSTXT_OBEY": site_cfg.respect_robots_txt,
        "CONCURRENT_REQUESTS": site_cfg.max_concurrency,
        "CONCURRENT_REQUESTS_PER_DOMAIN": site_cfg.max_concurrency,
        "DOWNLOAD_DELAY": delay,
        "RETRY_TIMES": site_cfg.max_retries,
        "DOWNLOAD_TIMEOUT": site_cfg.request_timeout_s,
        "HTTPERROR_ALLOW_ALL": False,
        "LOG_LEVEL": "ERROR",
        "TELNETCONSOLE_ENABLED": False,
    }
    if max_pages is not None:
        settings["CLOSESPIDER_PAGECOUNT"] = max_pages

    process = CrawlerProcess(settings=settings)
    process.crawl(
        ConfigurableDataHarvestSpider,
        site_config=site_cfg,
        output_jsonl=Path(output_jsonl_path),
        max_pages=max_pages,
    )
    process.start()


async def run_scrapy_crawl_async(
    site_config: SiteConfig,
    user_agent: str = "DataHarvestPro/1.0",
    max_pages: int | None = None,
) -> tuple[list[RawExtractedRecord], list[dict[str, Any]]]:
    """Execute a Scrapy spider crawl in an isolated subprocess so Twisted's reactor stays repeatable."""
    with tempfile.TemporaryDirectory(prefix="dataharvest_scrapy_") as tmp_dir:
        tmp = Path(tmp_dir)
        cfg_file = tmp / "site_config.json"
        out_file = tmp / "output.jsonl"
        cfg_file.write_text(site_config.model_dump_json(), encoding="utf-8")
        out_file.touch()

        cmd = [
            sys.executable,
            "-m",
            "dataharvest.fetchers.scrapy_runner",
            str(cfg_file),
            str(out_file),
            user_agent,
            str(max_pages if max_pages is not None else -1),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr_bytes = await proc.communicate()
        if proc.returncode != 0:
            err_msg = stderr_bytes.decode("utf-8", errors="replace")
            raise RuntimeError(f"Scrapy subprocess exited with code {proc.returncode}: {err_msg}")

        records: list[RawExtractedRecord] = []
        blocked_events: list[dict[str, Any]] = []
        for line in out_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("kind") == "record":
                records.append(
                    RawExtractedRecord(
                        site_id=row["site_id"],
                        source_url=row["source_url"],
                        extracted_at=row["extracted_at"],
                        http_status=int(row["http_status"]),
                        fields=row["fields"],
                    )
                )
            elif row.get("kind") == "policy_blocked":
                blocked_events.append(row)
        return records, blocked_events


if __name__ == "__main__":
    cfg_arg = sys.argv[1]
    out_arg = sys.argv[2]
    ua_arg = sys.argv[3]
    mp_val = int(sys.argv[4])
    _run_crawler_process(cfg_arg, out_arg, ua_arg, mp_val if mp_val > 0 else None)
