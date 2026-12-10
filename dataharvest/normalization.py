"""Deterministic, non-fabricating data normalization utilities with explicit field-state classification."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import UTC
from typing import Any

from dateutil import parser as date_parser

from dataharvest.config import FieldRule
from dataharvest.discovery import canonicalize_url


_WHITESPACE_RE = re.compile(r"\s+")
_CURRENCY_TOKENS_RE = re.compile(r"(?:\b(?:USD|EUR|GBP|CAD|AUD|JPY|CHF|CNY)\b|[$€£¥₹])", re.IGNORECASE)
_STRICT_FLOAT_RE = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)$")
_COMPACT_COUNT_RE = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+))\s*([kmbKMB])?$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
_PHONE_ALLOWED_RE = re.compile(r"^[+\d()\s.\-]+(?:\s*(?:ext\.?|x)\s*\d{1,6})?$", re.IGNORECASE)
_ISO_FAST_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_FAST_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:Z|\+00:00)?$")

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
        "—",
        "unknown",
        "not available",
        "unavailable",
        "private",
        "hidden",
        "locked",
        "undisclosed",
        "not disclosed",
    }
)


def is_placeholder_token(raw: Any) -> bool:
    """Return True if a string represents an unavailable or placeholder token such as 'N/A', 'TBD', or 'Private'."""
    if not isinstance(raw, str):
        return False
    cleaned = _WHITESPACE_RE.sub(" ", html.unescape(raw)).strip().lower()
    return cleaned in _PLACEHOLDER_STRINGS


def normalize_text(value: Any) -> str | None:
    """Unescape HTML entities, NFC-normalize Unicode, and collapse whitespace without fabricating values."""
    if value is None:
        return None
    text = str(value)
    if "&" in text:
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


def normalize_compact_int(value: Any) -> tuple[int | None, str | None]:
    """Parse integer counts supporting social metric suffixes ('12,450', '18.4K', '1.25M', '2B').

    Never fabricates 0 when missing or marked unavailable ('Private', 'Hidden', 'N/A').
    """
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

    cleaned = text.replace(",", "").strip()
    for suffix_word in ("likes", "followers", "subscribers", "fans"):
        if cleaned.lower().endswith(suffix_word):
            cleaned = cleaned[: -len(suffix_word)].strip()

    if cleaned.startswith("+"):
        cleaned = cleaned[1:].strip()

    m = _COMPACT_COUNT_RE.match(cleaned)
    if not m:
        return None, f"INVALID_COMPACT_INT:{text[:64]}"

    num_str, unit = m.group(1), m.group(2)
    try:
        base_num = float(num_str)
    except ValueError:
        return None, f"INVALID_COMPACT_INT:{text[:64]}"

    if unit is None:
        if "." in num_str:
            return None, f"NON_INTEGER_COUNT:{text[:64]}"
        return int(num_str), None

    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[unit.lower()]
    return int(round(base_num * mult)), None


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
    if "://" in text and not text.lower().startswith(("http://", "https://")):
        return None, f"UNSUPPORTED_URL_SCHEME:{text[:64]}"
    if " " in text:
        return None, f"INVALID_URL_WHITESPACE:{text[:64]}"
    canonical = canonicalize_url(text, base_url)
    if not canonical.startswith(("http://", "https://")):
        return None, f"INVALID_URL:{text[:64]}"
    host_part = canonical.split("://", 1)[1].split("/", 1)[0]
    if not host_part or ("." not in host_part and not host_part.startswith(("localhost", "127.0.0.1"))):
        return None, f"INVALID_URL_HOST:{text[:64]}"
    return canonical, None


def normalize_email(value: Any) -> tuple[str | None, str | None]:
    """Validate and normalize email addresses without fabricating missing values."""
    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"
    if text.lower().startswith("mailto:"):
        text = text[7:].split("?", 1)[0].strip()
    if not text:
        return None, None
    if ".." in text or not _EMAIL_RE.match(text):
        return None, f"INVALID_EMAIL:{text[:64]}"
    return text.lower(), None


def normalize_phone(value: Any) -> tuple[str | None, str | None]:
    """Validate and normalize phone numbers while preserving country codes and extensions."""
    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"
    if text.lower().startswith("tel:"):
        text = text[4:].strip()
    if not text:
        return None, None
    if not _PHONE_ALLOWED_RE.match(text):
        return None, f"INVALID_PHONE:{text[:64]}"
    main_part = re.split(r"(?:ext\.?|x)", text, maxsplit=1, flags=re.IGNORECASE)[0]
    digits = [ch for ch in main_part if ch.isdigit()]
    if not (7 <= len(digits) <= 16):
        return None, f"INVALID_PHONE_LENGTH:{text[:64]}"
    return text, None


def normalize_iso_date(value: Any) -> tuple[str | None, str | None]:
    """Normalize dates/timestamps to canonical ISO-8601 UTC strings without inventing dates."""
    text = normalize_text(value)
    if text is None:
        return None, None
    if is_placeholder_token(text):
        return None, f"PLACEHOLDER:{text}"

    # Fast-path common YYYY-MM-DD and YYYY-MM-DDTHH:MM:SSZ strings (avoids slow dateutil parse at 160k scale!)
    m_date = _ISO_FAST_DATE_RE.match(text)
    if m_date:
        yr, mo, dy = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
        if 1 <= mo <= 12 and 1 <= dy <= 31 and yr >= 1:
            return text, None

    m_dt = _ISO_FAST_DT_RE.match(text)
    if m_dt:
        return f"{m_dt.group(1)}T{m_dt.group(2)}Z", None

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


def normalize_record_fields_with_states(
    raw_fields: dict[str, Any],
    field_rules: list[FieldRule],
    source_url: str | None = None,
    failed_fields: set[str] | None = None,
) -> tuple[dict[str, Any], list[str], list[str], dict[str, str]]:
    """Normalize fields and explicitly classify each field as present, missing, unavailable, invalid, or failed."""
    normalized: dict[str, Any] = {}
    type_errors: list[str] = []
    placeholder_flags: list[str] = []
    field_states: dict[str, str] = {}
    failed_set = failed_fields or set()

    rules_by_name = {rule.name: rule for rule in field_rules}

    for field_name, rule in rules_by_name.items():
        if field_name in failed_set:
            normalized[field_name] = None
            field_states[field_name] = "failed"
            continue

        raw_val = raw_fields.get(field_name)
        if raw_val is None and rule.static_value is not None:
            raw_val = rule.static_value

        err: str | None = None
        norm_val: Any = None

        if rule.field_type == "str":
            norm_val = normalize_text(raw_val)
            if norm_val is not None and is_placeholder_token(norm_val):
                placeholder_flags.append(f"SUSPICIOUS_PLACEHOLDER:{field_name}:{norm_val}")
                norm_val = None
                field_states[field_name] = "unavailable"
            else:
                field_states[field_name] = "present" if norm_val is not None else "missing"
            normalized[field_name] = norm_val
            continue

        if rule.field_type == "int":
            norm_val, err = normalize_int(raw_val)
        elif rule.field_type == "compact_int":
            norm_val, err = normalize_compact_int(raw_val)
        elif rule.field_type == "float":
            norm_val, err = normalize_float(raw_val)
        elif rule.field_type == "bool":
            norm_val, err = normalize_bool(raw_val)
        elif rule.field_type == "url":
            norm_val, err = normalize_url_field(raw_val, base_url=source_url)
        elif rule.field_type == "email":
            norm_val, err = normalize_email(raw_val)
        elif rule.field_type == "phone":
            norm_val, err = normalize_phone(raw_val)
        elif rule.field_type == "iso_date":
            norm_val, err = normalize_iso_date(raw_val)
        else:
            norm_val = normalize_text(raw_val)

        if err is not None:
            if err.startswith("PLACEHOLDER:"):
                placeholder_flags.append(f"SUSPICIOUS_PLACEHOLDER:{field_name}:{err.split(':', 1)[1]}")
                field_states[field_name] = "unavailable"
            else:
                type_errors.append(f"TYPE_ERROR:{field_name}:{err}")
                field_states[field_name] = "invalid"
        else:
            field_states[field_name] = "present" if norm_val is not None else "missing"

        normalized[field_name] = norm_val

    for extra_key, extra_val in raw_fields.items():
        if extra_key not in rules_by_name:
            norm_extra = normalize_text(extra_val) if isinstance(extra_val, str) else extra_val
            normalized[extra_key] = norm_extra
            field_states[extra_key] = "present" if norm_extra is not None else "missing"

    return normalized, type_errors, placeholder_flags, field_states


def normalize_record_fields(
    raw_fields: dict[str, Any],
    field_rules: list[FieldRule],
    source_url: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Backward-compatible 3-tuple wrapper around normalize_record_fields_with_states."""
    normalized, type_errors, placeholder_flags, _ = normalize_record_fields_with_states(
        raw_fields=raw_fields,
        field_rules=field_rules,
        source_url=source_url,
    )
    return normalized, type_errors, placeholder_flags
