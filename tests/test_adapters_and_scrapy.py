"""Tests for all 4 website adapters, Selectolax vs BeautifulSoup parity, Playwright JS fallback, and Scrapy bridge."""

from __future__ import annotations

from pathlib import Path

import pytest

from dataharvest.config import PlatformConfig
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer


@pytest.mark.asyncio
async def test_all_four_adapters_and_playwright_only_when_necessary(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=60,
        site2_count=60,
        site3_count=80,
        site4_count=40,
        site1_page_size=20,
        site2_page_size=20,
        site3_page_size=40,
        site4_page_size=20,
        inject_cross_page_duplicates=True,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "four_sites.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        # Switch site2 to BeautifulSoup ('bs4') to verify both Selectolax and BS4 engines in full pipeline
        raw_cfg["sites"][1]["parser_engine"] = "bs4"

        cfg = PlatformConfig.model_validate(raw_cfg)
        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="four_adapters_run")
            assert summary.final_status == "COMPLETED"
            assert pipeline.storage.count_records() == 240
            # Playwright should ONLY have been invoked for Site 4's 2 SPA pages (never for Sites 1, 2, or 3!)
            site4_total_items = len(ds.site_records["site4_js_spa"])
            expected_js_pages = (site4_total_items + spec.site4_page_size - 1) // spec.site4_page_size
            assert summary.js_renders_used == expected_js_pages

            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            gt_audit = analyzer.audit_against_ground_truth(ds.ground_truth)
            assert gt_audit.audited_records == 240
            assert gt_audit.measured_record_accuracy == 1.0
            assert gt_audit.measured_field_accuracy == 1.0
        finally:
            await pipeline.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_scrapy_spider_runner_integration(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=0,
        site2_count=75,
        site3_count=0,
        site4_count=0,
        site2_page_size=25,
        inject_cross_page_duplicates=False,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "scrapy_mode.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        raw_cfg["sites"][0]["fetcher_type"] = "scrapy"
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="scrapy_bridge_run")
            assert summary.final_status == "COMPLETED"
            assert pipeline.storage.count_records("site2_paginated_table") == 75

            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            audit = analyzer.audit_against_ground_truth(ds.ground_truth)
            assert audit.measured_record_accuracy == 1.0
        finally:
            await pipeline.close()
    finally:
        await server.stop()
