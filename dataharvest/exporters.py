"""Formula-safe CSV and streaming Excel (.xlsx) exporters with configurable column ordering."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dataharvest.storage import StorageEngine


_DANGEROUS_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_spreadsheet_cell(value: Any) -> Any:
    """Prevent untrusted scraped text from executing as spreadsheet formulas in Excel or Google Sheets.

    Numeric types (int, float), booleans, and None are preserved as-is.
    Strings beginning with formula trigger characters (=, +, -, @, tab, CR) are prefixed with a leading apostrophe.
    """
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if not text:
        return ""
    stripped = text.lstrip(" ")
    if stripped.startswith(_DANGEROUS_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def resolve_export_columns(
    storage: StorageEngine,
    site_id: str | None = None,
    column_mapping: dict[str, str] | None = None,
    include_metadata: bool = True,
    ordered_columns: list[str] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Return ([(internal_key, display_header), ...], dynamic_field_keys)."""
    if ordered_columns:
        dynamic_fields = list(ordered_columns)
    else:
        site_configs = {s.site_id: s for s in storage.load_site_configs()}
        dynamic_fields = []
        if site_id and site_id in site_configs:
            dynamic_fields = [f.name for f in site_configs[site_id].fields]
        elif site_configs:
            seen: set[str] = set()
            for sc in site_configs.values():
                for f in sc.fields:
                    if f.name not in seen:
                        seen.add(f.name)
                        dynamic_fields.append(f.name)

        if not dynamic_fields:
            for sample in storage.iter_records(site_id=site_id, chunk_size=10):
                dynamic_fields = list(sample["data"].keys())
                break

    mapping = column_mapping or {}
    columns: list[tuple[str, str]] = []
    if include_metadata:
        meta_defaults = [
            ("record_uid", "record_uid"),
            ("site_id", "site_id"),
            ("external_id", "external_id"),
            ("source_url", "source_url"),
            ("last_extracted_at", "last_extracted_at"),
            ("sync_status", "sync_status"),
        ]
        for key, default_label in meta_defaults:
            label = mapping.get(key, default_label)
            if label:
                columns.append((key, label))

    for fname in dynamic_fields:
        label = mapping.get(fname, fname)
        if label:  # empty string hides column
            columns.append((f"data.{fname}", label))

    return columns, dynamic_fields


def export_records_to_csv(
    storage: StorageEngine,
    output_path: str | Path,
    site_id: str | None = None,
    column_mapping: dict[str, str] | None = None,
    ordered_columns: list[str] | None = None,
    include_metadata: bool = True,
) -> int:
    """Stream validated records to a formula-safe UTF-8 CSV file."""
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    columns, _ = resolve_export_columns(
        storage,
        site_id=site_id,
        column_mapping=column_mapping,
        include_metadata=include_metadata,
        ordered_columns=ordered_columns,
    )
    headers = [disp for _, disp in columns]

    exported = 0
    with out_file.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        for rec in storage.iter_records(site_id=site_id):
            row_out: list[Any] = []
            for key, _ in columns:
                if key.startswith("data."):
                    raw_val = rec["data"].get(key[5:])
                else:
                    raw_val = rec.get(key)
                row_out.append(sanitize_spreadsheet_cell(raw_val) if raw_val is not None else "")
            writer.writerow(row_out)
            exported += 1
    return exported


def export_records_to_xlsx(
    storage: StorageEngine,
    output_path: str | Path,
    site_id: str | None = None,
    column_mapping: dict[str, str] | None = None,
    ordered_columns: list[str] | None = None,
    include_metadata: bool = True,
    combine_all_sites_tab: str | None = None,
) -> int:
    """Stream validated records to a formula-safe Excel (.xlsx) workbook using write-only mode for low memory."""
    from openpyxl import Workbook

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook(write_only=True)
    site_configs = {s.site_id: s for s in storage.load_site_configs()}

    total_exported = 0
    sheets_created = 0

    if combine_all_sites_tab:
        ws = wb.create_sheet(title=combine_all_sites_tab[:31])
        sheets_created += 1
        columns, _ = resolve_export_columns(
            storage,
            site_id=site_id,
            column_mapping=column_mapping,
            include_metadata=include_metadata,
            ordered_columns=ordered_columns,
        )
        ws.append([disp for _, disp in columns])
        for rec in storage.iter_records(site_id=site_id):
            row_out: list[Any] = []
            for key, _ in columns:
                raw_val = rec["data"].get(key[5:]) if key.startswith("data.") else rec.get(key)
                row_out.append(sanitize_spreadsheet_cell(raw_val) if raw_val is not None else "")
            ws.append(row_out)
            total_exported += 1
    else:
        target_site_ids: list[str | None]
        if site_id:
            target_site_ids = [site_id]
        elif site_configs:
            target_site_ids = list(site_configs.keys())
        else:
            target_site_ids = [None]

        for sid in target_site_ids:
            tab_title = "Extracted_Data"
            if sid and sid in site_configs:
                tab_title = site_configs[sid].effective_sheet_tab()[:31]
            elif sid:
                tab_title = sid[:31]

            ws = wb.create_sheet(title=tab_title)
            sheets_created += 1
            columns, _ = resolve_export_columns(
                storage,
                site_id=sid,
                column_mapping=column_mapping,
                include_metadata=include_metadata,
                ordered_columns=ordered_columns,
            )
            ws.append([disp for _, disp in columns])

            for rec in storage.iter_records(site_id=sid):
                row_out = []
                for key, _ in columns:
                    raw_val = rec["data"].get(key[5:]) if key.startswith("data.") else rec.get(key)
                    row_out.append(sanitize_spreadsheet_cell(raw_val) if raw_val is not None else "")
                ws.append(row_out)
                total_exported += 1

    if sheets_created == 0:
        ws = wb.create_sheet(title="Extracted_Data")
        if ordered_columns:
            ws.append(list(ordered_columns))
        else:
            ws.append(["record_uid", "site_id", "external_id", "source_url", "last_extracted_at"])

    wb.save(str(out_file))
    wb.close()
    return total_exported
