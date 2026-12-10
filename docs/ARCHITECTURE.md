# DataHarvest Pro — System Architecture & Technical Documentation

## 1. Executive Overview

**DataHarvest Pro** is a modular, production-oriented web data extraction and synchronization platform built on Python 3.12, SQLite WAL, and PySide6. It processes `70,000` to `160,000+` pages across independent source adapters with bounded memory (`~140–184 MB` peak RSS), reconciles every processed record and field state deterministically, and synchronizes validated rows into Google Sheets (with automatic Excel `.xlsx` and `.csv` fail-safe fallbacks).

All development, testing, and demonstration fixtures use strictly **synthetic, non-identifying RFC 2606 / RFC 6761 datasets** (`.example.invalid`, `.example.org`, `+1 (555) 01xx`).

---

## 2. Streaming Extraction & Synchronization Architecture

```mermaid
flowchart TD
    CFG["Declarative SiteConfig / 14-Column Client Schema"] --> DISC["DiscoveryManager (Cached robots.txt, Crawl-delay, Sharded Sitemaps)"]
    DISC --> QUEUE["Persistent SQLite WAL Job Queue (Covering Order Index + Lease Recovery)"]
    QUEUE -->|"Low-Watermark Batch Lease"| POOL["Bounded Async Streaming Worker Pool (Adaptive AIMD Rate Limiter)"]

    POOL -->|"Default: Pooled Keep-Alive HTTP"| HTTP["HTTPX / C-Accelerated aiohttp Keep-Alive Fetcher (ETag / 304)"]
    POOL -->|"Crawl Spider Mode"| SCRAPY["Scrapy Spider Runner Bridge"]
    POOL -->|"JS Hydration Required Only"| PW["Playwright Pooled Chromium Fetcher"]

    HTTP --> ADAPT["Extensible Source Adapters (Alpha HTML / Beta JSON API / Gamma Hybrid JSON-LD / 4th+ Custom)"]
    SCRAPY --> ADAPT
    PW --> ADAPT

    ADAPT -->|"Discovered Pagination / Detail URLs"| QUEUE
    ADAPT -->|"RawExtractedRecord + failed_fields"| NORM["5-State Deterministic Normalizer (present / missing / unavailable / invalid / failed)"]
    NORM --> VAL["Pydantic Schema & Constraint Validator (Non-Fabricating)"]

    VAL -->|"Threaded Batch Flusher"| DB[("SQLite WAL Storage + In-Memory UID Dedup Cache + Source Reconciliation Ledger")]
    DB --> AUDIT["QualityAnalyzer & Random Sample Auditor"]
    DB --> SHEETS["Quota-Aware Google Sheets v4 Synchronizer (Sync Ledger + Column Reconciliation)"]
    SHEETS -->|"Automatic Outage Fallback"| EXPORT["Streaming Formula-Safe Excel (.xlsx) & CSV Exporters"]
    DB <--> DESKTOP["Roomy-Inspired PySide6 MVVM Desktop App (QThread Non-Blocking UI)"]
```

---

## 3. Core Engineering Subsystems

| Subsystem | Module Path | Technical Design |
|---|---|---|
| **Configuration & Client Schema** | `dataharvest/config.py`, `dataharvest/schema_client.py` | Pydantic v2 models supporting `str`, `int`, `compact_int` (`14.5K`/`1.25M`), `float`, `bool`, `url`, `email`, `phone`, `iso_date`, per-field `on_invalid` policies (`reject_record` vs `nullify_field`), and exact 14-column ordering (`CLIENT_14_COLUMNS`). |
| **Extensible Source Adapters** | `dataharvest/adapters/base.py`, `client_sources.py`, `registry.py` | `WebsiteExtractionAdapter` contract providing `access_limits`, `discover_initial_urls`, `parse`, `post_process_record`, `detect_structure_change`, independent error counters (`record_source_error`), and `serialize_checkpoint` / `restore_checkpoint`. Registering a 4th+ source via `AdapterRegistry.register(key, cls)` requires zero edits to `pipeline.py` or `storage.py`. |
| **Persistent Job Queue** | `dataharvest/queue.py` | SQLite WAL `job_queue` with composite index `(run_id, status, priority, job_id)` eliminating temp B-tree sorts at 160k+ rows, exponential backoff with jitter (`RETRY_WAIT`), crash-safe lease recovery (`recover_stale_leases`), and failed-page requeueing (`requeue_failed_pages`). |
| **Streaming Pipeline** | `dataharvest/pipeline.py` | Bounded async worker pool (`asyncio.Queue`) with low-watermark batch job leasing and `asyncio.to_thread` SQLite WAL batch flushing so HTTP I/O and Lexbor HTML5 parsing overlap continuously with disk persistence, plus bounded 10,000-sample reservoir latency tracking. |
| **5-State Field Integrity & Storage** | `dataharvest/normalization.py`, `validation.py`, `storage.py` | Never fabricates missing values. Every field is classified into `present`, `missing`, `unavailable`, `invalid`, or `failed`. `source_reconciliation` enforces `records_processed == records_inserted + records_updated + records_skipped_duplicate + records_failed_validation` per source. Bounded in-memory `_uid_index` (`<= 300k` rows) eliminates per-batch `SELECT` dedup queries. |
| **Google Sheets Sync & Fallbacks** | `dataharvest/sheets_sync.py`, `exporters.py` | Supports exact 14-column layout (`include_metadata_columns=False`, `ordered_columns`, `unique_key_column="Profile URL"`), reconciling remote Column `C` URLs deterministically to `record_uid` via `sync_ledger`. Enforces 10M-cell capacity checks, sliding-window per-minute quota pacing, formula-injection escaping (`'` prefix on `=`, `+`, `-`, `@`), and `sync_all_with_fallback` automatic `.xlsx` + `.csv` preservation during API outages. |
| **Desktop MVVM UI** | `dataharvest/desktop/` | Roomy-inspired dark-first PySide6 desktop interface with real non-blocking `Start`, `Pause`, `Resume`, `Cancel`, `Retry failed tasks`, and live `Export` controls, per-source progress cards, recoverable error counts, and database-paginated `DataExplorerView`. |
