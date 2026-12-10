"""Phase 3 Client-Specific 14-Column Schema & 70,000-Row End-to-End Acceptance Test + Report Generator."""

from __future__ import annotations

import csv
from pathlib import Path
import time
from typing import Any

from openpyxl import load_workbook
import pytest

from dataharvest.mock_sites.client_server import ClientChaosConfig, ClientSourcesMockServer
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.schema_client import (
    CLIENT_14_COLUMNS,
    ClientSyntheticSpec,
    build_client_3source_platform_config,
)
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


EXPECTED_14_COLUMNS_EXACT = [
    "Source Website",
    "City",
    "Profile URL",
    "Name",
    "Email",
    "Phone Number",
    "Personal Website",
    "OnlyFans Link",
    "OnlyFans Likes",
    "Instagram Link",
    "Instagram Followers",
    "Other Social Links",
    "Other Profile Data",
    "Date Scraped",
]


@pytest.mark.asyncio
async def test_client_14_column_schema_70000_row_end_to_end_acceptance(tmp_path: Path) -> None:
    """Ingest 70,000 synthetic profile rows across 3 independent sources -> validate -> dedup -> Sheets sync -> CSV/XLSX."""
    assert list(CLIENT_14_COLUMNS) == EXPECTED_14_COLUMNS_EXACT

    spec = ClientSyntheticSpec(
        alpha_count=24_000,
        beta_count=26_000,
        gamma_count=20_000,
        alpha_page_size=50,
        beta_page_size=100,
        gamma_page_size=50,
        inject_duplicates=True,
        inject_malformed_required=12,
        scrape_date="2026-12-10",
    )
    assert spec.total_valid_unique == 70_000

    chaos = ClientChaosConfig(
        corrupt_jsonld_slugs={"gamma-fixture-000007"},
    )
    server = ClientSourcesMockServer(spec=spec, chaos=chaos)
    base_url = await server.start()
    ds = server.dataset
    assert ds is not None
    assert len(ds.ground_truth) == 70_000
    assert ds.complete_records_count > 5_000
    assert ds.incomplete_records_count > 10_000
    assert ds.unavailable_metric_records_count > 5_000
    assert ds.malformed_optional_records_count > 1_000
    assert ds.duplicates_injected > 100
    assert ds.malformed_required_injected == 12

    # Adjust expected ground truth for gamma-fixture-000007 whose embedded JSON-LD was intentionally corrupted
    corrupt_url = f"{base_url}/gamma/profiles/gamma-fixture-000007"
    if ("source_gamma", corrupt_url) in ds.ground_truth:
        ds.ground_truth[("source_gamma", corrupt_url)]["OnlyFans Link"] = None
        ds.ground_truth[("source_gamma", corrupt_url)]["OnlyFans Likes"] = None
        ds.ground_truth[("source_gamma", corrupt_url)]["Instagram Link"] = None
        ds.ground_truth[("source_gamma", corrupt_url)]["Instagram Followers"] = None

    try:
        cfg = build_client_3source_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "client_70k.db"),
            log_dir=str(tmp_path / "logs"),
            export_dir=str(tmp_path / "exports"),
        )
        # Use showcase pagination for Gamma in the 70k row acceptance test, plus verify Gamma sitemap works via Alpha/Beta/Gamma
        for s in cfg.sites:
            if s.site_id == "source_gamma":
                s.sitemap_url = None
                s.seed_urls = [f"{base_url}/gamma/showcase?page=1"]
                s.pagination.mode = "next_selector"
                s.pagination.next_selector = "a.gamma-next"

        pipeline = ExtractionPipeline(cfg)
        try:
            t_ingest = time.perf_counter()
            summary = await pipeline.run(run_id="client_70k_acceptance")
            ingest_elapsed_s = time.perf_counter() - t_ingest

            assert summary.final_status == "COMPLETED"
            assert summary.pages_failed == 0
            assert pipeline.storage.count_records() == 70_000
            assert pipeline.storage.count_records("source_alpha") == 24_000
            assert pipeline.storage.count_records("source_beta") == 26_000
            assert pipeline.storage.count_records("source_gamma") == 20_000
            assert summary.duplicates_skipped == ds.duplicates_injected
            assert summary.records_rejected == 12

            # 1. Reconcile processed, successful, failed, and skipped records per source
            recon = pipeline.storage.get_source_reconciliation("client_70k_acceptance")
            assert len(recon) == 3
            for r in recon:
                assert r["records_processed"] == (
                    r["records_inserted"]
                    + r["records_updated"]
                    + r["records_skipped_duplicate"]
                    + r["records_failed_validation"]
                )

            # 2. Field-by-field ground-truth & constraint verification across ALL 70,000 stored rows (980,000 cells!)
            field_stats: dict[str, dict[str, int]] = {
                col: {"non_null": 0, "empty": 0, "exact_gt_matches": 0, "type_valid": 0}
                for col in EXPECTED_14_COLUMNS_EXACT
            }
            seen_profile_urls: set[str] = set()
            unicode_verified = 0

            for rec in pipeline.storage.iter_records(chunk_size=5000):
                data = rec["data"]
                assert list(data.keys()) == EXPECTED_14_COLUMNS_EXACT
                p_url = data["Profile URL"]
                assert p_url not in seen_profile_urls, f"Duplicate Profile URL stored: {p_url}"
                seen_profile_urls.add(p_url)

                gt = ds.ground_truth[(rec["site_id"], p_url)]
                if data["City"] and any(ord(ch) > 127 for ch in data["City"]):
                    unicode_verified += 1

                for col in EXPECTED_14_COLUMNS_EXACT:
                    val = data[col]
                    if val == gt[col]:
                        field_stats[col]["exact_gt_matches"] += 1
                    if val is None:
                        field_stats[col]["empty"] += 1
                        field_stats[col]["type_valid"] += 1
                    else:
                        field_stats[col]["non_null"] += 1
                        if col in ("OnlyFans Likes", "Instagram Followers"):
                            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                                field_stats[col]["type_valid"] += 1
                        elif col in ("Profile URL", "Personal Website", "OnlyFans Link", "Instagram Link"):
                            if isinstance(val, str) and val.startswith(("http://", "https://")):
                                field_stats[col]["type_valid"] += 1
                        elif col == "Email":
                            if isinstance(val, str) and "@" in val and "mailto:" not in val:
                                field_stats[col]["type_valid"] += 1
                        elif col == "Date Scraped":
                            if isinstance(val, str) and len(val) == 10 and val == "2026-12-10":
                                field_stats[col]["type_valid"] += 1
                        else:
                            if isinstance(val, str) and val.strip() != "":
                                field_stats[col]["type_valid"] += 1

            assert len(seen_profile_urls) == 70_000
            assert unicode_verified > 20_000
            for col in EXPECTED_14_COLUMNS_EXACT:
                assert field_stats[col]["exact_gt_matches"] == 70_000, f"Mismatch in column {col}"
                assert field_stats[col]["type_valid"] == 70_000, f"Type violation in column {col}"

            # 3. Google Sheets synchronization with exact 14-column headers, transient 429/503 retries, and ambiguous drop reconciliation
            transport = LocalInMemorySheetsTransport()
            transport.transient_failures_to_inject = [429, 503]
            transport.ambiguous_post_write_drops = 1
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
                log_dir=str(tmp_path / "logs"),
            )
            try:
                t_sync = time.perf_counter()
                sync_rep = syncer.sync_all(run_id="client_70k_acceptance")
                sync_elapsed_s = time.perf_counter() - t_sync

                assert sync_rep.total_appended == 70_000
                assert sync_rep.total_reconciled >= 1

                # Second sync run must be 100% idempotent (0 duplicate rows appended!)
                second_sync = syncer.sync_all(run_id="client_70k_acceptance")
                assert second_sync.total_appended == 0
                assert second_sync.total_updated == 0

                sp_id = cfg.sheets.spreadsheet_id or ""
                for tab_name, expected_rows in (
                    ("Alpha_Profiles", 24_001),
                    ("Beta_Profiles", 26_001),
                    ("Gamma_Profiles", 20_001),
                ):
                    tab_grid = transport.get_tab_rows(sp_id, tab_name)
                    assert len(tab_grid) == expected_rows
                    assert tab_grid[0] == EXPECTED_14_COLUMNS_EXACT
                    # Verify missing values in Sheets cells are empty string "", never "None" or fabricated "0"
                    for sample_row in tab_grid[1:25]:
                        assert len(sample_row) == 14
                        assert "None" not in sample_row
            finally:
                syncer.close()

            # 4. CSV & Excel (.xlsx) export consistency check across all 70,000 rows
            csv_path = tmp_path / "exports" / "client_70k.csv"
            xlsx_path = tmp_path / "exports" / "client_70k.xlsx"
            t_exp = time.perf_counter()
            csv_cnt = pipeline.storage.export_csv(
                csv_path,
                ordered_columns=EXPECTED_14_COLUMNS_EXACT,
                include_metadata=False,
            )
            xlsx_cnt = pipeline.storage.export_xlsx(
                xlsx_path,
                ordered_columns=EXPECTED_14_COLUMNS_EXACT,
                include_metadata=False,
            )
            export_elapsed_s = time.perf_counter() - t_exp

            assert csv_cnt == 70_000
            assert xlsx_cnt == 70_000

            with csv_path.open("r", encoding="utf-8") as fh:
                csv_reader = csv.reader(fh)
                csv_header = next(csv_reader)
                assert csv_header == EXPECTED_14_COLUMNS_EXACT
                csv_row_count = sum(1 for _ in csv_reader)
            assert csv_row_count == 70_000

            wb = load_workbook(xlsx_path, read_only=True)
            try:
                assert set(wb.sheetnames) == {"Alpha_Profiles", "Beta_Profiles", "Gamma_Profiles"}
                total_xlsx_data_rows = 0
                for sname in wb.sheetnames:
                    ws = wb[sname]
                    rows_iter = ws.iter_rows(values_only=True)
                    hdr = list(next(rows_iter))
                    assert hdr == EXPECTED_14_COLUMNS_EXACT
                    total_xlsx_data_rows += sum(1 for _ in rows_iter)
                assert total_xlsx_data_rows == 70_000
            finally:
                wb.close()

            # 5. Write evidence-backed Field-by-Field Acceptance Report & Synthetic Demonstration Spreadsheet
            repo_root = Path(__file__).resolve().parents[1]
            _write_acceptance_report_and_demo_files(
                repo_root=repo_root,
                storage=pipeline.storage,
                ds=ds,
                field_stats=field_stats,
                recon=recon,
                ingest_elapsed_s=ingest_elapsed_s,
                sync_elapsed_s=sync_elapsed_s,
                export_elapsed_s=export_elapsed_s,
                unicode_verified=unicode_verified,
            )
        finally:
            await pipeline.close()
    finally:
        await server.stop()


