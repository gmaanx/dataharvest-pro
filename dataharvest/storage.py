"""SQLite WAL storage engine with batched upserts, checkpoints, run telemetry, and streaming CSV export."""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dataharvest.config import SiteConfig
from dataharvest.validation import CanonicalExtractedRecord


@dataclass(slots=True)
class BatchWriteStats:
    inserted: int = 0
    updated: int = 0
    duplicates_skipped: int = 0
    cross_url_duplicates: int = 0
    rejected: int = 0


class StorageEngine:
    """Thread-safe SQLite WAL persistence engine optimized for high-throughput batched writes."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = self._connect()
        self._uid_index: dict[str, tuple[str, str]] | None = None
        self._uid_index_disabled = False
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-64000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sites (
                    site_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    config_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS crawl_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'RUNNING',
                    control_signal TEXT NOT NULL DEFAULT 'RUN',
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT,
                    active_elapsed_s REAL NOT NULL DEFAULT 0.0,
                    pages_attempted INTEGER NOT NULL DEFAULT 0,
                    pages_succeeded INTEGER NOT NULL DEFAULT 0,
                    pages_failed INTEGER NOT NULL DEFAULT 0,
                    pages_policy_blocked INTEGER NOT NULL DEFAULT 0,
                    pages_not_modified INTEGER NOT NULL DEFAULT 0,
                    records_inserted INTEGER NOT NULL DEFAULT 0,
                    records_updated INTEGER NOT NULL DEFAULT 0,
                    records_rejected INTEGER NOT NULL DEFAULT 0,
                    duplicates_skipped INTEGER NOT NULL DEFAULT 0,
                    cross_url_duplicates INTEGER NOT NULL DEFAULT 0,
                    js_renders_used INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS records (
                    record_uid TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    external_id TEXT,
                    source_url TEXT NOT NULL,
                    first_extracted_at TEXT NOT NULL,
                    last_extracted_at TEXT NOT NULL,
                    http_status INTEGER NOT NULL DEFAULT 200,
                    rendered_via_js INTEGER NOT NULL DEFAULT 0,
                    data_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    suspicious_flags_json TEXT NOT NULL DEFAULT '[]',
                    has_suspicious INTEGER NOT NULL DEFAULT 0,
                    sync_status TEXT NOT NULL DEFAULT 'PENDING',
                    sheet_tab TEXT,
                    sheet_row_number INTEGER,
                    last_synced_hash TEXT,
                    last_synced_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_records_site_sync
                ON records (site_id, sync_status);

                CREATE INDEX IF NOT EXISTS idx_records_site_ext
                ON records (site_id, external_id);

                CREATE TABLE IF NOT EXISTS rejected_records (
                    reject_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    extracted_at TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    validation_errors_json TEXT NOT NULL,
                    suspicious_flags_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_rejected_run_site
                ON rejected_records (run_id, site_id);

                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    pages_processed INTEGER NOT NULL DEFAULT 0,
                    records_saved INTEGER NOT NULL DEFAULT 0,
                    last_url TEXT,
                    state_json TEXT NOT NULL DEFAULT '{}',
                    saved_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, site_id)
                );

                CREATE TABLE IF NOT EXISTS sync_batches (
                    batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT,
                    site_id TEXT NOT NULL,
                    sheet_tab TEXT NOT NULL,
                    rows_appended INTEGER NOT NULL DEFAULT 0,
                    rows_updated INTEGER NOT NULL DEFAULT 0,
                    retries_used INTEGER NOT NULL DEFAULT 0,
                    duration_ms REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_ledger (
                    spreadsheet_id TEXT NOT NULL,
                    record_uid TEXT NOT NULL,
                    sheet_tab TEXT NOT NULL,
                    row_number INTEGER NOT NULL,
                    synced_hash TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'IN_FLIGHT',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (spreadsheet_id, record_uid)
                );

                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'DRAFT',
                    last_run_id TEXT,
                    destination_type TEXT NOT NULL DEFAULT 'csv',
                    destination_path TEXT,
                    spreadsheet_id TEXT,
                    sync_during_extraction INTEGER NOT NULL DEFAULT 0,
                    column_mapping_json TEXT NOT NULL DEFAULT '{}',
                    config_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS source_reconciliation (
                    run_id TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    pages_attempted INTEGER NOT NULL DEFAULT 0,
                    pages_succeeded INTEGER NOT NULL DEFAULT 0,
                    pages_failed INTEGER NOT NULL DEFAULT 0,
                    pages_policy_blocked INTEGER NOT NULL DEFAULT 0,
                    pages_not_modified INTEGER NOT NULL DEFAULT 0,
                    records_processed INTEGER NOT NULL DEFAULT 0,
                    records_inserted INTEGER NOT NULL DEFAULT 0,
                    records_updated INTEGER NOT NULL DEFAULT 0,
                    records_skipped_duplicate INTEGER NOT NULL DEFAULT 0,
                    records_failed_validation INTEGER NOT NULL DEFAULT 0,
                    fields_present INTEGER NOT NULL DEFAULT 0,
                    fields_missing INTEGER NOT NULL DEFAULT 0,
                    fields_unavailable INTEGER NOT NULL DEFAULT 0,
                    fields_invalid INTEGER NOT NULL DEFAULT 0,
                    fields_failed INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, site_id)
                );
                """
            )
            cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(crawl_runs)").fetchall()
            }
            if "structure_warnings_json" not in cols:
                self._conn.execute(
                    "ALTER TABLE crawl_runs ADD COLUMN structure_warnings_json TEXT NOT NULL DEFAULT '[]'"
                )
            rec_cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(records)").fetchall()
            }
            if "field_states_json" not in rec_cols:
                self._conn.execute(
                    "ALTER TABLE records ADD COLUMN field_states_json TEXT NOT NULL DEFAULT '{}'"
                )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Site configuration persistence
    # ------------------------------------------------------------------
    def save_site_configs(self, sites: list[SiteConfig]) -> None:
        now_iso = datetime.now(UTC).isoformat()
        rows = [
            (s.site_id, s.name, 1 if s.enabled else 0, s.model_dump_json(), now_iso)
            for s in sites
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO sites (site_id, name, enabled, config_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(site_id) DO UPDATE SET
                    name = excluded.name,
                    enabled = excluded.enabled,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                rows,
            )

    def load_site_configs(self) -> list[SiteConfig]:
        with self._lock:
            rows = self._conn.execute("SELECT config_json FROM sites ORDER BY site_id ASC").fetchall()
        return [SiteConfig.model_validate_json(r["config_json"]) for r in rows]

    # ------------------------------------------------------------------
    # Crawl run lifecycle & external Pause / Resume / Stop control
    # ------------------------------------------------------------------
    def create_or_resume_run(self, run_id: str) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            existing = self._conn.execute("SELECT * FROM crawl_runs WHERE run_id = ?", (run_id,)).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO crawl_runs (run_id, status, control_signal, started_at, updated_at)
                    VALUES (?, 'RUNNING', 'RUN', ?, ?)
                    """,
                    (run_id, now_iso, now_iso),
                )
            else:
                prev_signal = str(existing["control_signal"])
                next_signal = "PAUSE" if prev_signal == "PAUSE" else "RUN"
                next_status = "PAUSED" if next_signal == "PAUSE" else "RUNNING"
                self._conn.execute(
                    """
                    UPDATE crawl_runs
                    SET status = ?, control_signal = ?, finished_at = NULL, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (next_status, next_signal, now_iso, run_id),
                )
            row = self._conn.execute("SELECT * FROM crawl_runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row)

    def send_control_signal(self, run_id: str, signal: str) -> None:
        """Set external control signal ('RUN', 'PAUSE', 'STOP') from CLI or Streamlit dashboard."""
        if signal not in {"RUN", "PAUSE", "STOP"}:
            raise ValueError(f"Invalid control signal: {signal!r}")
        now_iso = datetime.now(UTC).isoformat()
        new_status = {"RUN": "RUNNING", "PAUSE": "PAUSED", "STOP": "STOPPED"}[signal]
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE crawl_runs SET control_signal = ?, status = ?, updated_at = ? WHERE run_id = ?",
                (signal, new_status, now_iso, run_id),
            )

    def get_control_signal(self, run_id: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT control_signal FROM crawl_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return str(row["control_signal"]) if row else "STOP"

    def update_run_metrics(
        self,
        run_id: str,
        *,
        status: str | None = None,
        add_elapsed_s: float = 0.0,
        pages_attempted: int = 0,
        pages_succeeded: int = 0,
        pages_failed: int = 0,
        pages_policy_blocked: int = 0,
        pages_not_modified: int = 0,
        records_inserted: int = 0,
        records_updated: int = 0,
        records_rejected: int = 0,
        duplicates_skipped: int = 0,
        cross_url_duplicates: int = 0,
        js_renders_used: int = 0,
        finished: bool = False,
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE crawl_runs
                SET status = COALESCE(?, status),
                    updated_at = ?,
                    finished_at = CASE WHEN ? THEN ? ELSE finished_at END,
                    active_elapsed_s = active_elapsed_s + ?,
                    pages_attempted = pages_attempted + ?,
                    pages_succeeded = pages_succeeded + ?,
                    pages_failed = pages_failed + ?,
                    pages_policy_blocked = pages_policy_blocked + ?,
                    pages_not_modified = pages_not_modified + ?,
                    records_inserted = records_inserted + ?,
                    records_updated = records_updated + ?,
                    records_rejected = records_rejected + ?,
                    duplicates_skipped = duplicates_skipped + ?,
                    cross_url_duplicates = cross_url_duplicates + ?,
                    js_renders_used = js_renders_used + ?
                WHERE run_id = ?
                """,
                (
                    status,
                    now_iso,
                    1 if finished else 0,
                    now_iso,
                    add_elapsed_s,
                    pages_attempted,
                    pages_succeeded,
                    pages_failed,
                    pages_policy_blocked,
                    pages_not_modified,
                    records_inserted,
                    records_updated,
                    records_rejected,
                    duplicates_skipped,
                    cross_url_duplicates,
                    js_renders_used,
                    run_id,
                ),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM crawl_runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def get_latest_run(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM crawl_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM crawl_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Persistent Checkpoints
    # ------------------------------------------------------------------
    def save_checkpoint(
        self,
        run_id: str,
        site_id: str,
        pages_processed: int,
        records_saved: int,
        last_url: str | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO checkpoints (run_id, site_id, pages_processed, records_saved, last_url, state_json, saved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, site_id) DO UPDATE SET
                    pages_processed = excluded.pages_processed,
                    records_saved = excluded.records_saved,
                    last_url = COALESCE(excluded.last_url, checkpoints.last_url),
                    state_json = excluded.state_json,
                    saved_at = excluded.saved_at
                """,
                (run_id, site_id, pages_processed, records_saved, last_url, json.dumps(state or {}), now_iso),
            )

    def save_checkpoints_batch(
        self,
        run_id: str,
        items: list[tuple[str, int, int, str | None, dict[str, Any] | None]],
    ) -> None:
        """Persist multiple (site_id, pages_processed, records_saved, last_url, state) checkpoints in one transaction."""
        if not items:
            return
        now_iso = datetime.now(UTC).isoformat()
        params = [
            (run_id, site_id, pages_p, recs_s, last_u, json.dumps(st or {}), now_iso)
            for site_id, pages_p, recs_s, last_u, st in items
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO checkpoints (run_id, site_id, pages_processed, records_saved, last_url, state_json, saved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, site_id) DO UPDATE SET
                    pages_processed = excluded.pages_processed,
                    records_saved = excluded.records_saved,
                    last_url = COALESCE(excluded.last_url, checkpoints.last_url),
                    state_json = excluded.state_json,
                    saved_at = excluded.saved_at
                """,
                params,
            )

    def record_source_page_stats_batch(
        self,
        run_id: str,
        page_deltas: dict[str, tuple[int, int, int, int, int]],
    ) -> None:
        """Atomically accumulate per-site (attempted, succeeded, failed, policy_blocked, not_modified) page counts."""
        if not page_deltas:
            return
        now_iso = datetime.now(UTC).isoformat()
        params = [
            (run_id, sid, att, suc, fail, blk, nmod, now_iso)
            for sid, (att, suc, fail, blk, nmod) in page_deltas.items()
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO source_reconciliation (
                    run_id, site_id, pages_attempted, pages_succeeded, pages_failed,
                    pages_policy_blocked, pages_not_modified, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, site_id) DO UPDATE SET
                    pages_attempted = source_reconciliation.pages_attempted + excluded.pages_attempted,
                    pages_succeeded = source_reconciliation.pages_succeeded + excluded.pages_succeeded,
                    pages_failed = source_reconciliation.pages_failed + excluded.pages_failed,
                    pages_policy_blocked = source_reconciliation.pages_policy_blocked + excluded.pages_policy_blocked,
                    pages_not_modified = source_reconciliation.pages_not_modified + excluded.pages_not_modified,
                    updated_at = excluded.updated_at
                """,
                params,
            )

    def get_source_reconciliation(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """Return per-source aggregate reconciliation statistics (pages, records, and 5-state field totals)."""
        with self._lock:
            if run_id:
                rows = self._conn.execute(
                    "SELECT * FROM source_reconciliation WHERE run_id = ? ORDER BY site_id ASC",
                    (run_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM source_reconciliation ORDER BY updated_at DESC, site_id ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def _ensure_uid_index_locked(self) -> dict[str, tuple[str, str]] | None:
        """Lazily load bounded in-memory record_uid -> (content_hash, source_url) index (up to 300k rows)."""
        if self._uid_index_disabled:
            return None
        if self._uid_index is not None:
            return self._uid_index
        cnt_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM records").fetchone()
        total_rows = int(cnt_row["cnt"]) if cnt_row else 0
        if total_rows > 300_000:
            self._uid_index_disabled = True
            return None
        idx: dict[str, tuple[str, str]] = {}
        if total_rows > 0:
            for r in self._conn.execute("SELECT record_uid, content_hash, source_url FROM records"):
                idx[r["record_uid"]] = (r["content_hash"], r["source_url"])
        self._uid_index = idx
        return self._uid_index

    def load_checkpoints(self, run_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM checkpoints WHERE run_id = ?", (run_id,)).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            item = dict(r)
            item["state"] = json.loads(item.pop("state_json") or "{}")
            result[r["site_id"]] = item
        return result

    # ------------------------------------------------------------------
    # High-Throughput Batched Record Persistence & Deduplication
    # ------------------------------------------------------------------
    def write_processed_batch(
        self,
        records: list[CanonicalExtractedRecord],
        run_id: str,
    ) -> BatchWriteStats:
        """Atomically persist a batch of validated/rejected records with exact & cross-URL dedup + source reconciliation."""
        stats = BatchWriteStats()
        if not records:
            return stats

        valid_candidates: list[CanonicalExtractedRecord] = []
        rejected_rows: list[tuple[Any, ...]] = []
        # site_id -> [processed, inserted, updated, skipped_dup, failed_val, f_present, f_missing, f_unavail, f_invalid, f_failed]
        site_recon: dict[str, list[int]] = {}

        def _site_tally(sid: str) -> list[int]:
            t = site_recon.get(sid)
            if t is None:
                t = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
                site_recon[sid] = t
            return t

        for rec in records:
            tally = _site_tally(rec.site_id)
            tally[0] += 1
            for f_state in rec.field_states.values():
                if f_state == "present":
                    tally[5] += 1
                elif f_state == "missing":
                    tally[6] += 1
                elif f_state == "unavailable":
                    tally[7] += 1
                elif f_state == "invalid":
                    tally[8] += 1
                elif f_state == "failed":
                    tally[9] += 1

            if not rec.is_valid or rec.record_uid is None:
                stats.rejected += 1
                tally[4] += 1
                rejected_rows.append(
                    (
                        run_id,
                        rec.site_id,
                        rec.source_url,
                        rec.extracted_at,
                        json.dumps(rec.data, ensure_ascii=False),
                        json.dumps(rec.validation_errors, ensure_ascii=False),
                        json.dumps(rec.suspicious_flags, ensure_ascii=False),
                    )
                )
            else:
                valid_candidates.append(rec)

        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            if rejected_rows:
                self._conn.executemany(
                    """
                    INSERT INTO rejected_records (
                        run_id, site_id, source_url, extracted_at,
                        data_json, validation_errors_json, suspicious_flags_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    rejected_rows,
                )

            if valid_candidates:
                uid_cache = self._ensure_uid_index_locked()
                if uid_cache is not None:
                    existing_map = uid_cache
                else:
                    candidate_uids = list({r.record_uid for r in valid_candidates if r.record_uid})
                    existing_map = {}
                    for start in range(0, len(candidate_uids), 500):
                        chunk = candidate_uids[start : start + 500]
                        placeholders = ",".join("?" for _ in chunk)
                        rows = self._conn.execute(
                            f"SELECT record_uid, content_hash, source_url FROM records WHERE record_uid IN ({placeholders})",
                            chunk,
                        ).fetchall()
                        for row in rows:
                            existing_map[row["record_uid"]] = (row["content_hash"], row["source_url"])

                inserts: list[tuple[Any, ...]] = []
                updates: list[tuple[Any, ...]] = []

                for rec in valid_candidates:
                    assert rec.record_uid is not None
                    uid = rec.record_uid
                    tally = _site_tally(rec.site_id)
                    prev = existing_map.get(uid)
                    flags_json = json.dumps(rec.suspicious_flags, ensure_ascii=False)
                    fstates_json = json.dumps(rec.field_states, ensure_ascii=False)
                    has_susp = 1 if rec.suspicious_flags else 0
                    data_json = json.dumps(rec.data, ensure_ascii=False)

                    if prev is None:
                        existing_map[uid] = (rec.content_hash, rec.source_url)
                        if uid_cache is not None and len(uid_cache) > 300_000:
                            self._uid_index = None
                            self._uid_index_disabled = True
                        stats.inserted += 1
                        tally[1] += 1
                        inserts.append(
                            (
                                uid,
                                rec.site_id,
                                rec.external_id,
                                rec.source_url,
                                rec.extracted_at,
                                rec.extracted_at,
                                rec.http_status,
                                1 if rec.rendered_via_js else 0,
                                data_json,
                                fstates_json,
                                rec.content_hash,
                                flags_json,
                                has_susp,
                                "PENDING",
                            )
                        )
                    else:
                        prev_hash, prev_url = prev
                        if prev_hash == rec.content_hash:
                            stats.duplicates_skipped += 1
                            tally[3] += 1
                            if prev_url != rec.source_url:
                                stats.cross_url_duplicates += 1
                        else:
                            existing_map[uid] = (rec.content_hash, rec.source_url)
                            stats.updated += 1
                            tally[2] += 1
                            updates.append(
                                (
                                    rec.external_id,
                                    rec.source_url,
                                    rec.extracted_at,
                                    rec.http_status,
                                    1 if rec.rendered_via_js else 0,
                                    data_json,
                                    fstates_json,
                                    rec.content_hash,
                                    flags_json,
                                    has_susp,
                                    "PENDING",
                                    uid,
                                )
                            )

                if inserts:
                    self._conn.executemany(
                        """
                        INSERT INTO records (
                            record_uid, site_id, external_id, source_url,
                            first_extracted_at, last_extracted_at, http_status, rendered_via_js,
                            data_json, field_states_json, content_hash, suspicious_flags_json, has_suspicious, sync_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        inserts,
                    )

                if updates:
                    self._conn.executemany(
                        """
                        UPDATE records
                        SET external_id = ?,
                            source_url = ?,
                            last_extracted_at = ?,
                            http_status = ?,
                            rendered_via_js = ?,
                            data_json = ?,
                            field_states_json = ?,
                            content_hash = ?,
                            suspicious_flags_json = ?,
                            has_suspicious = ?,
                            sync_status = ?
                        WHERE record_uid = ?
                        """,
                        updates,
                    )

            if site_recon:
                recon_params = [
                    (
                        run_id,
                        sid,
                        vals[0],
                        vals[1],
                        vals[2],
                        vals[3],
                        vals[4],
                        vals[5],
                        vals[6],
                        vals[7],
                        vals[8],
                        vals[9],
                        now_iso,
                    )
                    for sid, vals in site_recon.items()
                ]
                self._conn.executemany(
                    """
                    INSERT INTO source_reconciliation (
                        run_id, site_id,
                        records_processed, records_inserted, records_updated,
                        records_skipped_duplicate, records_failed_validation,
                        fields_present, fields_missing, fields_unavailable,
                        fields_invalid, fields_failed, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, site_id) DO UPDATE SET
                        records_processed = source_reconciliation.records_processed + excluded.records_processed,
                        records_inserted = source_reconciliation.records_inserted + excluded.records_inserted,
                        records_updated = source_reconciliation.records_updated + excluded.records_updated,
                        records_skipped_duplicate = source_reconciliation.records_skipped_duplicate + excluded.records_skipped_duplicate,
                        records_failed_validation = source_reconciliation.records_failed_validation + excluded.records_failed_validation,
                        fields_present = source_reconciliation.fields_present + excluded.fields_present,
                        fields_missing = source_reconciliation.fields_missing + excluded.fields_missing,
                        fields_unavailable = source_reconciliation.fields_unavailable + excluded.fields_unavailable,
                        fields_invalid = source_reconciliation.fields_invalid + excluded.fields_invalid,
                        fields_failed = source_reconciliation.fields_failed + excluded.fields_failed,
                        updated_at = excluded.updated_at
                    """,
                    recon_params,
                )

        return stats

    # ------------------------------------------------------------------
    # Google Sheets sync state queries & updates
    # ------------------------------------------------------------------
    def fetch_unsynced_records(self, site_id: str, limit: int = 2000) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT record_uid, site_id, external_id, source_url, last_extracted_at,
                       data_json, content_hash, sheet_tab, sheet_row_number
                FROM records
                WHERE site_id = ? AND sync_status = 'PENDING'
                ORDER BY COALESCE(sheet_row_number, 999999999) ASC, record_uid ASC
                LIMIT ?
                """,
                (site_id, limit),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d.pop("data_json"))
            result.append(d)
        return result

    def get_max_sheet_row(self, sheet_tab: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(sheet_row_number), 1) AS max_row FROM records WHERE sheet_tab = ?",
                (sheet_tab,),
            ).fetchone()
        return int(row["max_row"]) if row else 1

    def mark_records_synced_batch(
        self,
        synced_items: list[tuple[str, int, str, str]],
    ) -> None:
        """Mark records SYNCED: items are (sheet_tab, sheet_row_number, content_hash, record_uid)."""
        if not synced_items:
            return
        now_iso = datetime.now(UTC).isoformat()
        params = [(tab, row_num, chash, now_iso, uid) for tab, row_num, chash, uid in synced_items]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                UPDATE records
                SET sync_status = 'SYNCED',
                    sheet_tab = ?,
                    sheet_row_number = ?,
                    last_synced_hash = ?,
                    last_synced_at = ?
                WHERE record_uid = ?
                """,
                params,
            )

    def record_sync_batch_audit(
        self,
        site_id: str,
        sheet_tab: str,
        rows_appended: int,
        rows_updated: int,
        retries_used: int,
        duration_ms: float,
        status: str,
        run_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO sync_batches (
                    run_id, site_id, sheet_tab, rows_appended, rows_updated,
                    retries_used, duration_ms, status, error_message, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    site_id,
                    sheet_tab,
                    rows_appended,
                    rows_updated,
                    retries_used,
                    duration_ms,
                    status,
                    error_message,
                    now_iso,
                ),
            )

    # ------------------------------------------------------------------
    # Aggregations, Quality Queries, and CSV Export
    # ------------------------------------------------------------------
    def count_records(self, site_id: str | None = None) -> int:
        with self._lock:
            if site_id:
                row = self._conn.execute("SELECT COUNT(*) AS cnt FROM records WHERE site_id = ?", (site_id,)).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS cnt FROM records").fetchone()
        return int(row["cnt"]) if row else 0

    def get_sync_summary(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT site_id,
                       SUM(CASE WHEN sync_status = 'SYNCED' THEN 1 ELSE 0 END) AS synced_count,
                       SUM(CASE WHEN sync_status = 'PENDING' THEN 1 ELSE 0 END) AS pending_count,
                       COUNT(*) AS total_count,
                       MAX(last_synced_at) AS last_synced_at
                FROM records
                GROUP BY site_id
                ORDER BY site_id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def list_sync_batches(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sync_batches ORDER BY batch_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def sample_records(self, sample_size: int = 100, site_id: str | None = None, seed: int | None = None) -> list[dict[str, Any]]:
        """Draw a random sample of stored records for source / ground-truth quality auditing."""
        import random

        with self._lock:
            if site_id:
                uid_rows = self._conn.execute("SELECT record_uid FROM records WHERE site_id = ?", (site_id,)).fetchall()
            else:
                uid_rows = self._conn.execute("SELECT record_uid FROM records").fetchall()

        all_uids = [r["record_uid"] for r in uid_rows]
        if not all_uids:
            return []
        rng = random.Random(seed)
        chosen = rng.sample(all_uids, min(sample_size, len(all_uids)))

        results: list[dict[str, Any]] = []
        with self._lock:
            for start in range(0, len(chosen), 500):
                chunk = chosen[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT * FROM records WHERE record_uid IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    item["data"] = json.loads(item.pop("data_json"))
                    item["suspicious_flags"] = json.loads(item.pop("suspicious_flags_json"))
                    results.append(item)
        return results

    def iter_records(self, site_id: str | None = None, chunk_size: int = 2000):
        """Stream stored records in chunks with low memory footprint."""
        last_uid = ""
        while True:
            with self._lock:
                if site_id:
                    rows = self._conn.execute(
                        """
                        SELECT record_uid, site_id, external_id, source_url,
                               first_extracted_at, last_extracted_at, http_status,
                               rendered_via_js, data_json, content_hash,
                               suspicious_flags_json, has_suspicious, sync_status
                        FROM records
                        WHERE site_id = ? AND record_uid > ?
                        ORDER BY record_uid ASC
                        LIMIT ?
                        """,
                        (site_id, last_uid, chunk_size),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT record_uid, site_id, external_id, source_url,
                               first_extracted_at, last_extracted_at, http_status,
                               rendered_via_js, data_json, content_hash,
                               suspicious_flags_json, has_suspicious, sync_status
                        FROM records
                        WHERE record_uid > ?
                        ORDER BY record_uid ASC
                        LIMIT ?
                        """,
                        (last_uid, chunk_size),
                    ).fetchall()
            if not rows:
                break
            for r in rows:
                d = dict(r)
                d["data"] = json.loads(d.pop("data_json"))
                d["suspicious_flags"] = json.loads(d.pop("suspicious_flags_json"))
                yield d
            last_uid = rows[-1]["record_uid"]

    def export_csv(
        self,
        output_path: str | Path,
        site_id: str | None = None,
        column_mapping: dict[str, str] | None = None,
        ordered_columns: list[str] | None = None,
        include_metadata: bool = True,
    ) -> int:
        """Stream records to a formula-safe UTF-8 CSV file and return exported row count."""
        from dataharvest.exporters import export_records_to_csv

        return export_records_to_csv(
            self,
            output_path=output_path,
            site_id=site_id,
            column_mapping=column_mapping,
            ordered_columns=ordered_columns,
            include_metadata=include_metadata,
        )

    def export_xlsx(
        self,
        output_path: str | Path,
        site_id: str | None = None,
        column_mapping: dict[str, str] | None = None,
        ordered_columns: list[str] | None = None,
        include_metadata: bool = True,
    ) -> int:
        """Stream records to a formula-safe Excel (.xlsx) workbook and return exported row count."""
        from dataharvest.exporters import export_records_to_xlsx

        return export_records_to_xlsx(
            self,
            output_path=output_path,
            site_id=site_id,
            column_mapping=column_mapping,
            ordered_columns=ordered_columns,
            include_metadata=include_metadata,
        )

    # ------------------------------------------------------------------
    # Structure-change warnings, Sync Ledger, Paginated Explorer & Projects
    # ------------------------------------------------------------------
    def record_structure_warning(self, run_id: str, warning: str) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT structure_warnings_json FROM crawl_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return
            current: list[str] = json.loads(row["structure_warnings_json"] or "[]")
            if warning not in current:
                current.append(warning)
                self._conn.execute(
                    "UPDATE crawl_runs SET structure_warnings_json = ?, updated_at = ? WHERE run_id = ?",
                    (json.dumps(current, ensure_ascii=False), now_iso, run_id),
                )

    def get_structure_warnings(self, run_id: str) -> list[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT structure_warnings_json FROM crawl_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return json.loads(row["structure_warnings_json"] or "[]") if row else []

    def stage_sync_ledger_inflight(
        self,
        spreadsheet_id: str,
        entries: list[tuple[str, str, int, str]],
    ) -> None:
        """Record (record_uid, sheet_tab, row_number, content_hash) as IN_FLIGHT prior to Sheets API write."""
        if not entries:
            return
        now_iso = datetime.now(UTC).isoformat()
        params = [(spreadsheet_id, uid, tab, rnum, chash, "IN_FLIGHT", now_iso) for uid, tab, rnum, chash in entries]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO sync_ledger (spreadsheet_id, record_uid, sheet_tab, row_number, synced_hash, state, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(spreadsheet_id, record_uid) DO UPDATE SET
                    sheet_tab = excluded.sheet_tab,
                    row_number = excluded.row_number,
                    synced_hash = excluded.synced_hash,
                    state = 'IN_FLIGHT',
                    updated_at = excluded.updated_at
                """,
                params,
            )

    def confirm_sync_ledger_entries(self, spreadsheet_id: str, record_uids: list[str]) -> None:
        if not record_uids:
            return
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            for start in range(0, len(record_uids), 500):
                chunk = record_uids[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                self._conn.execute(
                    f"""
                    UPDATE sync_ledger
                    SET state = 'CONFIRMED', updated_at = ?
                    WHERE spreadsheet_id = ? AND record_uid IN ({placeholders})
                    """,
                    [now_iso, spreadsheet_id, *chunk],
                )

    def get_inflight_ledger_entries(self, spreadsheet_id: str, sheet_tab: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if sheet_tab:
                rows = self._conn.execute(
                    "SELECT * FROM sync_ledger WHERE spreadsheet_id = ? AND sheet_tab = ? AND state = 'IN_FLIGHT'",
                    (spreadsheet_id, sheet_tab),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM sync_ledger WHERE spreadsheet_id = ? AND state = 'IN_FLIGHT'",
                    (spreadsheet_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def query_records_page(
        self,
        offset: int = 0,
        limit: int = 50,
        site_id: str | None = None,
        search_query: str | None = None,
        only_suspicious: bool = False,
        sync_status: str | None = None,
        sort_by: str = "last_extracted_at",
        sort_desc: bool = True,
    ) -> list[dict[str, Any]]:
        """Database-backed paginated record lookup so large datasets never overwhelm UI memory."""
        allowed_sorts = {
            "last_extracted_at": "last_extracted_at",
            "external_id": "external_id",
            "site_id": "site_id",
            "sync_status": "sync_status",
            "source_url": "source_url",
        }
        order_col = allowed_sorts.get(sort_by, "last_extracted_at")
        direction = "DESC" if sort_desc else "ASC"
        where_sql, params = self._build_explorer_filter(site_id, search_query, only_suspicious, sync_status)
        params.extend([max(1, min(limit, 1000)), max(0, offset)])

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT record_uid, site_id, external_id, source_url,
                       first_extracted_at, last_extracted_at, http_status,
                       rendered_via_js, data_json, content_hash,
                       suspicious_flags_json, has_suspicious, sync_status, sheet_tab, sheet_row_number
                FROM records
                {where_sql}
                ORDER BY {order_col} {direction}, record_uid ASC
                LIMIT ? OFFSET ?
                """,
                params,
            ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["data"] = json.loads(item.pop("data_json") or "{}")
            item["suspicious_flags"] = json.loads(item.pop("suspicious_flags_json") or "[]")
            results.append(item)
        return results

    def count_filtered_records(
        self,
        site_id: str | None = None,
        search_query: str | None = None,
        only_suspicious: bool = False,
        sync_status: str | None = None,
    ) -> int:
        where_sql, params = self._build_explorer_filter(site_id, search_query, only_suspicious, sync_status)
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM records {where_sql}", params).fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    def _build_explorer_filter(
        site_id: str | None,
        search_query: str | None,
        only_suspicious: bool,
        sync_status: str | None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if site_id:
            clauses.append("site_id = ?")
            params.append(site_id)
        if only_suspicious:
            clauses.append("has_suspicious = 1")
        if sync_status:
            clauses.append("sync_status = ?")
            params.append(sync_status)
        if search_query and search_query.strip():
            q = f"%{search_query.strip()}%"
            clauses.append("(external_id LIKE ? OR source_url LIKE ? OR data_json LIKE ?)")
            params.extend([q, q, q])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def list_rejected_records(
        self,
        run_id: str | None = None,
        site_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if site_id:
            clauses.append("site_id = ?")
            params.append(site_id)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM rejected_records
                {where_sql}
                ORDER BY reject_id DESC
                LIMIT ? OFFSET ?
                """,
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d.pop("data_json") or "{}")
            d["validation_errors"] = json.loads(d.pop("validation_errors_json") or "[]")
            d["suspicious_flags"] = json.loads(d.pop("suspicious_flags_json") or "[]")
            out.append(d)
        return out

    def count_rejected_records(self, run_id: str | None = None, site_id: str | None = None) -> int:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if site_id:
            clauses.append("site_id = ?")
            params.append(site_id)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM rejected_records {where_sql}", params).fetchone()
        return int(row["cnt"]) if row else 0

    def save_project(self, project: dict[str, Any]) -> str:
        now_iso = datetime.now(UTC).isoformat()
        project_id = str(project.get("project_id") or f"proj_{int(datetime.now(UTC).timestamp())}")
        created_at = str(project.get("created_at") or now_iso)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO projects (
                    project_id, name, status, last_run_id, destination_type,
                    destination_path, spreadsheet_id, sync_during_extraction,
                    column_mapping_json, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    last_run_id = COALESCE(excluded.last_run_id, projects.last_run_id),
                    destination_type = excluded.destination_type,
                    destination_path = excluded.destination_path,
                    spreadsheet_id = excluded.spreadsheet_id,
                    sync_during_extraction = excluded.sync_during_extraction,
                    column_mapping_json = excluded.column_mapping_json,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (
                    project_id,
                    str(project.get("name") or "Untitled Extraction"),
                    str(project.get("status") or "DRAFT"),
                    project.get("last_run_id"),
                    str(project.get("destination_type") or "csv"),
                    project.get("destination_path"),
                    project.get("spreadsheet_id"),
                    1 if project.get("sync_during_extraction") else 0,
                    json.dumps(project.get("column_mapping") or {}, ensure_ascii=False),
                    json.dumps(project.get("config") or {}, ensure_ascii=False),
                    created_at,
                    now_iso,
                ),
            )
        return project_id

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM projects WHERE project_id = ?", (project_id,)).fetchone()
        return self._decode_project_row(row) if row else None

    def list_projects(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM projects ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._decode_project_row(r) for r in rows]

    def delete_project(self, project_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))

    @staticmethod
    def _decode_project_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["sync_during_extraction"] = bool(d["sync_during_extraction"])
        d["column_mapping"] = json.loads(d.pop("column_mapping_json") or "{}")
        d["config"] = json.loads(d.pop("config_json") or "{}")
        return d
