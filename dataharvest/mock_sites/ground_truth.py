"""Deterministic 70,000-record synthetic dataset generator with known ground truth."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


CATEGORIES = (
    "Industrial Sensors",
    "Robotics Actuators",
    "Laboratory Optics",
    "Power Controllers",
    "Fluid Telemetry",
    "Thermal Regulators",
    "Precision Motors",
    "Safety Relays",
)

ADJECTIVES = (
    "Ultra",
    "Precision",
    "Compact",
    "Heavy-Duty",
    "Digital",
    "Modular",
    "High-Torque",
    "Calibrated",
)

NOUNS = (
    "Transducer",
    "Encoder",
    "Manifold",
    "Spectrometer",
    "Servo Drive",
    "Flowmeter",
    "Controller",
    "Module",
)


@dataclass(slots=True)
class MockDatasetSpec:
    """Distribution of synthetic ground-truth records across the 4 mock websites (default = 70,000)."""

    site1_count: int = 20_000
    site2_count: int = 22_000
    site3_count: int = 25_000
    site4_count: int = 3_000

    site1_page_size: int = 50
    site2_page_size: int = 50
    site3_page_size: int = 100
    site4_page_size: int = 100

    inject_cross_page_duplicates: bool = True
    inject_invalid_records: int = 0

    @property
    def total_valid_records(self) -> int:
        return self.site1_count + self.site2_count + self.site3_count + self.site4_count


@dataclass(slots=True)
class GeneratedMockDataset:
    spec: MockDatasetSpec
    # Per-site ordered list of raw display records (with formatting noise that normalizes to ground_truth)
    site_records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Authoritative expected normalized values keyed by (site_id, external_id)
    ground_truth: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    duplicate_records_injected: int = 0
    invalid_records_injected: int = 0


def generate_ground_truth_dataset(spec: MockDatasetSpec | None = None) -> GeneratedMockDataset:
    """Deterministically generate 70,000 synthetic records + realistic formatting noise & known ground truth."""
    active_spec = spec or MockDatasetSpec()
    dataset = GeneratedMockDataset(spec=active_spec)

    site_allocations = [
        ("site1_static_catalog", "S1", active_spec.site1_count),
        ("site2_paginated_table", "S2", active_spec.site2_count),
        ("site3_json_api", "S3", active_spec.site3_count),
        ("site4_js_spa", "S4", active_spec.site4_count),
    ]

    global_idx = 0
    for site_id, prefix, count in site_allocations:
        records_for_site: list[dict[str, Any]] = []
        for local_i in range(1, count + 1):
            global_idx += 1
            ext_id = f"{prefix}-{local_i:06d}"
            cat = CATEGORIES[global_idx % len(CATEGORIES)]
            adj = ADJECTIVES[(global_idx // 3) % len(ADJECTIVES)]
            noun = NOUNS[(global_idx // 7) % len(NOUNS)]

            # Include ampersands occasionally to verify HTML entity decoding accuracy
            if global_idx % 17 == 0:
                clean_title = f"{adj} R&D {noun} Series {local_i}"
            else:
                clean_title = f"{adj} {noun} Model {local_i}"

            # Every 40th record omits optional price; every 53rd omits optional rating (never fabricated!)
            if global_idx % 40 == 0:
                clean_price: float | None = None
                raw_price_display: str | None = "N/A" if (global_idx % 80 == 0) else None
            else:
                clean_price = round(19.5 + ((global_idx * 37) % 450000) / 100.0, 2)
                if clean_price >= 1000.0:
                    raw_price_display = f"${clean_price:,.2f}"
                else:
                    raw_price_display = f"USD {clean_price:.2f}"

            if global_idx % 53 == 0:
                clean_rating: float | None = None
                raw_rating_display: str | None = "TBD" if (global_idx % 106 == 0) else None
            else:
                clean_rating = round(3.0 + ((global_idx * 13) % 21) / 10.0, 2)
                raw_rating_display = f"{clean_rating:.2f}"

            in_stock = (global_idx % 5) != 0
            day = 1 + (global_idx % 28)
            month = 1 + ((global_idx // 28) % 12)
            iso_date = f"2026-{month:02d}-{day:02d}"

            expected_clean = {
                "external_id": ext_id,
                "title": clean_title,
                "category": cat,
                "price": clean_price,
                "rating": clean_rating,
                "in_stock": in_stock,
                "published_date": iso_date,
            }
            dataset.ground_truth[(site_id, ext_id)] = expected_clean

            raw_entry = {
                "external_id": ext_id,
                "title_raw": f"  {clean_title}  ",
                "category": cat,
                "price_num": clean_price,
                "price_str": raw_price_display,
                "rating_num": clean_rating,
                "rating_str": raw_rating_display,
                "in_stock_bool": in_stock,
                "in_stock_str": "In Stock" if in_stock else "Out of Stock",
                "published_date": iso_date,
            }
            records_for_site.append(raw_entry)

        # Optionally inject cross-page duplicate appearances (should be deduplicated cleanly!)
        if active_spec.inject_cross_page_duplicates and len(records_for_site) >= 20:
            dup_step = max(50, len(records_for_site) // 40)
            duplicates = [dict(records_for_site[i]) for i in range(0, len(records_for_site), dup_step)]
            records_for_site.extend(duplicates)
            dataset.duplicate_records_injected += len(duplicates)

        dataset.site_records[site_id] = records_for_site

    # Optionally inject intentionally malformed records into site1 for validation quarantine testing
    if active_spec.inject_invalid_records > 0 and "site1_static_catalog" in dataset.site_records:
        for bad_i in range(1, active_spec.inject_invalid_records + 1):
            dataset.site_records["site1_static_catalog"].append(
                {
                    "external_id": f"BAD-{bad_i:04d}",
                    "title_raw": "",  # Missing required title!
                    "category": "Corrupt Category",
                    "price_num": -99.5,
                    "price_str": "-$99.50",  # Violates min_value=0.0!
                    "rating_num": 9.9,
                    "rating_str": "9.9",  # Violates max_value=5.0!
                    "in_stock_bool": True,
                    "in_stock_str": "In Stock",
                    "published_date": "2026-01-15",
                }
            )
            dataset.invalid_records_injected += 1

    return dataset
