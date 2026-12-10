"""Schema mapping engine: automatic column matching, manual overrides, PII field safeguards, and reusable presets."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dataharvest.config import FieldRule
from dataharvest.schema_client import CLIENT_14_COLUMNS, build_client_14col_field_rules
from dataharvest.services.paths import get_presets_dir


# Personal contact & restricted social fields blocked from unauthorized real-PII population
RESTRICTED_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "Email",
        "Phone Number",
        "OnlyFans Link",
        "OnlyFans Likes",
        "Instagram Link",
        "Instagram Followers",
    }
)

_SYNTHETIC_SAFE_MARKERS = (
    ".example.invalid",
    ".example.org",
    ".example.com",
    "(555) 01",
    "-555-01",
    "127.0.0.1",
    "localhost",
)

# Deterministic alias dictionary mapping normalized incoming headers -> exact 14 client columns
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "Source Website": (
        "source website", "source_website", "source", "source_site", "site_name", "website_source",
        "origin", "platform", "directory", "provider",
    ),
    "City": (
        "city", "city_name", "town", "municipality", "location", "metro", "locality",
    ),
    "Profile URL": (
        "profile url", "profile_url", "profile link", "profile_link", "listing_url", "detail_url",
        "source_url", "record_url", "page_url", "canonical_url", "url", "link",
    ),
    "Name": (
        "name", "display_name", "business_name", "entity_name", "title", "full_name",
        "company_name", "listing_name", "profile_name",
    ),
    "Email": (
        "email", "email_address", "e_mail", "contact_email", "mail",
    ),
    "Phone Number": (
        "phone number", "phone_number", "phone", "telephone", "tel", "contact_phone", "mobile",
    ),
    "Personal Website": (
        "personal website", "personal_website", "website", "website_url", "homepage",
        "web", "company_website", "external_website", "site_url",
    ),
    "OnlyFans Link": (
        "onlyfans link", "onlyfans_link", "onlyfans_url", "onlyfans", "of_link", "of_url",
    ),
    "OnlyFans Likes": (
        "onlyfans likes", "onlyfans_likes", "of_likes",
    ),
    "Instagram Link": (
        "instagram link", "instagram_link", "instagram_url", "instagram", "ig_link", "ig_url",
    ),
    "Instagram Followers": (
        "instagram followers", "instagram_followers", "ig_followers",
    ),
    "Other Social Links": (
        "other social links", "other_social_links", "social_links", "other_socials", "socials",
    ),
    "Other Profile Data": (
        "other profile data", "other_profile_data", "profile_data", "bio", "description",
        "notes", "details", "summary", "attributes", "metadata", "category", "extra",
    ),
    "Date Scraped": (
        "date scraped", "date_scraped", "scraped_date", "scraped_at", "collected_at",
        "extracted_at", "last_extracted_at", "import_date", "date",
    ),
}


def _norm_header_key(raw: str) -> str:
    cleaned = re.sub(r"[\s\-_/]+", " ", raw.strip().lower())
    return cleaned.strip()


def is_synthetic_safe_value(value: Any) -> bool:
    """Return True if a non-empty value clearly belongs to reserved RFC 2606 / 555-01xx synthetic fixtures."""
    if value is None or value == "":
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return True
    s = str(value).lower()
    return any(tok in s for tok in _SYNTHETIC_SAFE_MARKERS)


class SchemaMappingPreset(BaseModel):
    """Reusable declarative mapping from arbitrary source file headers to the target spreadsheet schema."""

    model_config = ConfigDict(extra="forbid")

    preset_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str = ""
    target_columns: list[str] = Field(default_factory=lambda: list(CLIENT_14_COLUMNS))
    # Mapping: target_column_name -> source_column_header (or None if unmapped/empty)
    column_map: dict[str, str | None] = Field(default_factory=dict)
    required_fields: list[str] = Field(default_factory=lambda: ["Source Website", "Profile URL", "Name", "Date Scraped"])
    unique_key_fields: list[str] = Field(default_factory=lambda: ["Profile URL"])
    # Safe non-fabricating operational provenance defaults (Source Website / Date Scraped only)
    default_source_label: str | None = None
    default_date_scraped: str | None = None
    # By default, block populating restricted personal-information columns on real non-synthetic datasets
    block_restricted_pii_columns: bool = True
    allow_synthetic_rfc2606_pii: bool = False

    def build_field_rules(self, fallback_source_label: str | None = None) -> list[FieldRule]:
        """Build explicit FieldRule definitions preserving exact column order and configurable required flags."""
        base_rules = {
            r.name: r for r in build_client_14col_field_rules(source_label=self.default_source_label or fallback_source_label)
        }
        req_set = set(self.required_fields)
        ordered_rules: list[FieldRule] = []
        for col in self.target_columns:
            if col in base_rules:
                rule = base_rules[col].model_copy(deep=True)
                rule.required = col in req_set
                ordered_rules.append(rule)
            else:
                ordered_rules.append(FieldRule(name=col, field_type="str", required=(col in req_set)))
        return ordered_rules


def auto_map_columns(
    source_headers: list[str],
    target_columns: list[str] | None = None,
    *,
    block_restricted_pii_columns: bool = True,
) -> dict[str, str | None]:
    """Automatically map incoming source file headers to exact target columns using deterministic alias matching."""
    targets = list(target_columns or CLIENT_14_COLUMNS)
    norm_to_orig: dict[str, str] = {}
    for h in source_headers:
        nh = _norm_header_key(h)
        if nh and nh not in norm_to_orig:
            norm_to_orig[nh] = h

    used_sources: set[str] = set()
    mapping: dict[str, str | None] = {t: None for t in targets}

    # Pass 1: exact normalized match
    for t in targets:
        if block_restricted_pii_columns and t in RESTRICTED_PII_COLUMNS:
            continue
        nt = _norm_header_key(t)
        if nt in norm_to_orig and norm_to_orig[nt] not in used_sources:
            mapping[t] = norm_to_orig[nt]
            used_sources.add(norm_to_orig[nt])

    # Pass 2: alias lookup
    for t in targets:
        if mapping[t] is not None:
            continue
        if block_restricted_pii_columns and t in RESTRICTED_PII_COLUMNS:
            continue
        aliases = _COLUMN_ALIASES.get(t, ())
        for alias in aliases:
            na = _norm_header_key(alias)
            if na in norm_to_orig and norm_to_orig[na] not in used_sources:
                mapping[t] = norm_to_orig[na]
                used_sources.add(norm_to_orig[na])
                break

    return mapping


def apply_row_mapping(
    raw_row: dict[str, Any],
    preset: SchemaMappingPreset,
    *,
    source_provenance_label: str,
    fallback_profile_url: str,
    import_date_iso: str,
) -> tuple[dict[str, Any], int]:
    """Map one raw imported row to target schema fields without fabricating missing data or leaking restricted PII.

    Returns (mapped_fields_dict, restricted_pii_cells_blocked_count).
    """
    out: dict[str, Any] = {}
    blocked_pii_cells = 0

    for target_col in preset.target_columns:
        src_col = preset.column_map.get(target_col)
        val = raw_row.get(src_col) if src_col else None

        # Operational provenance metadata (never fabricates missing subject attributes!)
        if target_col == "Source Website" and (val is None or str(val).strip() == ""):
            val = preset.default_source_label or source_provenance_label
        elif target_col == "Date Scraped" and (val is None or str(val).strip() == ""):
            val = preset.default_date_scraped or import_date_iso
        elif target_col == "Profile URL" and src_col is None and (val is None or str(val).strip() == ""):
            val = fallback_profile_url

        if target_col in RESTRICTED_PII_COLUMNS and val is not None and str(val).strip() != "":
            if preset.block_restricted_pii_columns:
                if not (preset.allow_synthetic_rfc2606_pii and is_synthetic_safe_value(val)):
                    val = None
                    blocked_pii_cells += 1

        out[target_col] = val

    return out, blocked_pii_cells


def builtin_mapping_presets() -> list[SchemaMappingPreset]:
    return [
        SchemaMappingPreset(
            preset_id="builtin_client_14col_non_pii",
            name="Client 14-Column Layout (Authorized Non-PII)",
            description=(
                "Preserves the exact 14-column spreadsheet schema while blocking unauthorized "
                "real personal contact/social fields (Email, Phone, OnlyFans, Instagram)."
            ),
            block_restricted_pii_columns=True,
            allow_synthetic_rfc2606_pii=False,
        ),
        SchemaMappingPreset(
            preset_id="builtin_client_14col_synthetic",
            name="Client 14-Column Layout (Synthetic Test Fixtures)",
            description=(
                "Preserves all 14 columns for reserved RFC 2606 (.example.invalid / +1-555-01xx) "
                "synthetic test datasets while still blocking real non-synthetic PII."
            ),
            block_restricted_pii_columns=True,
            allow_synthetic_rfc2606_pii=True,
        ),
    ]


def save_mapping_preset(preset: SchemaMappingPreset, presets_dir: Path | None = None) -> Path:
    target_dir = presets_dir or get_presets_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", preset.preset_id).strip("_") or "custom_preset"
    out_file = target_dir / f"{safe_id}.json"
    out_file.write_text(preset.model_dump_json(indent=2), encoding="utf-8")
    return out_file


def load_mapping_presets(presets_dir: Path | None = None) -> list[SchemaMappingPreset]:
    presets = list(builtin_mapping_presets())
    target_dir = presets_dir or get_presets_dir()
    if target_dir.exists():
        for fp in sorted(target_dir.glob("*.json")):
            try:
                loaded = SchemaMappingPreset.model_validate_json(fp.read_text(encoding="utf-8"))
                if not any(p.preset_id == loaded.preset_id for p in presets):
                    presets.append(loaded)
            except Exception:
                continue
    return presets


def delete_mapping_preset(preset_id: str, presets_dir: Path | None = None) -> bool:
    if preset_id.startswith("builtin_"):
        return False
    target_dir = presets_dir or get_presets_dir()
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", preset_id).strip("_")
    fp = target_dir / f"{safe_id}.json"
    if fp.exists():
        fp.unlink()
        return True
    return False
