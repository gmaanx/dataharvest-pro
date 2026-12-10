# DataHarvest Pro — Verified Multi-Scale Performance Benchmark Report

- **Executed At (UTC)**: `2026-12-10T01:26:36Z`
- **Runtime**: Python `3.12.0` on Windows (`win32`, 64-bit)
- **Architecture**: Bounded Async Streaming Worker Pool (`HTTPX` persistent keep-alive pool) + `Selectolax` Lexbor C HTML5 parser + Background Threaded SQLite WAL Batch Flusher + Bounded In-Memory UID Dedup Cache
- **Schema**: Client 14-Column Profile Schema (`Source Website` .. `Date Scraped`) across 3 independent source adapters (`SourceAlphaDirectoryAdapter`, `SourceBetaApiAdapter`, `SourceGammaHybridAdapter`)

> **Important Scope Note**: All throughput figures below were measured reproducibly against local synthetic HTTP servers (`1` distinct HTTP request and `1` 14-column record per page). Real-world external website completion times are governed by target server latency, network geography, `robots.txt` `Crawl-delay` directives, and polite per-domain rate limits — synthetic local throughput must never be extrapolated as guaranteed live-site speed.

---

## 1. Phase 3 Multi-Scale Synthetic Benchmarks (`1,000` / `10,000` / `70,000` / `160,000` Pages)

Each run discovers, fetches, parses, normalizes, validates, deduplicates, checkpoints, and writes `N` distinct HTTP pages across 3 independent source adapters into SQLite WAL, then synchronizes all `N` validated 14-column rows into worksheet tabs and measures crash-recovery latency.

| Pages (`N`) | Total Time | Pages / sec | Fetch `p50` / `p95` | Peak RAM (Delta) | Mean CPU | DB Write Throughput | Sheets Sync Throughput | Recovery Time | Completeness | Duplicate Rate |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1,000** | `0.95 s` | **`1,055.4 /s`** | `36.8 / 77.0 ms` | `105.4 MB` (`+24.4 MB`) | `98.7%` | `20,791 rows/s` | `15,228 rows/s` (`0.07s`) | `1.1 ms` | `100.00%` | `0.00%` |
| **10,000** | `8.00 s` | **`1,250.2 /s`** | `28.6 / 47.8 ms` | `110.9 MB` (`+12.8 MB`) | `102.9%` | `27,890 rows/s` | `14,828 rows/s` (`0.67s`) | `0.7 ms` | `100.00%` | `0.00%` |
| **70,000** | `56.87 s` | **`1,230.8 /s`** | `26.6 / 44.8 ms` | `140.5 MB` (`+29.7 MB`) | `103.4%` | `23,604 rows/s` | `7,896 rows/s` (`8.87s`) | `2.0 ms` | `100.00%` | `0.00%` |
| **160,000** | `128.15 s` | **`1,248.6 /s`** | `25.4 / 42.6 ms` | `183.9 MB` (`+45.1 MB`) | `102.7%` | `35,337 rows/s` | `8,439 rows/s` (`18.96s`) | `3.2 ms` | `100.00%` | `0.00%` |

---

## 2. Before-vs-After Optimization Comparison (Baseline Stop-and-Wait vs. Streaming Engine)

| Workload (`1` HTTP Request / Page) | Baseline Engine (Phase 2) | Optimized Streaming Engine (Phase 3) | Measured Improvement |
|---|---:|---:|---:|
| **1,000 Individual HTTP Pages** | `6.191 s` (`161.5 pages/sec`) | **`0.947 s` (`1,055.4 pages/sec`)** | **`6.53x` faster** |
| **70,000 Individual HTTP Pages** | `385.497 s` (`181.6 pages/sec`) | **`56.872 s` (`1,230.8 pages/sec`)** | **`6.78x` faster** (`328.6s` saved) |

### Key Engineering Optimizations Behind the Speedup
1. **Bounded Streaming Async Worker Pool (`pipeline.py`)**: Replaced stop-and-wait `asyncio.gather` batch barriers with persistent worker coroutines fed by a bounded `asyncio.Queue`, eliminating tail-latency stalls and coroutine allocation churn across 160,000 pages.
2. **Overlapped Background SQLite WAL Commits (`asyncio.to_thread`)**: Decoupled batched SQLite WAL persistence (`complete_many`, `write_processed_batch`, `source_reconciliation`, `save_checkpoints_batch`) from the async network/Lexbor HTML parsing loop.
3. **Bounded In-Memory `record_uid` Dedup Index (`storage.py`)**: Eliminated hundreds of per-batch `SELECT ... WHERE record_uid IN (...)` round-trips up to 300,000 rows while maintaining an automatic SQL fallback cap.
4. **Fast-Path ISO-8601 Date & O(1) Permissive `robots.txt` Checks (`normalization.py`, `discovery.py`)**: Bypassed slow `dateutil` parsing on canonical `YYYY-MM-DD` dates and cached permissive `robots.txt` policies per origin.
5. **Bounded Reservoir Latency Sampling**: Capped latency telemetry memory to `10,000` unbiased reservoir samples (`< 80 KB`) regardless of crawl volume.

---

## 3. Preserved Heterogeneous 4-Website + Browser & Desktop UI Responsiveness Benchmarks

- **70,000 Ground-Truth Multi-Record Crawl Across 4 Sites (including 3,000 Playwright Chromium JS SPA records)**: `~20.9 s` end-to-end (`100.00%` record & field accuracy across `490,000` field checks).
- **70,000-Row Client 14-Column Schema E2E Acceptance Suite (3 Independent Sources + Dedup + Sheets Sync + CSV/XLSX Export)**: Verified `980,000 / 980,000` cells (`100.00%` accuracy, `0.00%` duplicate output rate).
- **Desktop UI Thread Responsiveness Under Load** (`10,000` records extracted concurrently in `ExtractionRunWorker`): `p50 = 16.33 ms` (~60 FPS), `p95 = 31.69 ms` (`< 50 ms` responsiveness target verified).
