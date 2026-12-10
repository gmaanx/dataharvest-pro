# DataHarvest Pro

**DataHarvest Pro** is a minimalist, Roomy-inspired Windows desktop application and high-throughput Python 3.12 web data extraction platform that collects tens of thousands of public web pages across extensible source adapters and organizes validated data into **Google Sheets**, **Excel (`.xlsx`)**, or **CSV** — without manual copying and pasting, coding, or terminal commands.

![Welcome Resume Screen](docs/screenshots/01b_welcome_resume.png)

---

## Product & Engineering Highlights

- **Roomy-Inspired Native Desktop Experience (`PySide6` MVVM)**:
  - Dark-first, calm, single-task guided workflow across **9 focused screens** (`Welcome` -> `Add Websites` -> `Configure Extraction` -> `Data Preview` -> `Output Destination` -> `Review & Confirm` -> `Extraction in Progress` -> `Results Review` -> `Completion`) plus **Data Explorer**, **Previous Projects**, **Settings**, and **Safe Technical Diagnostics**.
  - Functional real-time operational controls (**Start**, **Pause**, **Resume**, **Cancel**, **Retry failed tasks**, and live **Export**), per-source progress bars, successful/failed/recoverable counters, and a one-click **14-column profile preset**.
- **High-Speed Streaming Extraction Engine (`1,055–1,250 pages/sec` Synthetic Benchmark)**:
  - Bounded asynchronous streaming worker pool (`HTTPX` + C-accelerated `aiohttp` keep-alive connection pool + `Selectolax` Lexbor HTML5 C parser + background threaded SQLite WAL batch flusher + bounded in-memory `record_uid` dedup index).
  - Verified linear `O(N)` scaling across **`1,000` (`0.95s`), `10,000` (`8.00s`), `70,000` (`56.87s` — `6.78x` faster than baseline), and `160,000` (`128.15s`, `183.9 MB` peak RAM) distinct HTTP pages**, plus optional `Scrapy` spider execution and pooled headless `Playwright` Chromium strictly when client-side JS rendering is required.
  - Strictly enforces `robots.txt` (`Disallow` + integer/fractional `Crawl-delay`), adaptive AIMD + token-bucket rate limiting (`Retry-After`), and halts on `401`/`403` login walls or CAPTCHAs (`BLOCKED_POLICY`) **without ever attempting bypasses**.
- **Extensible Source Adapter Architecture & Client 14-Column Schema**:
  - Includes three independent source adapters (`SourceAlphaDirectoryAdapter` HTML directory/details, `SourceBetaApiAdapter` cursor-paginated REST JSON API, `SourceGammaHybridAdapter` sitemap + HTML/JSON-LD hybrid) plus declarative `ConfigurableHtmlAdapter`, `JsonApiAdapter`, and `JsSpaAdapter`. Adding a 4th+ source (`AdapterRegistry.register(...)`) requires **zero modifications** to `ExtractionPipeline` or `StorageEngine`.
  - Preserves the client's exact 14-column schema and column order (`Source Website`, `City`, `Profile URL`, `Name`, `Email`, `Phone Number`, `Personal Website`, `OnlyFans Link`, `OnlyFans Likes`, `Instagram Link`, `Instagram Followers`, `Other Social Links`, `Other Profile Data`, `Date Scraped`), verified across **70,000 synthetic rows (`980,000 / 980,000` verified cells)**.
- **5-State Data Integrity & Non-Fabrication Guarantee**:
  - Explicitly classifies every field as `present`, `missing`, `unavailable` (`Private`, `Unavailable`, `N/A`, `TBD`), `invalid` (malformed optional values safely cleared without fabricating data), or `failed` (isolated sub-parser failure), and reconciles `processed == inserted + updated + skipped_duplicate + failed_validation` per source in SQLite WAL.
- **Universal Streaming Data Intake, Schema Mapping & Verified Delivery Packages (Phase 5)**:
  - Drag-and-drop multi-file importer supporting **CSV, TSV, XLSX (multi-sheet), JSON, and JSONL** with automatic encoding/delimiter/header/type detection, sample preview, reusable JSON mapping presets, restricted-PII safeguards, and checkpointed pause/resume (`6,526–6,821 rows/sec` across `1k`–`160k` records).
  - Generates an independently verified **7-artifact Delivery Package** (`final_verified_spreadsheet.xlsx`, `backup_records.csv`, `DATA_QUALITY_REPORT.md`, `COVERAGE_SUMMARY.md`, `PROCESSING_SUMMARY.md`, `KNOWN_LIMITATIONS.md`, and `delivery_manifest.json` with SHA-256 checksums, post-write row/column checks, and production-purity validation).
- **Idempotent Google Sheets Sync, Worksheet Selection, Payload Batching & Fail-Safe Local Exports**:
  - Supports exact 14-column worksheet headers (`A..N`), guided **Target worksheet** selection/creation, payload-byte & row-count batch chunking, sliding-window per-minute write quota pacing, remote key-column reconciliation (`Profile URL` / `record_uid` via `sync_ledger`) surviving ambiguous connection drops with `0.00%` duplicate rows, formula-injection sanitization (`=`, `+`, `-`, `@`), and automatic verified local fallback packages so zero records are lost if Google Sheets is unavailable.

---

## Screenshots

