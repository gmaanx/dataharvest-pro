"""Tests for website discovery, URL canonicalization, robots.txt compliance, and policy/CAPTCHA blocks."""

from __future__ import annotations

from pathlib import Path

import pytest

from dataharvest.config import PlatformConfig
from dataharvest.discovery import canonicalize_url, detect_access_restriction
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import ChaosConfig, MockWebsitesServer
from dataharvest.pipeline import ExtractionPipeline


def test_url_canonicalization_strips_tracking_and_sorts_query() -> None:
    raw = "HTTP://Example.COM:80/dir/items?utm_source=newsletter&b=2&a=1&fbclid=xyz#section-2"
    assert canonicalize_url(raw) == "http://example.com/dir/items?a=1&b=2"
    assert canonicalize_url("../page-2.html", "https://example.com/catalog/sub/page-1.html") == (
        "https://example.com/catalog/page-2.html"
    )


def test_detect_access_restriction_identifies_auth_and_captcha() -> None:
    assert detect_access_restriction(401, "Unauthorized") == "HTTP_401_AUTHENTICATION_REQUIRED"
    assert detect_access_restriction(403, "Forbidden") == "HTTP_403_FORBIDDEN"
    assert (
        detect_access_restriction(200, "<html><div class='g-recaptcha'>Verify</div></html>")
        == "CAPTCHA_OR_ANTIBOT_CHALLENGE"
    )
    assert detect_access_restriction(200, "<html><body>Normal public catalog</body></html>") is None


@pytest.mark.asyncio
async def test_robots_txt_and_policy_blocks_never_bypassed(tmp_path: Path) -> None:
    spec = MockDatasetSpec(site1_count=10, site2_count=0, site3_count=0, site4_count=0, site1_page_size=10)
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds, chaos=ChaosConfig(robots_crawl_delay_s=0.05))
    base_url = await server.start()

    try:
        cfg = PlatformConfig.model_validate(
            {
                "db_path": str(tmp_path / "policy.db"),
                "log_dir": str(tmp_path / "logs"),
                "sites": [
                    {
                        "site_id": "site1_static_catalog",
                        "name": "Policy Test Site",
                        "adapter_type": "static_html",
                        "fetcher_type": "httpx",
                        "base_url": base_url,
                        "seed_urls": [
                            f"{base_url}/site1/catalog/page-1.html",
                            f"{base_url}/private/secret",
                            f"{base_url}/auth-wall",
                            f"{base_url}/captcha-challenge",
                        ],
                        "respect_robots_txt": True,
                        "item_container_selector": "article.catalog-card",
                        "unique_key_fields": ["external_id"],
                        "fields": [
                            {"name": "external_id", "selector": "span.ext-id", "field_type": "str", "required": True},
                            {"name": "title", "selector": "h2.title", "field_type": "str", "required": True},
                        ],
                    }
                ],
            }
        )
        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="policy_test_run")
            assert summary.pages_succeeded == 1
            assert summary.pages_policy_blocked == 3
            assert summary.records_inserted == 10

            # Verify Crawl-delay (0.05s -> max 20 rps) was applied to the adaptive limiter
            limiter = pipeline.scheduler.get_limiter("site1_static_catalog")
            assert limiter.effective_ceiling_rps <= 20.01

            failed_list = pipeline.queue.list_failed_jobs("policy_test_run")
            statuses = {row["url"]: (row["status"], row["attempt_count"]) for row in failed_list}
            assert statuses[f"{base_url}/private/secret"] == ("BLOCKED_POLICY", 1)
            assert statuses[f"{base_url}/auth-wall"] == ("BLOCKED_POLICY", 1)
            assert statuses[f"{base_url}/captcha-challenge"] == ("BLOCKED_POLICY", 1)
        finally:
            await pipeline.close()
    finally:
        await server.stop()
