"""Phase 2 automated test suite covering formula safety, XLSX, Sheets ledger reconciliation, structure drift, friendly errors, and end-to-end PySide6 desktop customer workflow."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import FieldRule, PlatformConfig, SiteConfig
from dataharvest.desktop import theme
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.exporters import sanitize_spreadsheet_cell
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import ChaosConfig, MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.services.error_translator import translate_error
from dataharvest.services.website_inspector import (
    check_website_accessibility,
    discover_fields_for_site,
    extract_representative_preview,
)
from dataharvest.sheets_sync import (
    GoogleSheetsSynchronizer,
    LocalInMemorySheetsTransport,
    SheetsCapacityError,
)
from dataharvest.storage import StorageEngine
from dataharvest.validation import process_and_validate_record


def test_formula_injection_protection_and_xlsx_export(tmp_path: Path) -> None:
    assert sanitize_spreadsheet_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_spreadsheet_cell("  @SUM(A1:A5)") == "'  @SUM(A1:A5)"
    assert sanitize_spreadsheet_cell("+IMPORTXML('http://evil')") == "'+IMPORTXML('http://evil')"
    # Real numeric floats/ints must NOT be turned into strings!
    assert sanitize_spreadsheet_cell(-42.5) == -42.5
    assert sanitize_spreadsheet_cell(100) == 100

    site = SiteConfig(
        site_id="sec_site",
        name="Security Test Site",
        base_url="https://sec.example.com",
        unique_key_fields=["external_id"],
        fields=[
            FieldRule(name="external_id", field_type="str", required=True),
            FieldRule(name="title", field_type="str", required=True),
            FieldRule(name="price", field_type="float", required=False),
        ],
    )
    storage = StorageEngine(tmp_path / "formula.db")
    try:
        storage.save_site_configs([site])
        malicious = process_and_validate_record(
            RawExtractedRecord(
                site_id="sec_site",
                source_url="https://sec.example.com/1",
                fields={
                    "external_id": "ID-1",
                    "title": "=HYPERLINK(\"http://attacker.invalid\", \"Click\")",
                    "price": "$29.95",
                },
            ),
            site,
        )
        storage.write_processed_batch([malicious], run_id="sec_run")

        csv_out = tmp_path / "safe.csv"
        xlsx_out = tmp_path / "safe.xlsx"
        assert storage.export_csv(csv_out) == 1
        assert storage.export_xlsx(xlsx_out, column_mapping={"title": "Product Name"}) == 1

        csv_text = csv_out.read_text(encoding="utf-8")
        assert "'=HYPERLINK" in csv_text

        wb = load_workbook(xlsx_out, read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        assert "Product Name" in rows[0]
        title_idx = list(rows[0]).index("Product Name")
        assert str(rows[1][title_idx]).startswith("'=HYPERLINK")
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_sheets_ambiguous_failure_reconciliation_overflow_split_and_capacity(tmp_path: Path) -> None:
    spec = MockDatasetSpec(site1_count=55, site2_count=0, site3_count=0, site4_count=0, site1_page_size=20, inject_cross_page_duplicates=False)
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "ledger.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        # Force overflow split across worksheets at 30 rows/tab (1 header + 29 data rows per worksheet)
        raw_cfg["sheets"]["max_rows_per_tab"] = 30
        raw_cfg["sheets"]["batch_size"] = 30
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            await pipeline.run(run_id="ledger_run")
            assert pipeline.storage.count_records() == 55

            # 1. Verify workbook capacity guard triggers when limit is exceeded
            tiny_cap_syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=LocalInMemorySheetsTransport(),
                max_workbook_cells=100,
            )
            with pytest.raises(SheetsCapacityError):
                tiny_cap_syncer.sync_all(run_id="ledger_run")
            tiny_cap_syncer.close()

            # 2. Inject ambiguous post-write connection drops (fires on header write + first 30-row data batch!):
            # Reconciliation must detect remote UIDs via Column A and produce ZERO duplicate rows!
            transport = LocalInMemorySheetsTransport()
            transport.ambiguous_post_write_drops = 1
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
            )
            rep = syncer.sync_all(run_id="ledger_run")
            syncer.close()

            sp_id = cfg.sheets.spreadsheet_id or ""
            part1 = transport.get_tab_rows(sp_id, "Site1_Static")
            part2 = transport.get_tab_rows(sp_id, "Site1_Static_Part2")

            # Total unique data rows across Part1 + Part2 must be exact 55 (no duplicates!)
            all_synced_uids = [r[0] for r in part1[1:] if r] + [r[0] for r in part2[1:] if r]
            assert len(all_synced_uids) == 55
            assert len(set(all_synced_uids)) == 55
            assert rep.total_reconciled > 0
        finally:
            await pipeline.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_structure_change_detection_and_friendly_error_translation(tmp_path: Path) -> None:
    spec = MockDatasetSpec(site1_count=60, site2_count=0, site3_count=0, site4_count=0, site1_page_size=10)
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "drift.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        # Simulate upstream website redesign where container selector no longer matches anything
        raw_cfg["sites"][0]["item_container_selector"] = "div.redesigned-nonexistent-card"
        raw_cfg["empty_page_warning_threshold"] = 3
        raw_cfg["pause_on_broken_adapter"] = True
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="drift_run", exit_on_pause=True)
            assert any("STRUCTURE_EMPTY_PAGES" in w for w in summary.structure_warnings)
            fe = translate_error(summary.structure_warnings[0], saved_records_count=12)
            assert "website may have changed" in fe.what_happened.lower()
            assert "12" in fe.data_safety
        finally:
            await pipeline.close()
    finally:
        await server.stop()

    # Verify other customer-friendly translations & redaction
    fe_429 = translate_error("HTTP 429 Too Many Requests")
    assert "slow down" in fe_429.what_happened.lower()
    fe_auth = translate_error("CredentialSecurityError: Bearer secret_token_xyz failed Google API authentication")
    assert "google sheets connection needs attention" in fe_auth.what_happened.lower()
    assert "secret_token_xyz" not in fe_auth.technical_detail


@pytest.mark.asyncio
async def test_assisted_website_check_field_discovery_and_preview() -> None:
    spec = MockDatasetSpec(site1_count=20, site2_count=20, site3_count=20, site4_count=0, site1_page_size=10, site2_page_size=10, site3_page_size=10)
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        chk_ready = await check_website_accessibility(f"{base_url}/site2/table?page=1")
        assert chk_ready.status_label == "Ready"

        chk_restricted = await check_website_accessibility(f"{base_url}/private/secret")
        assert chk_restricted.status_label == "Access restricted"

        draft_html_site = SiteConfig(
            site_id="disc_html",
            name="Discovered HTML",
            base_url=base_url,
            seed_urls=[f"{base_url}/site2/table?page=1"],
            fields=[],
        )
        sugg_html = await discover_fields_for_site(draft_html_site)
        assert sugg_html.sample_count_on_page == 10
        assert len(sugg_html.fields) >= 5

        draft_json_site = SiteConfig(
            site_id="disc_json",
            name="Discovered JSON",
            base_url=base_url,
            seed_urls=[f"{base_url}/site3/api/items?cursor=0"],
            fields=[],
        )
        sugg_json = await discover_fields_for_site(draft_json_site)
        assert sugg_json.adapter_type == "json_api"
        assert sugg_json.sample_count_on_page == 10

        draft_html_site.item_container_selector = sugg_html.item_container_selector
        draft_html_site.fields = sugg_html.fields
        draft_html_site.unique_key_fields = [sugg_html.fields[0].name]
        preview = await extract_representative_preview([draft_html_site], max_records_per_site=4)
        assert len(preview.rows) == 4
        assert preview.measured_pages_per_sec > 0
    finally:
        await server.stop()


def test_complete_15_step_customer_desktop_workflow(tmp_path: Path) -> None:
    """End-to-end automated test of the 15 realistic customer steps in PySide6 without editing code."""
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.build_app_stylesheet())

    spec = MockDatasetSpec(
        site1_count=80,
        site2_count=80,
        site3_count=100,
        site4_count=0,
        site1_page_size=20,
        site2_page_size=20,
        site3_page_size=50,
        inject_cross_page_duplicates=True,
    )
    ds = generate_ground_truth_dataset(spec)
    chaos = ChaosConfig(fail_503_once_paths={"/site1/catalog/page-2.html"})
    server = MockWebsitesServer(dataset=ds, chaos=chaos)

    import asyncio
    import threading

    loop_box: list[asyncio.AbstractEventLoop] = []
    url_box: list[str] = []
    started = threading.Event()

    def _run_srv() -> None:
        lp = asyncio.new_event_loop()
        asyncio.set_event_loop(lp)
        loop_box.append(lp)
        url_box.append(lp.run_until_complete(server.start()))
        started.set()
        lp.run_forever()
        lp.close()

    srv_thread = threading.Thread(target=_run_srv, daemon=True)
    srv_thread.start()
    started.wait(timeout=10.0)
    base_url = url_box[0]

    db_file = tmp_path / "customer_journey.db"
    vm = AppViewModel(db_path=db_file, demo_mode=False)
    vm.exports_dir = tmp_path / "exports"
    vm.exports_dir.mkdir(parents=True, exist_ok=True)
    vm.reduced_motion = True

    # 1. Launch application
    win = MainWindow(vm)
    win.show()
    app.processEvents()
    assert win._current_screen_key == "welcome"

    try:
        # 2 & 3 & 4. Create project, add websites, configure fields
        vm.start_new_project_draft()
        vm.project_name = "Customer Catalog Project"
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(db_file),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
            rate_limit_rps=40.0,
        )
        parsed_cfg = PlatformConfig.model_validate(raw_cfg)
        from dataharvest.desktop.viewmodel import DraftWebsiteEntry

        vm.websites = [DraftWebsiteEntry(site_config=s) for s in parsed_cfg.sites]
        win.navigate_to("add_websites", animate=False)
        win.navigate_to("configure_fields", animate=False)
        app.processEvents()

        # 5. Preview sample records
        win.navigate_to("preview", animate=False)
        preview_screen = win._screens["preview"]
        t0 = time.monotonic()
        while vm.preview_outcome is None and (time.monotonic() - t0) < 10.0:
            app.processEvents()
            time.sleep(0.02)
        assert vm.preview_outcome is not None
        assert len(vm.preview_outcome.rows) > 0
        preview_screen._approve_and_continue()  # type: ignore[attr-defined]
        assert vm.preview_approved is True

        # 6. Configure output destination (Google Sheets local preview + XLSX/CSV exports)
        vm.destination_type = "google_sheets"
        vm.spreadsheet_id = "customer-workbook"
        win.navigate_to("review", animate=False)
        app.processEvents()

        # 7, 8, 9. Start extraction, pause, and resume
        win.start_full_extraction()
        assert win._run_worker is not None
        vm.pause_active_run()
        app.processEvents()
        vm.resume_active_run()

        t1 = time.monotonic()
        while win._run_worker.isRunning() and (time.monotonic() - t1) < 20.0:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()

        assert vm.storage.count_records() == 260

        # 10. Simulate restart recovery by opening a second ViewModel against the same SQLite WAL DB
        vm_restarted = AppViewModel(db_path=db_file, demo_mode=False)
        try:
            projects = vm_restarted.storage.list_projects()
            assert len(projects) >= 1
            assert vm_restarted.storage.count_records() == 260
        finally:
            vm_restarted.close()

        # 11. Inject a failed page and verify independent failed-page retry
        assert vm.active_run_id is not None
        vm.queue.enqueue_many(vm.active_run_id, "site1_static_catalog", [f"{base_url}/site1/catalog/page-1.html?retry_probe=1"])
        leased = vm.queue.lease_batch(vm.active_run_id, batch_size=1)
        vm.queue.fail_or_retry(leased[0], "NETWORK_ERROR", "Temporary drop", retryable=False)
        assert len(vm.queue.list_failed_jobs(vm.active_run_id)) == 1
        win.retry_failed_pages_only()
        assert win._run_worker is not None
        while win._run_worker.isRunning():
            app.processEvents()
            time.sleep(0.02)

        # 12 & 13. Export CSV & XLSX + Synchronize Google Sheets
        csv_file = vm.exports_dir / "customer.csv"
        xlsx_file = vm.exports_dir / "customer.xlsx"
        assert vm.storage.export_csv(csv_file) == 260
        assert vm.storage.export_xlsx(xlsx_file) == 260

        win.deliver_and_finish()
        assert win._aux_worker is not None
        while win._aux_worker.isRunning():
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()

        # 14 & 15. Review quality report & verify completion screen reached
        rep = vm.generate_current_quality_report()
        narrative = rep.to_customer_narrative()
        assert "260" in narrative["what_was_validated"]
        assert win._current_screen_key == "completion"
    finally:
        win._force_close = True
        win.close()
        fut = asyncio.run_coroutine_threadsafe(server.stop(), loop_box[0])
        fut.result(timeout=3.0)
        loop_box[0].call_soon_threadsafe(loop_box[0].stop)
        srv_thread.join(timeout=2.0)
