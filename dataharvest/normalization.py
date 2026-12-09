"""Deterministic, non-fabricating data normalization utilities."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import UTC, datetime
from typing import Any

from dateutil import parser as date_parser

from dataharvest.config import FieldRule
from dataharvest.discovery import canonicalize_url


_WHITESPACE_RE = re.compile(r"\s+")
_CURRENCY_TOKENS_RE = re.compile(r"(?:\b(?:USD|EUR|GBP|CAD|AUD|JPY|CHF|CNY)\b|[$€£¥₹])", re.IGNORECASE)
_STRICT_FLOAT_RE = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)$")
_PLACEHOLDER_STRINGS = frozenset(
    {
        "n/a",
        "na",
        "n.a.",
        "tbd",
        "tba",
        "null",
        "none",
        "undefined",
        "nil",
        "-",
        "--",
        "---",
        "unknown",
        "not available",
    }
)


def is_placeholder_token(raw: Any) -> bool:
    """Return True if a string represents a placeholder token such as 'N/A' or 'TBD'."""
    if not isinstance(raw, str):
        return False
    cleaned = _WHITESPACE_RE.sub(" ", html.unescape(raw)).strip().lower()
    return cleaned in _PLACEHOLDER_STRINGS


def normalize_text(value: Any) -> str | None:
    """Unescape HTML entities, NFC-normalize Unicode, and collapse whitespace without fabricating values."""
    if value is None:
        return None
    text = str(value)
    text = html.unescape(text)
    text = unicodedata.normalize("NFC", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text if text != "" else None


def normalize_int(value: Any) -> tuple[int | None, str | None]:
    """Parse integer values without fabricating 0 for missing or unparseable strings."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "BOOL_NOT_INT"
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if value.is_integer():
            return int(value), None
        return None, f"NON_INTEGER_FLOAT:{value}"

    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"

    cleaned = text.replace(",", "").replace(" ", "")
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    try:
        return int(cleaned), None
    except ValueError:
        return None, f"INVALID_INT:{text[:64]}"


def normalize_float(value: Any) -> tuple[float | None, str | None]:
    """Parse numeric/currency strings (e.g. '$1,299.50') without fabricating 0.0 on missing/invalid inputs."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "BOOL_NOT_FLOAT"
    if isinstance(value, (int, float)):
        return float(value), None

    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"

    negative = False
    working = text.strip()
    if working.startswith("(") and working.endswith(")"):
        negative = True
        working = working[1:-1].strip()

    working = _CURRENCY_TOKENS_RE.sub("", working)
    working = working.replace(",", "").replace(" ", "")
    if not _STRICT_FLOAT_RE.match(working):
        return None, f"INVALID_FLOAT:{text[:64]}"
    try:
        num = float(working)
        if negative and num > 0:
            num = -num
        return round(num, 6), None
    except ValueError:
        return None, f"INVALID_FLOAT:{text[:64]}"


def normalize_bool(value: Any) -> tuple[bool | None, str | None]:
    """Normalize boolean and stock-status strings without guessing unknown values."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, (int, float)):
        if value == 1:
            return True, None
        if value == 0:
            return False, None
        return None, f"INVALID_BOOL:{value}"

    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"

    lower = text.lower()
    if lower in {"true", "1", "yes", "y", "in stock", "in_stock", "available", "active"}:
        return True, None
    if lower in {"false", "0", "no", "n", "out of stock", "out_of_stock", "unavailable", "inactive", "sold out"}:
        return False, None
    return None, f"INVALID_BOOL:{text[:64]}"


def normalize_url_field(value: Any, base_url: str | None = None) -> tuple[str | None, str | None]:
    """Canonicalize relative or absolute HTTP/HTTPS URLs."""
    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"
    if text.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
        return None, f"NON_HTTP_URL:{text[:64]}"
    canonical = canonicalize_url(text, base_url)
    if not canonical.startswith(("http://", "https://")):
        return None, f"INVALID_URL:{text[:64]}"
    return canonical, None


def normalize_iso_date(value: Any) -> tuple[str | None, str | None]:
    """Normalize dates/timestamps to canonical ISO-8601 UTC strings without inventing dates."""
    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"
    try:
        dt = date_parser.parse(text)
    except (ValueError, TypeError, OverflowError):
        return None, f"INVALID_DATE:{text[:64]}"

    if dt.tzinfo is not None:
        dt_utc = dt.astimezone(UTC)
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), None
    if "T" in text or ":" in text:
        return dt.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), None
    return dt.strftime("%Y-%m-%d"), None


def normalize_record_fields(
    raw_fields: dict[str, Any],
    field_rules: list[FieldRule],
    source_url: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Normalize all fields according to FieldRule definitions.

    Returns:
        (normalized_data, type_errors, suspicious_placeholder_flags)
    """
    normalized: dict[str, Any] = {}
    type_errors: list[str] = []
    placeholder_flags: list[str] = []

    rules_by_name = {rule.name: rule for rule in field_rules}

    for field_name, rule in rules_by_name.items():
        raw_val = raw_fields.get(field_name)
        err: str | None = None
        norm_val: Any = None

        if rule.field_type == "str":
            norm_val = normalize_text(raw_val)
            if norm_val is not None and is_placeholder_token(norm_val):
                placeholder_flags.append(f"SUSPICIOUS_PLACEHOLDER:{field_name}:{norm_val}")
                norm_val = None
        elif rule.field_type == "int":
            norm_val, err = normalize_int(raw_val)
        elif rule.field_type == "float":
            norm_val, err = normalize_float(raw_val)
        elif rule.field_type == "bool":
            norm_val, err = normalize_bool(raw_val)
        elif rule.field_type == "url":
            norm_val, err = normalize_url_field(raw_val, base_url=source_url)
        elif rule.field_type == "iso_date":
            norm_val, err = normalize_iso_date(raw_val)
        else:
            norm_val = normalize_text(raw_val)

        if err is not None:
            if err.startswith("PLACEHOLDER:"):
                placeholder_flags.append(f"SUSPICIOUS_PLACEHOLDER:{field_name}:{err.split(':', 1)[1]}")
            else:
                type_errors.append(f"TYPE_ERROR:{field_name}:{err}")

        normalized[field_name] = norm_val

    for extra_key, extra_val in raw_fields.items():
        if extra_key not in rules_by_name:
            normalized[extra_key] = normalize_text(extra_val) if isinstance(extra_val, str) else extra_val

    return normalized, type_errors, placeholder_flags
