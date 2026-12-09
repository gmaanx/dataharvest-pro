"""End-to-end 70,000-record large-volume verification across all 4 mock websites + Google Sheets batch sync."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from dataharvest.config import PlatformConfig
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


@pytest.mark.asyncio
async def test_full_70000_records_across_four_websites_and_sheets_sync(tmp_path: Path) -> None:
    # Full 70,000 ground-truth records across all 4 heterogeneous websites + injected cross-page duplicates!
    spec = MockDatasetSpec(
        site1_count=20_000,
        site2_count=22_000,
        site3_count=25_000,
        site4_count=3_000,
        site1_page_size=50,
        site2_page_size=50,
        site3_page_size=100,
        site4_page_size=100,
        inject_cross_page_duplicates=True,
        inject_invalid_records=5,
    )
    assert spec.total_valid_records == 70_000

    ds = generate_ground_truth_dataset(spec)
    assert len(ds.ground_truth) == 70_000
    assert ds.duplicate_records_injected > 0
    assert ds.invalid_records_injected == 5

    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "harvest_70k.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            t0 = time.perf_counter()
            summary = await pipeline.run(run_id="verify_70k_run")
            crawl_elapsed = time.perf_counter() - t0

            assert summary.final_status == "COMPLETED"
            assert summary.pages_failed == 0
            # Exact 70,000 unique valid records persisted; all injected duplicates skipped; 5 invalid records quarantined
            assert pipeline.storage.count_records() == 70_000
            assert summary.duplicates_skipped == ds.duplicate_records_injected
            assert summary.records_rejected == 5
            assert summary.js_renders_used > 0

            # Verify 100.00% measured ground-truth accuracy across ALL 70,000 records (490,000 field checks!)
            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            full_gt_audit = analyzer.audit_against_ground_truth(ds.ground_truth)
            assert full_gt_audit.audited_records == 70_000
            assert full_gt_audit.exact_record_matches == 70_000
            assert full_gt_audit.measured_record_accuracy == 1.0
            assert full_gt_audit.measured_field_accuracy == 1.0

            # Also verify live random-sample source audit across the live mock websites
            live_sample_audit = await analyzer.audit_random_sample_against_live_source(sample_size=60)
            assert live_sample_audit.audited_records == 60
            assert live_sample_audit.measured_record_accuracy == 1.0

            report = analyzer.generate_report(run_id="verify_70k_run", audit_summary=full_gt_audit)
            assert report.overall_coverage_rate == 1.0
            assert report.extraction_success_rate == 1.0

            # Synchronize all 70,000 records into Google Sheets tabs with transient failure injection
            sheets_transport = LocalInMemorySheetsTransport()
            sheets_transport.transient_failures_to_inject = [429, 503]
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=sheets_transport,
            )
            sync_rep = syncer.sync_all(
                run_id="verify_70k_run",
                quality_summary_rows=report.to_sheets_summary_rows(),
            )
            assert sync_rep.total_appended == 70_000
            assert sync_rep.total_updated == 0
            assert sync_rep.total_retries == 2

            # Verify exact tab counts (1 header row + expected unique records)
            sp_id = cfg.sheets.spreadsheet_id or ""
            assert len(sheets_transport.get_tab_rows(sp_id, "Site1_Static")) == 20_001
            assert len(sheets_transport.get_tab_rows(sp_id, "Site2_Paginated")) == 22_001
            assert len(sheets_transport.get_tab_rows(sp_id, "Site3_JSON_API")) == 25_001
            assert len(sheets_transport.get_tab_rows(sp_id, "Site4_JS_SPA")) == 3_001

            # Verify CSV streaming export of all 70,000 records
            csv_file = tmp_path / "export_70k.csv"
            exported_rows = pipeline.storage.export_csv(csv_file)
            assert exported_rows == 70_000
            assert crawl_elapsed > 0
        finally:
            await pipeline.close()
    finally:
        await server.stop()
