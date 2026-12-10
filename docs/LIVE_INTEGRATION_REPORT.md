# DataHarvest Pro — Phase 4 Live Integration & Production Validation Report

- **Executed At (UTC)**: `2026-12-10T01:45:08Z`
- **Mode**: Strict Production Execution Path (`demo_mode=False`, zero mock transports substituted)
- **Compliance Posture**: Strictly verified live HTTP extraction against authorized, non-sensitive public data sources only. External restricted personal-directory/social domains were audited exclusively via read-only `/robots.txt` access-policy checks (zero personal profiles requested or collected).

---

## 1. Production Execution Path Audit (Mock Dependencies Eliminated)

| Component | Finding Before Phase 4 | Production Fix Applied | Verification Status |
|---|---|---|---|
| `dataharvest/desktop/viewmodel.py` | Silently fell back to `LocalInMemorySheetsTransport` when unauthenticated and falsely marked rows `SYNCED` | Production mode (`demo_mode=False`) exclusively uses real `GoogleSheetsApiTransport`; failures preserve `PENDING` rows in SQLite and export real `.xlsx`/`.csv` fallbacks | **PASS** |
| `dataharvest/desktop/screens_setup.py` (Screen 5) | `Test connection` silently turned green (`Verified`) via `LocalInMemorySheetsTransport` without credentials | Async real `check_sheets_preflight()` verifies TLS reachability + Service Account JSON + live spreadsheet metadata; shows honest `Needs attention` if unauthenticated | **PASS** |
| `dataharvest/desktop/screens_setup.py` (Screen 6) | Static summary screen with no live pre-launch check gate | Upgraded to live `Preflight Validation` gate checking `robots.txt`, PII guard, live RTT/throughput, real Google Sheets auth, and disk space before enabling `Start extraction` | **PASS** |
| `dataharvest/cli.py` (`sync-sheets`) | Silently used in-memory emulator when credentials env var was unset | In-memory emulator restricted strictly to explicit `--dry-run`; production runs require real Google Sheets API v4 auth | **PASS** |
| `dataharvest/security.py` & `sheets_sync.py` | UI-selected JSON key file (`credentials_path`) was ignored unless env var was manually set | Wired `explicit_path` / `SheetsSyncConfig.credentials_path` directly into `resolve_google_credentials` and `GoogleSheetsApiTransport` | **PASS** |
| `dataharvest/services/pii_guard.py` & `discovery.py` | No proactive safeguard blocking unauthorized sensitive personal-contact directories | Added `evaluate_source_pii_policy()` integrated across discovery, preview, preflight, and pipeline runtime | **PASS** |

---

## 2. Verified Live Integrations (Authorized, Non-Sensitive Public Data Sources)

### 2.1 Live Preflight Probes (Real HTTPS RTT & Permitted Throughput)

| Authorized Public Source | Preflight | HTTP Status | `robots.txt` | Crawl-Delay | Observed RTT | Permitted Pace |
|---|---|---:|---|---:|---:|---:|
| `Books to Scrape (Public HTML Sandbox)` | **PASS** | `200` | Allowed | `None` | `404.6 ms` | `5.00 pages/sec` |
| `Quotes to Scrape (Public HTML Sandbox)` | **PASS** | `200` | Allowed | `None` | `278.0 ms` | `5.00 pages/sec` |
| `Open Brewery DB (Authorized Public JSON API -> 14-Col Schema)` | **PASS** | `200` | Allowed | `None` | `92.9 ms` | `4.00 pages/sec` |

### 2.2 Actual Live Extraction, Audit & Exact 14-Column Schema Preservation Results

- **Live HTTP Pages Extracted**: `10 / 10` (`0` failed) in **`4.56 s`**
- **Measured Live Throughput**: **`2.19 pages/sec`** (`48.25 records/sec` across multi-item listings)
- **Measured Live Network Latency**: `p50 = 398.3 ms` | `p95 = 2111.8 ms`
- **Live Validated Records Stored in SQLite WAL**:
  - `live_books_toscrape` (Static/Paginated HTML): `60` records
  - `live_quotes_toscrape` (Paginated HTML): `30` records
  - `live_openbrewery_14col` (Public REST JSON API mapped to exact 14 client columns): `130` records
