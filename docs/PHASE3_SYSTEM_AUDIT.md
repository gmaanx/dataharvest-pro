# Phase 3 Production Readiness — Existing System Audit

## 1. Inspected Repository State
- **Branch / Commit**: `main` @ `9ebd7d7` (`https://github.com/gmaanx/dataharvest-pro`)
- **Modules Audited**: 32 Python modules across `dataharvest/`, `dataharvest/adapters/`, `dataharvest/fetchers/`, `dataharvest/services/`, `dataharvest/desktop/`, `dataharvest/dashboard/`, and `dataharvest/mock_sites/`.
- **Existing Automated Tests**: 21 Pytest tests passing (`tests/`).

## 2. Identified Bottlenecks, Gaps, and Technical Debt

1. **Stop-and-Wait Batch Stalls & Multi-Commit Overhead (`pipeline.py`, `queue.py`, `storage.py`)**:
   - `ExtractionPipeline.run()` currently leases a slice of URLs and awaits `asyncio.gather(*[...])`, meaning fast coroutines sit idle waiting for the single slowest request in each batch before leasing new work.
   - `PersistentJobQueue` and `StorageEngine` execute 5–6 separate SQLite WAL transactions per batch and query `SELECT record_uid ... FROM records WHERE record_uid IN (...)` on every batch even when UIDs can be tracked in an in-memory hash index.
   - `latencies_ms` accumulates up to 100,000 Python floats in memory rather than using bounded reservoir/percentile tracking for 160,000+ page runs.
2. **Adapter Contract Depth (`adapters/base.py`)**:
   - `WebsiteExtractionAdapter` currently defines only `parse(outcome)`. Production multi-source architecture requires self-contained hooks on each adapter for initial discovery, field validation/post-processing, structure-change health checks, independent per-source error classification, configurable access limits, and resumable adapter checkpoint state — so adding a 4th+ source requires zero edits to `pipeline.py`.
3. **Field-State Granularity & Source-Level Reconciliation (`normalization.py`, `validation.py`, `storage.py`)**:
   - Missing (`None`/`""`), explicitly unavailable (`"N/A"`, `"Private"`, `"Unavailable"`), invalid (malformed email/URL/negative counts), and extraction-failed fields need explicit per-field state classification (`present`, `missing`, `unavailable`, `invalid`, `failed`) and per-source aggregate reconciliation (`processed = inserted + updated + skipped_duplicate + failed_validation`).
4. **Client 14-Column Exact Schema & Ordered Spreadsheet Output (`exporters.py`, `sheets_sync.py`)**:
   - `GoogleSheetsSynchronizer` and `exporters.py` currently prepend internal metadata columns (`record_uid`, `site_id`, `external_id`, `source_url`, `last_extracted_at`, `sync_status`). Supporting the client's exact 14-column schema (`Source Website` through `Date Scraped` in exact column order `A..N`) requires configurable `ordered_columns` and dynamic unique-key column indexing (e.g., reconciling remote rows via `Profile URL` in Column C + persistent SQLite `sync_ledger`) alongside `email`, `phone`, and `compact_int` (`14.2K` / `1.5M`) validators.
5. **Desktop Operational Controls (`desktop/screens_execution.py`, `desktop/main_window.py`)**:
   - Execution screen should expose direct, real operational **Cancel**, **Retry Failed Tasks**, and **Export** controls alongside **Start**, **Pause**, and **Resume**, while displaying per-source progress, successful vs. failed records, and recoverable error counts cleanly within the Roomy visual hierarchy.
