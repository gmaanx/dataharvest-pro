"""Data quality analytics, random sample source auditing, and accuracy/completeness/coverage reports.

Explicitly distinguishes:
- Extraction Success Rate: operational HTTP + parse completion rate (pages_succeeded / pages_attempted).
- Measured Accuracy: empirical field- and record-level exact match rate verified against live source pages
  or known ground-truth records.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dataharvest.adapters.registry import AdapterRegistry
from dataharvest.config import PlatformConfig, SiteConfig
from dataharvest.fetchers.base import TransientFetchError
from dataharvest.fetchers.httpx_fetcher import HTTPXFetcher
from dataharvest.fetchers.playwright_fetcher import PlaywrightFetcher
from dataharvest.storage import StorageEngine
from dataharvest.validation import process_and_validate_record


class FieldDiscrepancy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_uid: str
    site_id: str
    external_id: str | None
    source_url: str
    field_name: str
    stored_value: Any
    reference_value: Any


class AuditSummary(BaseModel):
    """Measured accuracy results from random sample source re-verification or ground-truth audit."""

    model_config = ConfigDict(extra="forbid")

    audit_mode: str = "not_audited"  # live_source_sample | ground_truth_sample | ground_truth_full | not_audited
    audited_records: int = 0
    exact_record_matches: int = 0
    measured_record_accuracy: float | None = None
    total_fields_compared: int = 0
    matching_fields: int = 0
    measured_field_accuracy: float | None = None
    per_field_accuracy: dict[str, float] = Field(default_factory=dict)
    discrepancies: list[FieldDiscrepancy] = Field(default_factory=list)


class SiteQualityMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str
    site_name: str
    unique_valid_records: int
    expected_records: int | None
    coverage_rate: float | None
    suspicious_records_count: int
    field_completeness: dict[str, float]
    overall_completeness: float


class GeographicCoverageEntry(BaseModel):
    """Non-identifying aggregate geographic coverage bucket (contains zero PII)."""

    model_config = ConfigDict(extra="forbid")

    city: str
    record_count: int
    share_pct: float
    sources_count: int


class FieldAvailabilitySummary(BaseModel):
    """Distinguishes genuinely absent/unavailable source data from validation or extraction failures."""

    model_config = ConfigDict(extra="forbid")

    present_fields: int = 0
    missing_fields: int = 0
    unavailable_fields: int = 0
    invalid_fields: int = 0
    failed_fields: int = 0


class QualityReport(BaseModel):
    """Complete completeness, measured accuracy, coverage, geographic aggregates, and extraction success report."""

    model_config = ConfigDict(extra="forbid")

    generated_at: str
    run_id: str | None
    # Operational extraction mechanics (explicitly distinct from semantic accuracy)
    pages_attempted: int
    pages_succeeded: int
    pages_failed: int
    pages_policy_blocked: int
    pages_not_modified: int
    extraction_success_rate: float | None
    # Dataset coverage & deduplication
    total_valid_records: int
    total_expected_records: int | None
    overall_coverage_rate: float | None
    rejected_records_count: int
    duplicates_skipped: int
    cross_url_duplicates: int
    # Completeness, 5-state availability vs failure, & non-identifying geographic aggregates
    overall_field_completeness: float
    per_column_completeness: dict[str, float] = Field(default_factory=dict)
    schema_compliance_rate: float = 1.0
    processing_errors_count: int = 0
    processing_error_samples: list[str] = Field(default_factory=list)
    exported_records_count: int | None = None
    reconciliation_summary: dict[str, Any] = Field(default_factory=dict)
    total_suspicious_records: int
    suspicious_flag_counts: dict[str, int]
    field_availability: FieldAvailabilitySummary = Field(default_factory=FieldAvailabilitySummary)
    unique_cities_count: int = 0
    missing_city_records: int = 0
    geographic_coverage: list[GeographicCoverageEntry] = Field(default_factory=list)
    per_site: list[SiteQualityMetrics]
    # Measured semantic accuracy
    accuracy_audit: AuditSummary

    def to_customer_narrative(self) -> dict[str, str]:
        """Plain-English 6-part explanation required for non-technical customer confidence."""
        uncollected = self.pages_failed + self.pages_policy_blocked + self.processing_errors_count
        audit_note = (
            f"{self.accuracy_audit.audited_records:,} records were verified ({self.accuracy_audit.audit_mode}) "
            f"with {(self.accuracy_audit.measured_record_accuracy or 0.0) * 100:.2f}% exact record match."
            if self.accuracy_audit.audited_records > 0
            else (
                "No independent source or ground-truth audit has been run yet on this dataset. "
                "Format validation verifies schema and data-type compliance only — it does not prove factual accuracy."
            )
        )
        uncertain_items: list[str] = []
        if self.accuracy_audit.audited_records == 0:
            uncertain_items.append(
                "Format validation does not verify independent factual accuracy; sample auditing against original sources is recommended."
            )
        elif self.accuracy_audit.audit_mode.endswith("sample"):
            uncertain_items.append(
                f"Accuracy was measured on a random sample of {self.accuracy_audit.audited_records:,} records rather than all {self.total_valid_records:,} records."
            )
        if self.total_expected_records is None:
            uncertain_items.append("Total upstream inventory count is unknown, so exact percentage coverage cannot be guaranteed.")
        if uncollected > 0:
            uncertain_items.append(
                f"{uncollected:,} pages/rows could not be processed due to errors, malformed input, or access rules."
            )
        if not uncertain_items:
            uncertain_items.append("All discovered pages were collected, validated, and verified against reference data.")

        return {
            "what_was_collected": (
                f"Processed {self.pages_succeeded:,} of {self.pages_attempted:,} attempted batches/pages "
                f"(plus {self.pages_not_modified:,} unchanged cached pages)."
            ),
            "what_was_validated": (
                f"{self.total_valid_records:,} unique records passed required-field and data-type checks "
                f"({self.schema_compliance_rate * 100:.1f}% schema compliance; "
                f"{self.overall_field_completeness * 100:.1f}% overall field completeness; "
                f"{self.total_suspicious_records:,} records carry non-fatal placeholder/anomaly notes)."
            ),
            "what_could_not_be_collected": (
                f"{self.pages_failed:,} pages failed after retries, {self.pages_policy_blocked:,} pages were skipped "
                f"to respect robots.txt/access rules, and {self.processing_errors_count:,} malformed-input processing errors occurred."
            ),
            "what_was_excluded": (
                f"{self.duplicates_skipped:,} duplicate record appearances (including {self.cross_url_duplicates:,} cross-URL duplicates) "
                f"and {self.rejected_records_count:,} invalid records missing required fields or violating type bounds were excluded."
            ),
            "what_was_audited": audit_note,
            "what_remains_uncertain": " ".join(uncertain_items),
        }

    def to_markdown(self) -> str:
        esr_str = f"{self.extraction_success_rate * 100:.2f}%" if self.extraction_success_rate is not None else "N/A"
        cov_str = f"{self.overall_coverage_rate * 100:.2f}%" if self.overall_coverage_rate is not None else "N/A"
        rec_acc = (
            f"{self.accuracy_audit.measured_record_accuracy * 100:.2f}%"
            if self.accuracy_audit.measured_record_accuracy is not None
            else "Not Yet Audited"
        )
        fld_acc = (
            f"{self.accuracy_audit.measured_field_accuracy * 100:.2f}%"
            if self.accuracy_audit.measured_field_accuracy is not None
            else "Not Yet Audited"
        )

        lines = [
            "# DataHarvest Pro — Data Quality & Verification Report",
            "",
            f"- **Generated At (UTC)**: `{self.generated_at}`",
            f"- **Run ID**: `{self.run_id or 'latest'}`",
            "",
            "## 1. Operational Extraction vs. Measured Accuracy",
            "",
            "> **Metric Distinction**: *Extraction Success Rate* measures HTTP fetch and parser execution reliability. "
            "*Schema Compliance* measures structural and data-type validation only — passing format validation does **not** "
            "establish independent factual accuracy. *Measured Accuracy* requires verification against source pages or ground truth.",
            "",
            "| Metric | Value | Notes |",
            "|---|---|---|",
            f"| **Extraction Success Rate** | `{esr_str}` | `{self.pages_succeeded:,} / {self.pages_attempted:,}` pages/batches succeeded |",
            f"| **Schema Compliance Rate** | `{self.schema_compliance_rate * 100:.2f}%` | Format & required-field validation only (not factual accuracy) |",
            f"| **Measured Record Accuracy** | `{rec_acc}` | Mode: `{self.accuracy_audit.audit_mode}` (`{self.accuracy_audit.exact_record_matches:,} / {self.accuracy_audit.audited_records:,}` records) |",
            f"| **Measured Field Accuracy** | `{fld_acc}` | `{self.accuracy_audit.matching_fields:,} / {self.accuracy_audit.total_fields_compared:,}` fields exact match |",
            f"| **Overall Coverage Rate** | `{cov_str}` | `{self.total_valid_records:,}` valid unique records |",
            f"| **Overall Field Completeness** | `{self.overall_field_completeness * 100:.2f}%` | Non-null, non-placeholder field population |",
            f"| **Duplicates Skipped** | `{self.duplicates_skipped:,}` | Cross-URL duplicates: `{self.cross_url_duplicates:,}` |",
            f"| **Quarantined / Rejected Records** | `{self.rejected_records_count:,}` | Failed schema/required-field validation |",
            f"| **Processing Errors** | `{self.processing_errors_count:,}` | Malformed rows, broken files, or unrecoverable page errors |",
            f"| **Records with Suspicious Flags** | `{self.total_suspicious_records:,}` | Flagged without fabricating values |",
            "",
            "## 2. Source Distribution & Coverage",
            "",
            "| Site ID | Valid Records | Expected | Coverage | Completeness | Suspicious Records |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for s in self.per_site:
            s_cov = f"{s.coverage_rate * 100:.2f}%" if s.coverage_rate is not None else "N/A"
            s_exp = f"{s.expected_records:,}" if s.expected_records is not None else "Unknown"
            lines.append(
                f"| `{s.site_id}` | {s.unique_valid_records:,} | {s_exp} | {s_cov} | "
                f"{s.overall_completeness * 100:.2f}% | {s.suspicious_records_count:,} |"
            )

        if self.per_column_completeness:
            lines.extend(["", "## 2b. Per-Column Completeness", "", "| Column | Populated Rate | Missing / Empty Rate |", "|---|---:|---:|"])
            for col_name, ratio in self.per_column_completeness.items():
                lines.append(f"| `{col_name}` | `{ratio * 100:.2f}%` | `{(1.0 - ratio) * 100:.2f}%` |")

        if self.reconciliation_summary:
            rc = self.reconciliation_summary
            lines.extend(
                [
                    "",
                    "## 2c. Import / Extraction & Export Reconciliation",
                    "",
                    "| Stage | Count |",
                    "|---|---:|",
                    f"| Total Input Records Seen | {int(rc.get('total_input_records', 0)):,} |",
                    f"| Valid Unique Records Stored | {int(rc.get('valid_records', self.total_valid_records)):,} |",
                    f"| Invalid / Rejected Records | {int(rc.get('invalid_records', self.rejected_records_count)):,} |",
                    f"| Duplicates Skipped | {int(rc.get('duplicates_skipped', self.duplicates_skipped)):,} |",
                    f"| Processing / Parse Errors | {int(rc.get('processing_errors', self.processing_errors_count)):,} |",
                    f"| Exported / Delivered Records | {f'{self.exported_records_count:,}' if self.exported_records_count is not None else 'Pending export'} |",
                    f"| Reconciliation Status | `{'RECONCILED' if rc.get('reconciled_ok', True) else 'DISCREPANCY_DETECTED'}` |",
                ]
            )

        if self.suspicious_flag_counts:
            lines.extend(["", "## 3. Suspicious Flag Breakdown", "", "| Flag Category | Count |", "|---|---:|"])
            for k, v in sorted(self.suspicious_flag_counts.items(), key=lambda x: (-x[1], x[0])):
                lines.append(f"| `{k}` | {v:,} |")

        fa = self.field_availability
        if (fa.present_fields + fa.missing_fields + fa.unavailable_fields + fa.invalid_fields + fa.failed_fields) > 0:
            lines.extend(
                [
                    "",
                    "## 4. Field Availability vs. Extraction Failures (5-State Classification)",
                    "",
                    "> **Distinction**: `Missing` and `Unavailable` reflect data genuinely absent or marked private/N/A at the source (kept empty, never fabricated). `Failed` reflects an isolated parser/extraction failure.",
                    "",
                    "| Field Classification | Total Cells | Meaning |",
                    "|---|---:|---|",
                    f"| **Present** | {fa.present_fields:,} | Valid normalized value extracted |",
                    f"| **Missing (Genuinely Absent)** | {fa.missing_fields:,} | Field not present on source page (left empty) |",
                    f"| **Unavailable (Source Marked Private/N/A)** | {fa.unavailable_fields:,} | Explicitly unavailable at source (left empty, never `0`) |",
                    f"| **Invalid (Optional Cleared)** | {fa.invalid_fields:,} | Malformed optional value cleared without fabrication |",
                    f"| **Failed (Extraction Error)** | {fa.failed_fields:,} | Isolated sub-block parse failure (e.g. corrupt JSON-LD) |",
                ]
            )

        if self.geographic_coverage:
            lines.extend(
                [
                    "",
                    "## 5. Non-Identifying Aggregate Geographic Coverage",
                    "",
                    f"- **Unique Cities Represented**: `{self.unique_cities_count:,}` | **Records Without City**: `{self.missing_city_records:,}`",
                    "",
                    "| City (Aggregate Only — Zero PII) | Records | Share | Sources |",
                    "|---|---:|---:|---:|",
                ]
            )
            for geo in self.geographic_coverage[:25]:
                lines.append(
                    f"| {geo.city} | {geo.record_count:,} | {geo.share_pct:.2f}% | {geo.sources_count} |"
                )

        if self.accuracy_audit.discrepancies:
            lines.extend(["", "## 6. Sample Audit Discrepancies (Up to 25)", ""])
            for d in self.accuracy_audit.discrepancies[:25]:
                lines.append(
                    f"- `{d.record_uid}` (`{d.field_name}`): stored={d.stored_value!r} vs reference={d.reference_value!r} ({d.source_url})"
                )

        narrative = self.to_customer_narrative()
        lines.extend(
            [
                "",
                "## Executive Summary (Plain English)",
                "",
                f"- **What was collected**: {narrative['what_was_collected']}",
                f"- **What was validated**: {narrative['what_was_validated']}",
                f"- **What could not be collected**: {narrative['what_could_not_be_collected']}",
                f"- **What was excluded**: {narrative['what_was_excluded']}",
                f"- **What was audited**: {narrative['what_was_audited']}",
                f"- **What remains uncertain**: {narrative['what_remains_uncertain']}",
            ]
        )

        return "\n".join(lines) + "\n"

    def to_sheets_summary_rows(self) -> list[list[Any]]:
        rows: list[list[Any]] = [
            ["DataHarvest Pro Quality Summary", self.generated_at],
            ["Run ID", self.run_id or "latest"],
            [
                "Extraction Success Rate",
                round(self.extraction_success_rate, 6) if self.extraction_success_rate is not None else "N/A",
            ],
            [
                "Measured Record Accuracy",
                round(self.accuracy_audit.measured_record_accuracy, 6)
                if self.accuracy_audit.measured_record_accuracy is not None
                else "Not Audited",
            ],
            [
                "Overall Coverage Rate",
                round(self.overall_coverage_rate, 6) if self.overall_coverage_rate is not None else "N/A",
            ],
            ["Overall Field Completeness", round(self.overall_field_completeness, 6)],
            ["Total Valid Unique Records", self.total_valid_records],
            ["Duplicates Skipped", self.duplicates_skipped],
            ["Rejected Records", self.rejected_records_count],
            [],
            ["Site ID", "Site Name", "Valid Records", "Expected Records", "Coverage Rate", "Completeness", "Suspicious"],
        ]
        for s in self.per_site:
            rows.append(
                [
                    s.site_id,
                    s.site_name,
                    s.unique_valid_records,
                    s.expected_records if s.expected_records is not None else "",
                    round(s.coverage_rate, 6) if s.coverage_rate is not None else "",
                    round(s.overall_completeness, 6),
                    s.suspicious_records_count,
                ]
            )
        return rows


class QualityAnalyzer:
    """Computes completeness, coverage, anomaly counts, and random-sample or full accuracy audits."""

    def __init__(self, storage: StorageEngine, sites: list[SiteConfig]) -> None:
        self.storage = storage
        self.sites_by_id = {s.site_id: s for s in sites}

    async def audit_random_sample_against_live_source(
        self,
        sample_size: int = 50,
        site_id: str | None = None,
        seed: int = 42,
        user_agent: str = "DataHarvestPro-Auditor/1.0",
    ) -> AuditSummary:
        """Re-fetch source pages for a random sample of stored records and verify field-by-field match."""
        sampled = self.storage.sample_records(sample_size=sample_size, site_id=site_id, seed=seed)
        if not sampled:
            return AuditSummary(audit_mode="live_source_sample")

        httpx_fetcher = HTTPXFetcher(user_agent=user_agent, max_connections=16)
        pw_fetcher = PlaywrightFetcher(user_agent=user_agent, pool_size=2)
        adapters = {sid: AdapterRegistry.create(sc) for sid, sc in self.sites_by_id.items()}

        audited_count = 0
        exact_matches = 0
        total_fields = 0
        matching_fields = 0
        per_field_totals: dict[str, int] = {}
        per_field_matches: dict[str, int] = {}
        discrepancies: list[FieldDiscrepancy] = []

        url_cache: dict[tuple[str, bool], dict[str, dict[str, Any]]] = {}

        try:
            for stored in sampled:
                sid = stored["site_id"]
                site_cfg = self.sites_by_id.get(sid)
                if site_cfg is None:
                    continue
                url = stored["source_url"]
                use_js = bool(stored.get("rendered_via_js"))
                cache_key = (url, use_js)

                if cache_key not in url_cache:
                    uid_map: dict[str, dict[str, Any]] = {}
                    for attempt in range(max(1, site_cfg.max_retries + 1)):
                        try:
                            if use_js:
                                outcome = await pw_fetcher.fetch(
                                    url,
                                    wait_for_selector=site_cfg.wait_for_selector,
                                    timeout_s=site_cfg.request_timeout_s,
                                )
                            else:
                                outcome = await httpx_fetcher.fetch(url, timeout_s=site_cfg.request_timeout_s)
                            parsed = adapters[sid].parse(outcome)
                            if parsed.needs_js_render and not use_js:
                                outcome = await pw_fetcher.fetch(
                                    url,
                                    wait_for_selector=site_cfg.wait_for_selector,
                                    timeout_s=site_cfg.request_timeout_s,
                                )
                                parsed = adapters[sid].parse(outcome)

                            for raw in parsed.records:
                                canon = process_and_validate_record(raw, site_cfg)
                                if canon.record_uid:
                                    uid_map[canon.record_uid] = canon.data
                            break
                        except TransientFetchError as exc:
                            wait_s = exc.retry_after_s if exc.retry_after_s is not None else (0.1 * (2 ** attempt))
                            await asyncio.sleep(min(wait_s, 3.0))
                        except Exception:
                            break
                    url_cache[cache_key] = uid_map

                ref_data = url_cache[cache_key].get(stored["record_uid"])
                audited_count += 1
                field_names = [f.name for f in site_cfg.fields]

                if ref_data is None:
                    for fname in field_names:
                        total_fields += 1
                        per_field_totals[fname] = per_field_totals.get(fname, 0) + 1
                        if len(discrepancies) < 50:
                            discrepancies.append(
                                FieldDiscrepancy(
                                    record_uid=stored["record_uid"],
                                    site_id=sid,
                                    external_id=stored.get("external_id"),
                                    source_url=url,
                                    field_name=fname,
                                    stored_value=stored["data"].get(fname),
                                    reference_value="<RECORD_MISSING_AT_SOURCE>",
                                )
                            )
                    continue

                record_all_ok = True
                for fname in field_names:
                    total_fields += 1
                    per_field_totals[fname] = per_field_totals.get(fname, 0) + 1
                    s_val = stored["data"].get(fname)
                    r_val = ref_data.get(fname)
                    if _values_equivalent(s_val, r_val):
                        matching_fields += 1
                        per_field_matches[fname] = per_field_matches.get(fname, 0) + 1
                    else:
                        record_all_ok = False
                        if len(discrepancies) < 50:
                            discrepancies.append(
                                FieldDiscrepancy(
                                    record_uid=stored["record_uid"],
                                    site_id=sid,
                                    external_id=stored.get("external_id"),
                                    source_url=url,
                                    field_name=fname,
                                    stored_value=s_val,
                                    reference_value=r_val,
                                )
                            )
                if record_all_ok:
                    exact_matches += 1
        finally:
            await pw_fetcher.close()
            await httpx_fetcher.close()

        return _build_audit_summary(
            mode="live_source_sample",
            audited_count=audited_count,
            exact_matches=exact_matches,
            total_fields=total_fields,
            matching_fields=matching_fields,
            per_field_totals=per_field_totals,
            per_field_matches=per_field_matches,
            discrepancies=discrepancies,
        )

    def audit_against_ground_truth(
        self,
        ground_truth: dict[tuple[str, str], dict[str, Any]],
        sample_size: int | None = None,
        seed: int = 42,
    ) -> AuditSummary:
        """Verify stored records against known ground truth keyed by (site_id, external_id)."""
        if sample_size is not None:
            records_iter = self.storage.sample_records(sample_size=sample_size, seed=seed)
            mode = "ground_truth_sample"
        else:
            records_iter = self.storage.iter_records()
            mode = "ground_truth_full"

        audited_count = 0
        exact_matches = 0
        total_fields = 0
        matching_fields = 0
        per_field_totals: dict[str, int] = {}
        per_field_matches: dict[str, int] = {}
        discrepancies: list[FieldDiscrepancy] = []

        for stored in records_iter:
            sid = stored["site_id"]
            ext_id = str(stored.get("external_id") or "")
            site_cfg = self.sites_by_id.get(sid)
            if site_cfg is None:
                continue

            ref_data = ground_truth.get((sid, ext_id))
            audited_count += 1
            field_names = [f.name for f in site_cfg.fields]

            if ref_data is None:
                for fname in field_names:
                    total_fields += 1
                    per_field_totals[fname] = per_field_totals.get(fname, 0) + 1
                    if len(discrepancies) < 50:
                        discrepancies.append(
                            FieldDiscrepancy(
                                record_uid=stored["record_uid"],
                                site_id=sid,
                                external_id=ext_id,
                                source_url=stored["source_url"],
                                field_name=fname,
                                stored_value=stored["data"].get(fname),
                                reference_value="<NOT_IN_GROUND_TRUTH>",
                            )
                        )
                continue

            record_ok = True
            for fname in field_names:
                if fname not in ref_data:
                    continue
                total_fields += 1
                per_field_totals[fname] = per_field_totals.get(fname, 0) + 1
                s_val = stored["data"].get(fname)
                r_val = ref_data.get(fname)
                if _values_equivalent(s_val, r_val):
                    matching_fields += 1
                    per_field_matches[fname] = per_field_matches.get(fname, 0) + 1
                else:
                    record_ok = False
                    if len(discrepancies) < 50:
                        discrepancies.append(
                            FieldDiscrepancy(
                                record_uid=stored["record_uid"],
                                site_id=sid,
                                external_id=ext_id,
                                source_url=stored["source_url"],
                                field_name=fname,
                                stored_value=s_val,
                                reference_value=r_val,
                            )
                        )
            if record_ok:
                exact_matches += 1

        return _build_audit_summary(
            mode=mode,
            audited_count=audited_count,
            exact_matches=exact_matches,
            total_fields=total_fields,
            matching_fields=matching_fields,
            per_field_totals=per_field_totals,
            per_field_matches=per_field_matches,
            discrepancies=discrepancies,
        )

    def generate_report(
        self,
        run_id: str | None = None,
        audit_summary: AuditSummary | None = None,
        *,
        processing_errors_count: int = 0,
        processing_error_samples: list[str] | None = None,
        exported_records_count: int | None = None,
    ) -> QualityReport:
        """Compute full completeness, coverage, anomaly, and extraction success report."""
        run_row = self.storage.get_run(run_id) if run_id else self.storage.get_latest_run()
        effective_run_id = str(run_row["run_id"]) if run_row else run_id

        pages_attempted = int(run_row["pages_attempted"]) if run_row else 0
        pages_succeeded = int(run_row["pages_succeeded"]) if run_row else 0
        pages_failed = int(run_row["pages_failed"]) if run_row else 0
        pages_blocked = int(run_row["pages_policy_blocked"]) if run_row else 0
        pages_not_mod = int(run_row["pages_not_modified"]) if run_row else 0
        rejected_cnt = int(run_row["records_rejected"]) if run_row else 0
        dups_skipped = int(run_row["duplicates_skipped"]) if run_row else 0
        cross_dups = int(run_row["cross_url_duplicates"]) if run_row else 0

        esr = (pages_succeeded / pages_attempted) if pages_attempted > 0 else None

        site_record_counts: dict[str, int] = {sid: 0 for sid in self.sites_by_id}
        site_susp_counts: dict[str, int] = {sid: 0 for sid in self.sites_by_id}
        site_field_nonnull: dict[str, dict[str, int]] = {
            sid: {f.name: 0 for f in sc.fields} for sid, sc in self.sites_by_id.items()
        }
        flag_category_counts: dict[str, int] = {}
        city_counts: dict[str, int] = {}
        city_sources: dict[str, set[str]] = {}
        missing_city_records = 0

        for rec in self.storage.iter_records():
            sid = rec["site_id"]
            site_record_counts[sid] = site_record_counts.get(sid, 0) + 1
            flags: list[str] = rec.get("suspicious_flags", [])
            if flags:
                site_susp_counts[sid] = site_susp_counts.get(sid, 0) + 1
                for fl in flags:
                    parts = fl.split(":")
                    cat = ":".join(parts[:2]) if len(parts) >= 2 else fl
                    flag_category_counts[cat] = flag_category_counts.get(cat, 0) + 1

            data = rec["data"]
            raw_city = data.get("City") if "City" in data else data.get("city")
            if isinstance(raw_city, str) and raw_city.strip():
                c_key = raw_city.strip()
                city_counts[c_key] = city_counts.get(c_key, 0) + 1
                city_sources.setdefault(c_key, set()).add(sid)
            elif "City" in data or "city" in data:
                missing_city_records += 1

            if sid in site_field_nonnull:
                fmap = site_field_nonnull[sid]
                for fname in fmap:
                    if data.get(fname) is not None and data.get(fname) != "":
                        fmap[fname] += 1

        per_site_metrics: list[SiteQualityMetrics] = []
        total_valid = 0
        total_susp = 0
        total_expected_accum = 0
        all_sites_have_expected = len(self.sites_by_id) > 0
        global_populated_cells = 0
        global_total_cells = 0

        for sid, sc in self.sites_by_id.items():
            cnt = site_record_counts.get(sid, 0)
            susp_cnt = site_susp_counts.get(sid, 0)
            total_valid += cnt
            total_susp += susp_cnt

            if sc.expected_total_records is not None and sc.expected_total_records > 0:
                cov = min(1.0, cnt / sc.expected_total_records)
                total_expected_accum += sc.expected_total_records
            else:
                cov = None
                all_sites_have_expected = False

            f_comp: dict[str, float] = {}
            site_pop = 0
            site_cells = cnt * len(sc.fields)
            for f in sc.fields:
                nn = site_field_nonnull[sid][f.name]
                f_comp[f.name] = round(nn / cnt, 6) if cnt > 0 else 0.0
                site_pop += nn

            global_populated_cells += site_pop
            global_total_cells += site_cells
            site_overall_comp = round(site_pop / site_cells, 6) if site_cells > 0 else 0.0

            per_site_metrics.append(
                SiteQualityMetrics(
                    site_id=sid,
                    site_name=sc.name,
                    unique_valid_records=cnt,
                    expected_records=sc.expected_total_records,
                    coverage_rate=round(cov, 6) if cov is not None else None,
                    suspicious_records_count=susp_cnt,
                    field_completeness=f_comp,
                    overall_completeness=site_overall_comp,
                )
            )

        overall_expected = total_expected_accum if all_sites_have_expected and total_expected_accum > 0 else None
        overall_cov = (
            round(min(1.0, total_valid / overall_expected), 6)
            if overall_expected is not None
            else None
        )
        overall_comp = (
            round(global_populated_cells / global_total_cells, 6)
            if global_total_cells > 0
            else 0.0
        )

        # Compute aggregate per-column completeness across all configured sites in declaration order
        col_pop_totals: dict[str, int] = {}
        col_row_totals: dict[str, int] = {}
        for sid, sc in self.sites_by_id.items():
            cnt = site_record_counts.get(sid, 0)
            for f in sc.fields:
                col_pop_totals[f.name] = col_pop_totals.get(f.name, 0) + site_field_nonnull[sid][f.name]
                col_row_totals[f.name] = col_row_totals.get(f.name, 0) + cnt
        per_column_comp: dict[str, float] = {
            fname: (round(col_pop_totals[fname] / col_row_totals[fname], 6) if col_row_totals[fname] > 0 else 0.0)
            for fname in col_row_totals
        }

        schema_denom = total_valid + rejected_cnt
        schema_compliance = round(total_valid / schema_denom, 6) if schema_denom > 0 else 1.0
        total_input_seen = total_valid + rejected_cnt + dups_skipped + processing_errors_count
        reconciled_ok = (exported_records_count is None) or (exported_records_count == total_valid)
        reconciliation_summary = {
            "total_input_records": total_input_seen,
            "valid_records": total_valid,
            "invalid_records": rejected_cnt,
            "duplicates_skipped": dups_skipped,
            "processing_errors": processing_errors_count,
            "exported_records": exported_records_count,
            "reconciled_ok": reconciled_ok,
        }

        recon_rows = [
            r
            for r in self.storage.get_source_reconciliation(effective_run_id)
            if not self.sites_by_id or r["site_id"] in self.sites_by_id
        ]
        field_avail = FieldAvailabilitySummary(
            present_fields=sum(int(r.get("fields_present") or 0) for r in recon_rows),
            missing_fields=sum(int(r.get("fields_missing") or 0) for r in recon_rows),
            unavailable_fields=sum(int(r.get("fields_unavailable") or 0) for r in recon_rows),
            invalid_fields=sum(int(r.get("fields_invalid") or 0) for r in recon_rows),
            failed_fields=sum(int(r.get("fields_failed") or 0) for r in recon_rows),
        )

        geo_entries: list[GeographicCoverageEntry] = []
        if city_counts:
            denom = max(1, total_valid)
            for c_name, c_cnt in sorted(city_counts.items(), key=lambda x: (-x[1], x[0])):
                geo_entries.append(
                    GeographicCoverageEntry(
                        city=c_name,
                        record_count=c_cnt,
                        share_pct=round((c_cnt / denom) * 100.0, 2),
                        sources_count=len(city_sources.get(c_name, set())),
                    )
                )

        return QualityReport(
            generated_at=datetime.now(UTC).isoformat(),
            run_id=effective_run_id,
            pages_attempted=pages_attempted,
            pages_succeeded=pages_succeeded,
            pages_failed=pages_failed,
            pages_policy_blocked=pages_blocked,
            pages_not_modified=pages_not_mod,
            extraction_success_rate=round(esr, 6) if esr is not None else None,
            total_valid_records=total_valid,
            total_expected_records=overall_expected,
            overall_coverage_rate=overall_cov,
            rejected_records_count=rejected_cnt,
            duplicates_skipped=dups_skipped,
            cross_url_duplicates=cross_dups,
            overall_field_completeness=overall_comp,
            per_column_completeness=per_column_comp,
            schema_compliance_rate=schema_compliance,
            processing_errors_count=processing_errors_count,
            processing_error_samples=list((processing_error_samples or [])[:25]),
            exported_records_count=exported_records_count,
            reconciliation_summary=reconciliation_summary,
            total_suspicious_records=total_susp,
            suspicious_flag_counts=flag_category_counts,
            field_availability=field_avail,
            unique_cities_count=len(city_counts),
            missing_city_records=missing_city_records,
            geographic_coverage=geo_entries,
            per_site=per_site_metrics,
            accuracy_audit=audit_summary or AuditSummary(),
        )


def _values_equivalent(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if isinstance(a, float) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return abs(a - float(b)) <= 1e-4
    if isinstance(b, float) and isinstance(a, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - b) <= 1e-4
    return a == b


def _build_audit_summary(
    *,
    mode: str,
    audited_count: int,
    exact_matches: int,
    total_fields: int,
    matching_fields: int,
    per_field_totals: dict[str, int],
    per_field_matches: dict[str, int],
    discrepancies: list[FieldDiscrepancy],
) -> AuditSummary:
    rec_acc = round(exact_matches / audited_count, 6) if audited_count > 0 else None
    fld_acc = round(matching_fields / total_fields, 6) if total_fields > 0 else None
    per_field_acc = {
        fname: round(per_field_matches.get(fname, 0) / tot, 6)
        for fname, tot in per_field_totals.items()
        if tot > 0
    }
    return AuditSummary(
        audit_mode=mode,
        audited_records=audited_count,
        exact_record_matches=exact_matches,
        measured_record_accuracy=rec_acc,
        total_fields_compared=total_fields,
        matching_fields=matching_fields,
        measured_field_accuracy=fld_acc,
        per_field_accuracy=per_field_acc,
        discrepancies=discrepancies,
    )
