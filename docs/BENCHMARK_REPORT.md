# DataHarvest Pro — Verified 70,000-Scale Performance Benchmark Report

- **Executed At (UTC)**: `2026-12-09T10:19:49Z`
- **Runtime**: Python `3.12.0` on Windows (`win32`, 64-bit)
- **Database Engine**: SQLite WAL (`synchronous=NORMAL`, batched transactions)
- **HTML Parser**: Selectolax (`LexborHTMLParser` C HTML5 engine)
- **JS Engine**: Playwright Headless Chromium (invoked strictly for Mock Site 4 SPA pages)

---

## 1. Benchmark A — 70,000 Ground-Truth Records Across All 4 Mock Websites + Google Sheets Batch Sync

Extracts **70,000 unique ground-truth records** across Static HTML (`20,000`), Paginated HTML (`22,000`), Cursor JSON API (`25,000`), and Playwright JS-Rendered SPA (`3,000`) plus `160` injected cross-page duplicate appearances, validates every field against Pydantic schemas, audits against all 70,000 ground-truth records (490,000 field comparisons), synchronizes all 70,000 rows to Google Sheets tabs, and exports a 70,000-row CSV.

| Metric | Measured Result |
|---|---|
| **Unique Valid Records Stored** | `70,000` |
| **Duplicates Detected & Skipped** | `160` |
| **Pages Fetched** | `1,124` (Playwright JS renders: `31`) |
| **End-to-End Crawl Wall Time** | `18.517 s` |
| **Record Extraction Throughput** | `3,780.3 records/sec` |
| **Page Throughput (Mixed + Playwright)** | `60.7 pages/sec` |
| **Fetch Latency (p50 / p95 / p99)** | `11.583 ms` / `652.207 ms` / `1,338.261 ms` |
| **Process Memory (Baseline -> Peak RSS)** | `160.56 MB` -> `229.96 MB` (Delta: `+69.40 MB`) |
| **Extraction Success Rate** | `100.00%` |
| **Measured Ground-Truth Accuracy (70,000 records)** | `100.00%` record / `100.00%` field |
| **Google Sheets 70,000-Row Batch Sync** | `3.145 s` (`22,255.3 rows/sec`, `25` batched API calls) |
| **70,000-Row Streaming CSV Export** | `1.223 s` (`57,222.2 rows/sec`) |

---

## 2. Benchmark B — 70,000 Distinct Individual HTTP Pages Stress Benchmark

Fetches, parses, normalizes, validates, deduplicates, checkpoints, and writes **70,000 individual HTTP pages** (`1` record per page = `70,000` distinct HTTP requests across Static HTML and JSON API endpoints) end-to-end into SQLite WAL inside a single local Python process hosting both the async server and extraction client.

| Metric | Measured Result |
|---|---|
| **Distinct HTTP Pages Succeeded** | `70,000 / 70,000` (`0` failed) |
| **Unique Valid Records Stored** | `70,000` |
| **Total Wall-Clock Time** | `385.497 s` (~6.4 min) |
| **Sustained HTTP Page Throughput** | `181.6 pages/sec` (~653,760 pages/hour) |
| **HTTP Fetch Latency (Mean / p50 / p95 / p99)** | `568.206 ms` / `481.062 ms` / `1,483.467 ms` / `2,378.357 ms` |
| **Process Memory (Baseline -> Peak RSS)** | `252.99 MB` -> `273.84 MB` (Delta: `+20.85 MB`) |

---

## 3. Phase 2 Comparative Benchmarks — HTTP vs. Browser Extraction & Desktop UI Responsiveness

Executed via `scripts/benchmark_phase2.py` (raw JSON telemetry in `docs/phase2_benchmark_results.json`):

| Mode | Workload | Wall Time | Pages/sec | Records/sec | Fetch Latency (`p50` / `p95`) | Mean CPU | RSS Memory Delta | SQLite Disk |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **Lightweight HTTP Only** (`HTTPX` + `Selectolax` + JSON API) | `20,000` records (`343` pages, `0` JS renders) | `5.042 s` | `68.0` | `3,966.8` | `13.82 ms` / `721.09 ms` | `98.2%` | `+38.69 MB` (`181.40 MB` peak) | `12.91 MB` |
| **Browser Only** (`Playwright` Headless Chromium JS SPA) | `2,000` records (`21` SPA pages, `21` JS renders) | `3.244 s` | `6.5` | `616.5` | `52.88 ms` / `88.71 ms` | `31.0%` | `+3.79 MB` (`180.20 MB` peak) | `1.18 MB` |

- **Desktop UI Thread Responsiveness Under Load** (`10,000` records extracted concurrently in `ExtractionRunWorker` while a 60 FPS `16 ms` Qt main-thread heartbeat ran on `MainWindow`):
  - `176` UI event-loop samples captured
  - **`p50` frame interval**: `16.33 ms` (~60 FPS)
  - **`p95` frame interval**: `31.69 ms` (`< 50 ms` responsiveness target verified)

---

## 4. Issues Discovered & Resolved During Testing and Benchmarking

1. **Selectolax 1.0 Backend Deprecation**: Migrated HTML adapter from deprecated Modest backend (`selectolax.parser.HTMLParser`) to the modern HTML5 C engine (`selectolax.lexbor.LexborHTMLParser`).
2. **Signed Currency Prefix Normalization**: Fixed `normalize_float` to parse minus signs appearing *before* currency symbols (`-$15.00`, `-USD 15.00`) as well as parenthesized accounting negatives (`($15.00)`).
3. **Fractional `robots.txt` `Crawl-delay` Support**: Added fractional float parser fallback alongside Python stdlib `urllib.robotparser` (which truncates/ignores sub-second float delays like `Crawl-delay: 0.05`).
4. **Pause Signal Persistence Across Worker Invocations**: Preserved `PAUSE` control state in `StorageEngine.create_or_resume_run` until an explicit `RUN` resume signal is sent.
5. **Pagination Priority Starvation & Cache-Probe Overhead**: Equalized pagination discovery priority (`priority=10`) with sitemap seeds and fast-pathed empty `url_http_cache` probes, accelerating the 4-site 70,000-record crawl by **29%** (`25.91s` -> `18.52s`).
6. **Windows Log File Handle Release**: Added `close_structured_logger` to deterministically flush and close `FileHandler` descriptors on `ExtractionPipeline.close()`.