| Screen | Preview |
|---|---|
| **Welcome (First-Run Empty State)** | ![Welcome Empty](docs/screenshots/01_welcome_empty.png) |
| **Add Websites & Policy Check** | ![Add Websites](docs/screenshots/02_add_websites.png) |
| **Universal Data Intake, Preview & Schema Mapping** | ![Import Data](docs/screenshots/02b_import_data.png) |
| **Assisted Field Configuration & 14-Column Preset** | ![Configure Fields](docs/screenshots/03_configure_extraction.png) |
| **Live Representative Data Preview** | ![Data Preview](docs/screenshots/04_data_preview.png) |
| **Guided Output Destination** | ![Output Destination](docs/screenshots/05_output_destination.png) |
| **Extraction in Progress (Real Operational Controls)** | ![Progress](docs/screenshots/07_extraction_in_progress.png) |
| **Plain-English Friendly Error State** | ![Friendly Error](docs/screenshots/07b_friendly_error_state.png) |
| **Results Review & Accuracy Audit** | ![Results Review](docs/screenshots/08_results_review.png) |
| **Completion State** | ![Completion](docs/screenshots/09_completion.png) |
| **Database-Paginated Data Explorer** | ![Data Explorer](docs/screenshots/10_data_explorer.png) |

---

## Documentation & Reports Index

### Customer & Operations Guides (Non-Technical)
- [Customer Quick-Start & User Guide (`docs/customer/QUICK_START_GUIDE.md`)](docs/customer/QUICK_START_GUIDE.md)
- [Google Sheets Setup Guide (`docs/customer/GOOGLE_SHEETS_SETUP_GUIDE.md`)](docs/customer/GOOGLE_SHEETS_SETUP_GUIDE.md)
- [Troubleshooting Guide (`docs/customer/TROUBLESHOOTING_GUIDE.md`)](docs/customer/TROUBLESHOOTING_GUIDE.md)
- [Known Limitations & Operational Disclosures (`docs/customer/KNOWN_LIMITATIONS.md`)](docs/customer/KNOWN_LIMITATIONS.md)
- Synthetic Demonstration Workbooks:
  - Client 14-Column Profile Schema Workbook: [`examples/client_14col_demo_spreadsheet.xlsx`](examples/client_14col_demo_spreadsheet.xlsx) & [`examples/client_14col_demo_sample.csv`](examples/client_14col_demo_sample.csv)
  - Multi-Source Product Catalog Sample: [`examples/example_output_spreadsheet.xlsx`](examples/example_output_spreadsheet.xlsx) & [`examples/demo_dataset_sample.csv`](examples/demo_dataset_sample.csv)

### Engineering, Benchmarks & Acceptance Reports
- [Phase 5 Data Intake & Delivery Readiness Report (`PHASE5_DELIVERY_READINESS_REPORT.md`)](PHASE5_DELIVERY_READINESS_REPORT.md)
- [Phase 4 Live Integration & Production Validation Report (`LIVE_INTEGRATION_REPORT.md`)](LIVE_INTEGRATION_REPORT.md)
- [Client 14-Column Schema & 70,000-Row Acceptance Report (`docs/CLIENT_SCHEMA_ACCEPTANCE_REPORT.md`)](docs/CLIENT_SCHEMA_ACCEPTANCE_REPORT.md)
- [Multi-Scale Performance Benchmark Report — 1k / 10k / 70k / 160k Pages & Before/After Comparison (`docs/BENCHMARK_REPORT.md`)](docs/BENCHMARK_REPORT.md)
- [Automated Test Suite Report (`docs/AUTOMATED_TEST_REPORT.md`)](docs/AUTOMATED_TEST_REPORT.md)
- [System Architecture & Technical Documentation (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)
- [Phase 3 System Audit (`docs/PHASE3_SYSTEM_AUDIT.md`)](docs/PHASE3_SYSTEM_AUDIT.md) & [Phase 1 Audit (`docs/PHASE1_AUDIT.md`)](docs/PHASE1_AUDIT.md)
- [Visual Design Decisions (`docs/VISUAL_DESIGN_DECISIONS.md`)](docs/VISUAL_DESIGN_DECISIONS.md), [`DESIGN.md`](DESIGN.md) & [`PRODUCT.md`](PRODUCT.md)

---

## Installation, Testing & Benchmarking Instructions

```powershell
# 1. Create Python 3.12 virtual environment & install dependencies
py -3.12 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\playwright.exe install chromium   # Optional: required only for JS-rendered SPA sites

# 2. Launch the Desktop Application
.\.venv\Scripts\python.exe run_desktop.py

# 3. Launch directly in Interactive Synthetic Demo Mode (no credentials or external traffic)
.\.venv\Scripts\python.exe run_desktop.py --demo

# 4. Run full automated Pytest suite (36 unit, integration, intake, desktop, fault-tolerance & 70k acceptance tests)
.\.venv\Scripts\pytest.exe -v

# 5. Run reproducible multi-scale benchmarks (1k–160k web crawl & 1k–160k intake/delivery)
.\.venv\Scripts\python.exe scripts/benchmark_phase3_scale.py --scales 1000,10000,70000,160000
.\.venv\Scripts\python.exe scripts/benchmark_phase5_intake.py

# 6. Build portable Windows executable (dist\DataHarvestPro\DataHarvestPro.exe) & install shortcuts
.\.venv\Scripts\python.exe packaging/build_windows.py
powershell -ExecutionPolicy Bypass -File packaging/install_windows.ps1
```

*(The legacy Phase 1 technical Streamlit dashboard also remains preserved at `.\.venv\Scripts\streamlit.exe run dataharvest/dashboard/app.py`.)*
