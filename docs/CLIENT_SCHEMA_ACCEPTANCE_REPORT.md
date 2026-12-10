# Client 14-Column Schema & 70,000-Row End-to-End Acceptance Report

Generated automatically from actual execution of `tests/test_phase3_client_schema_70k.py`.

> **Privacy & Compliance Notice**: All 70,000 individual-level records tested and exported use strictly synthetic, non-identifying RFC 2606 / RFC 6761 fixtures (`.example.invalid`, `.example.org`, `+1 (555) 01xx`). No real personal identifiers, contact details, or live restricted platform profiles were collected.

## 1. End-to-End Execution Summary

- **Unique Valid Records Ingested & Stored**: `70,000` (`24,000` Alpha HTML Directory + `26,000` Beta REST JSON API + `20,000` Gamma Hybrid HTML/JSON-LD)
- **Dataset Composition**: `22,812` complete records, `27,198` incomplete records, `16,511` unavailable-metric records (`Private` / `Unavailable` / `N/A`), `3,479` malformed-optional records, `150` duplicate records, and `12` malformed-required records
- **Deduplication Outcome**: `150` injected duplicates detected and skipped (`0.00%` duplicate rows in SQLite, Google Sheets, CSV, and XLSX)
- **Malformed Required Records Quarantined**: `12` quarantined in `rejected_records`
- **Unicode Profile Rows Verified**: `45,499` rows (`Montréal`, `São Paulo`, `München`, `Đà Nẵng`, `東京`, `Zürich`, `Łódź`)
- **Cell-Level Ground-Truth Verification**: `980,000 / 980,000` cells (`100.00%` exact match; `0` fabricated missing values)
- **Measured Timings**: Ingestion + Validation + WAL Storage `25.18s` | Google Sheets Sync (with retry + ambiguous-drop reconciliation) `8.30s` | 70k CSV + 70k XLSX Streaming Export `14.80s`

## 2. Field-by-Field Acceptance Matrix (Exact 14 Columns & Order)

| # | Exact Column Name | Validation & Normalization Rule | Non-Empty Rows | Empty (Non-Fabricated) Rows | Ground-Truth Cell Match | Status |
|---:|---|---|---:|---:|---:|---|
| 1 | `Source Website` | Required String (`str`, non-empty source attribution) | 70,000 | 0 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 2 | `City` | Optional Unicode String (`str`, NFC-normalized) | 64,167 | 5,833 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 3 | `Profile URL` | Required Canonical HTTP/HTTPS URL (`url`, primary deduplication key) | 70,000 | 0 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 4 | `Name` | Required Unicode String (`str`, quarantines row if empty) | 70,000 | 0 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 5 | `Email` | Optional Email (`email`, strips `mailto:`, clears malformed optional values) | 61,600 | 8,400 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 6 | `Phone Number` | Optional Phone (`phone`, 7–16 digits, preserves country code, clears `N/A`) | 60,336 | 9,664 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 7 | `Personal Website` | Optional Canonical HTTP/HTTPS URL (`url`, strips `utm_*`, blocks `javascript:`) | 57,631 | 12,369 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 8 | `OnlyFans Link` | Optional Canonical HTTP/HTTPS URL (`url`) | 55,999 | 14,001 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 9 | `OnlyFans Likes` | Optional Non-Negative Count (`compact_int`, parses `14.5K`/`1,250`, empty on `Private`) | 50,803 | 19,197 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 10 | `Instagram Link` | Optional Canonical HTTP/HTTPS URL (`url`) | 59,999 | 10,001 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 11 | `Instagram Followers` | Optional Non-Negative Count (`compact_int`, parses `1.25M`/`18,400`, empty on `Unavailable`) | 54,999 | 15,001 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 12 | `Other Social Links` | Optional Pipe-Delimited String (`str`) | 62,223 | 7,777 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 13 | `Other Profile Data` | Optional Unescaped Text (`str`, decodes `&amp;`, collapses whitespace) | 63,637 | 6,363 | 70,000 / 70,000 (`100.00%`) | **PASS** |
| 14 | `Date Scraped` | Required ISO-8601 Date (`iso_date`, `YYYY-MM-DD`) | 70,000 | 0 | 70,000 / 70,000 (`100.00%`) | **PASS** |

## 3. Source-Level Record & 5-State Field Reconciliation

| Source ID | Processed | Inserted | Updated | Skipped Dup | Failed Validation | Present Fields | Missing Fields | Unavailable Fields | Invalid (Cleared) Fields | Failed (Parse) Fields | Reconciliation |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `source_alpha` | 24,062 | 24,000 | 0 | 50 | 12 | 299,431 | 29,806 | 6,373 | 1,258 | 0 | **PASS** |
| `source_beta` | 26,050 | 26,000 | 0 | 50 | 0 | 324,303 | 32,204 | 6,865 | 1,328 | 0 | **PASS** |
| `source_gamma` | 20,050 | 20,000 | 0 | 50 | 0 | 249,563 | 24,783 | 5,285 | 1,065 | 4 | **PASS** |

## 4. System & Client Acceptance Checklist

| Requirement Area | Evidence | Status |
|---|---|---|
| Exact 14-column header names & order (`A..N`) | Verified identically across Google Sheets tabs, `.xlsx`, and `.csv` | **PASS** |
| Non-fabrication of missing & unavailable metrics | `Private`, `Unavailable`, `N/A`, and missing tags remain empty `""` (`None`), never `0` | **PASS** |
| Shorthand numerical counts (`14.5K`, `1.25M`, `12,450`) | Normalized deterministically to exact integers (`14500`, `1250000`, `12450`) | **PASS** |
| Duplicate prevention & idempotent Sheets re-sync | 2nd `sync_all()` pass appended `0` duplicate rows; ambiguous drop reconciled via Column `C` (`Profile URL`) | **PASS** |
| Live external client target URLs & live Google Service Account | Client target URLs and cloud credentials not yet provided; restricted third-party platforms require authorized API/policy review | **NOT VERIFIED** (Pending Authorized Client Targets & Credentials) |

> **Overall Determination**: All permitted synthetic schema, 70,000-row ingestion, validation, deduplication, fault recovery, Google Sheets synchronization, and Excel/CSV export acceptance tests **PASSED** (`980,000 / 980,000` verified cells). Final live client sign-off intentionally remains pending until authorized non-restricted client target URLs and live Google Sheets credentials are supplied.