- **Exact 14-Column Live Export Verification**: `130` rows exported to `.csv` and `130` rows to `.xlsx` preserving exact column order (`Source Website` .. `Date Scraped`).
- **Live Random-Sample Re-Fetch Audit**: `15 / 15` records exact match (`100.00%` record accuracy, `100.00%` field accuracy against live internet source pages).

### 2.3 Distinguishing Genuinely Unavailable/Absent Data vs. Extraction Failures (14-Column Live API Run)

| Field State Classification | Cells Counted | Operational Meaning |
|---|---:|---|
| **Present** | `892` | Valid normalized values returned by the live public API (`Source Website`, `City`, `Profile URL`, `Name`, `Personal Website`, `Other Profile Data`, `Date Scraped`) |
| **Missing (Genuinely Absent)** | `928` | Attributes not provided by the source (`Email`, `Phone Number`, `OnlyFans Link/Likes`, `Instagram Link/Followers`, `Other Social Links`, or breweries with `website_url: null`) — preserved empty `""`, **never fabricated** |
| **Unavailable (Marked Private / N/A)** | `0` | Source explicitly indicated metric unavailability |
| **Invalid (Optional Cleared)** | `0` | Malformed optional field values safely cleared |
| **Failed (Extraction / Parser Error)** | `0` | Isolated sub-block parse errors (`0` on live run) |

### 2.4 Non-Identifying Aggregate Geographic Coverage (Live Open Brewery DB Run — Zero PII)

- **Unique Cities Observed**: `119` | **Records Missing City**: `0`

| City (Aggregate Only — Zero Personal Identifiers) | Records | Share |
|---|---:|---:|
| Bend | 3 | 2.31% |
| Houston | 3 | 2.31% |
| Anchorage | 2 | 1.54% |
| Austin | 2 | 1.54% |
| Denver | 2 | 1.54% |
| Portland | 2 | 1.54% |
| Saint Louis | 2 | 1.54% |
| San Diego | 2 | 1.54% |
| Woodinville | 2 | 1.54% |
| Abington | 1 | 0.77% |
| Anoka | 1 | 0.77% |
| Arlington | 1 | 0.77% |

---

## 3. Access Policy & Platform Restrictions Audit (Read-Only `/robots.txt` + PII Safeguard)

> **Note**: No profile pages or personal records were fetched from any restricted domain below. Inspection was limited exclusively to `/robots.txt` access policies and DataHarvest Pro's sensitive-PII safeguard.

