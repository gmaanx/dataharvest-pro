"""Phase 5 Data Intake, Schema Mapping, Quality Assurance, Sheets Batching & Verified Delivery Tests."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import Workbook, load_workbook
import pytest
from PySide6.QtWidgets import QApplication

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import SheetsSyncConfig, SiteConfig
from dataharvest.delivery import build_verified_delivery_package
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.screens_intake import ImportDataScreen
from dataharvest.desktop.screens_setup import OutputDestinationScreen
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.importer import UniversalDataImporter, inspect_import_file
from dataharvest.mapping import (
    SchemaMappingPreset,
    auto_map_columns,
    builtin_mapping_presets,
    delete_mapping_preset,
    load_mapping_presets,
    save_mapping_preset,
)
from dataharvest.quality import QualityAnalyzer
from dataharvest.schema_client import CLIENT_14_COLUMNS, build_client_14col_field_rules
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.storage import StorageEngine
from dataharvest.validation import process_and_validate_record


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_universal_multi_format_importer_and_edge_cases(tmp_path: Path) -> None:
    """Verify CSV (semicolon + BOM + cp1252 + jagged rows), multi-sheet XLSX, JSON, JSONL, and malformed/empty files."""
    # 1. Semicolon-delimited UTF-8-BOM CSV with an inconsistent short row
    csv_semi = tmp_path / "businesses_semi.csv"
    csv_semi.write_text(
        "\ufeffsource_site;city;listing_url;business_name;homepage;category;date\n"
        "Civic Registry;Austin;https://civic.example.org/1;Austin Roasters;https://roasters.example.org;Coffee;2026-12-10\n"
        "Civic Registry;Denver;https://civic.example.org/2;Denver Books\n",  # short row (jagged width)
        encoding="utf-8",
    )
    insp_csv = inspect_import_file(csv_semi)
    assert insp_csv.status == "READY"
    assert insp_csv.delimiter == ";"
    assert len(insp_csv.sample_rows) == 2
    assert any("inconsistent column counts" in w.lower() for w in insp_csv.warnings)

    # 2. Windows-1252 CSV with accented characters
    csv_cp = tmp_path / "businesses_cp1252.csv"
    csv_cp.write_bytes(
        "source_site,city,listing_url,business_name,date\n"
        "Café Directory,Montréal,https://cafe.example.org/1,Café Lumière,2026-12-10\n".encode("cp1252")
    )
    insp_cp = inspect_import_file(csv_cp)
    assert insp_cp.status == "READY"
    assert insp_cp.encoding in {"cp1252", "latin-1"}
    assert insp_cp.sample_rows[0]["city"] == "Montréal"

    # 3. Multi-sheet XLSX selecting second worksheet
    xlsx_file = tmp_path / "multi_sheet.xlsx"
    wb = Workbook()
    ws_cover = wb.active
    ws_cover.title = "Cover_Notes"
    ws_cover.append(["Note"])
    ws_cover.append(["Internal cover sheet"])
    ws_data = wb.create_sheet("Authorized_Data")
    ws_data.append(["source_site", "city", "listing_url", "business_name", "date"])
    ws_data.append(["XLSX Registry", "Seattle", "https://xlsx.example.org/1", "Emerald Cycles", "2026-12-10"])
    ws_data.append(["XLSX Registry", "Portland", "https://xlsx.example.org/2", "Cascade Tea", "2026-12-10"])
    wb.save(str(xlsx_file))
    wb.close()
    insp_xlsx = inspect_import_file(xlsx_file, worksheet_name="Authorized_Data")
    assert insp_xlsx.status == "READY"
    assert insp_xlsx.worksheet_names == ["Cover_Notes", "Authorized_Data"]
    assert insp_xlsx.selected_worksheet == "Authorized_Data"
    assert len(insp_xlsx.sample_rows) == 2

    # 4. Wrapped JSON object {"records": [...]}
    json_file = tmp_path / "wrapped.json"
    json_file.write_text(
        json.dumps(
            {
                "meta": {"version": 1},
                "records": [
                    {
                        "source_site": "JSON Feed",
                        "city": "Chicago",
                        "listing_url": "https://json.example.org/1",
                        "business_name": "Lakefront Bakery",
                        "date": "2026-12-10",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    insp_json = inspect_import_file(json_file)
    assert insp_json.status == "READY"
    assert len(insp_json.sample_rows) == 1

    # 5. JSONL with one corrupt line amidst valid lines
    jsonl_file = tmp_path / "mixed.jsonl"
    jsonl_file.write_text(
        '{"source_site":"JSONL Feed","city":"Boston","listing_url":"https://jsonl.example.org/1","business_name":"Harbor Books","date":"2026-12-10"}\n'
        '{CORRUPT_JSON_LINE\n'
        '{"source_site":"JSONL Feed","city":"Miami","listing_url":"https://jsonl.example.org/2","business_name":"Bayside Coffee","date":"2026-12-10"}\n',
        encoding="utf-8",
    )

    # 6. Edge-case broken/empty files
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    assert inspect_import_file(empty_csv).status == "EMPTY"

    bad_xlsx = tmp_path / "corrupt.xlsx"
    bad_xlsx.write_bytes(b"not a zip archive")
    assert inspect_import_file(bad_xlsx).status == "ERROR"

    bin_csv = tmp_path / "binary.csv"
    bin_csv.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    insp_bin = inspect_import_file(bin_csv)
    assert insp_bin.status == "ERROR"
    assert "INVALID_ENCODING" in (insp_bin.error_message or "")

    # Run full multi-file streaming import across all valid + edge files together
    db_path = tmp_path / "multi_format.db"
    storage = StorageEngine(db_path)
    try:
        importer = UniversalDataImporter(storage=storage, batch_size=50)
        preset = builtin_mapping_presets()[0]
        summary = importer.import_files(
            file_paths=[csv_semi, csv_cp, xlsx_file, json_file, jsonl_file, empty_csv, bad_xlsx, bin_csv],
            preset=preset,
            worksheet_overrides={str(xlsx_file): "Authorized_Data"},
        )
        assert summary.status == "COMPLETED_WITH_ERRORS"
        assert summary.records_inserted == 8  # 2 + 1 + 2 + 1 + 2 valid unique records
        assert summary.files_failed == 2  # corrupt.xlsx + binary.csv
        assert summary.processing_errors == 3  # 2 failed files + 1 malformed JSONL line
        assert storage.count_records() == 8
    finally:
        storage.close()


def test_interrupted_import_checkpointed_resume_and_reconciliation(tmp_path: Path) -> None:
    """Verify pausing/interrupting mid-file resumes from exact row offset with zero duplicates."""
    csv_path = tmp_path / "batch_120.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source_site", "city", "listing_url", "business_name", "date"])
        for i in range(1, 113):
            w.writerow(["DirA", "Austin", f"https://dira.example.org/p/{i}", f"Shop #{i}", "2026-12-10"])
        # 5 exact duplicates of earlier rows
        for i in range(1, 6):
            w.writerow(["DirA", "Austin", f"https://dira.example.org/p/{i}", f"Shop #{i}", "2026-12-10"])
        # 3 invalid rows missing required Name
        for i in range(200, 203):
            w.writerow(["DirA", "Austin", f"https://dira.example.org/p/{i}", "", "2026-12-10"])

    storage = StorageEngine(tmp_path / "resume.db")
    try:
        importer = UniversalDataImporter(storage=storage, batch_size=20)
        preset = builtin_mapping_presets()[0]
        run_id = "run_resume_test"

        part1 = importer.import_files([csv_path], preset=preset, run_id=run_id, resume=True, max_rows_limit=45)
        assert part1.status == "PAUSED"
        assert part1.records_inserted == 45
        assert storage.count_records() == 45

        part2 = importer.import_files([csv_path], preset=preset, run_id=run_id, resume=True)
        assert part2.status == "COMPLETED"
        assert part2.rows_skipped_resumed == 45
        assert part2.records_inserted == 67  # 112 - 45
        assert part2.duplicates_skipped == 5
        assert part2.records_rejected == 3
        assert storage.count_records() == 112

        # Verify extended QualityReport reconciliation
        analyzer = QualityAnalyzer(storage, storage.load_site_configs())
        q_rep = analyzer.generate_report(run_id=run_id, exported_records_count=112)
        assert q_rep.total_valid_records == 112
        assert q_rep.rejected_records_count == 3
        assert q_rep.duplicates_skipped == 5
        assert q_rep.reconciliation_summary["total_input_records"] == 120
        assert q_rep.reconciliation_summary["reconciled_ok"] is True
        assert q_rep.per_column_completeness["Name"] == 1.0
        assert q_rep.per_column_completeness["Email"] == 0.0
    finally:
        storage.close()


def test_schema_mapping_presets_normalization_and_pii_safeguard(tmp_path: Path) -> None:
    """Verify auto-mapping, reusable JSON presets, non-fabrication, and strict real-PII blocking."""
    headers = ["origin", "town", "detail_url", "company_name", "contact_email", "tel", "homepage", "ig_url", "date"]
    auto_non_pii = auto_map_columns(headers, CLIENT_14_COLUMNS, block_restricted_pii_columns=True)
    assert auto_non_pii["Source Website"] == "origin"
    assert auto_non_pii["City"] == "town"
    assert auto_non_pii["Profile URL"] == "detail_url"
    assert auto_non_pii["Name"] == "company_name"
    assert auto_non_pii["Personal Website"] == "homepage"
    assert auto_non_pii["Email"] is None
    assert auto_non_pii["Phone Number"] is None
    assert auto_non_pii["Instagram Link"] is None

    # Save, reload, and delete custom mapping preset
    presets_dir = tmp_path / "presets"
    custom = SchemaMappingPreset(
        preset_id="user_partner_feed",
        name="Partner Feed 14-Col",
        description="Custom reusable mapping",
        column_map={**auto_non_pii, "Email": "contact_email", "Phone Number": "tel"},
        block_restricted_pii_columns=True,
        allow_synthetic_rfc2606_pii=False,
    )
    saved_path = save_mapping_preset(custom, presets_dir=presets_dir)
    assert saved_path.exists()
    reloaded = load_mapping_presets(presets_dir=presets_dir)
    assert any(p.preset_id == "user_partner_feed" for p in reloaded)

    # Even if a user manually maps contact_email / tel, real PII values are STILL withheld!
    csv_pii = tmp_path / "pii_guard_test.csv"
    csv_pii.write_text(
        "origin,town,detail_url,company_name,contact_email,tel,date\n"
        "DirX,,https://dirx.example.org/1,  Acme   Labs  ,alice@realperson.com,+1 (212) 555-9876,2026-12-10\n",
        encoding="utf-8",
    )
    storage = StorageEngine(tmp_path / "pii_test.db")
    try:
        importer = UniversalDataImporter(storage=storage)
        summary = importer.import_files([csv_pii], preset=custom)
        assert summary.records_inserted == 1
        assert summary.restricted_pii_cells_blocked == 2
        stored = list(storage.iter_records())[0]["data"]
        assert stored["Name"] == "Acme Labs"  # whitespace normalized
        assert stored["City"] is None  # missing city NEVER fabricated
        assert stored["Email"] is None  # real PII blocked
        assert stored["Phone Number"] is None  # real PII blocked
    finally:
        storage.close()

    assert delete_mapping_preset("user_partner_feed", presets_dir=presets_dir) is True
    assert delete_mapping_preset("builtin_client_14col_non_pii", presets_dir=presets_dir) is False


def test_sheets_worksheet_selection_and_payload_aware_batching(tmp_path: Path) -> None:
    """Verify target_worksheet_name selection/creation and byte-size batch splitting under max_batch_payload_bytes."""
    db_path = tmp_path / "sheets_batch.db"
    storage = StorageEngine(db_path)
    try:
        site = SiteConfig(
            site_id="s_wide",
            name="Authorized Open Directory",
            base_url="https://open.example.org",
            unique_key_fields=["Profile URL"],
            fields=build_client_14col_field_rules("Authorized Open Directory"),
        )
        storage.save_site_configs([site])

        wide_bio = "Authorized public catalog description. " * 45  # ~1,755 bytes per row
        recs = []
        for i in range(1, 31):
            recs.append(
                process_and_validate_record(
                    RawExtractedRecord(
                        site_id="s_wide",
                        source_url=f"https://open.example.org/p/{i}",
                        fields={
                            "Source Website": "Authorized Open Directory",
                            "City": "Austin",
                            "Profile URL": f"https://open.example.org/p/{i}",
                            "Name": f"Business #{i}",
                            "Other Profile Data": wide_bio,
                            "Date Scraped": "2026-12-10",
                        },
                    ),
                    site,
                )
            )
        storage.write_processed_batch(recs, run_id="r_wide")

        transport = LocalInMemorySheetsTransport()
        sheets_cfg = SheetsSyncConfig(
            enabled=True,
            spreadsheet_id="test-sheet-payload",
            target_worksheet_name="Client_Delivery_Tab",
            batch_size=500,  # large row batch, but payload byte cap forces multiple API calls!
            max_batch_payload_bytes=20_000,
            ordered_columns=list(CLIENT_14_COLUMNS),
            unique_key_column="Profile URL",
            include_metadata_columns=False,
        )
        syncer = GoogleSheetsSynchronizer(
            storage=storage,
            sheets_config=sheets_cfg,
            sites=[site],
            transport=transport,
            log_dir=str(tmp_path / "logs"),
        )
        try:
            rep = syncer.sync_all(run_id="r_wide")
            assert rep.total_appended == 30
            assert rep.total_updated == 0
            assert "Client_Delivery_Tab" in transport.spreadsheets["test-sheet-payload"]
            tab_rows = transport.spreadsheets["test-sheet-payload"]["Client_Delivery_Tab"]
            assert tab_rows[0] == list(CLIENT_14_COLUMNS)
            assert len(tab_rows) == 31  # header + 30 rows
            # 30 rows * ~1.8KB = ~54KB -> MUST split into >= 3 batch_update_values calls under 20KB cap!
            assert transport.api_calls >= 5

            # Re-run sync -> idempotent (0 duplicates appended)
            rep2 = syncer.sync_all(run_id="r_wide")
            assert rep2.total_appended == 0
            assert len(transport.spreadsheets["test-sheet-payload"]["Client_Delivery_Tab"]) == 31
        finally:
            syncer.close()
    finally:
        storage.close()


def test_verified_delivery_package_and_production_purity_guard(tmp_path: Path) -> None:
    """Verify 7-artifact delivery package, independent row/column verification, formula safety, and synthetic leak detection."""
    csv_src = tmp_path / "authorized_export.csv"
    csv_src.write_text(
        "source_site,city,listing_url,business_name,homepage,category,date\n"
        'Open Directory,Austin,https://open.example.org/1,"=HYPERLINK(""http://evil"",""FormulaName"")",https://biz1.example.org,Cafe,2026-12-10\n'
        "Open Directory,Denver,https://open.example.org/2,Denver Gear,,Retail,2026-12-10\n",
        encoding="utf-8",
    )
    storage = StorageEngine(tmp_path / "delivery.db")
    try:
        importer = UniversalDataImporter(storage=storage)
        imp_sum = importer.import_files([csv_src], preset=builtin_mapping_presets()[0], run_id="r_deliv")

        pkg = build_verified_delivery_package(
            storage=storage,
            output_root=tmp_path / "packages",
            project_id="authorized_client_run",
            project_name="Authorized Open Directory",
            run_id="r_deliv",
            ordered_columns=list(CLIENT_14_COLUMNS),
            include_metadata=False,
            import_summary=imp_sum,
            sheets_requested=True,
            sheets_auth_error="Google Service Account credentials not configured",
            is_synthetic_test_project=False,
        )
        assert pkg.verified is True
        assert pkg.reconciled_with_sqlite is True
        assert pkg.production_purity_ok is True
        assert pkg.xlsx_verified_rows == 2
        assert pkg.csv_verified_rows == 2
        assert pkg.expected_columns == list(CLIENT_14_COLUMNS)
        assert pkg.sheets_sync_status == "BLOCKED_MISSING_CREDENTIALS"

        for fp in (
            pkg.xlsx_path,
            pkg.csv_path,
            pkg.quality_report_path,
            pkg.coverage_summary_path,
            pkg.processing_summary_path,
            pkg.known_limitations_path,
            pkg.manifest_path,
        ):
            assert fp.exists() and fp.stat().st_size > 0

        manifest = json.loads(pkg.manifest_path.read_text(encoding="utf-8"))
        assert manifest["verified"] is True
        assert manifest["spreadsheet_schema"]["column_count"] == 14
        assert manifest["google_sheets_sync"]["status"] == "BLOCKED_MISSING_CREDENTIALS"
        assert len(manifest["artifacts"]) == 6

        # Formula injection must be neutralized in both XLSX and CSV (order-independent across SHA-256 record_uid keys)
        wb = load_workbook(str(pkg.xlsx_path), read_only=True, data_only=True)
        rows_xlsx = list(wb[wb.sheetnames[0]].iter_rows(values_only=True))
        wb.close()
        assert rows_xlsx[0] == tuple(CLIENT_14_COLUMNS)
        names_xlsx = [str(r[3]) for r in rows_xlsx[1:]]
        assert any(n.startswith("'=HYPERLINK") for n in names_xlsx)
        assert "Denver Gear" in names_xlsx

        # Disclaimer separating format validation from factual accuracy must be present
        q_md = pkg.quality_report_path.read_text(encoding="utf-8")
        assert "factual accuracy" in q_md.lower()
        assert "Per-Column Completeness" in q_md

        # Now inject a mock_site config to verify production purity guard flags accidental synthetic contamination!
        mock_sc = SiteConfig(
            site_id="mock_site_1",
            name="Mock Contamination",
            base_url="http://site1.mock.local",
            fields=build_client_14col_field_rules("Mock Contamination"),
        )
        storage.save_site_configs([mock_sc])
        pkg_tainted = build_verified_delivery_package(
            storage=storage,
            output_root=tmp_path / "packages_tainted",
            project_id="prod_tainted_check",
            ordered_columns=list(CLIENT_14_COLUMNS),
            include_metadata=False,
            is_synthetic_test_project=False,
        )
        assert pkg_tainted.production_purity_ok is False
        assert pkg_tainted.verified is False
    finally:
        storage.close()


def test_desktop_e2e_import_mapping_quality_worksheet_and_verified_delivery(tmp_path: Path) -> None:
    """Exercise full Phase 5 PySide6 workflow: Welcome -> Import -> Preview/Map -> Validate -> Review -> Destination -> Deliver."""
    app = _get_qapp()
    csv_in = tmp_path / "desktop_intake.csv"
    csv_in.write_text(
        "source_site,city,listing_url,business_name,homepage,category,date\n"
        "Civic Open Data,Austin,https://civic.example.org/a1,Austin Solar Co,https://solar.example.org,Energy,2026-12-10\n"
        "Civic Open Data,Seattle,https://civic.example.org/a2,Rainier Roasters,,Coffee,2026-12-10\n",
        encoding="utf-8",
    )
    jsonl_in = tmp_path / "desktop_intake.jsonl"
    jsonl_in.write_text(
        '{"source_site":"Civic Open Data","city":"Denver","listing_url":"https://civic.example.org/a3","business_name":"Peak Books","date":"2026-12-10"}\n'
        '{BROKEN_ROW\n',
        encoding="utf-8",
    )

    vm = AppViewModel(db_path=tmp_path / "desktop_p5.db", demo_mode=False)
    vm.exports_dir = tmp_path / "exports"
    vm.logs_dir = tmp_path / "logs"
    vm.reduced_motion = True
    window = MainWindow(vm)
    try:
        # 1. Navigate to ImportDataScreen & load multi-format files
        window.navigate_to("import_data", animate=False)
        import_screen: ImportDataScreen = window._screens["import_data"]  # type: ignore[assignment]
        import_screen.add_files([csv_in, jsonl_in])
        app.processEvents()
        assert import_screen.preview_table.rowCount() == 2
        assert import_screen.action_row.primary_btn.isEnabled() is True

        # 2. Run streaming background import worker & wait without blocking Qt events
        import_screen.start_import()
        deadline = time.monotonic() + 15.0
        while import_screen.is_import_running() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        for _ in range(10):
            app.processEvents()

        assert window._current_screen_key == "results"
        assert vm.last_import_summary is not None
        assert vm.last_import_summary.records_inserted == 3
        assert vm.last_import_summary.processing_errors == 1

        # 3. Visit OutputDestinationScreen, verify worksheet control exists & select Excel (.xlsx)
        window.navigate_to("destination", animate=False)
        dest_screen: OutputDestinationScreen = window._screens["destination"]  # type: ignore[assignment]
        dest_screen.worksheet_combo.setCurrentText("Verified_Client_Tab")
        dest_screen.rb_xlsx.setChecked(True)
        dest_screen._save_and_continue()
        assert vm.target_worksheet_name == "Verified_Client_Tab"
        assert window._current_screen_key == "results"

        # 4. Deliver & verify package -> transitions to CompletionScreen
        window.deliver_and_finish()
        deadline2 = time.monotonic() + 15.0
        while (
            window._aux_worker is not None
            and window._aux_worker.isRunning()
            and time.monotonic() < deadline2
        ):
            app.processEvents()
            time.sleep(0.02)
        for _ in range(10):
            app.processEvents()

        assert window._current_screen_key == "completion"
        assert vm.last_delivery_package is not None
        assert vm.last_delivery_package.verified is True
        assert vm.last_delivery_package.xlsx_verified_rows == 3
        assert vm.last_delivery_package.csv_verified_rows == 3
        assert vm.last_delivery_package.production_purity_ok is True
        assert vm.last_delivery_package.manifest_path.exists()
    finally:
        window._force_close = True
        window.close()
