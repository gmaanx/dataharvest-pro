# DataHarvest Pro — Automated Test & Quality Assurance Report

- **Runtime**: Python `3.12.0` (`pytest 9.2.0`, `pytest-asyncio 1.5.0`, `PySide6 6.12.1`)
- **Platform**: Windows 11 64-bit (`win32`)

---

## 1. Execution Summary Categories

To maintain strict scientific honesty, test evidence is separated into four distinct categories:

| Category | Scope | Execution Status |
|---|---|---|
| **Automated Engine & Resilience Tests** | 15 Pytest tests covering discovery, `robots.txt`/CAPTCHA blocks, all 4 adapters, Scrapy bridge, Playwright JS fallback, validation, dedup, network drops, HTTP 429/503 retries, crash lease recovery, pause/resume, Sheets retries, and full **70,000-record** ground-truth verification. | **Executed & Passed (`15 / 15`)** |
| **Automated Desktop UI & Phase 2 Workflow Tests** | 6 Pytest tests covering formula-injection neutralization (`.csv`, `.xlsx`, Sheets), ambiguous post-write Google Sheets reconciliation & worksheet overflow splitting, website structure-drift circuit breaker, plain-English error translation, assisted field discovery & live preview, preserved Streamlit `AppTest`, and the **15-step PySide6 desktop customer journey**. | **Executed & Passed (`6 / 6`)** |
| **Packaged Portable Windows `.exe` Smoke Test** | Executed compiled `dist\DataHarvestPro\DataHarvestPro.exe --shots <temp_dir>` via PyInstaller `6.22.3` on Windows 11. | **Executed & Passed (`ExitCode = 0`, 14 PNG screens rendered)** |
| **Real Client Production Websites & Live Cloud Sheet** | Pending client delivery of the 4 production URLs, target schemas, and live Google Service Account credentials. | **Not Yet Tested (Blocked on Client Inputs)** |

---

## 2. Full 21-Test Automated Pytest Inventory

1. `tests/test_adapters_and_scrapy.py::test_all_four_adapters_and_playwright_only_when_necessary` — **PASSED**
2. `tests/test_adapters_and_scrapy.py::test_scrapy_spider_runner_integration` — **PASSED**
3. `tests/test_dashboard_ui.py::test_streamlit_dashboard_renders_cleanly` — **PASSED**
4. `tests/test_discovery_and_policy.py::test_url_canonicalization_strips_tracking_and_sorts_query` — **PASSED**
5. `tests/test_discovery_and_policy.py::test_detect_access_restriction_identifies_auth_and_captcha` — **PASSED**
6. `tests/test_discovery_and_policy.py::test_robots_txt_and_policy_blocks_never_bypassed` — **PASSED**
7. `tests/test_large_volume_70k.py::test_full_70000_records_across_four_websites_and_sheets_sync` — **PASSED**
8. `tests/test_phase2_desktop_and_features.py::test_formula_injection_protection_and_xlsx_export` — **PASSED**
9. `tests/test_phase2_desktop_and_features.py::test_sheets_ambiguous_failure_reconciliation_overflow_split_and_capacity` — **PASSED**
10. `tests/test_phase2_desktop_and_features.py::test_structure_change_detection_and_friendly_error_translation` — **PASSED**
11. `tests/test_phase2_desktop_and_features.py::test_assisted_website_check_field_discovery_and_preview` — **PASSED**
12. `tests/test_phase2_desktop_and_features.py::test_complete_15_step_customer_desktop_workflow` — **PASSED**
13. `tests/test_resilience_crash_pause_network.py::test_network_interruptions_and_rate_limits_recover_100_percent` — **PASSED**
14. `tests/test_resilience_crash_pause_network.py::test_process_crash_recovery_and_incremental_etag_304` — **PASSED**
15. `tests/test_resilience_crash_pause_network.py::test_pause_and_resume_lifecycle_controls` — **PASSED**
16. `tests/test_sheets_sync_and_quality.py::test_google_sheets_sync_retries_and_idempotent_updates` — **PASSED**
17. `tests/test_sheets_sync_and_quality.py::test_quality_report_distinguishes_extraction_success_from_measured_accuracy` — **PASSED**
18. `tests/test_validation_norm_dedup.py::test_missing_optional_and_placeholder_fields_never_fabricated` — **PASSED**
19. `tests/test_validation_norm_dedup.py::test_missing_required_and_suspicious_values_quarantined` — **PASSED**
20. `tests/test_validation_norm_dedup.py::test_deduplication_exact_cross_url_and_content_updates` — **PASSED**
21. `tests/test_validation_norm_dedup.py::test_structured_logging_redacts_secrets` — **PASSED**
