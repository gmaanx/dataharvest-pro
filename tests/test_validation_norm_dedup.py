"""Tests for normalization, missing/suspicious fields, non-fabrication, deduplication, and secret redaction."""

from __future__ import annotations

from pathlib import Path

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import FieldRule, SiteConfig
from dataharvest.logging_utils import redact_sensitive
from dataharvest.storage import StorageEngine
from dataharvest.validation import process_and_validate_record


def _sample_site_config() -> SiteConfig:
    return SiteConfig(
        site_id="unit_site",
        name="Unit Test Site",
        base_url="https://unit.example.com",
        unique_key_fields=["external_id"],
        fields=[
            FieldRule(name="external_id", field_type="str", required=True),
            FieldRule(name="title", field_type="str", required=True),
            FieldRule(name="price", field_type="float", required=False, min_value=0.0),
            FieldRule(name="rating", field_type="float", required=False, min_value=0.0, max_value=5.0),
            FieldRule(name="published_date", field_type="iso_date", required=False),
        ],
    )


def test_missing_optional_and_placeholder_fields_never_fabricated() -> None:
    site = _sample_site_config()
    raw = RawExtractedRecord(
        site_id="unit_site",
        source_url="https://unit.example.com/item/1",
        fields={
            "external_id": "  SKU-001 ",
            "title": "Precision &amp; Valve   Assembly",
            "price": "N/A",
            "rating": None,
            "published_date": "May 14, 2026",
        },
    )
    canon = process_and_validate_record(raw, site)
    assert canon.is_valid is True
    assert canon.data["external_id"] == "SKU-001"
    assert canon.data["title"] == "Precision & Valve Assembly"
    # Never fabricate 0.0 for missing or placeholder numeric fields!
    assert canon.data["price"] is None
    assert canon.data["rating"] is None
    assert canon.data["published_date"] == "2026-05-14"
    assert any("SUSPICIOUS_PLACEHOLDER:price" in f for f in canon.suspicious_flags)


def test_missing_required_and_suspicious_values_quarantined(tmp_path: Path) -> None:
    site = _sample_site_config()
    bad_raw = RawExtractedRecord(
        site_id="unit_site",
        source_url="https://unit.example.com/item/bad",
        fields={
            "external_id": "SKU-BAD",
            "title": "",  # Missing required title
            "price": "-$15.00",  # Below min_value=0.0 & suspicious negative
            "rating": "9.5",  # Above max_value=5.0
            "published_date": "1920-01-01",
        },
    )
    canon = process_and_validate_record(bad_raw, site)
    assert canon.is_valid is False
    assert "MISSING_REQUIRED:title" in canon.validation_errors
    assert any(err.startswith("BELOW_MIN:price") for err in canon.validation_errors)
    assert any(err.startswith("ABOVE_MAX:rating") for err in canon.validation_errors)
    assert any("SUSPICIOUS_DATE_YEAR:published_date" in f for f in canon.suspicious_flags)

    storage = StorageEngine(tmp_path / "quarantine.db")
    try:
        stats = storage.write_processed_batch([canon], run_id="r1")
        assert stats.rejected == 1
        assert stats.inserted == 0
        assert storage.count_records() == 0
    finally:
        storage.close()


def test_deduplication_exact_cross_url_and_content_updates(tmp_path: Path) -> None:
    site = _sample_site_config()
    storage = StorageEngine(tmp_path / "dedup.db")
    try:
        r1 = process_and_validate_record(
            RawExtractedRecord(
                site_id="unit_site",
                source_url="https://unit.example.com/p/1",
                fields={"external_id": "SKU-10", "title": "Sensor A", "price": "$100.00"},
            ),
            site,
        )
        # Same UID & same content on a different URL (cross-URL duplicate)
        r1_cross = process_and_validate_record(
            RawExtractedRecord(
                site_id="unit_site",
                source_url="https://unit.example.com/featured/1",
                fields={"external_id": "SKU-10", "title": "Sensor A", "price": "USD 100"},
            ),
            site,
        )
        stats1 = storage.write_processed_batch([r1, r1_cross], run_id="run_a")
        assert stats1.inserted == 1
        assert stats1.duplicates_skipped == 1
        assert stats1.cross_url_duplicates == 1
        assert storage.count_records() == 1

        # Upstream price changed -> should update in-place, not duplicate!
        r1_updated = process_and_validate_record(
            RawExtractedRecord(
                site_id="unit_site",
                source_url="https://unit.example.com/p/1",
                fields={"external_id": "SKU-10", "title": "Sensor A", "price": "$125.00"},
            ),
            site,
        )
        stats2 = storage.write_processed_batch([r1_updated], run_id="run_b")
        assert stats2.inserted == 0
        assert stats2.updated == 1
        assert storage.count_records() == 1
    finally:
        storage.close()


def test_structured_logging_redacts_secrets() -> None:
    payload = {
        "site_id": "s1",
        "client_secret": "top-secret-value",
        "private_key": "-----BEGIN PRIVATE KEY-----\nMIIEvAIBADANBg...\n-----END PRIVATE KEY-----",
        "headers": {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.secret"},
        "note": "Token header Bearer abcdef123456 should never leak",
    }
    clean = redact_sensitive(payload)
    assert clean["client_secret"] == "***REDACTED***"
    assert clean["private_key"] == "***REDACTED***"
    assert clean["headers"]["Authorization"] == "***REDACTED***"
    assert "abcdef123456" not in clean["note"]
