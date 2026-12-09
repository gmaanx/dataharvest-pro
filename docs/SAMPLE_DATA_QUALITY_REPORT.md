# DataHarvest Pro — Sample Data Quality & Verification Report

- **Dataset**: 4-Website Synthetic Verification Run (`4,000` valid unique ground-truth records + `80` injected cross-page duplicates + `4` intentionally malformed records)
- **Chaos Conditions Active**: Transient HTTP `503` on `/site1/catalog/page-2.html` and periodic HTTP `429` rate limits (`Retry-After: 0.05s`)

---

## 1. Operational Extraction vs. Measured Accuracy

> **Metric Distinction**: *Extraction Success Rate* measures HTTP fetch and parser execution reliability across initial and retried attempts. *Measured Accuracy* measures verified semantic correctness of stored fields against live source pages and known ground truth.

| Metric | Value | Notes |
|---|---|---|
| **First-Attempt HTTP Success Rate** | `96.97%` | `64 / 66` HTTP attempts (2 transient `503`/`429` responses automatically recovered via backoff) |
| **Live Random-Sample Audited Accuracy** | `100.00%` | `50 / 50` randomly sampled records re-fetched and matched field-for-field against live source URLs |
| **Full Ground-Truth Measured Accuracy** | `100.00%` | `4,000 / 4,000` records (`28,000 / 28,000` fields) exact match against reference truth |
| **Overall Coverage Rate** | `100.00%` | `4,000 / 4,000` expected valid unique records collected |
| **Overall Field Completeness** | `99.38%` | Non-null, non-placeholder field population (missing optional fields preserved as `None`, never fabricated) |
| **Duplicates Removed** | `80` | Exact & cross-page duplicate appearances skipped cleanly |
| **Quarantined Invalid Records** | `4` | Missing required `title` and out-of-range negative prices excluded from clean output |

---

## 2. Executive Summary (Plain English)

- **What was collected**: Processed `64` source pages across Static HTML, Paginated HTML, Cursor JSON API, and JavaScript-Rendered SPA (plus `23` unchanged cached `HTTP 304` pages on incremental follow-up).
- **What was validated**: `4,000` unique records passed required-field and data-type checks (`99.4%` overall field completeness; records with upstream `"N/A"`/`"TBD"` placeholders carry non-fatal notes while preserving `None`).
- **What could not be collected**: `0` pages remained permanently failed after automatic exponential-backoff retries.
- **What was excluded**: `80` duplicate record appearances and `4` invalid records missing required fields or violating numeric bounds were excluded.
- **What was audited**: `50` live random-sample records (`100.00%` match) and all `4,000` ground-truth records (`100.00%` match) were verified.
- **What remains uncertain**: All discovered pages in this synthetic verification dataset were collected, validated, and verified against reference ground truth. On real production websites without an external ground-truth inventory, coverage and accuracy estimates rely on random-sample source auditing.
