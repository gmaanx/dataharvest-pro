"""Desktop application entrypoint supporting normal mode, --demo mode, and --shots screenshot capture."""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.desktop import theme
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.screens_execution import CompletionScreen, ExtractionProgressScreen, ResultsReviewScreen
from dataharvest.desktop.screens_setup import AddWebsitesScreen
from dataharvest.desktop.viewmodel import AppViewModel, LiveProgressSnapshot
from dataharvest.services.website_inspector import (
    PreviewBatchOutcome,
    PreviewSampleRow,
    WebsiteCheckResult,
)
from dataharvest.validation import process_and_validate_record


def _pump_events(app: QApplication, cycles: int = 8) -> None:
    for _ in range(cycles):
        app.processEvents()


def capture_all_visual_qa_screenshots(shots_dir: Path) -> list[Path]:
    """Render the live PySide6 desktop window across all major screens & states and save PNG captures."""
    shots_dir.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(theme.build_app_stylesheet())

    saved_files: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="dataharvest_shots_", ignore_cleanup_errors=True) as tmp_dir:
        tmp = Path(tmp_dir)
        vm = AppViewModel(db_path=tmp / "shots.db", demo_mode=False)
        vm.reduced_motion = True  # deterministic crisp captures without mid-fade opacity
        window = MainWindow(vm)
        window.resize(1120, 720)
        window.show()
        _pump_events(app, 12)

        def _snap(filename: str) -> None:
            _pump_events(app, 12)
            out_path = shots_dir / filename
            window.grab().save(str(out_path), "PNG")
            saved_files.append(out_path)

        # 1. Screen 1 — Welcome (First-time clean empty state)
        window.navigate_to("welcome", animate=False)
        _snap("01_welcome_empty.png")

        # Seed synthetic demo data & unfinished checkpoint to capture Welcome Resume state (Roomy home parallel)
        asyncio.run(vm.prepare_demo_environment())
        vm.demo_mode = True
        cfg = vm.build_platform_config()
        vm.storage.save_site_configs(cfg.sites)
        vm.storage.create_or_resume_run("demo_saved_run")
        sample_urls = [f"http://127.0.0.1/p/{i}" for i in range(1, 101)]
        vm.queue.enqueue_many("demo_saved_run", cfg.sites[0].site_id, sample_urls)
        leased = vm.queue.lease_batch("demo_saved_run", batch_size=64)
        from dataharvest.queue import JobCompletion

        vm.queue.complete_many(
            [
                JobCompletion(
                    job_id=j.job_id,
                    url=j.url,
                    site_id=j.site_id,
                    http_status=200,
                    latency_ms=11.4,
                    records_extracted=25,
                )
                for j in leased
            ]
        )
        # Seed 1,420 real validated synthetic records into SQLite WAL
        demo_records = []
        assert vm.demo_dataset is not None
        for sid, raw_list in vm.demo_dataset.site_records.items():
            sc = next(s for s in cfg.sites if s.site_id == sid)
            for item in raw_list[:355]:
                raw = RawExtractedRecord(
                    site_id=sid,
                    source_url=f"{sc.base_url}/{sid}/sample",
                    fields={
                        "external_id": item["external_id"],
                        "title": item["title_raw"],
                        "category": item["category"],
                        "price": item["price_str"],
                        "rating": item["rating_str"],
                        "in_stock": item["in_stock_str"],
                        "published_date": item["published_date"],
                    },
                )
                demo_records.append(process_and_validate_record(raw, sc))
        write_stats = vm.storage.write_processed_batch(demo_records, run_id="demo_saved_run")
        vm.storage.update_run_metrics(
            "demo_saved_run",
            status="PAUSED",
            add_elapsed_s=12.4,
            pages_attempted=65,
            pages_succeeded=64,
            pages_failed=1,
            records_inserted=write_stats.inserted,
            duplicates_skipped=write_stats.duplicates_skipped,
            records_rejected=write_stats.rejected,
        )
        vm.storage.send_control_signal("demo_saved_run", "PAUSE")
        vm.active_run_id = "demo_saved_run"
        vm.last_elapsed_s = 12.4
        vm.persist_current_project(status="PAUSED")

        window.navigate_to("welcome", animate=False)
        _snap("01b_welcome_resume.png")

        # 2. Screen 2 — Add Websites (showing Ready + Access restricted statuses clearly)
        restricted_entry = vm.add_website_url("Restricted Member Portal", "https://portal.example.org/private/listings")
        restricted_entry.check_result = WebsiteCheckResult(
            url="https://portal.example.org/private/listings",
            canonical_url="https://portal.example.org/private/listings",
            status_label="Access restricted",
            status_variant="error",
            summary="Disallowed by this website's robots.txt policy. DataHarvest Pro respects access rules.",
        )
        window.navigate_to("add_websites", animate=False)
        _snap("02_add_websites.png")
        vm.websites.pop()  # remove illustrative restricted entry before remaining workflow shots

        # 2b. Universal Data Intake, Preview & Schema Mapping Screen
        sample_csv = tmp / "authorized_businesses_sample.csv"
        sample_csv.write_text(
            "source_site,city,listing_url,business_name,homepage,category,date\n"
            "Open Business Directory,Austin,https://dir.example.org/b/1,Austin Coffee Roasters,https://roasters.example.org,Cafe | TX,2026-12-10\n"
            "Open Business Directory,Denver,https://dir.example.org/b/2,Mile High Bakery,https://bakery.example.org,Bakery | CO,2026-12-10\n"
            "Open Business Directory,Seattle,https://dir.example.org/b/3,Emerald Bookshop,,Books | WA,2026-12-10\n",
            encoding="utf-8",
        )
        import_screen = window._screens["import_data"]
        import_screen.add_files([sample_csv])  # type: ignore[attr-defined]
        window.navigate_to("import_data", animate=False)
        _snap("02b_import_data.png")

        # 3. Screen 3 — Configure Extraction
        window.navigate_to("configure_fields", animate=False)
        _snap("03_configure_extraction.png")

        # 4. Screen 4 — Data Preview
        preview_rows = []
        for rec in demo_records[:7]:
            preview_rows.append(
                PreviewSampleRow(
                    site_id=rec.site_id,
                    site_name="Catalog Source",
                    source_url=rec.source_url,
                    data=rec.data,
                    is_valid=rec.is_valid,
                    missing_fields=[k for k, v in rec.data.items() if v is None],
                    warnings=rec.suspicious_flags,
                    is_duplicate=False,
                )
            )
        vm.preview_outcome = PreviewBatchOutcome(
            rows=preview_rows,
            detected_columns=["external_id", "title", "category", "price", "rating", "in_stock", "published_date"],
            measured_pages_per_sec=48.5,
            total_pages_probed=4,
        )
        window.navigate_to("preview", animate=False)
        _snap("04_data_preview.png")

        # 5. Screen 5 — Output Destination
        window.navigate_to("destination", animate=False)
        _snap("05_output_destination.png")

        # 6. Screen 6 — Preflight Validation, Review and Confirm
        window.navigate_to("review", animate=False)
        review_screen = window._screens["review"]
        import time as _time

        t_pf = _time.monotonic()
        while (
            getattr(review_screen, "_preflight_worker", None) is not None
            and review_screen._preflight_worker.isRunning()  # type: ignore[attr-defined]
            and (_time.monotonic() - t_pf) < 8.0
        ):
            _pump_events(app, 4)
            _time.sleep(0.02)
        _snap("06_review_confirm.png")

        # 7. Screen 7 — Extraction in Progress
        window.navigate_to("progress", animate=False)
        prog_screen: ExtractionProgressScreen = window._screens["progress"]  # type: ignore[assignment]
        prog_screen.apply_snapshot(
            LiveProgressSnapshot(
                run_id="demo_saved_run",
                status="RUNNING",
                human_message="Collecting data from your websites and saving checkpoints...",
                pages_processed=64,
                estimated_total_pages=100,
                percent_complete=0.64,
                pages_per_sec=52.4,
                eta_seconds=1,
                validated_records=vm.storage.count_records(),
                duplicates_removed=24,
                failed_pages=0,
                policy_blocked_pages=0,
                rejected_records=write_stats.rejected,
                sheets_synced_records=900,
                sheets_pending_records=500,
                per_site_progress=[
                    {"site_id": s.site_id, "name": s.name, "done": 16, "total": 25, "records": 350, "failed": 0}
                    for s in cfg.sites
                ],
            )
        )
        _snap("07_extraction_in_progress.png")

        # 7b. Friendly Error State (Customer-friendly translation — zero stack traces)
        fe = vm.raise_friendly_error("HTTP 429 Too Many Requests")
        prog_screen.alert_card.show_friendly_error(
            fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
        )
        _snap("07b_friendly_error_state.png")
        prog_screen.alert_card.clear_alert()

        # 8. Screen 8 — Results Review (demonstrates honest failed-page disclosure + Retry button)
        vm.storage.update_run_metrics("demo_saved_run", status="COMPLETED", finished=True)
        window.navigate_to("results", animate=False)
        _snap("08_results_review.png")

        # 9. Screen 9 — Completion (after failed page is retried & resolved -> clean finished state)
        vm.storage.update_run_metrics("demo_saved_run", pages_succeeded=1, pages_failed=-1)
        summary_msg = vm.execute_output_delivery()
        vm.persist_current_project(status="COMPLETED")
        comp_screen: CompletionScreen = window._screens["completion"]  # type: ignore[assignment]
        comp_screen.delivery_summary_text = summary_msg
        window.navigate_to("completion", animate=False)
        _snap("09_completion.png")

        # 10. Secondary View — Data Explorer
        window.navigate_to("explorer", animate=False)
        _snap("10_data_explorer.png")

        # 11. Secondary View — Project History
        window.navigate_to("history", animate=False)
        _snap("11_project_history.png")

        # 12. Secondary View — Settings
        window.navigate_to("settings", animate=False)
        _snap("12_settings.png")

        vm.stop_demo_environment()
        window._force_close = True
        window.close()

    return saved_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DataHarvest Pro Desktop Application")
    parser.add_argument("--demo", action="store_true", help="Start in synthetic Demo Mode without external credentials")
    parser.add_argument("--shots", default=None, help="Capture Visual QA screenshots of every screen into directory and exit")
    parser.add_argument("--db-path", default=None, help="Optional custom SQLite WAL database path")
    args = parser.parse_args(argv)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    if args.shots:
        paths = capture_all_visual_qa_screenshots(Path(args.shots))
        print(f"Captured {len(paths)} Visual QA screenshots into {args.shots}")
        return 0

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("DataHarvest Pro")
    app.setOrganizationName("DataHarvest")
    app.setStyleSheet(theme.build_app_stylesheet())

    vm = AppViewModel(db_path=args.db_path, demo_mode=args.demo)
    window = MainWindow(vm)
    window.show()

    if args.demo:
        window.launch_interactive_demo()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
