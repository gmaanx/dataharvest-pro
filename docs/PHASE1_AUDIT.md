# Phase 1 System Audit & Baseline Assessment

## 1. Verified Phase 1 Capabilities (Preserved)
- **Extraction Engine (`dataharvest/pipeline.py`, `fetchers/`, `adapters/`)**:
  - Async connection-reusing `HTTPXFetcher` with `ETag` / `If-None-Match` (`HTTP 304`).
  - `ConfigurableHtmlAdapter` (`Selectolax` Lexbor HTML5 C parser + `BeautifulSoup`), `JsonApiAdapter`, `JsSpaAdapter`.
  - Pooled headless `PlaywrightFetcher` invoked strictly when static HTML lacks hydrated records.
  - Isolated `Scrapy` spider bridge (`scrapy_runner.py`).
- **Compliance, Queue & Storage (`discovery.py`, `queue.py`, `scheduler.py`, `storage.py`)**:
  - `robots.txt` (`Disallow` + integer/fractional `Crawl-delay`), `401`/`403`/CAPTCHA detection (`BLOCKED_POLICY`).
  - Token-bucket + AIMD adaptive rate limiting honoring `Retry-After`.
  - SQLite WAL persistent job queue, lease crash recovery, batched upserts, pause/resume/stop control signals, streaming CSV export.
- **Quality & Sheets Sync (`normalization.py`, `validation.py`, `deduplication.py`, `quality.py`, `sheets_sync.py`)**:
  - Non-fabricating normalization, Pydantic v2 validation, suspicious-value detection, SHA-256 deduplication, random-sample live source auditing, and Google Sheets v4 batch updates.
- **Baseline Automated Tests & Benchmarks**:
  - `16 / 16` Pytest tests passing (`39.09s`).
  - 70,000 ground-truth records across 4 mock websites extracted in `18.52s` (`3,780.3 records/sec`, `100.00%` ground-truth accuracy, `+69.40 MB` RSS delta).
  - Existing Streamlit dashboard (`dataharvest/dashboard/app.py`) preserved intact for backward compatibility.

## 2. Customer Experience & Architectural Gaps Addressed in Phase 2
1. **Customer-Facing Desktop Interface**: Streamlit is developer-centric and requires a terminal/browser. Phase 2 introduces a native **PySide6** desktop utility (`dataharvest/desktop/`) built around a 9-screen guided workflow inspired by **Roomy**, keeping workers strictly off the UI thread.
2. **Spreadsheet Safety & `.xlsx` Support**: Untrusted web strings starting with `=`, `+`, `-`, `@` could trigger spreadsheet formula execution. Phase 2 adds formula-injection sanitization across CSV, Excel `.xlsx` (`openpyxl` write-only streaming), and Google Sheets, plus custom column rename/visibility mappings.
3. **Google Sheets Ledger & Ambiguous Failure Reconciliation**: Adds a persistent `sync_ledger` table, pre-sync 10M-cell capacity checks, multi-worksheet overflow splitting, and remote Column-A reconciliation after ambiguous mid-flight network timeouts.
4. **Assisted Setup, Preview & Structure-Drift Protection**: Adds pre-flight URL accessibility/policy checking, assisted field discovery on sample pages, interactive pre-run sample preview & approval, disk-space guards, and runtime structure-drift detection when repeated empty/invalid pages signal a changed website layout.
5. **Plain-English Error Handling & Windows Packaging**: Adds a customer-friendly error translator (keeping redacted technical traces in a separate Diagnostics dialog), an accelerated `--demo` mode + `--shots` visual verification harness, and a tested portable Windows `.exe` build via PyInstaller.
