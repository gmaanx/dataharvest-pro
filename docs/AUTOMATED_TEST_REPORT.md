# DataHarvest Pro — Automated QA & Acceptance Test Report

- **Command Executed**: `.\.venv\Scripts\pytest.exe -v`
- **Runtime**: Python `3.12.0` (`pytest 9.2.0`, `PySide6 6.12.1`, `Playwright`, `Scrapy`, `Selectolax 1.0.2`, `SQLite WAL`)
- **Result**: **`36 passed, 0 failed` in `124.37s`**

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
| `tests/test_phase4_live_integration.py` | `test_production_mode_has_zero_mock_sheets_fallback_and_validates_explicit_key` | Verifies production mode (`demo_mode=False`) never substitutes `LocalInMemorySheetsTransport`, preserves `PENDING` SQLite state, writes real local fallback exports, and validates explicit UI JSON key files | **PASSED** |
| `tests/test_phase4_live_integration.py` | `test_pii_guard_blocks_unauthorized_sensitive_directories_and_allows_authorized_public_sources` | Blocks unauthorized sensitive personal-contact directories & prohibited social scrapers while permitting authorized public/local hosts | **PASSED** |
| `tests/test_phase4_live_integration.py` | `test_geographic_coverage_aggregates_and_unavailable_vs_failure_distinction` | Verifies non-identifying `City` aggregate geographic coverage (zero PII) and explicit 5-state unavailable vs. extraction-failure reporting | **PASSED** |
| `tests/test_phase4_live_integration.py` | `test_desktop_preflight_screen_blocks_restricted_or_unauthenticated_production_runs` | Verifies Screen 5 never fakes green connection without credentials and Screen 6 Preflight Gate blocks launch on restricted/unauthenticated production setups | **PASSED** |
| `tests/test_phase4_live_integration.py` | `test_live_https_extraction_authorized_public_sources_14col_schema_and_sheets_discovery` | Executes real live HTTPS extraction from `books.toscrape.com` & `api.openbrewerydb.org` mapped into exact 14 client columns + live Google Sheets API v4 TLS discovery | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_universal_multi_format_importer_and_edge_cases` | Streams semicolon/BOM/cp1252/jagged CSV, multi-sheet XLSX, wrapped JSON, JSONL with corrupt line isolation, and empty/corrupt/binary files | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_interrupted_import_checkpointed_resume_and_reconciliation` | Mid-file checkpointed pause/resume with zero resume duplicates and exact SQLite + `QualityReport` reconciliation | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_schema_mapping_presets_normalization_and_pii_safeguard` | Auto-mapping, reusable JSON preset persistence, non-fabrication of empty values, and real-PII blocking | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_sheets_worksheet_selection_and_payload_aware_batching` | `target_worksheet_name` selection/creation, payload-byte batch splitting under 20 KB cap, and idempotent re-sync | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_verified_delivery_package_and_production_purity_guard` | 7-artifact verified delivery package (XLSX, CSV, 4 MD reports, SHA-256 manifest), independent verification, formula safety, and `mock_*` purity check | **PASSED** |
| `tests/test_phase5_intake_and_delivery.py` | `test_desktop_e2e_import_mapping_quality_worksheet_and_verified_delivery` | Full PySide6 desktop intake -> preview -> mapping -> `ImportRunWorker` -> quality review -> worksheet selection -> verified delivery workflow | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_network_interruptions_and_rate_limits_recover_100_percent` | 100% recovery across transient TCP resets, 503s, and 429 `Retry-After` | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_process_crash_recovery_and_incremental_etag_304` | Recovers abandoned `IN_PROGRESS` leases and skips unchanged pages via HTTP `304 Not Modified` | **PASSED** |
| `tests/test_resilience_crash_pause_network.py` | `test_pause_and_resume_lifecycle_controls` | Verifies external `PAUSE` / `RUN` / `STOP` control state machine | **PASSED** |
| `tests/test_sheets_sync_and_quality.py` | `test_google_sheets_sync_retries_and_idempotent_updates` | Exponential backoff on transient Sheets errors and in-place row updates on upstream changes | **PASSED** |
| `tests/test_sheets_sync_and_quality.py` | `test_quality_report_distinguishes_extraction_success_from_measured_accuracy` | Separates operational fetch success rate from verified field/record accuracy | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_missing_optional_and_placeholder_fields_never_fabricated` | Ensures missing values and placeholders (`N/A`, `TBD`, `Private`) stay `None`, never `0` | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_missing_required_and_suspicious_values_quarantined` | Quarantines missing required fields and flags suspicious dummy text / raw HTML | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_deduplication_exact_cross_url_and_content_updates` | SHA-256 `record_uid` + `content_hash` exact & cross-URL deduplication | **PASSED** |
| `tests/test_validation_norm_dedup.py` | `test_structured_logging_redacts_secrets` | Redacts private keys, bearer tokens, and credentials in JSONL logs | **PASSED** |
