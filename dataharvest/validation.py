"""Explicit Pydantic extraction schemas, 5-state field tracking, constraint checks, and anomaly detection."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dataharvest.adapters.base import RawExtractedRecord
from dataharvest.config import FieldRule, SiteConfig
from dataharvest.deduplication import compute_content_hash, compute_record_uid
from dataharvest.normalization import normalize_record_fields_with_states


_RAW_HTML_TAG_RE = re.compile(r"<\s*(script|style|div|span|table|tr|td|a|img|iframe)\b", re.IGNORECASE)
_SUSPICIOUS_TEXT_RE = re.compile(
    r"\b(lorem ipsum|dolor sit amet|test product do not buy|sample placeholder|undefined|\[object Object\])\b",
    re.IGNORECASE,
)


class CanonicalExtractedRecord(BaseModel):
    """Explicit Pydantic schema representing a processed record with provenance and per-field state."""

    model_config = ConfigDict(extra="forbid")

    record_uid: str | None = None
    site_id: str = Field(..., min_length=1)
    external_id: str | None = None
    source_url: str = Field(..., min_length=4)
    extracted_at: str
    http_status: int = 200
    rendered_via_js: bool = False
    data: dict[str, Any] = Field(default_factory=dict)
    field_states: dict[str, str] = Field(default_factory=dict)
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
            low = name.lower()
            if ("price" in low or "amount" in low or "cost" in low) and val <= 0:
                flags.append(f"SUSPICIOUS_NON_POSITIVE_AMOUNT:{name}:{val}")
            elif ("likes" in low or "followers" in low) and val < 0:
                flags.append(f"SUSPICIOUS_NEGATIVE_METRIC:{name}:{val}")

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
    """Run deterministic normalization, 5-state field classification, Pydantic schema checks, and UID generation."""
    normalized_data, type_errors, placeholder_flags, field_states = normalize_record_fields_with_states(
        raw_fields=raw_record.fields,
        field_rules=site_config.fields,
        source_url=raw_record.source_url,
        failed_fields=raw_record.failed_fields,
    )

    rules_by_name = {r.name: r for r in site_config.fields}
    validation_errors: list[str] = []
    suspicious_flags: list[str] = list(placeholder_flags)

    # Route type errors according to per-field policy (reject_record vs nullify_field on optional fields)
    for terr in type_errors:
        parts = terr.split(":", 2)
        fname = parts[1] if len(parts) >= 2 else ""
        rule = rules_by_name.get(fname)
        if rule and not rule.required and rule.on_invalid == "nullify_field":
            normalized_data[fname] = None
            field_states[fname] = "invalid"
            suspicious_flags.append(f"INVALID_OPTIONAL_CLEARED:{fname}")
        else:
            validation_errors.append(terr)

    for rule in site_config.fields:
        val = normalized_data.get(rule.name)
        if rule.required and val is None:
            if field_states.get(rule.name) not in {"invalid", "failed"}:
                pass
            validation_errors.append(f"MISSING_REQUIRED:{rule.name}")
            continue

        if val is None:
            continue

        bound_error: str | None = None
        if rule.min_value is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
            if float(val) < rule.min_value:
                bound_error = f"BELOW_MIN:{rule.name}:{val}<{rule.min_value}"

        if bound_error is None and rule.max_value is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
            if float(val) > rule.max_value:
                bound_error = f"ABOVE_MAX:{rule.name}:{val}>{rule.max_value}"

        if bound_error is None and rule.pattern and isinstance(val, str):
            if not re.search(rule.pattern, val):
                bound_error = f"PATTERN_MISMATCH:{rule.name}"

        if bound_error is not None:
            field_states[rule.name] = "invalid"
            if not rule.required and rule.on_invalid == "nullify_field":
                suspicious_flags.extend(detect_suspicious_values({rule.name: val}, [rule]))
                normalized_data[rule.name] = None
                suspicious_flags.append(f"INVALID_OPTIONAL_CLEARED:{rule.name}:{bound_error}")
            else:
                validation_errors.append(bound_error)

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

    return CanonicalExtractedRecord.model_construct(
        record_uid=record_uid,
        site_id=raw_record.site_id,
        external_id=external_id,
        source_url=raw_record.source_url,
        extracted_at=raw_record.extracted_at,
        http_status=raw_record.http_status,
        rendered_via_js=raw_record.rendered_via_js,
        data=normalized_data,
        field_states=field_states,
        content_hash=content_hash,
        is_valid=is_valid,
        validation_errors=validation_errors,
        suspicious_flags=suspicious_flags,
    )
