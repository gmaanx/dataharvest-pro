"""Reproducible Phase 5 Multi-Scale Data Intake, Validation, Recovery & Delivery Benchmark (1k / 10k / 70k / 160k).

Uses strictly non-sensitive synthetic business directory fixtures (RFC 2606 .example.org URLs, zero real PII).
Outputs raw measured JSON telemetry to docs/phase5_intake_benchmarks.json.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime
import gc
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import Workbook
import psutil

from dataharvest.delivery import build_verified_delivery_package
from dataharvest.importer import UniversalDataImporter
from dataharvest.mapping import builtin_mapping_presets
from dataharvest.schema_client import CLIENT_14_COLUMNS
from dataharvest.storage import StorageEngine

_CITIES = [
    "Austin", "Denver", "Seattle", "Chicago", "Boston",
    "Portland", "Atlanta", "Miami", "Nashville", "San Diego",
    "Minneapolis", "Phoenix", "Philadelphia", "Dallas", "Raleigh",
]
_CATEGORIES = [
    "Coffee Roastery", "Independent Bookstore", "Hardware Supply",
    "Artisan Bakery", "Bicycle Workshop", "Architecture Studio",
]


def _make_row(idx: int, *, duplicate_of: int | None = None, malformed_missing_name: bool = False) -> dict[str, Any]:
    eff = duplicate_of if duplicate_of is not None else idx
    city = _CITIES[eff % len(_CITIES)]
    cat = _CATEGORIES[eff % len(_CATEGORIES)]
    return {
        "source_site": "Authorized Business Registry (Synthetic)",
        "city": city if (eff % 25 != 0) else "",
        "listing_url": f"https://directory.example.org/listings/{eff:07d}",
        "business_name": "" if malformed_missing_name else f"{city} {cat} #{eff:06d}",
        "homepage": f"https://biz-{eff:07d}.example.org" if (eff % 3 != 0) else "",
        "category": f"Category: {cat} | Region: {city}",
        "date": "2026-12-10",
    }


def _generate_multi_format_dataset(
    base_dir: Path,
    total_rows: int,
    *,
    include_xlsx_slice: bool = False,
) -> tuple[list[Path], dict[str, int]]:
    """Generate non-sensitive synthetic multi-format files with controlled 2% duplicates & 0.5% invalid rows."""
    csv_rows = int(total_rows * (0.50 if include_xlsx_slice else 0.625))
    xlsx_rows = int(total_rows * 0.20) if include_xlsx_slice else 0
    jsonl_rows = total_rows - csv_rows - xlsx_rows

    files: list[Path] = []
    hdrs = ["source_site", "city", "listing_url", "business_name", "homepage", "category", "date"]
    expected_dups = 0
    expected_invalid = 0
    global_idx = 0

    def _next_row() -> dict[str, Any]:
        nonlocal global_idx, expected_dups, expected_invalid
        global_idx += 1
        if global_idx > 20 and global_idx % 50 == 0:
            expected_dups += 1
            return _make_row(global_idx, duplicate_of=global_idx - 10)
        if global_idx % 200 == 0:
            expected_invalid += 1
            return _make_row(global_idx, malformed_missing_name=True)
        return _make_row(global_idx)

    # 1. CSV slice
    csv_path = base_dir / f"intake_{total_rows}_part1.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=hdrs)
        w.writeheader()
        for _ in range(csv_rows):
            w.writerow(_next_row())
    files.append(csv_path)

    # 2. JSONL slice
    jsonl_path = base_dir / f"intake_{total_rows}_part2.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for _ in range(jsonl_rows):
            fh.write(json.dumps(_next_row()) + "\n")
    files.append(jsonl_path)

    # 3. Optional XLSX slice (for 1k mixed-format verification)
    if xlsx_rows > 0:
        xlsx_path = base_dir / f"intake_{total_rows}_part3.xlsx"
        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title="Authorized_Listings")
        ws.append(hdrs)
        for _ in range(xlsx_rows):
            row = _next_row()
            ws.append([row[h] for h in hdrs])
        wb.save(str(xlsx_path))
        wb.close()
        files.append(xlsx_path)

    expected_valid = total_rows - expected_dups - expected_invalid
    return files, {
        "total_input_rows": total_rows,
        "expected_valid": expected_valid,
        "expected_duplicates": expected_dups,
        "expected_invalid": expected_invalid,
    }


def run_scale_benchmark(total_rows: int) -> dict[str, Any]:
    proc = psutil.Process()
    gc.collect()
    rss_start_mb = proc.memory_info().rss / (1024 * 1024)
    peak_rss_mb = rss_start_mb

    def _sample_rss() -> None:
        nonlocal peak_rss_mb
        cur = proc.memory_info().rss / (1024 * 1024)
        if cur > peak_rss_mb:
            peak_rss_mb = cur

    with tempfile.TemporaryDirectory(prefix=f"dh_p5_bench_{total_rows}_") as td:
        root = Path(td)
        input_dir = root / "inputs"
        input_dir.mkdir(parents=True, exist_ok=True)
        db_path = root / f"bench_{total_rows}.db"
        export_dir = root / "exports"

        t_gen0 = time.perf_counter()
        files, spec_counts = _generate_multi_format_dataset(
            input_dir,
            total_rows=total_rows,
            include_xlsx_slice=(total_rows <= 1000),
        )
        gen_s = time.perf_counter() - t_gen0
        _sample_rss()

        storage = StorageEngine(db_path)
        try:
            importer = UniversalDataImporter(storage=storage, batch_size=2500)
            preset = builtin_mapping_presets()[0]  # Non-PII 14-column layout

            t_imp0 = time.perf_counter()
            imp_summary = importer.import_files(
                file_paths=files,
                preset=preset,
                run_id=f"bench_p5_{total_rows}",
                resume=False,
                progress_callback=lambda _p: _sample_rss(),
            )
            import_s = time.perf_counter() - t_imp0
            _sample_rss()

            t_del0 = time.perf_counter()
            pkg = build_verified_delivery_package(
                storage=storage,
                output_root=export_dir,
                project_id=f"bench_p5_{total_rows}",
                project_name=f"Phase 5 Benchmark ({total_rows:,} rows)",
                run_id=imp_summary.run_id,
                ordered_columns=list(CLIENT_14_COLUMNS),
                include_metadata=False,
                import_summary=imp_summary,
                sheets_requested=False,
                is_synthetic_test_project=True,
            )
            delivery_s = time.perf_counter() - t_del0
            _sample_rss()

            assert pkg.verified is True, f"Delivery verification failed at {total_rows}: {pkg.verification_errors}"
            assert pkg.reconciled_with_sqlite is True
            assert pkg.xlsx_verified_rows == imp_summary.records_inserted
            assert pkg.csv_verified_rows == imp_summary.records_inserted
            assert len(pkg.expected_columns) == 14

            return {
                "scale_records": total_rows,
                "formats": [f.suffix.lstrip(".") for f in files],
                "fixture_generation_s": round(gen_s, 3),
                "import_validation_s": round(import_s, 3),
                "import_throughput_rows_per_sec": round(imp_summary.total_rows_read / max(0.0001, import_s), 1),
                "valid_records_stored": imp_summary.records_inserted,
                "duplicates_skipped": imp_summary.duplicates_skipped,
                "invalid_records_rejected": imp_summary.records_rejected,
                "processing_errors": imp_summary.processing_errors,
                "delivery_export_and_verify_s": round(delivery_s, 3),
                "xlsx_size_mb": round(pkg.xlsx_path.stat().st_size / (1024 * 1024), 2),
                "csv_size_mb": round(pkg.csv_path.stat().st_size / (1024 * 1024), 2),
                "delivery_verified": pkg.verified,
                "reconciled_with_sqlite": pkg.reconciled_with_sqlite,
                "rss_start_mb": round(rss_start_mb, 1),
                "peak_rss_mb": round(peak_rss_mb, 1),
                "rss_delta_mb": round(max(0.0, peak_rss_mb - rss_start_mb), 1),
                "expected_spec": spec_counts,
            }
        finally:
            storage.close()


def run_recovery_benchmark(total_rows: int = 10_000, pause_after: int = 4_000) -> dict[str, Any]:
    """Measure checkpointed pause-and-resume recovery time & zero-duplicate integrity on interrupted import."""
    with tempfile.TemporaryDirectory(prefix="dh_p5_recovery_") as td:
        root = Path(td)
        input_dir = root / "inputs"
        input_dir.mkdir(parents=True, exist_ok=True)
        files, _ = _generate_multi_format_dataset(input_dir, total_rows=total_rows, include_xlsx_slice=False)
        csv_only = [files[0]]  # 6,250 rows in single file to test exact mid-file resume
        db_path = root / "recovery.db"
        storage = StorageEngine(db_path)
        try:
            importer = UniversalDataImporter(storage=storage, batch_size=1000)
            preset = builtin_mapping_presets()[0]
            run_id = "recovery_bench_run"

            first = importer.import_files(
                file_paths=csv_only,
                preset=preset,
                run_id=run_id,
                resume=True,
                max_rows_limit=pause_after,
            )
            assert first.status == "PAUSED"
            saved_before = storage.count_records()

            t_res0 = time.perf_counter()
            resumed = importer.import_files(
                file_paths=csv_only,
                preset=preset,
                run_id=run_id,
                resume=True,
            )
            resume_s = time.perf_counter() - t_res0
            final_saved = storage.count_records()
            assert resumed.status == "COMPLETED"
            assert resumed.rows_skipped_resumed == pause_after
            assert final_saved == saved_before + resumed.records_inserted

            return {
                "file_rows": 6250,
                "paused_after_rows": pause_after,
                "saved_before_pause": saved_before,
                "rows_skipped_on_resume": resumed.rows_skipped_resumed,
                "rows_read_after_resume": resumed.total_rows_read,
                "records_inserted_after_resume": resumed.records_inserted,
                "final_sqlite_records": final_saved,
                "resume_elapsed_ms": round(resume_s * 1000.0, 1),
                "zero_resume_duplicates_verified": (final_saved == saved_before + resumed.records_inserted),
            }
        finally:
            storage.close()


def main() -> None:
    results: dict[str, Any] = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "dataset_type": "Non-sensitive synthetic business registry fixtures (RFC 2606 .example.org)",
        "scales": [],
    }
    for scale in (1_000, 10_000, 70_000, 160_000):
        print(f"Running Phase 5 intake + delivery benchmark at {scale:,} records...", flush=True)
        entry = run_scale_benchmark(scale)
        results["scales"].append(entry)
        print(
            f"  -> {scale:,} rows: import={entry['import_validation_s']}s "
            f"({entry['import_throughput_rows_per_sec']:,.1f} rows/s), "
            f"delivery+verify={entry['delivery_export_and_verify_s']}s, "
            f"peak_rss={entry['peak_rss_mb']} MB (delta +{entry['rss_delta_mb']} MB), "
            f"verified={entry['delivery_verified']}",
            flush=True,
        )

    print("Running interrupted-import checkpoint recovery benchmark...", flush=True)
    results["interrupted_import_recovery"] = run_recovery_benchmark()
    print(f"  -> Recovery: {results['interrupted_import_recovery']}", flush=True)

    out_path = Path("docs/phase5_intake_benchmarks.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Saved Phase 5 benchmark telemetry to {out_path}", flush=True)


if __name__ == "__main__":
    main()
