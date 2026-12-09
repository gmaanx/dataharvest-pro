"""Explicit Pydantic extraction schemas, constraint checks, and suspicious-value detection."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import FieldRule, SiteConfig
from dataharvest.deduplication import compute_content_hash, compute_record_uid
from dataharvest.normalization import normalize_record_fields


_RAW_HTML_TAG_RE = re.compile(r"<\s*(script|style|div|span|table|tr|td|a|img|iframe)\b", re.IGNORECASE)
_SUSPICIOUS_TEXT_RE = re.compile(
    r"\b(lorem ipsum|dolor sit amet|test product do not buy|sample placeholder|undefined|\[object Object\])\b",
    re.IGNORECASE,
)


class CanonicalExtractedRecord(BaseModel):
    """Explicit Pydantic schema representing a processed record with provenance and quality flags."""

    model_config = ConfigDict(extra="forbid")

    record_uid: str | None = None
    site_id: str = Field(..., min_length=1)
    external_id: str | None = None
    source_url: str = Field(..., min_length=4)
    extracted_at: str
    http_status: int = 200
    rendered_via_js: bool = False
    data: dict[str, Any] = Field(default_factory=dict)
    content_hash: str
    is_valid: bool = True
    validation_errors: list[str] = Field(default_factory=list)
    suspicious_flags: list[str] = Field(default_factory=list)


def detect_suspicious_values(normalized_data: dict[str, Any], field_rules: list[FieldRule]) -> list[str]:
    """Inspect normalized fields for suspicious anomalies without modifying or fabricating data."""
    flags: list[str] = []
    rules_by_name = {r.name: r for r in field_rules}

    for name, val in normalized_data.items():
        if val is None:
            continue
        rule = rules_by_name.get(name)

        if isinstance(val, str):
            if _RAW_HTML_TAG_RE.search(val):
                flags.append(f"SUSPICIOUS_RAW_HTML:{name}")
            if _SUSPICIOUS_TEXT_RE.search(val):
                flags.append(f"SUSPICIOUS_DUMMY_TEXT:{name}")
            if len(val) > 10_000:
                flags.append(f"SUSPICIOUS_EXTREME_LENGTH:{name}:{len(val)}")
            if val in {"?", "??", "???", "..."}:
                flags.append(f"SUSPICIOUS_TRUNCATED_TOKEN:{name}:{val}")

        elif isinstance(val, (int, float)) and not isinstance(val, bool):
            if ("price" in name.lower() or "amount" in name.lower() or "cost" in name.lower()) and val <= 0:
                flags.append(f"SUSPICIOUS_NON_POSITIVE_AMOUNT:{name}:{val}")

        if rule and rule.field_type == "iso_date" and isinstance(val, str):
            try:
                year = int(val[:4])
                current_year = datetime.now(UTC).year
                if year < 1970 or year > current_year + 2:
                    flags.append(f"SUSPICIOUS_DATE_YEAR:{name}:{year}")
            except ValueError:
                pass

    return flags


def process_and_validate_record(
    raw_record: RawExtractedRecord,
    site_config: SiteConfig,
) -> CanonicalExtractedRecord:
    """Run deterministic normalization, Pydantic schema validation, UID generation, and anomaly checks."""
    normalized_data, type_errors, placeholder_flags = normalize_record_fields(
        raw_fields=raw_record.fields,
        field_rules=site_config.fields,
        source_url=raw_record.source_url,
    )

    validation_errors: list[str] = list(type_errors)
    suspicious_flags: list[str] = list(placeholder_flags)

    for rule in site_config.fields:
        val = normalized_data.get(rule.name)
        if rule.required and val is None:
            validation_errors.append(f"MISSING_REQUIRED:{rule.name}")
            continue

        if val is None:
            continue

        if rule.min_value is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
            if float(val) < rule.min_value:
                validation_errors.append(f"BELOW_MIN:{rule.name}:{val}<{rule.min_value}")

        if rule.max_value is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
            if float(val) > rule.max_value:
                validation_errors.append(f"ABOVE_MAX:{rule.name}:{val}>{rule.max_value}")

        if rule.pattern and isinstance(val, str):
            if not re.search(rule.pattern, val):
                validation_errors.append(f"PATTERN_MISMATCH:{rule.name}")

    suspicious_flags.extend(detect_suspicious_values(normalized_data, site_config.fields))
    suspicious_flags = list(dict.fromkeys(suspicious_flags))

    record_uid, missing_uid_keys = compute_record_uid(
        site_id=site_config.site_id,
        normalized_data=normalized_data,
        unique_key_fields=site_config.unique_key_fields,
    )
    if missing_uid_keys:
        for mk in missing_uid_keys:
            err_tag = f"MISSING_UNIQUE_KEY:{mk}"
            if err_tag not in validation_errors:
                validation_errors.append(err_tag)

    content_hash = compute_content_hash(normalized_data)
    primary_key_name = site_config.unique_key_fields[0] if site_config.unique_key_fields else "external_id"
    ext_val = normalized_data.get(primary_key_name)
    external_id = str(ext_val) if ext_val is not None else None

    is_valid = len(validation_errors) == 0 and record_uid is not None

    return CanonicalExtractedRecord(
        record_uid=record_uid,
        site_id=raw_record.site_id,
        external_id=external_id,
        source_url=raw_record.source_url,
        extracted_at=raw_record.extracted_at,
        http_status=raw_record.http_status,
        rendered_via_js=raw_record.rendered_via_js,
        data=normalized_data,
        content_hash=content_hash,
        is_valid=is_valid,
        validation_errors=validation_errors,
        suspicious_flags=suspicious_flags,
    )
