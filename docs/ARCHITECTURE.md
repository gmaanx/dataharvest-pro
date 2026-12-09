# DataHarvest Pro — System Architecture & Design Specification

## 1. Executive Overview

**DataHarvest Pro** is a modular, configurable web data extraction and synchronization platform engineered for Python 3.12. The initial deployment target extracts ~70,000 pages/records across four heterogeneous public websites and synchronizes validated, normalized, deduplicated data into Google Sheets with minimal manual intervention.

Because the client's final four production URLs and target schemas are pending discovery, every site-specific assumption is externalized into declarative YAML/JSON `SiteConfig` definitions and pluggable `WebsiteExtractionAdapter` classes.

---

## 2. High-Level Architecture

```mermaid
flowchart TD
    CFG["Declarative SiteConfig (YAML / Dashboard)"] --> DISC["Discovery Module (robots.txt, Sitemaps, Seeds)"]
    DISC --> QUEUE["Persistent SQLite WAL Job Queue"]
    QUEUE --> SCHED["Adaptive Scheduler (AIMD Rate Limiter + Concurrency + Checkpoints)"]

    SCHED -->|"Default: Fast Async HTTP / REST"| HTTPX["HTTPX Pooled Fetcher (ETag / 304)"]
    SCHED -->|"Crawl Spider Mode"| SCRAPY["Scrapy Spider Runner Bridge"]
    SCHED -->|"JS Hydration Required Only"| PW["Playwright Pooled Chromium Fetcher"]

    HTTPX --> ADAPT["Website Extraction Adapters (Selectolax / BS4 / JSON)"]
    SCRAPY --> ADAPT
    PW --> ADAPT

    ADAPT -->|"Discovered Pagination Links"| DISC
    ADAPT -->|"Raw Extracted Items"| NORM["Deterministic Normalization (Non-Fabricating)"]
    NORM --> VAL["Pydantic Schema & Suspicious-Value Validator"]

    VAL -->|"Invalid / Policy Blocked"| QUAR["Failed-Page & Quarantine Recovery Queue"]
    VAL -->|"Valid Record"| DEDUP["SHA-256 Deduplication & Change Detector"]

    DEDUP -->|"Batched Upserts"| DB[("SQLite WAL Storage")]
    DB --> AUDIT["Random Sample Auditor & Quality Reporter"]
    DB --> SHEETS["Idempotent Google Sheets v4 Batch Synchronizer"]
    DB <--> UI["Streamlit Control & Monitoring Dashboard"]
```

---

## 3. Independent Module Responsibilities

