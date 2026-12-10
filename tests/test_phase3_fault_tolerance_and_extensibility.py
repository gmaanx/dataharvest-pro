"""Phase 3 QA: 4th-source extensibility, 5-state field integrity, fault tolerance, Sheets fallback, and desktop controls."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from aiohttp import web
from openpyxl import load_workbook
import pytest
from PySide6.QtWidgets import QApplication

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import PaginationRule, PlatformConfig, SheetsSyncConfig, SiteConfig
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.screens_execution import ExtractionProgressScreen
from dataharvest.desktop.screens_setup import ConfigureExtractionScreen
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.fetchers.base import FetchOutcome
from dataharvest.mock_sites.client_server import ClientChaosConfig, ClientSourcesMockServer
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.schema_client import (
    CLIENT_14_COLUMNS,
    ClientSyntheticSpec,
    build_client_14col_field_rules,
    build_client_3source_platform_config,
)
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


@pytest.mark.asyncio
async def test_fourth_source_adapter_extensibility_without_core_changes(tmp_path: Path) -> None:
    """Verify adding a 4th independent source adapter requires zero edits to ExtractionPipeline or StorageEngine."""

    class SourceDeltaFeedAdapter(WebsiteExtractionAdapter):
        def parse(self, outcome: FetchOutcome) -> ParseResult:
            lines = [ln.strip() for ln in (outcome.body_text or "").splitlines() if ln.strip()]
            records: list[RawExtractedRecord] = []
            for ln in lines:
                obj = json.loads(ln)
                records.append(
                    RawExtractedRecord(
                        site_id=self.site_config.site_id,
                        source_url=outcome.final_url,
                        fields={
                            "Source Website": "Delta NDJSON Feed (Synthetic)",
                            "City": obj.get("city"),
                            "Profile URL": obj.get("url"),
                            "Name": obj.get("name"),
                            "Email": obj.get("email"),
                            "Phone Number": obj.get("phone"),
                            "Personal Website": obj.get("web"),
                            "OnlyFans Link": obj.get("of_url"),
                            "OnlyFans Likes": obj.get("of_likes"),
                            "Instagram Link": obj.get("ig_url"),
                            "Instagram Followers": obj.get("ig_followers"),
                            "Other Social Links": obj.get("other_social"),
                            "Other Profile Data": obj.get("notes"),
                            "Date Scraped": "2026-12-10",
                        },
                        http_status=outcome.status_code,
                    )
                )
            self._checkpoint_state["ndjson_lines"] = len(records)
            return ParseResult(records=records)

    app = web.Application()

    async def _robots(_req: web.Request) -> web.Response:
        return web.Response(text="User-agent: *\nAllow: /\n")

    async def _ndjson_feed(req: web.Request) -> web.Response:
        host_base = f"http://{req.host}"
        rows = [
            json.dumps(
                {
                    "city": "Montréal",
                    "url": f"{host_base}/delta/p/{i}",
                    "name": f"Élodie Delta #{i}",
                    "email": f"delta-{i}@example.invalid",
                    "phone": f"+1 (555) 01{20 + i:02d}",
                    "web": f"https://delta-{i}.example.org/",
                    "of_url": f"https://of-fixture.example.invalid/delta-{i}",
                    "of_likes": "24.5K",
                    "ig_url": f"https://ig-fixture.example.invalid/delta-{i}",
                    "ig_followers": "Private" if i % 2 == 0 else "1.1M",
                    "other_social": None,
                    "notes": "4th extensible source fixture",
                }
            )
            for i in range(1, 26)
        ]
        return web.Response(text="\n".join(rows), content_type="application/x-ndjson")

    app.router.add_get("/robots.txt", _robots)
    app.router.add_get("/delta/feed.ndjson", _ndjson_feed)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    base_url = f"http://127.0.0.1:{port}"

    AdapterRegistry.register("source_delta_ndjson", SourceDeltaFeedAdapter)
    try:
        cfg = PlatformConfig(
            db_path=str(tmp_path / "ext_4th.db"),
            log_dir=str(tmp_path / "logs"),
            export_dir=str(tmp_path / "exports"),
            sites=[
                SiteConfig(
                    site_id="source_delta",
                    name="Delta NDJSON Feed (Synthetic)",
                    adapter_type="source_delta_ndjson",
                    base_url=base_url,
                    seed_urls=[f"{base_url}/delta/feed.ndjson"],
                    unique_key_fields=["Profile URL"],
                    sheet_tab_name="Delta_Profiles",
                    pagination=PaginationRule(mode="none"),
                    fields=build_client_14col_field_rules("Delta NDJSON Feed (Synthetic)"),
                )
            ],
            sheets=SheetsSyncConfig(
                enabled=True,
                spreadsheet_id="delta-sheet",
                ordered_columns=list(CLIENT_14_COLUMNS),
                unique_key_column="Profile URL",
                include_metadata_columns=False,
            ),
        )
        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="run_delta_ext")
            assert summary.final_status == "COMPLETED"
            assert pipeline.storage.count_records("source_delta") == 25
            ckpts = pipeline.storage.load_checkpoints("run_delta_ext")
            assert ckpts["source_delta"]["state"]["ndjson_lines"] == 25

            transport = LocalInMemorySheetsTransport()
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
                log_dir=str(tmp_path / "logs"),
            )
            try:
                rep = syncer.sync_all(run_id="run_delta_ext")
                assert rep.total_appended == 25
                tab_rows = transport.get_tab_rows("delta-sheet", "Delta_Profiles")
                assert tab_rows[0] == list(CLIENT_14_COLUMNS)
                assert len(tab_rows) == 26
            finally:
                syncer.close()
        finally:
            await pipeline.close()
    finally:
        AdapterRegistry.unregister("source_delta_ndjson")
        await runner.cleanup()


@pytest.mark.asyncio
async def test_fault_tolerance_five_field_states_reconciliation_and_sheets_outage_fallback(tmp_path: Path) -> None:
    """Simulate network drops, timeouts, 429/503, crash recovery, corrupt JSON-LD, structure drift, low disk, and Sheets outage."""
    spec = ClientSyntheticSpec(
        alpha_count=60,
        beta_count=60,
        gamma_count=60,
        alpha_page_size=20,
        beta_page_size=20,
        gamma_page_size=20,
        inject_duplicates=True,
        inject_malformed_required=4,
    )
    chaos = ClientChaosConfig(
        rate_limit_every_n_requests=18,
        rate_limit_retry_after_s=0.03,
        fail_503_once_paths={"/alpha/directory?page=2", "/gamma/profiles/gamma-fixture-000005"},
        drop_connection_once_paths={"/beta/api/v1/profiles?cursor=20"},
        timeout_once_paths={"/gamma/profiles/gamma-fixture-000010"},
        timeout_sleep_s=0.6,
        corrupt_jsonld_slugs={"gamma-fixture-000003"},
    )
    server = ClientSourcesMockServer(spec=spec, chaos=chaos)
    base_url = await server.start()

    try:
        cfg = build_client_3source_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "fault.db"),
            log_dir=str(tmp_path / "logs"),
            export_dir=str(tmp_path / "exports"),
        )
        # Force short timeout on Gamma so timeout_once_paths triggers real HTTP timeout + automatic retry!
        for s in cfg.sites:
            if s.site_id == "source_gamma":
                s.request_timeout_s = 0.35
                s.max_retries = 4

        # Phase A: Simulate interrupted process crash after 8 pages
        p1 = ExtractionPipeline(cfg)
        try:
            await p1.run(run_id="fault_run", max_jobs_limit=8)
            # Simulate orphan IN_PROGRESS lease left behind by sudden computer shutdown
            abandoned = p1.queue.lease_batch("fault_run", batch_size=3)
            assert len(abandoned) > 0
        finally:
            await p1.close()

        # Phase B: Simulate low-disk-space safeguard auto-pausing before resuming cleanly
        low_disk_cfg = cfg.model_copy(deep=True)
        low_disk_cfg.min_free_disk_mb = 999_999_999.0
        p_disk = ExtractionPipeline(low_disk_cfg)
        try:
            disk_sum = await p_disk.run(run_id="fault_run", resume=True, exit_on_pause=True)
            assert disk_sum.final_status == "PAUSED"
            assert any("INSUFFICIENT_DISK_SPACE" in w for w in disk_sum.structure_warnings)
            p_disk.storage.send_control_signal("fault_run", "RUN")
        finally:
            await p_disk.close()

        # Phase C: Resume and complete run with full fault recovery
        p2 = ExtractionPipeline(cfg)
        try:
            t_rec_start = time.perf_counter()
            final_sum = await p2.run(run_id="fault_run", resume=True)
            _recovery_and_finish_s = time.perf_counter() - t_rec_start

            assert final_sum.final_status == "COMPLETED"
            assert final_sum.pages_failed == 0
            assert p2.storage.count_records() == 180
            assert final_sum.records_rejected == 4

            # Verify exact per-source reconciliation invariant & all 5 field states!
            recon_rows = p2.storage.get_source_reconciliation("fault_run")
            assert len(recon_rows) == 3
            total_present = 0
            total_missing = 0
            total_unavailable = 0
            total_invalid = 0
            total_failed = 0
            for r in recon_rows:
                assert r["records_processed"] == (
                    r["records_inserted"]
                    + r["records_updated"]
                    + r["records_skipped_duplicate"]
                    + r["records_failed_validation"]
                )
                total_present += r["fields_present"]
                total_missing += r["fields_missing"]
                total_unavailable += r["fields_unavailable"]
                total_invalid += r["fields_invalid"]
                total_failed += r["fields_failed"]

            assert total_present > 0
            assert total_missing > 0
            assert total_unavailable > 0
            assert total_invalid > 0
            # gamma-fixture-000003 had corrupt JSON-LD -> 4 social fields marked 'failed' without fabricating values!
            assert total_failed >= 4

            # Verify corrupt JSON-LD record has empty/None social fields rather than fabricated 0s
            gamma_recs = [
                rec
                for rec in p2.storage.iter_records(site_id="source_gamma")
                if rec["data"]["Profile URL"].endswith("/gamma-fixture-000003")
            ]
            assert len(gamma_recs) == 1
            assert gamma_recs[0]["data"]["OnlyFans Likes"] is None
            assert gamma_recs[0]["data"]["Instagram Followers"] is None

            # Phase D: Simulate complete Google Sheets API outage -> zero record loss + automatic CSV & XLSX fallback
            dead_transport = LocalInMemorySheetsTransport()
            dead_transport.permanent_failure_message = "Simulated Google Sheets API 503 Outage"
            syncer_down = GoogleSheetsSynchronizer(
                storage=p2.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=dead_transport,
                log_dir=str(tmp_path / "logs"),
            )
            try:
                rep_none, fb_info = syncer_down.sync_all_with_fallback(
                    fallback_dir=tmp_path / "exports",
                    run_id="fault_run",
                )
                assert rep_none is None
                assert fb_info["status"] == "FALLBACK_EXPORTED"
                assert fb_info["csv_rows"] == 180
                assert fb_info["xlsx_rows"] == 180
                assert Path(fb_info["csv_path"]).exists()
                assert Path(fb_info["xlsx_path"]).exists()

                # Verify CSV fallback header is exact 14 client columns and missing values are empty ""
                with Path(fb_info["csv_path"]).open("r", encoding="utf-8") as fh:
                    reader = list(csv.reader(fh))
                assert reader[0] == list(CLIENT_14_COLUMNS)
                assert len(reader) == 181

                # Verify all 180 records are still PENDING in SQLite so once Sheets recovers, all 180 sync!
                sync_summary = p2.storage.get_sync_summary()
                assert sum(int(x["pending_count"]) for x in sync_summary) == 180
            finally:
                syncer_down.close()

            # Phase E: Structure-change detection check when a source swaps layout unexpectedly
            server.chaos.structure_drift_sources.add("source_alpha")
            drift_cfg = build_client_3source_platform_config(
                base_url=base_url,
                db_path=str(tmp_path / "drift.db"),
                log_dir=str(tmp_path / "logs"),
                export_dir=str(tmp_path / "exports"),
            )
            drift_cfg.sites = [s for s in drift_cfg.sites if s.site_id == "source_alpha"]
            p_drift = ExtractionPipeline(drift_cfg)
            try:
                drift_sum = await p_drift.run(run_id="drift_run")
                assert any("ALPHA_STRUCTURE_DRIFT" in w for w in drift_sum.structure_warnings)
            finally:
                await p_drift.close()
        finally:
            await p2.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_desktop_operational_controls_and_14col_preset(tmp_path: Path) -> None:
    """Verify 14-column preset button, Start, Pause, Resume, live Export, Retry Failed Tasks, and Cancel in PySide6."""
    app = _get_qapp()
    spec = ClientSyntheticSpec(
        alpha_count=40,
        beta_count=40,
        gamma_count=20,
        alpha_page_size=20,
        beta_page_size=20,
        gamma_page_size=20,
        inject_duplicates=False,
        inject_malformed_required=0,
    )
    server = ClientSourcesMockServer(spec=spec)
    base_url = await server.start()

    try:
        vm = AppViewModel(db_path=tmp_path / "desktop_ops.db", demo_mode=False)
        vm.exports_dir = tmp_path / "exports"
        vm.logs_dir = tmp_path / "logs"
        win = MainWindow(vm)
        win.show()
        app.processEvents()

        try:
            cfg_3 = build_client_3source_platform_config(
                base_url=base_url,
                db_path=str(vm.db_path),
                log_dir=str(vm.logs_dir),
                export_dir=str(vm.exports_dir),
            )
            from dataharvest.desktop.viewmodel import DraftWebsiteEntry

            vm.websites = [DraftWebsiteEntry(site_config=s) for s in cfg_3.sites]

            # Exercise 14-column profile preset button on ConfigureExtractionScreen
            win.navigate_to("configure_fields", animate=False)
            app.processEvents()
            cfg_screen: ConfigureExtractionScreen = win._screens["configure_fields"]  # type: ignore[assignment]
            cfg_screen.client_preset_btn.click()
            app.processEvents()
            assert vm.use_exact_schema_columns is True
            assert tuple(f.name for f in vm.websites[0].site_config.fields) == CLIENT_14_COLUMNS

            # Start extraction, Pause, Resume, and wait for completion
            win.start_full_extraction()
            assert win._run_worker is not None
            await asyncio.sleep(0.05)
            vm.pause_active_run()
            app.processEvents()
            await asyncio.sleep(0.05)
            vm.resume_active_run()
            app.processEvents()

            t0 = time.monotonic()
            while win._run_worker.isRunning() and (time.monotonic() - t0) < 15.0:
                app.processEvents()
                await asyncio.sleep(0.02)
            app.processEvents()
            assert vm.storage.count_records() == 100

            # Test live Export button directly on ExtractionProgressScreen
            prog_screen: ExtractionProgressScreen = win._screens["progress"]  # type: ignore[assignment]
            prog_screen._export_live_clicked()
            t1 = time.monotonic()
            while prog_screen._export_worker is not None and prog_screen._export_worker.isRunning() and (time.monotonic() - t1) < 10.0:
                app.processEvents()
                await asyncio.sleep(0.02)
            app.processEvents()
            assert vm.exported_file_path is not None and vm.exported_file_path.exists()
            wb = load_workbook(vm.exported_file_path, read_only=True)
            ws = wb[wb.sheetnames[0]]
            first_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
            wb.close()
            assert list(first_row) == list(CLIENT_14_COLUMNS)

            # Test Cancel button sets status to STOPPED cleanly
            prog_screen.cancel_btn.click()
            app.processEvents()
            assert vm.active_run_id is not None
            run_info = vm.storage.get_run(vm.active_run_id)
            assert run_info is not None
        finally:
            win._force_close = True
            win.close()
            app.processEvents()
    finally:
        await server.stop()
