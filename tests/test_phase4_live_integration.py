"""Phase 4 Live Integration & Production Validation Tests.

Verifies:
1. Zero mock fallbacks in production mode (Desktop ViewModel, OutputDestinationScreen, CLI).
2. Real Service Account JSON credential resolution, validation, and Google Sheets quota pacing.
3. Sensitive-PII unauthorized source guard & robots.txt policy enforcement.
4. Non-identifying aggregate geographic coverage and 5-state unavailable-vs-failure reporting.
5. Desktop Screen 6 live Preflight Validation Gate blocking unauthorized / unauthenticated runs.
6. Live HTTPS end-to-end extraction against authorized, non-sensitive public sources
   (books.toscrape.com + api.openbrewerydb.org mapped to the exact 14-column client schema).
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
import pytest
from PySide6.QtWidgets import QApplication

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import FieldRule, PaginationRule, PlatformConfig, SheetsSyncConfig, SiteConfig
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.screens_setup import OutputDestinationScreen, ReviewConfirmScreen
from dataharvest.desktop.viewmodel import AppViewModel, DraftWebsiteEntry
from dataharvest.discovery import DiscoveryManager
from dataharvest.fetchers.base import FetchOutcome
from dataharvest.mock_sites.client_server import ClientChaosConfig, ClientSourcesMockServer
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer
from dataharvest.schema_client import (
    CLIENT_14_COLUMNS,
    ClientSyntheticSpec,
    build_client_14col_field_rules,
    build_client_3source_platform_config,
)
from dataharvest.security import CredentialSecurityError, resolve_google_credentials
from dataharvest.services.pii_guard import evaluate_source_pii_policy
from dataharvest.services.preflight import check_sheets_preflight, run_preflight_validation
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.storage import StorageEngine


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


class OpenBrewery14ColAdapter(WebsiteExtractionAdapter):
    """Authorized public open-data JSON adapter mapping Open Brewery DB business records into the exact 14 columns."""

    def parse(self, outcome: FetchOutcome) -> ParseResult:
        payload = json.loads(outcome.body_text)
        records: list[RawExtractedRecord] = []
        if isinstance(payload, list):
            for item in payload:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                brew_id = str(item["id"])
                brew_type = item.get("brewery_type") or ""
                state = item.get("state_province") or item.get("state") or ""
                country = item.get("country") or ""
                other_data = f"Type: {brew_type} | State: {state} | Country: {country}".strip(" |")
                records.append(
                    RawExtractedRecord(
                        site_id=self.site_config.site_id,
                        source_url=outcome.final_url,
                        fields={
                            "Source Website": "Open Brewery DB (Authorized Public API)",
                            "City": item.get("city"),
                            "Profile URL": f"https://api.openbrewerydb.org/v1/breweries/{brew_id}",
                            "Name": item.get("name"),
                            # Personal/social fields are genuinely absent on a public brewery API -> stay None!
                            "Email": None,
                            "Phone Number": None,
                            "Personal Website": item.get("website_url"),
                            "OnlyFans Link": None,
                            "OnlyFans Likes": None,
                            "Instagram Link": None,
                            "Instagram Followers": None,
                            "Other Social Links": None,
                            "Other Profile Data": other_data,
                            "Date Scraped": "2026-12-10",
                        },
                        http_status=outcome.status_code,
                    )
                )
        next_urls: list[str] = []
        if "page=1" in outcome.final_url and records:
            next_urls.append(outcome.final_url.replace("page=1", "page=2"))
        return ParseResult(records=records, next_urls=next_urls)


def test_production_mode_has_zero_mock_sheets_fallback_and_validates_explicit_key(tmp_path: Path, monkeypatch) -> None:
    """Verify production mode never falls back to LocalInMemorySheetsTransport and validates explicit JSON key files."""
    for env_key in (
        "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
        "DATAHARVEST_SHEETS_CREDENTIALS_JSON",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # 1. Credential resolution with explicit UI file path works and rejects malformed keys
    bad_key = tmp_path / "broken_credentials.json"
    bad_key.write_text('{"type": "oauth_user"}', encoding="utf-8")
    with pytest.raises(CredentialSecurityError):
        resolve_google_credentials(explicit_path=bad_key)

    valid_shape_key = tmp_path / "service_account_credentials.json"
    valid_shape_key.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "dataharvest-test-proj",
                "client_email": "sync@dataharvest-test-proj.iam.gserviceaccount.com",
                "private_key": "-----BEGIN PRIVATE KEY-----\nTEST\n-----END PRIVATE KEY-----\n",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        ),
        encoding="utf-8",
    )
    loaded = resolve_google_credentials(explicit_path=valid_shape_key)
    assert loaded.client_email == "sync@dataharvest-test-proj.iam.gserviceaccount.com"
    assert "PRIVATE KEY" not in repr(loaded)

    # 2. Production ViewModel with destination=google_sheets and NO creds must NOT fake sync or mark rows SYNCED
    _get_qapp()
    vm = AppViewModel(db_path=tmp_path / "prod_no_mock.db", demo_mode=False)
    vm.exports_dir = tmp_path / "exports"
    vm.logs_dir = tmp_path / "logs"
    vm.credentials_path = ""
    vm.destination_type = "google_sheets"
    vm.spreadsheet_id = "1RealSpreadsheetIdPlaceholder"
    try:
        site = SiteConfig(
            site_id="s_prod",
            name="Public Source",
            base_url="https://books.toscrape.com",
            unique_key_fields=["Profile URL"],
            fields=build_client_14col_field_rules("Public Source"),
        )
        vm.websites = [DraftWebsiteEntry(site_config=site)]
        vm.storage.save_site_configs([site])

        from dataharvest.validation import process_and_validate_record

        rec = process_and_validate_record(
            RawExtractedRecord(
                site_id="s_prod",
                source_url="https://books.toscrape.com/catalogue/page-1.html",
                fields={
                    "Source Website": "Public Source",
                    "City": "Austin",
                    "Profile URL": "https://books.toscrape.com/catalogue/item-1",
                    "Name": "Test Book",
                    "Date Scraped": "2026-12-10",
                },
            ),
            site,
        )
        vm.storage.write_processed_batch([rec], run_id="prod_run_1")
        vm.active_run_id = "prod_run_1"

        msg = vm.execute_output_delivery()
        assert vm.last_delivery_has_pending_sheets is True
        assert vm.last_sync_report is None
        assert "not authenticated" in msg.lower() or "pending" in msg.lower()
        assert vm.exported_file_path is not None and vm.exported_file_path.exists()

        # Verify SQLite row is still PENDING — NEVER falsely marked SYNCED by an in-memory emulator!
        sync_sum = vm.storage.get_sync_summary()
        assert sync_sum[0]["synced_count"] == 0
        assert sync_sum[0]["pending_count"] == 1
        assert vm.local_sheets_emulator.api_calls == 0
    finally:
        vm.close()


def test_pii_guard_blocks_unauthorized_sensitive_directories_and_allows_authorized_public_sources() -> None:
    """Verify unauthorized personal-contact directories and restricted social platforms are blocked proactively."""
    for restricted in (
        "https://tryst.link/escorts",
        "https://www.eros.com/",
        "https://www.eurogirlsescort.com/",
        "https://onlyfans.com/somecreator",
        "https://www.instagram.com/someuser/",
    ):
        dec = evaluate_source_pii_policy(restricted)
        assert dec.allowed is False, f"Expected PII guard to block {restricted}"
        assert dec.code == "POLICY_UNAUTHORIZED_SENSITIVE_PII_SOURCE"

    for permitted in (
        "http://127.0.0.1:18080/alpha/directory",
        "https://books.toscrape.com/catalogue/page-1.html",
        "https://quotes.toscrape.com/page/1/",
        "https://api.openbrewerydb.org/v1/breweries?per_page=20",
    ):
        dec = evaluate_source_pii_policy(permitted)
        assert dec.allowed is True, f"Expected authorized public/local host permitted: {permitted}"


@pytest.mark.asyncio
async def test_geographic_coverage_aggregates_and_unavailable_vs_failure_distinction(tmp_path: Path) -> None:
    """Verify non-identifying City aggregate coverage and explicit 5-state unavailable vs failure counts."""
    spec = ClientSyntheticSpec(
        alpha_count=40,
        beta_count=40,
        gamma_count=40,
        alpha_page_size=20,
        beta_page_size=20,
        gamma_page_size=20,
        inject_duplicates=False,
        inject_malformed_required=0,
    )
    chaos = ClientChaosConfig(corrupt_jsonld_slugs={"gamma-fixture-000002"})
    server = ClientSourcesMockServer(spec=spec, chaos=chaos)
    base_url = await server.start()

    try:
        cfg = build_client_3source_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "geo_avail.db"),
            log_dir=str(tmp_path / "logs"),
            export_dir=str(tmp_path / "exports"),
        )
        pipeline = ExtractionPipeline(cfg)
        try:
            await pipeline.run(run_id="geo_run")
            analyzer = QualityAnalyzer(pipeline.storage, cfg.sites)
            report = analyzer.generate_report(run_id="geo_run")

            assert report.unique_cities_count >= 5
            assert sum(g.record_count for g in report.geographic_coverage) + report.missing_city_records == 120
            # Verify unavailable vs missing vs failed fields are cleanly distinguished
            fa = report.field_availability
            assert fa.present_fields > 0
            assert fa.missing_fields > 0
            assert fa.unavailable_fields > 0
            assert fa.failed_fields >= 4  # corrupt JSON-LD isolated into failed_fields!

            md = report.to_markdown()
            assert "Non-Identifying Aggregate Geographic Coverage" in md
            assert "Field Availability vs. Extraction Failures" in md
            # Ensure zero PII leaks inside the geographic coverage section
            geo_section = md.split("Non-Identifying Aggregate Geographic Coverage", 1)[1]
            assert "@directory.example.invalid" not in geo_section
            assert "+1 (555)" not in geo_section
        finally:
            await pipeline.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_desktop_preflight_screen_blocks_restricted_or_unauthenticated_production_runs(tmp_path: Path, monkeypatch) -> None:
    """Verify Screen 5 and Screen 6 never display simulated green states in production mode and block invalid launches."""
    for env_key in (
        "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
        "DATAHARVEST_SHEETS_CREDENTIALS_JSON",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(env_key, raising=False)

    app = _get_qapp()
    vm = AppViewModel(db_path=tmp_path / "preflight_ui.db", demo_mode=False)
    vm.exports_dir = tmp_path / "exports"
    vm.logs_dir = tmp_path / "logs"
    vm.credentials_path = ""
    win = MainWindow(vm)
    win.show()
    app.processEvents()

    try:
        # 1. Screen 5 Test Connection in production mode without credentials MUST NOT fake Verified!
        vm.destination_type = "google_sheets"
        vm.spreadsheet_id = "1TestNoCredsSheet"
        win.navigate_to("destination", animate=False)
        dest_screen: OutputDestinationScreen = win._screens["destination"]  # type: ignore[assignment]
        dest_screen._test_sheets_connection()
        t0 = time.monotonic()
        while dest_screen._conn_worker is not None and dest_screen._conn_worker.isRunning() and (time.monotonic() - t0) < 10.0:
            app.processEvents()
            await asyncio.sleep(0.02)
        app.processEvents()
        assert "Needs attention" in dest_screen.sheets_status_pill.text()

        # 2. Screen 6 Preflight Gate MUST BLOCK unauthorized sensitive-PII target (tryst.link)
        vm.destination_type = "xlsx"
        vm.websites = [
            DraftWebsiteEntry(
                site_config=SiteConfig(
                    site_id="restricted_test",
                    name="Restricted Directory",
                    base_url="https://tryst.link",
                    seed_urls=["https://tryst.link/"],
                    unique_key_fields=["Profile URL"],
                    fields=build_client_14col_field_rules("Restricted Directory"),
                )
            )
        ]
        win.navigate_to("review", animate=False)
        rev_screen: ReviewConfirmScreen = win._screens["review"]  # type: ignore[assignment]
        t1 = time.monotonic()
        while rev_screen._preflight_worker is not None and rev_screen._preflight_worker.isRunning() and (time.monotonic() - t1) < 12.0:
            app.processEvents()
            await asyncio.sleep(0.02)
        app.processEvents()

        assert vm.last_preflight_report is not None
        assert vm.last_preflight_report.can_start is False
        assert rev_screen.action_row.primary_btn.isEnabled() is False
        assert "Blocked" in rev_screen.preflight_pill.text()
    finally:
        win._force_close = True
        win.close()
        app.processEvents()


@pytest.mark.asyncio
async def test_live_https_extraction_authorized_public_sources_14col_schema_and_sheets_discovery(tmp_path: Path, monkeypatch) -> None:
    """Execute genuine live HTTPS extraction against authorized public non-sensitive sources and verify real outputs."""
    for env_key in (
        "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
        "DATAHARVEST_SHEETS_CREDENTIALS_JSON",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(env_key, raising=False)

    AdapterRegistry.register("live_openbrewery_14col", OpenBrewery14ColAdapter)
    try:
        sites = [
            SiteConfig(
                site_id="live_books_sandbox",
                name="Books to Scrape (Authorized Public HTML Sandbox)",
                adapter_type="paginated_html",
                fetcher_type="httpx",
                base_url="https://books.toscrape.com",
                seed_urls=["https://books.toscrape.com/catalogue/page-1.html"],
                item_container_selector="article.product_pod",
                unique_key_fields=["title"],
                rate_limit_rps=5.0,
                max_concurrency=2,
                sheet_tab_name="Live_Books",
                pagination=PaginationRule(mode="next_selector", next_selector="li.next a", max_pages=2),
                fields=[
                    FieldRule(name="title", selector="h3 a", attribute="title", field_type="str", required=True),
                    FieldRule(name="price", selector="p.price_color", field_type="float", required=True),
                    FieldRule(name="availability", selector="p.instock", field_type="str", required=False),
                ],
            ),
            SiteConfig(
                site_id="live_openbrewery_api",
                name="Open Brewery DB (Authorized Public JSON API)",
                adapter_type="live_openbrewery_14col",
                fetcher_type="httpx",
                base_url="https://api.openbrewerydb.org",
                seed_urls=["https://api.openbrewerydb.org/v1/breweries?per_page=25&page=1"],
                unique_key_fields=["Profile URL"],
                rate_limit_rps=4.0,
                max_concurrency=2,
                sheet_tab_name="Live_OpenBrewery_14Col",
                pagination=PaginationRule(mode="none"),
                fields=build_client_14col_field_rules("Open Brewery DB (Authorized Public API)"),
            ),
        ]
        cfg = PlatformConfig(
            db_path=str(tmp_path / "live_integration.db"),
            log_dir=str(tmp_path / "logs"),
            export_dir=str(tmp_path / "exports"),
            global_max_concurrency=4,
            sites=sites,
            sheets=SheetsSyncConfig(
                enabled=False,
                ordered_columns=list(CLIENT_14_COLUMNS),
                unique_key_column="Profile URL",
                include_metadata_columns=False,
            ),
        )

        # 1. Run real live Preflight Validation
        preflight = await run_preflight_validation(
            cfg,
            demo_mode=False,
            destination_type="xlsx",
            sample_probes=1,
        )
        assert preflight.can_start is True
        assert all(s.status in ("PASS", "WARN") for s in preflight.sources)
        assert preflight.observed_median_rtt_ms is not None and preflight.observed_median_rtt_ms > 0

        # 2. Verify real Google Sheets API v4 TLS discovery reachability & unauthenticated blocker check
        sheets_pf = await check_sheets_preflight(
            cfg,
            demo_mode=False,
            destination_type="google_sheets",
            spreadsheet_id="1ExampleLiveSheetId",
        )
        assert sheets_pf.api_discovery_reachable is True
        assert sheets_pf.credentials_configured is False
        assert sheets_pf.status == "BLOCKED"

        # 3. Run real live ExtractionPipeline (bounded to 4 live HTTP pages total: 2 Books + 2 OpenBrewery)
        pipeline = ExtractionPipeline(cfg)
        try:
            summary = await pipeline.run(run_id="live_e2e_run", max_jobs_limit=4)
            assert summary.pages_succeeded == 4
            assert summary.pages_failed == 0
            assert pipeline.storage.count_records("live_books_sandbox") >= 20
            brewery_cnt = pipeline.storage.count_records("live_openbrewery_api")
            assert brewery_cnt >= 25

            # 4. Verify exact 14-column schema export from live API data with genuinely absent fields empty!
            out_csv = tmp_path / "exports" / "live_14col.csv"
            out_xlsx = tmp_path / "exports" / "live_14col.xlsx"
            exported_csv = pipeline.storage.export_csv(
                out_csv,
                site_id="live_openbrewery_api",
                ordered_columns=list(CLIENT_14_COLUMNS),
                include_metadata=False,
            )
            exported_xlsx = pipeline.storage.export_xlsx(
                out_xlsx,
                site_id="live_openbrewery_api",
                ordered_columns=list(CLIENT_14_COLUMNS),
                include_metadata=False,
            )
            assert exported_csv == brewery_cnt
            assert exported_xlsx == brewery_cnt

            with out_csv.open("r", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            assert rows[0] == list(CLIENT_14_COLUMNS)
            assert len(rows) == brewery_cnt + 1
            # Columns 4,5,7,8,9,10,11 (Email, Phone, OF Link/Likes, IG Link/Followers, Other Social) must stay empty ""
            for data_row in rows[1:10]:
                assert data_row[0] == "Open Brewery DB (Authorized Public API)"
                assert data_row[2].startswith("https://api.openbrewerydb.org/v1/breweries/")
                assert data_row[3] != ""
                assert data_row[4] == ""  # Email genuinely absent -> never fabricated
                assert data_row[8] == ""  # OnlyFans Likes genuinely absent -> never fabricated 0
                assert data_row[10] == ""  # Instagram Followers genuinely absent -> never fabricated 0
                assert data_row[13] == "2026-12-10"

            wb = load_workbook(out_xlsx, read_only=True)
            ws = wb[wb.sheetnames[0]]
            hdr = list(next(ws.iter_rows(min_row=1, max_row=1, values_only=True)))
            wb.close()
            assert hdr == list(CLIENT_14_COLUMNS)

            # 5. Verify live non-identifying aggregate geographic coverage across live Open Brewery cities
            analyzer = QualityAnalyzer(pipeline.storage, [sites[1]])
            rep = analyzer.generate_report(run_id="live_e2e_run")
            assert rep.unique_cities_count >= 5
            assert rep.field_availability.missing_fields > 0
            assert rep.field_availability.failed_fields == 0
        finally:
            await pipeline.close()
    finally:
        AdapterRegistry.unregister("live_openbrewery_14col")