| Module | Path | Key Responsibilities |
|---|---|---|
| **Configuration** | `dataharvest/config.py` | Pydantic v2 definitions for `PlatformConfig`, `SiteConfig`, `FieldRule`, `PaginationRule`, and `SheetsSyncConfig`. |
| **Website Discovery** | `dataharvest/discovery.py` | Fetches and caches `robots.txt` (`urllib.robotparser`), enforces `Crawl-delay` and `Disallow` rules, parses XML sitemaps, and canonicalizes discovered URLs. |
| **Fetchers** | `dataharvest/fetchers/` | Connection-reusing `HTTPXFetcher` (primary), `ScrapyBridgeRunner` (Scrapy spider execution), and `PlaywrightFetcher` (invoked strictly when static HTML lacks target content or JS mode is required). |
| **Extraction Adapters** | `dataharvest/adapters/` | Pluggable adapters for Static HTML (`ConfigurableHtmlAdapter`), Paginated HTML tables/listings, REST JSON APIs (`JsonApiAdapter`), and JS-rendered SPAs (`JsSpaAdapter`). Supports both Selectolax (default C-speed parser) and BeautifulSoup. |
| **Persistent Job Queue** | `dataharvest/queue.py` | SQLite WAL-backed URL queue with URL deduplication, priority ordering, lease-based crash recovery, exponential backoff with full jitter, and a dedicated failed-page recovery queue. |
| **Extraction Scheduler** | `dataharvest/scheduler.py` | Per-domain token-bucket + AIMD adaptive rate limiting, `Retry-After` compliance, conditional `If-None-Match` / `If-Modified-Since` incremental skips, and cross-process `START` / `PAUSE` / `RESUME` / `STOP` controls. |
| **Data Normalization** | `dataharvest/normalization.py` | Unicode NFC normalization, HTML entity decoding, whitespace collapsing, currency/number parsing, ISO-8601 UTC date formatting, and canonical URL resolution. Never fabricates missing values (`None` remains `None`). |
| **Data Validation** | `dataharvest/validation.py` | Explicit Pydantic schema validation, configurable type/range/regex checks, and suspicious-value flagging (placeholders like `"N/A"`, `"TBD"`, `"Lorem ipsum"`, negative prices, unstripped HTML). |
| **Deduplication** | `dataharvest/deduplication.py` | Deterministic `record_uid` (SHA-256 over `site_id` + natural key fields) and `content_hash` (SHA-256 over canonical JSON payload) separating no-op exact duplicates from legitimate upstream updates. |
| **Database Storage** | `dataharvest/storage.py` | SQLite in `WAL` mode (`synchronous=NORMAL`, `busy_timeout=10000`) with batched transactional writes (`executemany`), persistent run checkpoints, failed-page quarantine, and streaming CSV export. |
| **Google Sheets Sync** | `dataharvest/sheets_sync.py` | Organizes records into per-site tabs plus a summary sheet using `spreadsheets.values.batchUpdate` and `append`. Tracks `record_uid -> sheet_row_number` for idempotent updates without duplicate rows, with exponential backoff on `429`/`5xx`. |
| **Quality & Auditing** | `dataharvest/quality.py` | Re-verifies random record samples against source pages/ground truth and generates reports separating **Extraction Success Rate** (operational fetch/parse rate) from **Measured Accuracy** (field/record ground-truth verification), **Completeness**, and **Coverage**. |
| **Dashboard (Legacy Preserved)** | `dataharvest/dashboard/app.py` | Preserved Phase 1 Streamlit interface for technical/CLI operators. |
| **Application Services (Phase 2)** | `dataharvest/services/` | Per-user AppData paths (`paths.py`), plain-English error translator (`error_translator.py`), assisted website/field discovery & live sample preview (`website_inspector.py`). |
| **Formula-Safe Exporters (Phase 2)** | `dataharvest/exporters.py` | Neutralizes spreadsheet formula prefixes (`=`, `+`, `-`, `@`) across CSV, write-only streaming Excel (`.xlsx`), and Google Sheets. |
| **Desktop Experience (Phase 2 MVVM)** | `dataharvest/desktop/` | Roomy-inspired dark-first **PySide6** desktop utility (`theme.py`, `icons.py`, `components.py`, `viewmodel.py`, `workers.py`, `screens_setup.py`, `screens_execution.py`, `views_secondary.py`, `main_window.py`). Extraction workers execute strictly on background `QThread` event loops so the Qt UI thread stays responsive (~60 FPS). |

---

## 4. Key Architectural Decisions & Assumptions

1. **Configurable Adapters Pending Final Client Schemas**:
   - Since the client's four real URLs and field definitions are not yet provided, adapters consume a unified normalized record envelope (`external_id`, `title`, `category`, `price`, `currency`, `rating`, `availability`, `updated_at_source`, `detail_url`, `description`, plus arbitrary `attributes: dict[str, Any]`) governed by per-site `FieldRule` lists in YAML/JSON. Adding a real client site requires only authoring a `SiteConfig` block (selectors or JSON paths) or registering a subclass of `WebsiteExtractionAdapter`.
2. **Hierarchy of Extraction Cost**:
   - `JsonApiAdapter` + `HTTPXFetcher` (lowest CPU/bandwidth) -> `ConfigurableHtmlAdapter` + `HTTPXFetcher` + `Selectolax` -> `JsSpaAdapter` + `PlaywrightFetcher` (invoked **only** when static HTML probe fails to yield content or `render_js: auto/always` triggers).
3. **Ethical & Policy Compliance by Construction**:
   - `robots.txt` is checked before enqueueing/fetching any URL.
   - HTTP `401`, `403`, and CAPTCHA challenge signatures (`g-recaptcha`, `cf-turnstile`, `h-captcha`, anti-bot challenge titles) immediately transition the job to `BLOCKED_POLICY` without retries or bypass attempts.
4. **Distinguishing Extraction Success Rate vs. Measured Accuracy**:
   - *Extraction Success Rate* measures pipeline mechanics (`pages fetched & parsed without error / pages attempted`). A faulty CSS selector could yield a 100% extraction success rate while extracting wrong text.
   - *Measured Accuracy* compares stored records directly against re-fetched/parsed source truth (random sample audit) or known ground truth (test harness), reporting exact record-level and field-level match percentages.