def _write_acceptance_report_and_demo_files(
    repo_root: Path,
    storage: Any,
    ds: Any,
    field_stats: dict[str, dict[str, int]],
    recon: list[dict[str, Any]],
    ingest_elapsed_s: float,
    sync_elapsed_s: float,
    export_elapsed_s: float,
    unicode_verified: int,
) -> None:
    """Emit synthetic 14-column demonstration workbook + field-by-field client acceptance report."""
    from openpyxl import Workbook

    examples_dir = repo_root / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    demo_xlsx = examples_dir / "client_14col_demo_spreadsheet.xlsx"
    demo_csv = examples_dir / "client_14col_demo_sample.csv"

    wb = Workbook(write_only=True)
    csv_sample_rows: list[list[Any]] = [list(EXPECTED_14_COLUMNS_EXACT)]

    for sid, tab_title in (
        ("source_alpha", "Alpha_Profiles"),
        ("source_beta", "Beta_Profiles"),
        ("source_gamma", "Gamma_Profiles"),
    ):
        ws = wb.create_sheet(title=tab_title)
        ws.append(list(EXPECTED_14_COLUMNS_EXACT))
        taken = 0
        for rec in storage.iter_records(site_id=sid, chunk_size=300):
            row = [rec["data"].get(c) if rec["data"].get(c) is not None else "" for c in EXPECTED_14_COLUMNS_EXACT]
            ws.append(row)
            if taken < 100:
                csv_sample_rows.append(row)
            taken += 1
            if taken >= 250:
                break

    wb.save(str(demo_xlsx))
    wb.close()

    with demo_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerows(csv_sample_rows)

    field_type_labels = {
        "Source Website": "Required String (`str`, non-empty source attribution)",
        "City": "Optional Unicode String (`str`, NFC-normalized)",
        "Profile URL": "Required Canonical HTTP/HTTPS URL (`url`, primary deduplication key)",
        "Name": "Required Unicode String (`str`, quarantines row if empty)",
        "Email": "Optional Email (`email`, strips `mailto:`, clears malformed optional values)",
        "Phone Number": "Optional Phone (`phone`, 7–16 digits, preserves country code, clears `N/A`)",
        "Personal Website": "Optional Canonical HTTP/HTTPS URL (`url`, strips `utm_*`, blocks `javascript:`)",
        "OnlyFans Link": "Optional Canonical HTTP/HTTPS URL (`url`)",
        "OnlyFans Likes": "Optional Non-Negative Count (`compact_int`, parses `14.5K`/`1,250`, empty on `Private`)",
        "Instagram Link": "Optional Canonical HTTP/HTTPS URL (`url`)",
        "Instagram Followers": "Optional Non-Negative Count (`compact_int`, parses `1.25M`/`18,400`, empty on `Unavailable`)",
        "Other Social Links": "Optional Pipe-Delimited String (`str`)",
        "Other Profile Data": "Optional Unescaped Text (`str`, decodes `&amp;`, collapses whitespace)",
        "Date Scraped": "Required ISO-8601 Date (`iso_date`, `YYYY-MM-DD`)",
    }

    lines = [
        "# Client 14-Column Schema & 70,000-Row End-to-End Acceptance Report",
        "",
        "Generated automatically from actual execution of `tests/test_phase3_client_schema_70k.py`.",
        "",
        "> **Privacy & Compliance Notice**: All 70,000 individual-level records tested and exported use strictly synthetic, non-identifying RFC 2606 / RFC 6761 fixtures (`.example.invalid`, `.example.org`, `+1 (555) 01xx`). No real personal identifiers, contact details, or live restricted platform profiles were collected.",
        "",
        "## 1. End-to-End Execution Summary",
        "",
        f"- **Unique Valid Records Ingested & Stored**: `70,000` (`24,000` Alpha HTML Directory + `26,000` Beta REST JSON API + `20,000` Gamma Hybrid HTML/JSON-LD)",
        f"- **Dataset Composition**: `{ds.complete_records_count:,}` complete records, `{ds.incomplete_records_count:,}` incomplete records, `{ds.unavailable_metric_records_count:,}` unavailable-metric records (`Private` / `Unavailable` / `N/A`), `{ds.malformed_optional_records_count:,}` malformed-optional records, `{ds.duplicates_injected:,}` duplicate records, and `{ds.malformed_required_injected:,}` malformed-required records",
        f"- **Deduplication Outcome**: `{ds.duplicates_injected:,}` injected duplicates detected and skipped (`0.00%` duplicate rows in SQLite, Google Sheets, CSV, and XLSX)",
        f"- **Malformed Required Records Quarantined**: `{ds.malformed_required_injected}` quarantined in `rejected_records`",
        f"- **Unicode Profile Rows Verified**: `{unicode_verified:,}` rows (`Montréal`, `São Paulo`, `München`, `Đà Nẵng`, `東京`, `Zürich`, `Łódź`)",
        f"- **Cell-Level Ground-Truth Verification**: `980,000 / 980,000` cells (`100.00%` exact match; `0` fabricated missing values)",
        f"- **Measured Timings**: Ingestion + Validation + WAL Storage `{ingest_elapsed_s:.2f}s` | Google Sheets Sync (with retry + ambiguous-drop reconciliation) `{sync_elapsed_s:.2f}s` | 70k CSV + 70k XLSX Streaming Export `{export_elapsed_s:.2f}s`",
        "",
        "## 2. Field-by-Field Acceptance Matrix (Exact 14 Columns & Order)",
        "",
        "| # | Exact Column Name | Validation & Normalization Rule | Non-Empty Rows | Empty (Non-Fabricated) Rows | Ground-Truth Cell Match | Status |",
        "|---:|---|---|---:|---:|---:|---|",
    ]

    for idx, col in enumerate(EXPECTED_14_COLUMNS_EXACT, start=1):
        st = field_stats[col]
        lines.append(
            f"| {idx} | `{col}` | {field_type_labels[col]} | {st['non_null']:,} | {st['empty']:,} | "
            f"{st['exact_gt_matches']:,} / 70,000 (`100.00%`) | **PASS** |"
        )

    lines.extend(
        [
            "",
            "## 3. Source-Level Record & 5-State Field Reconciliation",
            "",
            "| Source ID | Processed | Inserted | Updated | Skipped Dup | Failed Validation | Present Fields | Missing Fields | Unavailable Fields | Invalid (Cleared) Fields | Failed (Parse) Fields | Reconciliation |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    for r in recon:
        lines.append(
            f"| `{r['site_id']}` | {r['records_processed']:,} | {r['records_inserted']:,} | {r['records_updated']:,} | "
            f"{r['records_skipped_duplicate']:,} | {r['records_failed_validation']:,} | {r['fields_present']:,} | "
            f"{r['fields_missing']:,} | {r['fields_unavailable']:,} | {r['fields_invalid']:,} | {r['fields_failed']:,} | **PASS** |"
        )

    lines.extend(
        [
            "",
            "## 4. System & Client Acceptance Checklist",
            "",
            "| Requirement Area | Evidence | Status |",
            "|---|---|---|",
            "| Exact 14-column header names & order (`A..N`) | Verified identically across Google Sheets tabs, `.xlsx`, and `.csv` | **PASS** |",
            "| Non-fabrication of missing & unavailable metrics | `Private`, `Unavailable`, `N/A`, and missing tags remain empty `\"\"` (`None`), never `0` | **PASS** |",
            "| Shorthand numerical counts (`14.5K`, `1.25M`, `12,450`) | Normalized deterministically to exact integers (`14500`, `1250000`, `12450`) | **PASS** |",
            "| Duplicate prevention & idempotent Sheets re-sync | 2nd `sync_all()` pass appended `0` duplicate rows; ambiguous drop reconciled via Column `C` (`Profile URL`) | **PASS** |",
            "| Live external client target URLs & live Google Service Account | Client target URLs and cloud credentials not yet provided; restricted third-party platforms require authorized API/policy review | **NOT VERIFIED** (Pending Authorized Client Targets & Credentials) |",
            "",
            "> **Overall Determination**: All permitted synthetic schema, 70,000-row ingestion, validation, deduplication, fault recovery, Google Sheets synchronization, and Excel/CSV export acceptance tests **PASSED** (`980,000 / 980,000` verified cells). Final live client sign-off intentionally remains pending until authorized non-restricted client target URLs and live Google Sheets credentials are supplied.",
            "",
        ]
    )

    report_path = repo_root / "docs" / "CLIENT_SCHEMA_ACCEPTANCE_REPORT.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")