| Domain | Preflight Result | `robots.txt` Allowed? | `Crawl-delay` | Server Header | Enforced Policy / Limitation |
|---|---|---|---:|---|---|
| `tryst.link` | **BLOCKED** | No (`ROBOTS_TXT_DISALLOWED`) | `None` | `Unannounced` | Blocked unauthorized collection from tryst.link: Personal adult-worker directory whose robots.txt disallows all non-search crawlers (Disallow: /) and contains sensitive individual contact details. |
| `eros.com` | **BLOCKED** | Yes | `None` | `cloudflare` | Blocked unauthorized collection from eros.com: Personal adult-service directory protected by Cloudflare with disallowed search/contact/query routes and sensitive individual PII. |
| `eurogirlsescort.com` | **BLOCKED** | Yes | `5.0s` | `cloudflare` | Blocked unauthorized collection from eurogirlsescort.com: Personal adult-service directory containing sensitive individual contact details protected by Cloudflare and strict Crawl-delay constraints. |
| `onlyfans.com` | **BLOCKED** | Yes | `None` | `cloudflare` | Blocked unauthorized collection from onlyfans.com: Creator platform protected by Cloudflare whose robots.txt disallows /*/likes and restricts automated personal profile scraping. |
| `instagram.com` | **BLOCKED** | No (`ROBOTS_TXT_DISALLOWED`) | `None` | `Unannounced` | Blocked unauthorized collection from instagram.com: Social platform whose robots.txt and Automated Data Collection Terms explicitly prohibit automated collection without express written permission / official Meta Graph API authorization. |

---

## 4. Google Sheets Live Connectivity & Authentication Status

- **Overall Live Authenticated Sync Status**: **NOT VERIFIED — BLOCKER (No Live Service Account Key / Spreadsheet ID Configured)**
- **Live HTTPS API v4 Discovery (`sheets.googleapis.com/$discovery/rest?version=v4`)**: **PASS** (`HTTP 200`, `618.8 ms` TLS RTT)
- **Service Account Credentials Configured in Environment**: `No`
- **Target Live Spreadsheet Accessible**: `Not Verified (Missing Credentials / Spreadsheet ID)`
- **Verified Offline/Production Safeguards**:
  - Production mode never substitutes `LocalInMemorySheetsTransport` when unauthenticated (`0` mock API calls, `0` rows falsely marked `SYNCED`).
  - Explicit Service Account JSON file validation (`resolve_google_credentials(explicit_path=...)`), sliding-window per-minute quota guard (`quota_writes_per_minute`), 10M-cell capacity pre-check, remote key-column reconciliation (`sync_ledger`), and automatic `.xlsx`/`.csv` fail-safe exports are verified by automated tests.

---

## 5. Measured Live Throughput & Realistic 70,000-Page Completion Estimates

> **Important**: Unlike Phase 3 synthetic localhost throughput (`1,230 pages/sec`), real internet completion times depend strictly on observed live network RTT, polite concurrency caps, and each origin's `robots.txt` `Crawl-delay`.

| Workload Scenario | Basis | Effective Permitted Pace | Realistic 70,000-Page Completion Estimate |
|---|---|---:|---:|
| **Observed Live Multi-Source Run** (`Books + Quotes + OpenBrewery`) | Actual 10-page HTTPS run (`p50 = 398 ms`) | `2.19 pages/sec` | **8.88 hours** |
| **Preflight Conservative Permitted Pace** (3 Authorized Hosts Combined) | Live RTT probes + polite concurrency caps | `14.00 pages/sec` | **1.39 hours** |
| **Strict Single-Host `Crawl-delay: 5s` Target** | Compliant `robots.txt` pacing (`0.20 req/sec`) | `0.20 pages/sec` | **97.22 hours (~4.05 days)** |

---

## 6. Remaining Production Blockers Before Full Client Live Sign-Off

1. **Live Google Cloud Service Account JSON Key & Shared Target Spreadsheet ID (BLOCKER — `NOT VERIFIED`)**: No live Google Cloud Service Account key or shared client Spreadsheet ID is configured in this environment. Live authenticated batch writes, live 60 writes/min Google API quota recovery, and live remote tab creation remain `NOT VERIFIED` until credentials are provided and tested.
2. **Unauthorized / Policy-Restricted Client Target Websites (BLOCKER — `BLOCKED BY ACCESS & PII POLICY`)**: `tryst.link` (`Disallow: /`), `instagram.com` (automated collection explicitly prohibited without written permission / official Meta Graph API), `onlyfans.com` (`Disallow: /*/likes` + Cloudflare), `eros.com` (`Disallow: /search, /contact, /*?*` + Cloudflare), and `eurogirlsescort.com` (Cloudflare + `Crawl-delay: 5s` + sensitive personal contact PII) cannot be scraped automatically in compliance with access controls and privacy safeguards. Authorized public non-PII data sources or official partner APIs are required for live client deployment.
3. **Clean-Room Windows Installer Validation (PARTIAL)**: Portable PyInstaller binary (`dist\DataHarvestPro\DataHarvestPro.exe`) is tested on the build machine but remains untested on an isolated virgin Windows VM without dev toolchains and is unsigned (SmartScreen prompt applies).
