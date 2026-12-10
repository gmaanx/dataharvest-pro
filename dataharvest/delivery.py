"""Verified Production Delivery Package generator with independent post-write integrity checks."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from dataharvest.exporters import export_records_to_csv, export_records_to_xlsx, resolve_export_columns
from dataharvest.importer import ImportRunSummary
from dataharvest.quality import QualityAnalyzer, QualityReport
from dataharvest.sheets_sync import FullSyncReport
from dataharvest.storage import StorageEngine


@dataclass(slots=True)
class FileIntegrityCheck:
    relative_path: str
    size_bytes: int
    sha256: str
    row_count: int | None = None
    column_count: int | None = None
    headers: list[str] = field(default_factory=list)
    integrity_ok: bool = True
    notes: str = ""


@dataclass(slots=True)
class DeliveryPackageResult:
    package_dir: Path
    manifest_path: Path
    xlsx_path: Path
    csv_path: Path
    quality_report_path: Path
    coverage_summary_path: Path
    processing_summary_path: Path
    known_limitations_path: Path
    expected_records: int
    xlsx_verified_rows: int
    csv_verified_rows: int
    expected_columns: list[str]
    xlsx_columns_match: bool
    csv_columns_match: bool
    reconciled_with_sqlite: bool
    production_purity_ok: bool
    sheets_sync_status: str
    verified: bool
    verification_errors: list[str] = field(default_factory=list)
    file_checks: list[FileIntegrityCheck] = field(default_factory=list)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262_144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _verify_csv_file(csv_path: Path, expected_headers: list[str]) -> FileIntegrityCheck:
    size_bytes = csv_path.stat().st_size
    sha = _sha256_file(csv_path)
    headers: list[str] = []
    data_rows = 0
    bad_width_rows = 0
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        raw_hdr = next(reader, None)
        if raw_hdr is not None:
            headers = list(raw_hdr)
        expected_width = len(headers)
        for row in reader:
            data_rows += 1
            if len(row) != expected_width:
                bad_width_rows += 1

    headers_match = headers == expected_headers
    ok = headers_match and bad_width_rows == 0
    notes = "Exact headers and column width verified across all rows."
    if not headers_match:
        notes = f"Header mismatch: expected {expected_headers!r}, found {headers!r}."
    elif bad_width_rows > 0:
        notes = f"Detected {bad_width_rows} row(s) with unexpected column width."

    return FileIntegrityCheck(
        relative_path=csv_path.name,
        size_bytes=size_bytes,
        sha256=sha,
        row_count=data_rows,
        column_count=len(headers),
        headers=headers,
        integrity_ok=ok,
        notes=notes,
    )


def _verify_xlsx_file(xlsx_path: Path, expected_headers: list[str]) -> FileIntegrityCheck:
    """Independently verify ZIP integrity, exact header row via openpyxl, and exact XML data row count."""
    from openpyxl import load_workbook

    size_bytes = xlsx_path.stat().st_size
    sha = _sha256_file(xlsx_path)
    headers: list[str] = []
    data_rows = 0
    notes = "ZIP archive, exact headers, and streaming XML row count verified."
    ok = True

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            return FileIntegrityCheck(
                relative_path=xlsx_path.name,
                size_bytes=size_bytes,
                sha256=sha,
                integrity_ok=False,
                notes=f"Corrupt ZIP entry inside XLSX: {bad_member}",
            )
        sheet_xmls = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_xmls:
            return FileIntegrityCheck(
                relative_path=xlsx_path.name,
                size_bytes=size_bytes,
                sha256=sha,
                integrity_ok=False,
                notes="XLSX archive contains no worksheet XML files.",
            )
        for sheet_name in sheet_xmls:
            sheet_rows = 0
            with zf.open(sheet_name) as s_fh:
                for _ev, elem in ET.iterparse(s_fh, events=("end",)):
                    if elem.tag.endswith("}row") or elem.tag == "row":
                        sheet_rows += 1
                        elem.clear()
            if sheet_rows > 0:
                data_rows += max(0, sheet_rows - 1)  # exclude header row per worksheet

    wb = load_workbook(filename=str(xlsx_path), read_only=True, data_only=True)
    try:
        if wb.sheetnames:
            ws = wb[wb.sheetnames[0]]
            first_row = next(ws.iter_rows(values_only=True), None)
            if first_row:
                headers = [str(c) if c is not None else "" for c in first_row]
    finally:
        wb.close()

    if headers != expected_headers:
        ok = False
        notes = f"Header mismatch: expected {expected_headers!r}, found {headers!r}."

    return FileIntegrityCheck(
        relative_path=xlsx_path.name,
        size_bytes=size_bytes,
        sha256=sha,
        row_count=data_rows,
        column_count=len(headers),
        headers=headers,
        integrity_ok=ok,
        notes=notes,
    )


def build_verified_delivery_package(
    storage: StorageEngine,
    output_root: str | Path,
    *,
    project_id: str,
    project_name: str = "DataHarvest Pro Delivery",
    run_id: str | None = None,
    site_id: str | None = None,
    ordered_columns: list[str] | None = None,
    column_mapping: dict[str, str] | None = None,
    include_metadata: bool = False,
    import_summary: ImportRunSummary | None = None,
    sync_report: FullSyncReport | None = None,
    sheets_requested: bool = False,
    sheets_auth_error: str | None = None,
    is_synthetic_test_project: bool = False,
    explicit_package_dir: str | Path | None = None,
) -> DeliveryPackageResult:
    """Export, document, and independently verify a complete 7-artifact production delivery package."""
    ts_slug = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    safe_proj = re.sub(r"[^a-zA-Z0-9_-]", "_", project_id).strip("_")[:40] or "project"
    pkg_dir = Path(explicit_package_dir) if explicit_package_dir else (Path(output_root) / f"delivery_{safe_proj}_{ts_slug}")
    pkg_dir.mkdir(parents=True, exist_ok=True)

    # Resolve exact expected output columns and record count from SQLite
    columns_spec, _ = resolve_export_columns(
        storage,
        site_id=site_id,
        column_mapping=column_mapping,
        include_metadata=include_metadata,
        ordered_columns=ordered_columns,
    )
    expected_headers = [disp for _, disp in columns_spec]
    expected_records = storage.count_records(site_id=site_id)

    # Production purity check: production deliveries must never accidentally contain demo/mock site IDs
    loaded_sites = storage.load_site_configs()
    if site_id:
        loaded_sites = [s for s in loaded_sites if s.site_id == site_id]
    production_purity_ok = True
    if not is_synthetic_test_project:
        for sc in loaded_sites:
            if sc.site_id.startswith("mock_") or ".mock.local" in sc.base_url.lower():
                production_purity_ok = False
                break

    # 1. Final verified spreadsheet (.xlsx)
    xlsx_path = pkg_dir / "final_verified_spreadsheet.xlsx"
    xlsx_written = export_records_to_xlsx(
        storage,
        xlsx_path,
        site_id=site_id,
        column_mapping=column_mapping,
        ordered_columns=ordered_columns,
        include_metadata=include_metadata,
        combine_all_sites_tab="Verified_Records",
    )

    # 2. CSV backup (.csv)
    csv_path = pkg_dir / "backup_records.csv"
    csv_written = export_records_to_csv(
        storage,
        csv_path,
        site_id=site_id,
        column_mapping=column_mapping,
        ordered_columns=ordered_columns,
        include_metadata=include_metadata,
    )

    # Independent post-write verification of XLSX and CSV
    xlsx_check = _verify_xlsx_file(xlsx_path, expected_headers)
    csv_check = _verify_csv_file(csv_path, expected_headers)

    # Generate extended Quality Report with reconciliation & per-column completeness
    analyzer = QualityAnalyzer(storage, loaded_sites)
    proc_errors = import_summary.processing_errors if import_summary else 0
    proc_samples = list(import_summary.error_details) if import_summary else []
    q_report: QualityReport = analyzer.generate_report(
        run_id=run_id,
        processing_errors_count=proc_errors,
        processing_error_samples=proc_samples,
        exported_records_count=xlsx_check.row_count,
    )

    # Determine honest Google Sheets synchronization status
    if not sheets_requested:
        sheets_status = "LOCAL_DELIVERY_ONLY"
    elif is_synthetic_test_project and sync_report is not None:
        sheets_status = "DEMO_SIMULATED_SYNC"
    elif sync_report is not None and not sync_report.quota_exhausted:
        sheets_status = "SYNCHRONIZED_CLOUD"
    elif sheets_auth_error:
        sheets_status = "BLOCKED_MISSING_CREDENTIALS"
    else:
        sheets_status = "PENDING_RETRY"

    # 3. DATA_QUALITY_REPORT.md
    quality_path = pkg_dir / "DATA_QUALITY_REPORT.md"
    quality_path.write_text(q_report.to_markdown(), encoding="utf-8")

    # 4. COVERAGE_SUMMARY.md (Source distribution + Per-Column Completeness + Non-identifying Aggregate Geography)
    coverage_path = pkg_dir / "COVERAGE_SUMMARY.md"
    coverage_path.write_text(_render_coverage_summary_md(q_report, project_name=project_name), encoding="utf-8")

    # 5. PROCESSING_SUMMARY.md
    processing_path = pkg_dir / "PROCESSING_SUMMARY.md"
    processing_path.write_text(
        _render_processing_summary_md(
            project_id=project_id,
            project_name=project_name,
            q_report=q_report,
            import_summary=import_summary,
            sync_report=sync_report,
            sheets_status=sheets_status,
            sheets_auth_error=sheets_auth_error,
            xlsx_check=xlsx_check,
            csv_check=csv_check,
        ),
        encoding="utf-8",
    )

    # 6. KNOWN_LIMITATIONS.md
    limitations_path = pkg_dir / "KNOWN_LIMITATIONS.md"
    limitations_path.write_text(
        _render_known_limitations_md(
            is_synthetic_test_project=is_synthetic_test_project,
            sheets_status=sheets_status,
            sheets_auth_error=sheets_auth_error,
            q_report=q_report,
            import_summary=import_summary,
        ),
        encoding="utf-8",
    )

    # Collect SHA-256 checks for documentation files as well
    doc_checks: list[FileIntegrityCheck] = []
    for p in (quality_path, coverage_path, processing_path, limitations_path):
        doc_checks.append(
            FileIntegrityCheck(
                relative_path=p.name,
                size_bytes=p.stat().st_size,
                sha256=_sha256_file(p),
                integrity_ok=p.stat().st_size > 0,
                notes="Generated UTF-8 markdown report.",
            )
        )

    all_checks = [xlsx_check, csv_check, *doc_checks]
    verification_errors: list[str] = []
    if not xlsx_check.integrity_ok:
        verification_errors.append(f"XLSX check failed: {xlsx_check.notes}")
    if not csv_check.integrity_ok:
        verification_errors.append(f"CSV check failed: {csv_check.notes}")
    if xlsx_check.row_count != expected_records or xlsx_written != expected_records:
        verification_errors.append(
            f"XLSX row mismatch: SQLite has {expected_records}, verified XLSX has {xlsx_check.row_count}."
        )
    if csv_check.row_count != expected_records or csv_written != expected_records:
        verification_errors.append(
            f"CSV row mismatch: SQLite has {expected_records}, verified CSV has {csv_check.row_count}."
        )
    if not production_purity_ok:
        verification_errors.append(
            "Production purity check failed: synthetic mock site records detected in a non-test delivery."
        )

    reconciled_with_sqlite = (
        xlsx_check.row_count == expected_records
        and csv_check.row_count == expected_records
        and xlsx_written == expected_records
        and csv_written == expected_records
    )
    verified = len(verification_errors) == 0

    # 7. delivery_manifest.json
    manifest_path = pkg_dir / "delivery_manifest.json"
    manifest_payload: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "project_id": project_id,
        "project_name": project_name,
        "run_id": q_report.run_id,
        "is_synthetic_test_project": is_synthetic_test_project,
        "verified": verified,
        "verification_errors": verification_errors,
        "reconciliation": {
            "sqlite_valid_records": expected_records,
            "xlsx_verified_rows": xlsx_check.row_count,
            "csv_verified_rows": csv_check.row_count,
            "duplicates_skipped": q_report.duplicates_skipped,
            "rejected_records": q_report.rejected_records_count,
            "processing_errors": q_report.processing_errors_count,
            "reconciled_with_sqlite": reconciled_with_sqlite,
            "production_purity_ok": production_purity_ok,
        },
        "spreadsheet_schema": {
            "column_count": len(expected_headers),
            "columns": expected_headers,
            "xlsx_headers_match": xlsx_check.headers == expected_headers,
            "csv_headers_match": csv_check.headers == expected_headers,
        },
        "google_sheets_sync": {
            "requested": sheets_requested,
            "status": sheets_status,
            "spreadsheet_id": sync_report.spreadsheet_id if sync_report else None,
            "records_synced": (sync_report.total_appended + sync_report.total_updated) if sync_report else 0,
            "auth_or_sync_blocker": sheets_auth_error,
        },
        "artifacts": [
            {
                "file": fc.relative_path,
                "size_bytes": fc.size_bytes,
                "sha256": fc.sha256,
                "row_count": fc.row_count,
                "column_count": fc.column_count,
                "integrity_ok": fc.integrity_ok,
                "notes": fc.notes,
            }
            for fc in all_checks
        ],
    }
    manifest_path.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")

    return DeliveryPackageResult(
        package_dir=pkg_dir,
        manifest_path=manifest_path,
        xlsx_path=xlsx_path,
        csv_path=csv_path,
        quality_report_path=quality_path,
        coverage_summary_path=coverage_path,
        processing_summary_path=processing_path,
        known_limitations_path=limitations_path,
        expected_records=expected_records,
        xlsx_verified_rows=xlsx_check.row_count or 0,
        csv_verified_rows=csv_check.row_count or 0,
        expected_columns=expected_headers,
        xlsx_columns_match=(xlsx_check.headers == expected_headers),
        csv_columns_match=(csv_check.headers == expected_headers),
        reconciled_with_sqlite=reconciled_with_sqlite,
        production_purity_ok=production_purity_ok,
        sheets_sync_status=sheets_status,
        verified=verified,
        verification_errors=verification_errors,
        file_checks=all_checks,
    )


def _render_coverage_summary_md(q_report: QualityReport, *, project_name: str) -> str:
    lines = [
        f"# Coverage Summary — {project_name}",
        "",
        f"- **Generated At (UTC)**: `{q_report.generated_at}`",
        f"- **Total Valid Unique Records**: `{q_report.total_valid_records:,}`",
        f"- **Overall Field Completeness**: `{q_report.overall_field_completeness * 100:.2f}%`",
        f"- **Schema Compliance Rate**: `{q_report.schema_compliance_rate * 100:.2f}%` *(structural/type compliance only)*",
        "",
        "## 1. Source Distribution",
        "",
        "| Source ID | Source Name | Valid Records | Completeness | Suspicious Notes |",
        "|---|---|---:|---:|---:|",
    ]
    for s in q_report.per_site:
        lines.append(
            f"| `{s.site_id}` | {s.site_name} | {s.unique_valid_records:,} | "
            f"`{s.overall_completeness * 100:.2f}%` | {s.suspicious_records_count:,} |"
        )

    if q_report.per_column_completeness:
        lines.extend(["", "## 2. Per-Column Completeness", "", "| Column | Populated | Empty / Missing |", "|---|---:|---:|"])
        for col, ratio in q_report.per_column_completeness.items():
            lines.append(f"| `{col}` | `{ratio * 100:.2f}%` | `{(1.0 - ratio) * 100:.2f}%` |")

    lines.extend(
        [
            "",
            "## 3. Non-Identifying Aggregate Geographic Coverage",
            "",
            f"- **Unique Cities Represented**: `{q_report.unique_cities_count:,}`",
            f"- **Records Without City**: `{q_report.missing_city_records:,}`",
            "",
        ]
    )
    if q_report.geographic_coverage:
        lines.extend(["| City (Aggregate Only — Zero PII) | Records | Share | Sources |", "|---|---:|---:|---:|"])
        for geo in q_report.geographic_coverage[:50]:
            lines.append(f"| {geo.city} | {geo.record_count:,} | `{geo.share_pct:.2f}%` | {geo.sources_count} |")
    else:
        lines.append("_No city values were populated in this dataset._")

    return "\n".join(lines) + "\n"


def _render_processing_summary_md(
    *,
    project_id: str,
    project_name: str,
    q_report: QualityReport,
    import_summary: ImportRunSummary | None,
    sync_report: FullSyncReport | None,
    sheets_status: str,
    sheets_auth_error: str | None,
    xlsx_check: FileIntegrityCheck,
    csv_check: FileIntegrityCheck,
) -> str:
    lines = [
        f"# Processing & Delivery Summary — {project_name}",
        "",
        f"- **Project ID**: `{project_id}`",
        f"- **Run ID**: `{q_report.run_id or 'latest'}`",
        f"- **Generated At (UTC)**: `{q_report.generated_at}`",
        "",
        "## 1. Ingestion & Validation Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Valid Unique Records Stored | {q_report.total_valid_records:,} |",
        f"| Invalid / Rejected Records | {q_report.rejected_records_count:,} |",
        f"| Duplicates Skipped | {q_report.duplicates_skipped:,} |",
        f"| Processing / Parse Errors | {q_report.processing_errors_count:,} |",
    ]
    if import_summary is not None:
        lines.extend(
            [
                f"| Files Processed | {import_summary.files_processed:,} |",
                f"| Files Failed | {import_summary.files_failed:,} |",
                f"| Total Input Rows Read | {import_summary.total_rows_read:,} |",
                f"| Rows Skipped via Checkpoint Resume | {import_summary.rows_skipped_resumed:,} |",
                f"| Restricted PII Cells Withheld | {import_summary.restricted_pii_cells_blocked:,} |",
                f"| Processing Duration | `{import_summary.elapsed_s:.3f}s` (`{import_summary.rows_per_sec:,.1f} rows/s`) |",
            ]
        )

    lines.extend(
        [
            "",
            "## 2. Export & Post-Write Verification",
            "",
            "| Artifact | Verified Rows | Verified Columns | Size (bytes) | Integrity |",
            "|---|---:|---:|---:|---|",
            f"| `{xlsx_check.relative_path}` | {xlsx_check.row_count or 0:,} | {xlsx_check.column_count or 0} | {xlsx_check.size_bytes:,} | `{'PASS' if xlsx_check.integrity_ok else 'FAIL'}` |",
            f"| `{csv_check.relative_path}` | {csv_check.row_count or 0:,} | {csv_check.column_count or 0} | {csv_check.size_bytes:,} | `{'PASS' if csv_check.integrity_ok else 'FAIL'}` |",
            "",
            "## 3. Google Sheets Synchronization Status",
            "",
            f"- **Status**: `{sheets_status}`",
        ]
    )
    if sync_report is not None:
        lines.append(f"- **Spreadsheet ID**: `{sync_report.spreadsheet_id}`")
        lines.append(
            f"- **Rows Synced**: `{sync_report.total_appended + sync_report.total_updated:,}` "
            f"(appended `{sync_report.total_appended:,}`, updated `{sync_report.total_updated:,}`)"
        )
    if sheets_auth_error:
        lines.append(f"- **Blocker Detail**: `{sheets_auth_error}`")

    if q_report.processing_error_samples:
        lines.extend(["", "## 4. Processing Error Samples (Up to 25)", ""])
        for err in q_report.processing_error_samples[:25]:
            lines.append(f"- `{err}`")

    return "\n".join(lines) + "\n"


def _render_known_limitations_md(
    *,
    is_synthetic_test_project: bool,
    sheets_status: str,
    sheets_auth_error: str | None,
    q_report: QualityReport,
    import_summary: ImportRunSummary | None,
) -> str:
    lines = [
        "# Known Limitations & Scope Disclosures",
        "",
        "1. **Format Validation vs. Factual Accuracy**: Passing schema, required-field, and type validation confirms structural "
        "compliance only. It does **not** independently verify factual accuracy against live external sources unless an explicit "
        "source or ground-truth audit was executed.",
        "2. **Zero Data Fabrication**: Missing, empty, or upstream-unavailable fields remain blank (`\"\"`) in exported spreadsheets. "
        "DataHarvest Pro never fabricates missing values or converts unavailable counts into `0`.",
        "3. **Privacy & Access Safeguards**: By default, unauthorized collection or import of real personal contact details and "
        "restricted social identifiers (`Email`, `Phone Number`, `OnlyFans Link/Likes`, `Instagram Link/Followers`) is withheld, "
        "and geographic summaries are strictly non-identifying aggregates.",
        "4. **Spreadsheet Formula Injection Protection**: Untrusted text starting with `=`, `+`, `-`, `@`, tab, or carriage return "
        "is prefixed with an apostrophe (`'`) during XLSX/CSV export to prevent unintended formula execution.",
    ]
    if is_synthetic_test_project:
        lines.append(
            "5. **Synthetic Test Dataset Notice**: This package was generated from a synthetic test project using RFC 2606 / "
            "`+1-555-01xx` fixtures and must **not** be presented as a live collected client dataset."
        )
    if sheets_status == "BLOCKED_MISSING_CREDENTIALS":
        lines.append(
            f"5. **Google Sheets Cloud Sync Pending**: Real Google Cloud Service Account credentials were not configured "
            f"(`{sheets_auth_error}`). Verified local XLSX and CSV deliverables were written cleanly and all records remain "
            f"`PENDING` in SQLite for future idempotent cloud sync once credentials are supplied."
        )
    if import_summary and import_summary.restricted_pii_cells_blocked > 0:
        lines.append(
            f"- **Restricted PII Cells Withheld During Import**: `{import_summary.restricted_pii_cells_blocked:,}` cell(s) "
            f"were cleared in accordance with non-PII import safeguards."
        )
    if q_report.pages_failed > 0 or q_report.processing_errors_count > 0:
        lines.append(
            f"- **Unresolved Errors**: `{q_report.pages_failed:,}` failed page(s) and `{q_report.processing_errors_count:,}` "
            f"processing error(s) occurred; inspect `DATA_QUALITY_REPORT.md` and `PROCESSING_SUMMARY.md` for details."
        )
    return "\n".join(lines) + "\n"
