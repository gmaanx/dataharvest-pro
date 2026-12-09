# DataHarvest Pro

**DataHarvest Pro** is a minimalist, Roomy-inspired Windows desktop application and high-throughput Python 3.12 web data extraction platform that collects tens of thousands of public web pages and organizes validated data into **Google Sheets**, **Excel (`.xlsx`)**, or **CSV** — without manual copying and pasting, coding, or terminal commands.

![Welcome Resume Screen](docs/screenshots/01b_welcome_resume.png)

---

## Product Highlights

- **Roomy-Inspired Native Desktop Experience (`PySide6` MVVM)**:
  - Dark-first, calm, single-task guided workflow across **9 focused screens** (`Welcome` -> `Add Websites` -> `Configure Extraction` -> `Data Preview` -> `Output Destination` -> `Review & Confirm` -> `Extraction in Progress` -> `Results Review` -> `Completion`) plus **Data Explorer**, **Previous Projects**, **Settings**, and **Safe Technical Diagnostics**.
  - Custom anti-aliased `QPainter` cards, authored 2x HiDPI vector line icons, smooth `160–220ms` progress/counter animations, Windows 10/11 immersive dark title bar, and non-blocking `QThread` extraction workers (`16.3 ms` `p50` UI frame interval under 10,000-record background load).
- **High-Speed, Policy-Compliant Extraction Engine**:
  - Prioritizes lightweight HTTP & JSON APIs (`HTTPX` connection pooling + `Selectolax` Lexbor HTML5 C parser at **~3,967 records/sec** on synthetic benchmarks), supports `Scrapy` spiders, and escalates to pooled headless `Playwright` Chromium **only when client-side JavaScript rendering is required**.
  - Enforces `robots.txt` (`Disallow` + integer/fractional `Crawl-delay`), adaptive AIMD + token-bucket rate limiting (`Retry-After`), and halts on `401`/`403` login walls or CAPTCHAs (`BLOCKED_POLICY`) **without ever attempting bypasses**.
- **Data Integrity, Structure-Drift Guard & Plain-English Transparency**:
  - Explicit **Pydantic v2** schemas and deterministic normalization that **never fabricates missing data** (`None` remains `None`; placeholders like `"N/A"` or `"TBD"` are flagged without inventing `0.0`).
  - Pre-run live representative sample preview & approval, runtime website structure-change / empty-result circuit breaker, disk-space safety pause, and plain-English error guidance.
  - Distinguishes operational **Processed Pages** from **Validated Unique Records**, **Synchronized Records**, and **Audited Accuracy** (verified via live random-sample source re-fetching or ground-truth checks).
- **Idempotent Google Sheets Sync & Formula-Safe `.xlsx` / `.csv` Exports**:
  - Persistent SQLite WAL `sync_ledger` reconciles remote Column A `record_uid`s even after ambiguous mid-flight connection drops — zero duplicate rows, existing customer data preserved, 10M-cell capacity pre-check, and multi-tab overflow splitting.
  - Neutralizes untrusted spreadsheet formula prefixes (`=`, `+`, `-`, `@`) across Google Sheets, streaming Excel `.xlsx`, and CSV.

---

## Screenshots

| Screen | Preview |
|---|---|
| **Welcome (First-Run Empty State)** | ![Welcome Empty](docs/screenshots/01_welcome_empty.png) |
| **Add Websites & Policy Check** | ![Add Websites](docs/screenshots/02_add_websites.png) |
| **Assisted Field Configuration** | ![Configure Fields](docs/screenshots/03_configure_extraction.png) |
| **Live Representative Data Preview** | ![Data Preview](docs/screenshots/04_data_preview.png) |
| **Guided Output Destination** | ![Output Destination](docs/screenshots/05_output_destination.png) |
| **Extraction in Progress** | ![Progress](docs/screenshots/07_extraction_in_progress.png) |
| **Plain-English Friendly Error State** | ![Friendly Error](docs/screenshots/07b_friendly_error_state.png) |
| **Results Review & Accuracy Audit** | ![Results Review](docs/screenshots/08_results_review.png) |
| **Completion State** | ![Completion](docs/screenshots/09_completion.png) |
| **Database-Paginated Data Explorer** | ![Data Explorer](docs/screenshots/10_data_explorer.png) |

---

## Documentation Index

### Customer Guides (Non-Technical)
- [Customer Quick-Start Guide](docs/customer/QUICK_START_GUIDE.md)
- [Google Sheets Setup Guide](docs/customer/GOOGLE_SHEETS_SETUP_GUIDE.md)
- [Troubleshooting Guide](docs/customer/TROUBLESHOOTING_GUIDE.md)
- [Known Limitations & Operational Disclosures](docs/customer/KNOWN_LIMITATIONS.md)
- Example Deliverables: [`examples/example_output_spreadsheet.xlsx`](examples/example_output_spreadsheet.xlsx) and [`examples/demo_dataset_sample.csv`](examples/demo_dataset_sample.csv)

### Developer & Architecture Documentation
- [System Architecture (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)
- [Phase 1 System Audit (`docs/PHASE1_AUDIT.md`)](docs/PHASE1_AUDIT.md)
- [Visual Design & Visual QA Decisions (`docs/VISUAL_DESIGN_DECISIONS.md`)](docs/VISUAL_DESIGN_DECISIONS.md)
- [Design System Tokens (`DESIGN.md`)](DESIGN.md) & [Product Brief (`PRODUCT.md`)](PRODUCT.md)
- [Verified 70,000-Scale & Phase 2 Benchmark Report (`docs/BENCHMARK_REPORT.md`)](docs/BENCHMARK_REPORT.md)

---

## Running from Source & Building the Windows Package

```powershell
# 1. Create Python 3.12 virtual environment & install dependencies
py -3.12 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\playwright.exe install chromium   # Optional: required only for JS-rendered SPA sites

# 2. Launch the Desktop Application
.\.venv\Scripts\python.exe run_desktop.py

# 3. Launch directly in Interactive Synthetic Demo Mode (no credentials or external traffic)
.\.venv\Scripts\python.exe run_desktop.py --demo

# 4. Regenerate Visual QA screenshots across all screens
.\.venv\Scripts\python.exe run_desktop.py --shots docs/screenshots

# 5. Build portable Windows executable (dist\DataHarvestPro\DataHarvestPro.exe) & install shortcuts
.\.venv\Scripts\python.exe packaging/build_windows.py
powershell -ExecutionPolicy Bypass -File packaging/install_windows.ps1

# 6. Run full automated Pytest suite (Phase 1 + Phase 2 desktop & engine tests)
.\.venv\Scripts\pytest.exe -v
```

*(The legacy Phase 1 technical Streamlit dashboard also remains preserved at `.\.venv\Scripts\streamlit.exe run dataharvest/dashboard/app.py`.)*
