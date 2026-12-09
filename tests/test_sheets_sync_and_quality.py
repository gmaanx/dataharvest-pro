"""Tests for Google Sheets batch sync retries, idempotency, in-place updates, and quality auditing."""

from __future__ import annotations

from pathlib import Path

import pytest

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import PlatformConfig
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.validation import process_and_validate_record


@pytest.mark.asyncio
async def test_google_sheets_sync_retries_and_idempotent_updates(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=50,
        site2_count=40,
        site3_count=0,
        site4_count=0,
        site1_page_size=25,
        site2_page_size=20,
        inject_cross_page_duplicates=False,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "sheets_test.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        raw_cfg["sheets"]["batch_size"] = 25
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            await pipeline.run(run_id="sheets_run")
            transport = LocalInMemorySheetsTransport()
            # Inject HTTP 429 and 503 transient errors to verify exponential backoff retry handling
            transport.transient_failures_to_inject = [429, 503, 429]

            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
            )
            rep1 = syncer.sync_all(run_id="sheets_run")
            assert rep1.total_appended == 90
            assert rep1.total_updated == 0
            assert rep1.total_retries == 3

            site1_rows = transport.get_tab_rows(cfg.sheets.spreadsheet_id or "", "Site1_Static")
            # 1 header row + 50 unique records = 51 rows
            assert len(site1_rows) == 51

            # Re-running sync with zero changes must perform 0 appends and 0 updates (idempotent!)
            rep2 = syncer.sync_all(run_id="sheets_run")
            assert rep2.total_appended == 0
            assert rep2.total_updated == 0
            assert len(transport.get_tab_rows(cfg.sheets.spreadsheet_id or "", "Site1_Static")) == 51

            # Update one record's price -> must update in-place without adding a duplicate row!
            site1_cfg = cfg.sites[0]
            updated_rec = process_and_validate_record(
                RawExtractedRecord(
                    site_id="site1_static_catalog",
                    source_url=f"{base_url}/site1/catalog/page-1.html",
                    fields={
                        "external_id": "S1-000001",
                        "title": "Updated Sensor Title",
                        "category": "Industrial Sensors",
                        "price": "$999.99",
                        "rating": "4.90",
                        "in_stock": "In Stock",
                        "published_date": "2026-01-02",
                    },
                ),
                site1_cfg,
            )
            pipeline.storage.write_processed_batch([updated_rec], run_id="sheets_run")

            transport.transient_failures_to_inject = [502]
            rep3 = syncer.sync_all(run_id="sheets_run")
            assert rep3.total_appended == 0
            assert rep3.total_updated == 1
            assert rep3.total_retries == 1

            after_rows = transport.get_tab_rows(cfg.sheets.spreadsheet_id or "", "Site1_Static")
            assert len(after_rows) == 51
            matching = [r for r in after_rows[1:] if r[1] == "S1-000001"]
            assert len(matching) == 1
            assert "Updated Sensor Title" in matching[0]
        finally:
            await pipeline.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_quality_report_distinguishes_extraction_success_from_measured_accuracy(tmp_path: Path) -> None:
    spec = MockDatasetSpec(site1_count=30, site2_count=0, site3_count=0, site4_count=0, site1_page_size=15)
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "quality_distinction.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        # Deliberately point 'title' selector to 'span.category' to simulate a wrong CSS selector!
        # HTTP fetch & parsing will succeed 100% (extraction_success_rate = 1.0),
        # while ground-truth Measured Accuracy must expose the semantic error (< 1.0)!
        raw_cfg["sites"][0]["fields"][1]["selector"] = "span.category"
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            await pipeline.run(run_id="bad_selector_run")
            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            gt_audit = analyzer.audit_against_ground_truth(ds.ground_truth)
            report = analyzer.generate_report(run_id="bad_selector_run", audit_summary=gt_audit)

            assert report.extraction_success_rate == 1.0
            assert report.accuracy_audit.measured_record_accuracy == 0.0
            assert (report.accuracy_audit.measured_field_accuracy or 1.0) < 1.0
        finally:
            await pipeline.close()
    finally:
        await server.stop()
