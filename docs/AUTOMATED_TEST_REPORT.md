# DataHarvest Pro — Automated QA & Acceptance Test Report

- **Command Executed**: `.\.venv\Scripts\pytest.exe -v`
- **Runtime**: Python `3.12.0` (`pytest 9.2.0`, `PySide6 6.12.1`, `Playwright`, `Scrapy`, `Selectolax 1.0.2`, `SQLite WAL`)
- **Result**: **`25 passed, 0 failed` in `111.12s`**

---

## Executed Test Suite Breakdown

| Test File | Test Case | Scope & Verified Guarantees | Result |
|---|---|---|---|
| `tests/test_adapters_and_scrapy.py` | `test_all_four_adapters_and_playwright_only_when_necessary` | Static HTML, Paginated HTML, REST JSON API, and Playwright JS SPA fallback invoked strictly when static DOM is empty | **PASSED** |
| `tests/test_adapters_and_scrapy.py` | `test_scrapy_spider_runner_integration` | Subprocess Scrapy spider bridge extraction and validation | **PASSED** |
| `tests/test_dashboard_ui.py` | `test_streamlit_dashboard_renders_cleanly` | Legacy Phase 1 Streamlit monitoring UI preserved without regression | **PASSED** |
| `tests/test_discovery_and_policy.py` | `test_url_canonicalization_strips_tracking_and_sorts_query` | Strips `utm_*`/`fbclid`/`gclid`, normalizes ports, sorts query keys | **PASSED** |
| `tests/test_discovery_and_policy.py` | `test_detect_access_restriction_identifies_auth_and_captcha` | Detects `401`, `403`, reCAPTCHA, Cloudflare Turnstile, hCaptcha | **PASSED** |
| `tests/test_discovery_and_policy.py` | `test_robots_txt_and_policy_blocks_never_bypassed` | Honors `Disallow:` and fractional `Crawl-delay:`, marks `BLOCKED_POLICY` without bypass | **PASSED** |
| `tests/test_large_volume_70k.py` | `test_full_70000_records_across_four_websites_and_sheets_sync` | 70,000 ground-truth records across 4 heterogeneous mock sites (`490,000` field checks), live sample audit, Sheets sync & CSV export | **PASSED** |
| `tests/test_phase2_desktop_and_features.py` | `test_formula_injection_protection_and_xlsx_export` | Neutralizes `=`, `+`, `-`, `@` formula triggers in `.csv`, `.xlsx`, and Google Sheets | **PASSED** |
| `tests/test_phase2_desktop_and_features.py` | `test_sheets_ambiguous_failure_reconciliation_overflow_split_and_capacity` | Reconciles ambiguous post-write network drops via `sync_ledger`, splits tabs at row cap, guards 10M-cell limit | **PASSED** |
| `tests/test_phase2_desktop_and_features.py` | `test_structure_change_detection_and_friendly_error_translation` | Flags empty-page / validation-drift broken adapters and translates technical errors into plain English | **PASSED** |
| `tests/test_phase2_desktop_and_features.py` | `test_assisted_website_check_field_discovery_and_preview` | Live website policy check, automatic selector suggestion, and sample preview | **PASSED** |
| `tests/test_phase2_desktop_and_features.py` | `test_complete_15_step_customer_desktop_workflow` | Full 15-step PySide6 desktop customer workflow including restart recovery & failed-page retry | **PASSED** |
| `tests/test_phase3_client_schema_70k.py` | `test_client_14_column_schema_70000_row_end_to_end_acceptance` | **70,000-row E2E Client 14-Column Schema Acceptance**: 3 independent source adapters, complete/incomplete/unavailable/malformed/duplicate rows, `980,000 / 980,000` verified cells, exact `A..N` Sheets sync + `.xlsx` + `.csv` | **PASSED** |
| `tests/test_phase3_fault_tolerance_and_extensibility.py` | `test_fourth_source_adapter_extensibility_without_core_changes` | Registers a 4th custom NDJSON source adapter (`source_delta_ndjson`) and runs E2E with zero edits to core engine files | **PASSED** |
| `tests/test_phase3_fault_tolerance_and_extensibility.py` | `test_fault_tolerance_five_field_states_reconciliation_and_sheets_outage_fallback` | Socket drops, timeouts, `429`/`503`, crash recovery, low-disk pause, corrupt JSON-LD (`failed` field state), structure drift, per-source reconciliation equation, and Google Sheets outage `.xlsx`/`.csv` fallback | **PASSED** |
| `tests/test_phase3_fault_tolerance_and_extensibility.py` | `test_desktop_operational_controls_and_14col_preset` | Verifies PySide6 `14-column profile preset`, `Start`, `Pause`, `Resume`, live `Export`, and `Cancel` controls | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_network_interruptions_and_rate_limits_recover_100_percent` | 100% recovery across transient TCP resets, 503s, and 429 `Retry-After` | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_process_crash_recovery_and_incremental_etag_304` | Recovers abandoned `IN_PROGRESS` leases and skips unchanged pages via HTTP `304 Not Modified` | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_pause_and_resume_lifecycle_controls` | Verifies external `PAUSE` / `RUN` / `STOP` control state machine | **PASSED** |
| `tests/test_sheets_sync_and_quality.py` | `test_google_sheets_sync_retries_and_idempotent_updates` | Exponential backoff on transient Sheets errors and in-place row updates on upstream changes | **PASSED** |
| `tests/test_sheets_sync_and_quality.py` | `test_quality_report_distinguishes_extraction_success_from_measured_accuracy` | Separates operational fetch success rate from verified field/record accuracy | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_missing_optional_and_placeholder_fields_never_fabricated` | Ensures missing values and placeholders (`N/A`, `TBD`, `Private`) stay `None`, never `0` | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_missing_required_and_suspicious_values_quarantined` | Quarantines missing required fields and flags suspicious dummy text / raw HTML | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_deduplication_exact_cross_url_and_content_updates` | SHA-256 `record_uid` + `content_hash` exact & cross-URL deduplication | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_structured_logging_redacts_secrets` | Redacts private keys, bearer tokens, and credentials in JSONL logs | **PASSED** |
