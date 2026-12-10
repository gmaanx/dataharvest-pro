"""Persistent SQLite WAL job queue with crash recovery, exponential backoff, and failed-page queue."""

from __future__ import annotations

import json
import random
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dataharvest.discovery import canonicalize_url


JobStatus = str  # PENDING | IN_PROGRESS | COMPLETED | SKIPPED_NOT_MODIFIED | RETRY_WAIT | FAILED_PERMANENT | BLOCKED_POLICY


@dataclass(slots=True)
class QueuedJob:
    job_id: int
    run_id: str
    site_id: str
    url: str
    depth: int
    attempt_count: int
    etag: str | None
    last_modified: str | None
    metadata: dict[str, Any]


@dataclass(slots=True)
class JobCompletion:
    job_id: int
    url: str
    site_id: str
    http_status: int
    latency_ms: float
    records_extracted: int
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None


class PersistentJobQueue:
    """Thread-safe persistent URL job queue backed by SQLite in WAL mode."""

    def __init__(
        self,
        db_path: str | Path,
        base_backoff_s: float = 0.5,
        max_backoff_s: float = 30.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s
        self._lock = threading.Lock()
        self._conn = self._connect()
        self._has_url_cache = False
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-32000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS job_queue (
                    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    site_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    priority INTEGER NOT NULL DEFAULT 100,
                    depth INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL DEFAULT 0.0,
                    leased_at REAL,
                    completed_at TEXT,
                    http_status INTEGER,
                    latency_ms REAL,
                    records_extracted INTEGER NOT NULL DEFAULT 0,
                    error_type TEXT,
                    error_message TEXT,
                    etag TEXT,
                    last_modified TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(run_id, url)
                );

                CREATE INDEX IF NOT EXISTS idx_job_queue_lease
                ON job_queue (run_id, status, next_retry_at, priority, job_id);

                CREATE INDEX IF NOT EXISTS idx_job_queue_pending_order
                ON job_queue (run_id, status, priority, job_id);

                CREATE INDEX IF NOT EXISTS idx_job_queue_site_status
                ON job_queue (run_id, site_id, status);

                CREATE TABLE IF NOT EXISTS url_http_cache (
                    url TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    etag TEXT,
                    last_modified TEXT,
                    last_fetched_at TEXT NOT NULL
                );
                """
            )
            self._has_url_cache = (
                self._conn.execute("SELECT 1 FROM url_http_cache LIMIT 1").fetchone() is not None
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def enqueue_many(
        self,
        run_id: str,
        site_id: str,
        urls: list[str],
        base_url: str | None = None,
        priority: int = 100,
        depth: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Atomically enqueue canonicalized URLs, ignoring duplicates already in the run."""
        if not urls:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        canonical_urls = list(dict.fromkeys(canonicalize_url(u, base_url) for u in urls if u and u.strip()))

        with self._lock, self._conn:
            cache_rows: dict[str, tuple[str | None, str | None]] = {}
            if self._has_url_cache:
                for chunk_start in range(0, len(canonical_urls), 500):
                    chunk = canonical_urls[chunk_start : chunk_start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = self._conn.execute(
                        f"SELECT url, etag, last_modified FROM url_http_cache WHERE url IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for r in rows:
                        cache_rows[r["url"]] = (r["etag"], r["last_modified"])

            before_changes = self._conn.total_changes
            chunk_sz = 10_000
            for start in range(0, len(canonical_urls), chunk_sz):
                sub = canonical_urls[start : start + chunk_sz]
                params = [
                    (
                        run_id,
                        site_id,
                        u,
                        "PENDING",
                        priority,
                        depth,
                        cache_rows.get(u, (None, None))[0],
                        cache_rows.get(u, (None, None))[1],
                        meta_json,
                        now_iso,
                        now_iso,
                    )
                    for u in sub
                ]
                self._conn.executemany(
                    """
                    INSERT OR IGNORE INTO job_queue (
                        run_id, site_id, url, status, priority, depth,
                        etag, last_modified, metadata_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    params,
                )
            return self._conn.total_changes - before_changes

    def lease_batch(
        self,
        run_id: str,
        batch_size: int = 64,
        site_id: str | None = None,
        now_ts: float | None = None,
    ) -> list[QueuedJob]:
        """Atomically claim a batch of ready PENDING or due RETRY_WAIT jobs."""
        ts = now_ts if now_ts is not None else time.time()
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            rows: list[sqlite3.Row] = []
            if site_id:
                retry_rows = self._conn.execute(
                    """
                    SELECT job_id, run_id, site_id, url, depth, attempt_count, etag, last_modified, metadata_json
                    FROM job_queue
                    WHERE run_id = ? AND site_id = ? AND status = 'RETRY_WAIT' AND next_retry_at <= ?
                    ORDER BY next_retry_at ASC, priority ASC, job_id ASC
                    LIMIT ?
                    """,
                    (run_id, site_id, ts, batch_size),
                ).fetchall()
                rows.extend(retry_rows)
                rem = batch_size - len(rows)
                if rem > 0:
                    pend_rows = self._conn.execute(
                        """
                        SELECT job_id, run_id, site_id, url, depth, attempt_count, etag, last_modified, metadata_json
                        FROM job_queue
                        WHERE run_id = ? AND site_id = ? AND status = 'PENDING'
                        ORDER BY priority ASC, job_id ASC
                        LIMIT ?
                        """,
                        (run_id, site_id, rem),
                    ).fetchall()
                    rows.extend(pend_rows)
            else:
                retry_rows = self._conn.execute(
                    """
                    SELECT job_id, run_id, site_id, url, depth, attempt_count, etag, last_modified, metadata_json
                    FROM job_queue
                    WHERE run_id = ? AND status = 'RETRY_WAIT' AND next_retry_at <= ?
                    ORDER BY next_retry_at ASC, priority ASC, job_id ASC
                    LIMIT ?
                    """,
                    (run_id, ts, batch_size),
                ).fetchall()
                rows.extend(retry_rows)
                rem = batch_size - len(rows)
                if rem > 0:
                    pend_rows = self._conn.execute(
                        """
                        SELECT job_id, run_id, site_id, url, depth, attempt_count, etag, last_modified, metadata_json
                        FROM job_queue
                        WHERE run_id = ? AND status = 'PENDING'
                        ORDER BY priority ASC, job_id ASC
                        LIMIT ?
                        """,
                        (run_id, rem),
                    ).fetchall()
                    rows.extend(pend_rows)

            if not rows:
                return []

            job_ids = [r["job_id"] for r in rows]
            placeholders = ",".join("?" for _ in job_ids)
            self._conn.execute(
                f"""
                UPDATE job_queue
                SET status = 'IN_PROGRESS',
                    leased_at = ?,
                    attempt_count = attempt_count + 1,
                    updated_at = ?
                WHERE job_id IN ({placeholders})
                """,
                [ts, now_iso, *job_ids],
            )

            return [
                QueuedJob(
                    job_id=r["job_id"],
                    run_id=r["run_id"],
                    site_id=r["site_id"],
                    url=r["url"],
                    depth=r["depth"],
                    attempt_count=r["attempt_count"] + 1,
                    etag=r["etag"],
                    last_modified=r["last_modified"],
                    metadata=json.loads(r["metadata_json"] or "{}"),
                )
                for r in rows
            ]

    def complete_many(self, completions: list[JobCompletion]) -> None:
        """Batch-mark completed or 304-not-modified jobs and update HTTP ETag/Last-Modified cache."""
        if not completions:
            return
        now_iso = datetime.now(UTC).isoformat()
        job_updates = []
        cache_updates = []
        for item in completions:
            status = "SKIPPED_NOT_MODIFIED" if item.not_modified else "COMPLETED"
            job_updates.append(
                (
                    status,
                    now_iso,
                    item.http_status,
                    item.latency_ms,
                    item.records_extracted,
                    item.etag,
                    item.last_modified,
                    now_iso,
                    item.job_id,
                )
            )
            if item.etag or item.last_modified:
                cache_updates.append((item.url, item.site_id, item.etag, item.last_modified, now_iso))

        with self._lock, self._conn:
            self._conn.executemany(
                """
                UPDATE job_queue
                SET status = ?,
                    completed_at = ?,
                    leased_at = NULL,
                    http_status = ?,
                    latency_ms = ?,
                    records_extracted = ?,
                    etag = COALESCE(?, etag),
                    last_modified = COALESCE(?, last_modified),
                    error_type = NULL,
                    error_message = NULL,
                    updated_at = ?
                WHERE job_id = ?
                """,
                job_updates,
            )
            if cache_updates:
                self._has_url_cache = True
                self._conn.executemany(
                    """
                    INSERT INTO url_http_cache (url, site_id, etag, last_modified, last_fetched_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        etag = COALESCE(excluded.etag, url_http_cache.etag),
                        last_modified = COALESCE(excluded.last_modified, url_http_cache.last_modified),
                        last_fetched_at = excluded.last_fetched_at
                    """,
                    cache_updates,
                )

    def fail_or_retry(
        self,
        job: QueuedJob,
        error_type: str,
        error_message: str,
        http_status: int | None = None,
        retryable: bool = True,
        max_retries: int = 3,
        policy_blocked: bool = False,
        retry_after_s: float | None = None,
        now_ts: float | None = None,
    ) -> str:
        """Transition a failed job to RETRY_WAIT (with exponential backoff), FAILED_PERMANENT, or BLOCKED_POLICY."""
        ts = now_ts if now_ts is not None else time.time()
        now_iso = datetime.now(UTC).isoformat()

        if policy_blocked:
            next_status = "BLOCKED_POLICY"
            next_retry_at = 0.0
        elif retryable and job.attempt_count <= max_retries:
            next_status = "RETRY_WAIT"
            exp_delay = min(self.max_backoff_s, self.base_backoff_s * (2 ** max(0, job.attempt_count - 1)))
            jittered = exp_delay * random.uniform(0.75, 1.25)
            if retry_after_s is not None:
                jittered = max(jittered, retry_after_s)
            next_retry_at = ts + jittered
        else:
            next_status = "FAILED_PERMANENT"
            next_retry_at = 0.0

        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE job_queue
                SET status = ?,
                    leased_at = NULL,
                    next_retry_at = ?,
                    http_status = ?,
                    error_type = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (next_status, next_retry_at, http_status, error_type, error_message[:1000], now_iso, job.job_id),
            )
        return next_status

    def recover_stale_leases(
        self,
        run_id: str,
        lease_timeout_s: float = 120.0,
        force_all: bool = False,
        now_ts: float | None = None,
    ) -> int:
        """Crash recovery: reset abandoned IN_PROGRESS jobs back to PENDING without decrementing history."""
        ts = now_ts if now_ts is not None else time.time()
        now_iso = datetime.now(UTC).isoformat()
        cutoff = ts if force_all else (ts - lease_timeout_s)
        with self._lock, self._conn:
            before = self._conn.total_changes
            if force_all:
                self._conn.execute(
                    """
                    UPDATE job_queue
                    SET status = 'PENDING',
                        leased_at = NULL,
                        attempt_count = CASE WHEN attempt_count > 0 THEN attempt_count - 1 ELSE 0 END,
                        updated_at = ?
                    WHERE run_id = ? AND status = 'IN_PROGRESS'
                    """,
                    (now_iso, run_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE job_queue
                    SET status = 'PENDING',
                        leased_at = NULL,
                        attempt_count = CASE WHEN attempt_count > 0 THEN attempt_count - 1 ELSE 0 END,
                        updated_at = ?
                    WHERE run_id = ? AND status = 'IN_PROGRESS' AND leased_at <= ?
                    """,
                    (now_iso, run_id, cutoff),
                )
            return self._conn.total_changes - before

    def requeue_failed_pages(
        self,
        run_id: str,
        site_id: str | None = None,
        include_policy_blocked: bool = False,
    ) -> int:
        """Move failed pages from the recovery queue back to PENDING for safe retry."""
        statuses = ("FAILED_PERMANENT", "BLOCKED_POLICY") if include_policy_blocked else ("FAILED_PERMANENT",)
        placeholders = ",".join("?" for _ in statuses)
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            before = self._conn.total_changes
            if site_id:
                self._conn.execute(
                    f"""
                    UPDATE job_queue
                    SET status = 'PENDING',
                        attempt_count = 0,
                        next_retry_at = 0.0,
                        error_type = NULL,
                        error_message = NULL,
                        updated_at = ?
                    WHERE run_id = ? AND site_id = ? AND status IN ({placeholders})
                    """,
                    [now_iso, run_id, site_id, *statuses],
                )
            else:
                self._conn.execute(
                    f"""
                    UPDATE job_queue
                    SET status = 'PENDING',
                        attempt_count = 0,
                        next_retry_at = 0.0,
                        error_type = NULL,
                        error_message = NULL,
                        updated_at = ?
                    WHERE run_id = ? AND status IN ({placeholders})
                    """,
                    [now_iso, run_id, *statuses],
                )
            return self._conn.total_changes - before

    def get_status_counts(self, run_id: str, site_id: str | None = None) -> dict[str, int]:
        """Return counts of jobs grouped by status."""
        with self._lock:
            if site_id:
                rows = self._conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM job_queue WHERE run_id = ? AND site_id = ? GROUP BY status",
                    (run_id, site_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM job_queue WHERE run_id = ? GROUP BY status",
                    (run_id,),
                ).fetchall()
        counts = {
            "PENDING": 0,
            "IN_PROGRESS": 0,
            "COMPLETED": 0,
            "SKIPPED_NOT_MODIFIED": 0,
            "RETRY_WAIT": 0,
            "FAILED_PERMANENT": 0,
            "BLOCKED_POLICY": 0,
        }
        for r in rows:
            counts[r["status"]] = int(r["cnt"])
        return counts

    def next_retry_wake_delay(self, run_id: str, now_ts: float | None = None) -> float | None:
        """Return seconds until the earliest RETRY_WAIT job becomes eligible, or None if none waiting."""
        ts = now_ts if now_ts is not None else time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT MIN(next_retry_at) AS min_ts FROM job_queue WHERE run_id = ? AND status = 'RETRY_WAIT'",
                (run_id,),
            ).fetchone()
        if row is None or row["min_ts"] is None:
            return None
        return max(0.01, float(row["min_ts"]) - ts)

    def has_remaining_work(self, run_id: str) -> bool:
        counts = self.get_status_counts(run_id)
        return (counts["PENDING"] + counts["IN_PROGRESS"] + counts["RETRY_WAIT"]) > 0

    def list_failed_jobs(
        self,
        run_id: str | None = None,
        site_id: str | None = None,
        limit: int = 250,
    ) -> list[dict[str, Any]]:
        """Inspect failed and policy-blocked pages in the failed-page recovery queue."""
        clauses = ["status IN ('FAILED_PERMANENT', 'BLOCKED_POLICY', 'RETRY_WAIT')"]
        params: list[Any] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if site_id:
            clauses.append("site_id = ?")
            params.append(site_id)
        params.append(limit)
        where_sql = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT job_id, run_id, site_id, url, status, attempt_count, http_status,
                       error_type, error_message, updated_at
                FROM job_queue
                WHERE {where_sql}
                ORDER BY updated_at DESC, job_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]
