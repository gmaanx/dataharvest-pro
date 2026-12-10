"""Streaming Universal Data Importer for CSV, XLSX, JSON, and JSONL with preview, validation, and checkpointed resume."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterator
import uuid
import zipfile

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import SiteConfig
from dataharvest.mapping import SchemaMappingPreset, apply_row_mapping, auto_map_columns
from dataharvest.storage import StorageEngine
from dataharvest.validation import CanonicalExtractedRecord, process_and_validate_record


SUPPORTED_IMPORT_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson"})


@dataclass(slots=True)
class FileInspectionResult:
    file_path: str
    file_name: str
    file_format: str  # csv | xlsx | json | jsonl | unsupported
    status: str  # READY | EMPTY | ERROR
    file_size_bytes: int = 0
    encoding: str = "utf-8"
    delimiter: str | None = None
    worksheet_names: list[str] = field(default_factory=list)
    selected_worksheet: str | None = None
    headers: list[str] = field(default_factory=list)
    inferred_types: dict[str, str] = field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = field(default_factory=list)
    estimated_rows: int | None = None
    warnings: list[str] = field(default_factory=list)
    error_message: str | None = None


@dataclass(slots=True)
class ImportRunSummary:
    run_id: str
    status: str  # COMPLETED | PAUSED | STOPPED | COMPLETED_WITH_ERRORS
    files_processed: int = 0
    files_failed: int = 0
    total_rows_read: int = 0
    rows_skipped_resumed: int = 0
    records_inserted: int = 0
    records_updated: int = 0
    duplicates_skipped: int = 0
    records_rejected: int = 0
    processing_errors: int = 0
    restricted_pii_cells_blocked: int = 0
    elapsed_s: float = 0.0
    rows_per_sec: float = 0.0
    error_details: list[str] = field(default_factory=list)
    site_ids_imported: list[str] = field(default_factory=list)


def detect_file_encoding(file_path: Path, probe_bytes: int = 65_536) -> tuple[str | None, str | None]:
    """Detect text encoding safely; returns (encoding, error_message)."""
    try:
        raw = file_path.read_bytes()[:probe_bytes]
    except OSError as exc:
        return None, f"Cannot read file: {exc}"

    if not raw:
        return "utf-8", None
    if b"\x00" in raw[:4096]:
        # UTF-16 BOM check before treating NUL bytes as corrupt binary
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return "utf-16", None
        return None, "INVALID_ENCODING: File contains NUL binary bytes and is not valid UTF-8/CSV/JSON text."

    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            raw.decode(enc)
            return enc, None
        except UnicodeDecodeError:
            continue
    return None, "INVALID_ENCODING: Unable to decode file using UTF-8, Windows-1252, or Latin-1."


def detect_csv_delimiter(sample_text: str, ext: str = ".csv") -> str:
    if ext.lower() == ".tsv":
        return "\t"
    first_lines = "\n".join(sample_text.splitlines()[:10])
    if not first_lines.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(first_lines, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        counts = {d: first_lines.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts.items(), key=lambda kv: kv[1])
        return best[0] if best[1] > 0 else ","


def _infer_column_types(headers: list[str], sample_rows: list[dict[str, Any]]) -> dict[str, str]:
    inferred: dict[str, str] = {}
    for h in headers:
        vals = [r.get(h) for r in sample_rows if r.get(h) is not None and str(r.get(h)).strip() != ""]
        if not vals:
            inferred[h] = "str"
            continue
        strs = [str(v).strip() for v in vals]
        if all(s.lower().startswith(("http://", "https://")) for s in strs):
            inferred[h] = "url"
        elif all(re.match(r"^\d{4}-\d{2}-\d{2}", s) for s in strs):
            inferred[h] = "iso_date"
        elif all(re.match(r"^[-+]?\d+$", s.replace(",", "")) for s in strs):
            inferred[h] = "int"
        elif all(re.match(r"^[-+]?(?:\d+\.?\d*|\.\d+)$", s.replace(",", "").replace("$", "")) for s in strs):
            inferred[h] = "float"
        elif all(s.lower() in {"true", "false", "yes", "no", "0", "1"} for s in strs):
            inferred[h] = "bool"
        else:
            inferred[h] = "str"
    return inferred


def inspect_import_file(
    file_path: str | Path,
    *,
    preview_rows: int = 12,
    worksheet_name: str | None = None,
) -> FileInspectionResult:
    """Inspect a CSV, XLSX, JSON, or JSONL file without loading large files into RAM."""
    fp = Path(file_path)
    if not fp.exists() or not fp.is_file():
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="unsupported",
            status="ERROR",
            error_message=f"File not found: {fp}",
        )

    ext = fp.suffix.lower()
    size_bytes = fp.stat().st_size
    if ext not in SUPPORTED_IMPORT_EXTENSIONS:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="unsupported",
            status="ERROR",
            file_size_bytes=size_bytes,
            error_message=f"Unsupported file extension '{ext}'. Supported: CSV, TSV, XLSX, JSON, JSONL.",
        )

    if size_bytes == 0:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format=ext.lstrip("."),
            status="EMPTY",
            file_size_bytes=0,
            warnings=["File is empty (0 bytes)."],
        )

    if ext == ".xlsx":
        return _inspect_xlsx(fp, size_bytes, preview_rows=preview_rows, worksheet_name=worksheet_name)

    enc, enc_err = detect_file_encoding(fp)
    if enc_err or enc is None:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format=ext.lstrip("."),
            status="ERROR",
            file_size_bytes=size_bytes,
            error_message=enc_err or "Invalid text encoding.",
        )

    if ext in (".csv", ".tsv"):
        return _inspect_csv(fp, size_bytes, encoding=enc, ext=ext, preview_rows=preview_rows)
    if ext in (".jsonl", ".ndjson"):
        return _inspect_jsonl(fp, size_bytes, encoding=enc, preview_rows=preview_rows)
    return _inspect_json(fp, size_bytes, encoding=enc, preview_rows=preview_rows)


def _inspect_csv(
    fp: Path, size_bytes: int, *, encoding: str, ext: str, preview_rows: int
) -> FileInspectionResult:
    try:
        with fp.open("r", encoding=encoding, newline="") as fh:
            head_chunk = fh.read(32_768)
        delim = detect_csv_delimiter(head_chunk, ext=ext)

        sample_rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        headers: list[str] = []
        inconsistent_seen = 0

        with fp.open("r", encoding=encoding, newline="") as fh:
            reader = csv.reader(fh, delimiter=delim)
            raw_hdr = next(reader, None)
            if not raw_hdr or all(not c.strip() for c in raw_hdr):
                return FileInspectionResult(
                    file_path=str(fp),
                    file_name=fp.name,
                    file_format="csv",
                    status="EMPTY",
                    file_size_bytes=size_bytes,
                    encoding=encoding,
                    delimiter=delim,
                    warnings=["CSV file has no header row."],
                )
            headers = _dedupe_headers([c.strip() or f"column_{i + 1}" for i, c in enumerate(raw_hdr)])
            for row_cells in reader:
                if not any(str(c).strip() for c in row_cells):
                    continue
                if len(row_cells) != len(headers):
                    inconsistent_seen += 1
                row_dict = _zip_row_safely(headers, row_cells)
                sample_rows.append(row_dict)
                if len(sample_rows) >= preview_rows:
                    break

        if inconsistent_seen > 0:
            warnings.append(
                f"Detected {inconsistent_seen} preview row(s) with inconsistent column counts; missing cells will stay empty."
            )
        status = "READY" if sample_rows else "EMPTY"
        if status == "EMPTY":
            warnings.append("File contains headers only (0 data rows).")

        est_rows = _estimate_line_based_rows(size_bytes, head_chunk)
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="csv",
            status=status,
            file_size_bytes=size_bytes,
            encoding=encoding,
            delimiter=delim,
            headers=headers,
            inferred_types=_infer_column_types(headers, sample_rows),
            sample_rows=sample_rows,
            estimated_rows=est_rows if status == "READY" else 0,
            warnings=warnings,
        )
    except Exception as exc:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="csv",
            status="ERROR",
            file_size_bytes=size_bytes,
            encoding=encoding,
            error_message=f"Malformed CSV file: {exc}",
        )


def _inspect_xlsx(
    fp: Path, size_bytes: int, *, preview_rows: int, worksheet_name: str | None
) -> FileInspectionResult:
    from openpyxl import load_workbook

    wb = None
    try:
        wb = load_workbook(filename=str(fp), read_only=True, data_only=True)
        sheets = list(wb.sheetnames)
        if not sheets:
            return FileInspectionResult(
                file_path=str(fp),
                file_name=fp.name,
                file_format="xlsx",
                status="EMPTY",
                file_size_bytes=size_bytes,
                warnings=["Workbook contains no worksheets."],
            )
        chosen = worksheet_name if (worksheet_name and worksheet_name in sheets) else sheets[0]
        ws = wb[chosen]
        rows_iter = ws.iter_rows(values_only=True)
        raw_hdr = next(rows_iter, None)
        if not raw_hdr or all(c is None or str(c).strip() == "" for c in raw_hdr):
            return FileInspectionResult(
                file_path=str(fp),
                file_name=fp.name,
                file_format="xlsx",
                status="EMPTY",
                file_size_bytes=size_bytes,
                worksheet_names=sheets,
                selected_worksheet=chosen,
                warnings=[f"Worksheet '{chosen}' has no header row."],
            )
        headers = _dedupe_headers([str(c).strip() if c is not None and str(c).strip() else f"column_{i + 1}" for i, c in enumerate(raw_hdr)])
        sample_rows: list[dict[str, Any]] = []
        for vals in rows_iter:
            if all(v is None or str(v).strip() == "" for v in vals):
                continue
            sample_rows.append(_zip_row_safely(headers, list(vals)))
            if len(sample_rows) >= preview_rows:
                break

        est_rows = max(0, (ws.max_row - 1)) if isinstance(ws.max_row, int) and ws.max_row >= 1 else None
        status = "READY" if sample_rows else "EMPTY"
        warnings = [] if sample_rows else [f"Worksheet '{chosen}' contains headers only (0 data rows)."]
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="xlsx",
            status=status,
            file_size_bytes=size_bytes,
            encoding="xlsx-binary",
            worksheet_names=sheets,
            selected_worksheet=chosen,
            headers=headers,
            inferred_types=_infer_column_types(headers, sample_rows),
            sample_rows=sample_rows,
            estimated_rows=est_rows if status == "READY" else 0,
            warnings=warnings,
        )
    except (zipfile.BadZipFile, Exception) as exc:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="xlsx",
            status="ERROR",
            file_size_bytes=size_bytes,
            error_message=f"Malformed or unreadable Excel (.xlsx) workbook: {exc}",
        )
    finally:
        if wb is not None:
            wb.close()


def _inspect_jsonl(fp: Path, size_bytes: int, *, encoding: str, preview_rows: int) -> FileInspectionResult:
    sample_rows: list[dict[str, Any]] = []
    headers_seen: list[str] = []
    warnings: list[str] = []
    bad_lines = 0
    head_bytes = 0
    lines_seen = 0
    try:
        with fp.open("r", encoding=encoding) as fh:
            for line in fh:
                head_bytes += len(line.encode("utf-8", errors="ignore"))
                lines_seen += 1
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError:
                    bad_lines += 1
                    continue
                if isinstance(obj, dict):
                    flat = _flatten_record_dict(obj)
                    for k in flat:
                        if k not in headers_seen:
                            headers_seen.append(k)
                    sample_rows.append(flat)
                    if len(sample_rows) >= preview_rows:
                        break
        if bad_lines > 0:
            warnings.append(f"Skipped {bad_lines} malformed JSONL line(s) during preview; valid lines remain importable.")
        if not sample_rows and bad_lines > 0:
            return FileInspectionResult(
                file_path=str(fp),
                file_name=fp.name,
                file_format="jsonl",
                status="ERROR",
                file_size_bytes=size_bytes,
                encoding=encoding,
                error_message="All sampled lines were malformed JSON.",
            )
        status = "READY" if sample_rows else "EMPTY"
        avg_line = max(1.0, head_bytes / max(1, lines_seen))
        est_rows = int(round(size_bytes / avg_line)) if status == "READY" else 0
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="jsonl",
            status=status,
            file_size_bytes=size_bytes,
            encoding=encoding,
            headers=headers_seen,
            inferred_types=_infer_column_types(headers_seen, sample_rows),
            sample_rows=sample_rows,
            estimated_rows=est_rows,
            warnings=warnings,
        )
    except Exception as exc:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="jsonl",
            status="ERROR",
            file_size_bytes=size_bytes,
            encoding=encoding,
            error_message=f"Unable to parse JSONL file: {exc}",
        )


def _inspect_json(fp: Path, size_bytes: int, *, encoding: str, preview_rows: int) -> FileInspectionResult:
    try:
        sample_rows: list[dict[str, Any]] = []
        headers_seen: list[str] = []
        total_detected: int | None = None
        for idx, (rec, err) in enumerate(_iter_json_records(fp, encoding=encoding)):
            if err:
                return FileInspectionResult(
                    file_path=str(fp),
                    file_name=fp.name,
                    file_format="json",
                    status="ERROR",
                    file_size_bytes=size_bytes,
                    encoding=encoding,
                    error_message=err,
                )
            if rec is not None:
                for k in rec:
                    if k not in headers_seen:
                        headers_seen.append(k)
                if len(sample_rows) < preview_rows:
                    sample_rows.append(rec)
                if idx + 1 >= preview_rows and size_bytes > 5_000_000:
                    break
            total_detected = idx + 1

        status = "READY" if sample_rows else "EMPTY"
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="json",
            status=status,
            file_size_bytes=size_bytes,
            encoding=encoding,
            headers=headers_seen,
            inferred_types=_infer_column_types(headers_seen, sample_rows),
            sample_rows=sample_rows,
            estimated_rows=total_detected if size_bytes <= 5_000_000 else None,
            warnings=[] if sample_rows else ["JSON file contains 0 records."],
        )
    except Exception as exc:
        return FileInspectionResult(
            file_path=str(fp),
            file_name=fp.name,
            file_format="json",
            status="ERROR",
            file_size_bytes=size_bytes,
            encoding=encoding,
            error_message=f"Malformed JSON file: {exc}",
        )


def _iter_json_records(fp: Path, *, encoding: str) -> Iterator[tuple[dict[str, Any] | None, str | None]]:
    """Streaming JSON array / wrapped-object iterator using incremental JSONDecoder.raw_decode."""
    decoder = json.JSONDecoder()
    buf = ""
    chunk_sz = 262_144
    started_array = False

    with fp.open("r", encoding=encoding) as fh:
        # Read first chunk to determine whether root is [...] or {"records": [...]} or {...}
        while len(buf) < chunk_sz:
            part = fh.read(chunk_sz)
            if not part:
                break
            buf += part
            if buf.lstrip():
                break

        stripped = buf.lstrip()
        if not stripped:
            return

        if stripped.startswith("["):
            pos = buf.find("[") + 1
            started_array = True
        elif stripped.startswith("{"):
            # Look for an immediate wrapper array key like {"records": [, {"data": [, {"items": [
            m = re.search(r'"(?:records|data|items|rows|profiles|results)"\s*:\s*\[', buf[:4096])
            if m:
                pos = m.end()
                started_array = True
            else:
                # Single JSON object or small wrapped payload: load cleanly
                rest = fh.read()
                try:
                    obj = json.loads(buf + rest)
                except json.JSONDecodeError as exc:
                    yield None, f"Malformed JSON payload: {exc}"
                    return
                if isinstance(obj, dict):
                    for v in obj.values():
                        if isinstance(v, list) and v and isinstance(v[0], dict):
                            for elem in v:
                                if isinstance(elem, dict):
                                    yield _flatten_record_dict(elem), None
                            return
                    yield _flatten_record_dict(obj), None
                return
        else:
            yield None, "JSON root must be an array of objects or a JSON object."
            return

        eof = False
        while started_array:
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n,":
                    pos += 1
                if pos < len(buf):
                    break
                if eof:
                    return
                nxt = fh.read(chunk_sz)
                if not nxt:
                    eof = True
                    return
                buf = nxt
                pos = 0

            if buf[pos] == "]":
                return

            while True:
                try:
                    elem, end_pos = decoder.raw_decode(buf, pos)
                    pos = end_pos
                    if pos > chunk_sz:
                        buf = buf[pos:]
                        pos = 0
                    if isinstance(elem, dict):
                        yield _flatten_record_dict(elem), None
                    else:
                        yield None, f"Expected JSON object in array, got {type(elem).__name__}"
                    break
                except json.JSONDecodeError as exc:
                    if eof:
                        yield None, f"Malformed JSON array element: {exc}"
                        return
                    nxt = fh.read(chunk_sz)
                    if not nxt:
                        eof = True
                        yield None, f"Truncated or malformed JSON array: {exc}"
                        return
                    buf = buf[pos:] + nxt
                    pos = 0


def stream_file_rows(
    inspection: FileInspectionResult,
    *,
    worksheet_name: str | None = None,
) -> Iterator[tuple[int, dict[str, Any] | None, str | None]]:
    """Stream (1-based row_num, row_dict_or_None, error_msg_or_None) with constant low memory."""
    fp = Path(inspection.file_path)
    if inspection.status == "ERROR":
        yield 0, None, inspection.error_message or "File inspection failed"
        return
    if inspection.status == "EMPTY":
        return

    fmt = inspection.file_format
    if fmt == "csv":
        delim = inspection.delimiter or ","
        with fp.open("r", encoding=inspection.encoding, newline="") as fh:
            reader = csv.reader(fh, delimiter=delim)
            raw_hdr = next(reader, None)
            if not raw_hdr:
                return
            headers = _dedupe_headers([c.strip() or f"column_{i + 1}" for i, c in enumerate(raw_hdr)])
            for row_idx, row_cells in enumerate(reader, start=1):
                if not any(str(c).strip() for c in row_cells):
                    continue
                yield row_idx, _zip_row_safely(headers, row_cells), None
        return

    if fmt == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(filename=str(fp), read_only=True, data_only=True)
        try:
            target_ws = worksheet_name or inspection.selected_worksheet or wb.sheetnames[0]
            ws = wb[target_ws]
            rows_iter = ws.iter_rows(values_only=True)
            raw_hdr = next(rows_iter, None)
            if not raw_hdr:
                return
            headers = _dedupe_headers(
                [str(c).strip() if c is not None and str(c).strip() else f"column_{i + 1}" for i, c in enumerate(raw_hdr)]
            )
            for row_idx, vals in enumerate(rows_iter, start=1):
                if all(v is None or str(v).strip() == "" for v in vals):
                    continue
                yield row_idx, _zip_row_safely(headers, list(vals)), None
        finally:
            wb.close()
        return

    if fmt == "jsonl":
        with fp.open("r", encoding=inspection.encoding) as fh:
            for row_idx, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    yield row_idx, None, f"MALFORMED_JSONL_LINE:{row_idx}:{exc.msg}"
                    continue
                if isinstance(obj, dict):
                    yield row_idx, _flatten_record_dict(obj), None
                else:
                    yield row_idx, None, f"INVALID_JSONL_TYPE:{row_idx}:{type(obj).__name__}"
        return

    if fmt == "json":
        for row_idx, (obj, err) in enumerate(_iter_json_records(fp, encoding=inspection.encoding), start=1):
            yield row_idx, obj, err


class UniversalDataImporter:
    """Streaming multi-file importer reusing StorageEngine, validation, dedup, and resumable checkpoints."""

    def __init__(self, storage: StorageEngine, batch_size: int = 2000) -> None:
        self.storage = storage
        self.batch_size = max(100, batch_size)

    def import_files(
        self,
        file_paths: list[str | Path],
        preset: SchemaMappingPreset,
        *,
        run_id: str | None = None,
        worksheet_overrides: dict[str, str] | None = None,
        resume: bool = True,
        max_rows_limit: int | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ImportRunSummary:
        """Stream, normalize, validate, deduplicate, and commit one or more authorized files into SQLite WAL."""
        active_run_id = run_id or f"import_{uuid.uuid4().hex[:10]}"
        started = time.perf_counter()
        summary = ImportRunSummary(run_id=active_run_id, status="COMPLETED")
        self.storage.create_or_resume_run(active_run_id)
        existing_ckpts = self.storage.load_checkpoints(active_run_id) if resume else {}
        ws_overrides = worksheet_overrides or {}
        import_date_iso = datetime.now(UTC).strftime("%Y-%m-%d")

        rows_committed_this_invocation = 0
        interrupted_early = False

        for raw_fp in file_paths:
            fp = Path(raw_fp)
            ws_name = ws_overrides.get(str(fp)) or ws_overrides.get(fp.name)
            insp = inspect_import_file(fp, preview_rows=5, worksheet_name=ws_name)
            if insp.status == "ERROR":
                summary.files_failed += 1
                summary.processing_errors += 1
                summary.error_details.append(f"{fp.name}: {insp.error_message}")
                continue
            if insp.status == "EMPTY":
                summary.files_processed += 1
                summary.error_details.append(f"{fp.name}: Empty file (0 rows imported)")
                continue

            file_sig = hashlib.sha256(f"{fp.resolve()}:{insp.file_size_bytes}".encode("utf-8")).hexdigest()[:10]
            site_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", fp.stem).strip("_")[:36] or "dataset"
            site_id = f"import_{site_slug}_{file_sig[:6]}"
            source_label = preset.default_source_label or f"Imported: {fp.name}"

            # Build per-file mapping (applying preset overrides or auto-mapping if preset map is empty)
            eff_preset = preset.model_copy(deep=True)
            if not any(v for v in eff_preset.column_map.values()):
                eff_preset.column_map = auto_map_columns(
                    insp.headers,
                    eff_preset.target_columns,
                    block_restricted_pii_columns=(
                        eff_preset.block_restricted_pii_columns and not eff_preset.allow_synthetic_rfc2606_pii
                    ),
                )

            site_cfg = SiteConfig(
                site_id=site_id,
                name=source_label,
                adapter_type="static_html",
                fetcher_type="httpx",
                base_url=f"https://{site_slug}.import.local",
                unique_key_fields=list(eff_preset.unique_key_fields or ["Profile URL"]),
                sheet_tab_name=site_slug[:31] or "Imported_Data",
                fields=eff_preset.build_field_rules(fallback_source_label=source_label),
            )
            self.storage.save_site_configs([site_cfg])
            if site_id not in summary.site_ids_imported:
                summary.site_ids_imported.append(site_id)

            ckpt = existing_ckpts.get(site_id, {})
            resume_after_row = int(ckpt.get("state", {}).get("last_row_committed", 0)) if resume else 0
            last_row_seen = resume_after_row
            file_records_saved = int(ckpt.get("records_saved", 0))

            batch_buf: list[CanonicalExtractedRecord] = []

            def _flush_buf() -> None:
                nonlocal file_records_saved
                if not batch_buf:
                    return
                w_stats = self.storage.write_processed_batch(batch_buf, run_id=active_run_id)
                summary.records_inserted += w_stats.inserted
                summary.records_updated += w_stats.updated
                summary.duplicates_skipped += w_stats.duplicates_skipped
                summary.records_rejected += w_stats.rejected
                file_records_saved += w_stats.inserted + w_stats.updated

                self.storage.update_run_metrics(
                    active_run_id,
                    add_elapsed_s=0.0,
                    pages_attempted=1,
                    pages_succeeded=1,
                    records_inserted=w_stats.inserted,
                    records_updated=w_stats.updated,
                    records_rejected=w_stats.rejected,
                    duplicates_skipped=w_stats.duplicates_skipped,
                    cross_url_duplicates=w_stats.cross_url_duplicates,
                )
                self.storage.save_checkpoint(
                    run_id=active_run_id,
                    site_id=site_id,
                    pages_processed=last_row_seen,
                    records_saved=file_records_saved,
                    last_url=f"file://{fp.name}#row={last_row_seen}",
                    state={"last_row_committed": last_row_seen, "file_name": fp.name},
                )
                batch_buf.clear()
                if progress_callback is not None:
                    progress_callback(
                        {
                            "file_name": fp.name,
                            "rows_read": summary.total_rows_read,
                            "inserted": summary.records_inserted,
                            "duplicates": summary.duplicates_skipped,
                            "rejected": summary.records_rejected,
                            "errors": summary.processing_errors,
                        }
                    )

            for row_num, raw_dict, row_err in stream_file_rows(insp, worksheet_name=ws_name):
                if row_num <= resume_after_row:
                    summary.rows_skipped_resumed += 1
                    continue

                if cancel_check is not None and cancel_check():
                    _flush_buf()
                    self.storage.update_run_metrics(active_run_id, status="PAUSED")
                    summary.status = "PAUSED"
                    interrupted_early = True
                    break

                if rows_committed_this_invocation % 250 == 0:
                    sig = self.storage.get_control_signal(active_run_id)
                    if sig in ("PAUSE", "STOP"):
                        _flush_buf()
                        final_st = "STOPPED" if sig == "STOP" else "PAUSED"
                        self.storage.update_run_metrics(active_run_id, status=final_st, finished=(sig == "STOP"))
                        summary.status = final_st
                        interrupted_early = True
                        break

                summary.total_rows_read += 1
                last_row_seen = row_num

                if row_err is not None or raw_dict is None:
                    summary.processing_errors += 1
                    if len(summary.error_details) < 100:
                        summary.error_details.append(f"{fp.name} row {row_num}: {row_err}")
                    continue

                fallback_url = f"https://{site_slug}.import.local/row/{row_num}"
                mapped_fields, pii_blocked = apply_row_mapping(
                    raw_dict,
                    eff_preset,
                    source_provenance_label=source_label,
                    fallback_profile_url=fallback_url,
                    import_date_iso=import_date_iso,
                )
                summary.restricted_pii_cells_blocked += pii_blocked

                raw_rec = RawExtractedRecord(
                    site_id=site_id,
                    source_url=f"file://{fp.name}#row={row_num}",
                    fields=mapped_fields,
                    http_status=200,
                )
                canon = process_and_validate_record(raw_rec, site_cfg)
                batch_buf.append(canon)
                rows_committed_this_invocation += 1

                if len(batch_buf) >= self.batch_size:
                    _flush_buf()

                if max_rows_limit is not None and rows_committed_this_invocation >= max_rows_limit:
                    _flush_buf()
                    self.storage.update_run_metrics(active_run_id, status="PAUSED")
                    summary.status = "PAUSED"
                    interrupted_early = True
                    break

            _flush_buf()
            summary.files_processed += 1
            if interrupted_early:
                break

        elapsed = max(0.0001, time.perf_counter() - started)
        summary.elapsed_s = round(elapsed, 3)
        summary.rows_per_sec = round(summary.total_rows_read / elapsed, 1)

        if not interrupted_early:
            final_status = "COMPLETED_WITH_ERRORS" if (summary.files_failed > 0 or summary.processing_errors > 0) else "COMPLETED"
            summary.status = final_status
            self.storage.update_run_metrics(
                active_run_id,
                status="COMPLETED",
                add_elapsed_s=elapsed,
                finished=True,
            )
        else:
            self.storage.update_run_metrics(active_run_id, add_elapsed_s=elapsed)

        return summary


def _dedupe_headers(raw_headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for h in raw_headers:
        if h not in seen:
            seen[h] = 1
            out.append(h)
        else:
            seen[h] += 1
            out.append(f"{h}_{seen[h]}")
    return out


def _zip_row_safely(headers: list[str], cells: list[Any]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    n_cells = len(cells)
    for idx, col in enumerate(headers):
        val = cells[idx] if idx < n_cells else None
        if isinstance(val, str) and val.strip() == "":
            val = None
        row[col] = val
    return row


def _flatten_record_dict(obj: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for k, v in obj.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            flat.update(_flatten_record_dict(v, prefix=key))
        elif isinstance(v, list):
            flat[key] = " | ".join(str(x) for x in v if x is not None) if v else None
        else:
            flat[key] = v
    return flat


def _estimate_line_based_rows(size_bytes: int, head_chunk: str) -> int:
    lines = [ln for ln in head_chunk.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return 0
    avg_bytes = max(1.0, len(head_chunk.encode("utf-8", errors="ignore")) / len(lines))
    return max(len(lines) - 1, int(round(size_bytes / avg_bytes)) - 1)
