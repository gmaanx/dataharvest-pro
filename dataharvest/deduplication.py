"""Deterministic SHA-256 record unique identifier and content-hash deduplication."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


def compute_record_uid(
    site_id: str,
    normalized_data: dict[str, Any],
    unique_key_fields: list[str],
) -> tuple[str | None, list[str]]:
    """Compute a stable SHA-256 unique identifier from site_id and configured natural key fields.

    Never fabricates key values: if any required unique key field is missing, returns (None, missing_keys).
    """
    missing_keys: list[str] = []
    key_components: list[str] = [site_id.strip().lower()]

    for key_field in unique_key_fields:
        val = normalized_data.get(key_field)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing_keys.append(key_field)
        else:
            key_components.append(f"{key_field}={str(val).strip()}")

    if missing_keys:
        return None, missing_keys

    canonical_key = "|".join(key_components)
    digest = hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:32]
    return f"{site_id}:{digest}", []


def compute_content_hash(normalized_data: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 digest of normalized business fields."""
    canonical_json = json.dumps(normalized_data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class DeduplicationVerdict:
    status: str  # NEW | UPDATED | EXACT_DUPLICATE | CROSS_URL_DUPLICATE
    record_uid: str
    content_hash: str


class RunDeduplicator:
    """Fast in-process cache tracking seen record_uids and content_hashes within/across batches."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[str, str]] = {}

    def seed_existing(self, existing_rows: dict[str, tuple[str, str]]) -> None:
        """Seed cache with {record_uid: (content_hash, source_url)} from persistent storage."""
        self._seen.update(existing_rows)

    def classify(self, record_uid: str, content_hash: str, source_url: str) -> DeduplicationVerdict:
        prev = self._seen.get(record_uid)
        if prev is None:
            self._seen[record_uid] = (content_hash, source_url)
            return DeduplicationVerdict(status="NEW", record_uid=record_uid, content_hash=content_hash)

        prev_hash, prev_url = prev
        if prev_hash == content_hash:
            dup_kind = "EXACT_DUPLICATE" if prev_url == source_url else "CROSS_URL_DUPLICATE"
            return DeduplicationVerdict(status=dup_kind, record_uid=record_uid, content_hash=content_hash)

        self._seen[record_uid] = (content_hash, source_url)
        return DeduplicationVerdict(status="UPDATED", record_uid=record_uid, content_hash=content_hash)
