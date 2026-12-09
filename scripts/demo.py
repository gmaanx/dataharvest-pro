"""Self-contained end-to-end demonstration script for DataHarvest Pro."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dataharvest.config import PlatformConfig
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import ChaosConfig, MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer
from dataharvest.security import has_configured_google_credentials
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


async def run_demo(scale: str = "quick", keep_server_alive: bool = False) -> None:
    if scale == "full70k":
        spec = MockDatasetSpec(
            site1_count=20_000,
            site2_count=22_000,
            site3_count=25_000,
            site4_count=3_000,
            inject_cross_page_duplicates=True,
            inject_invalid_records=5,
        )
    else:
        spec = MockDatasetSpec(
            site1_count=1_000,
            site2_count=1_000,
            site3_count=1_500,
            site4_count=500,
            site1_page_size=50,
            site2_page_size=50,
            site3_page_size=100,
            site4_page_size=100,
            inject_cross_page_duplicates=True,
            inject_invalid_records=4,
        )

    print(f"=== DataHarvest Pro Live Demo ({spec.total_valid_records:,} ground-truth records across 4 websites) ===")
    ds = generate_ground_truth_dataset(spec)
    chaos = ChaosConfig(
        fail_503_once_paths={"/site1/catalog/page-2.html"},
        rate_limit_every_n_requests=40,
        rate_limit_retry_after_s=0.05,
    )
    server = MockWebsitesServer(dataset=ds, chaos=chaos, host="127.0.0.1", port=18765)
    base_url = await server.start()
    print(f"[1/6] Started 4 heterogeneous mock websites at {base_url}")

    db_path = PROJECT_ROOT / "data" / "dataharvest.db"
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-wal", "-shm"):
        aux = Path(str(db_path) + suffix)
        if aux.exists():
            aux.unlink()

    export_dir = PROJECT_ROOT / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(db_path),
            log_dir=str(PROJECT_ROOT / "logs"),
            spec=spec,
        )
        cfg = PlatformConfig.model_validate(raw_cfg)
        pipeline = ExtractionPipeline(cfg)

        try:
            print("[2/6] Running asynchronous extraction pipeline (HTTPX + Selectolax + Playwright JS SPA + WAL batches)...")
            summary = await pipeline.run(run_id="demo_primary_run")
            print(
                f"      Status={summary.final_status} | Pages={summary.pages_succeeded:,} "
                f"(Playwright JS renders={summary.js_renders_used}) | "
                f"Valid Stored={pipeline.storage.count_records():,} | "
                f"Duplicates Skipped={summary.duplicates_skipped:,} | "
                f"Quarantined Invalid={summary.records_rejected:,} | "
                f"Elapsed={summary.elapsed_s:.2f}s"
            )

            print("[3/6] Demonstrating incremental ETag / HTTP 304 Not-Modified re-crawl...")
            inc_summary = await pipeline.run(run_id="demo_incremental_run", resume=False, incremental=True)
            print(
                f"      HTTP 304 Skipped Pages={inc_summary.pages_not_modified:,} | "
                f"New Inserts={inc_summary.records_inserted} (idempotent)"
            )

            print("[4/6] Running live random-sample source audit & full ground-truth accuracy verification...")
            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            live_audit = await analyzer.audit_random_sample_against_live_source(sample_size=50)
            gt_audit = analyzer.audit_against_ground_truth(ds.ground_truth)
            report = analyzer.generate_report(run_id="demo_primary_run", audit_summary=gt_audit)
            print(
                f"      Extraction Success Rate = {(report.extraction_success_rate or 0) * 100:.2f}% | "
                f"Live Sample Accuracy ({live_audit.audited_records} records) = {(live_audit.measured_record_accuracy or 0) * 100:.2f}% | "
                f"Full Ground-Truth Accuracy ({gt_audit.audited_records:,} records) = {(gt_audit.measured_record_accuracy or 0) * 100:.2f}%"
            )

            print("[5/6] Synchronizing organized tabs + Quality_Summary into Google Sheets...")
            live_creds = has_configured_google_credentials(cfg.sheets.credentials_env_var)
            transport = None if live_creds else LocalInMemorySheetsTransport()
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
                log_dir=cfg.log_dir,
            )
            sync_rep = syncer.sync_all(
                run_id="demo_primary_run",
                quality_summary_rows=report.to_sheets_summary_rows(),
            )
            mode_label = "Google Sheets API v4" if live_creds else "Local Sheets v4 Grid Emulator"
            print(
                f"      Synced {sync_rep.total_appended:,} rows across {len(sync_rep.per_site)} tabs + Quality_Summary "
                f"via {mode_label} in {sync_rep.duration_ms:.1f} ms"
            )

            print("[6/6] Exporting CSV and Quality Reports...")
            csv_file = export_dir / "demo_extracted_records.csv"
            md_file = export_dir / "demo_quality_report.md"
            json_file = export_dir / "demo_quality_report.json"
            csv_count = pipeline.storage.export_csv(csv_file)
            md_file.write_text(report.to_markdown(), encoding="utf-8")
            json_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")
            print(f"      Exported {csv_count:,} CSV rows -> {csv_file}")
            print(f"      Quality reports -> {md_file} & {json_file}")
            print(
                "\nLaunch the monitoring dashboard anytime with:\n"
                "  .venv\\Scripts\\streamlit.exe run dataharvest/dashboard/app.py"
            )
        finally:
            await pipeline.close()

        if keep_server_alive:
            print(f"\nMock websites remain live at {base_url}. Press Ctrl+C to stop.")
            while True:
                await asyncio.sleep(3600)
    finally:
        await server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run DataHarvest Pro end-to-end demonstration")
    parser.add_argument("--scale", choices=["quick", "full70k"], default="quick")
    parser.add_argument("--serve", action="store_true", help="Keep mock websites running for dashboard exploration")
    args = parser.parse_args()
    asyncio.run(run_demo(scale=args.scale, keep_server_alive=args.serve))


if __name__ == "__main__":
    main()
