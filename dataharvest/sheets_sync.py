"""Idempotent Google Sheets API v4 batch synchronization with exact column ordering, quota pacing, ledger reconciliation, and CSV/XLSX fallbacks."""

from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from dataharvest.config import SheetsSyncConfig, SiteConfig
from dataharvest.deduplication import compute_record_uid
from dataharvest.exporters import sanitize_spreadsheet_cell
from dataharvest.logging_utils import close_structured_logger, get_structured_logger, log_event
from dataharvest.security import resolve_google_credentials
from dataharvest.storage import StorageEngine


GOOGLE_SHEETS_MAX_WORKBOOK_CELLS = 10_000_000


def _col_index_to_letter(idx_0: int) -> str:
    """Convert 0-based column index to Excel/Sheets A1 column letter (0 -> 'A', 2 -> 'C', 26 -> 'AA')."""
    letters: list[str] = []
    n = idx_0 + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _col_letter_to_index(col_letter: str) -> int:
    idx = 0
    for ch in col_letter.strip().upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


class SheetsSyncError(RuntimeError):
    """Base error for Google Sheets synchronization failures."""


class SheetsCapacityError(SheetsSyncError):
    """Raised when synchronizing would exceed Google Sheets' 10,000,000-cell workbook limit."""


class TransientSheetsSyncError(SheetsSyncError):
    """Retryable Google Sheets API failure (HTTP 429, 500, 502, 503, 504, or network timeout)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SheetsTransport(Protocol):
    """Transport abstraction allowing real Google Sheets v4 API or deterministic local testing."""

    def ensure_tabs(self, spreadsheet_id: str, tab_names: list[str]) -> None: ...

    def get_column_a(self, spreadsheet_id: str, tab_name: str) -> list[str]: ...

    def batch_update_values(
        self,
        spreadsheet_id: str,
        data_ranges: list[dict[str, Any]],
    ) -> int: ...


class GoogleSheetsApiTransport:
    """Official Google Sheets v4 API client using service-account credentials from environment."""

    SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

    def __init__(
        self,
        credentials_env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_PATH",
        credentials_path: str | Path | None = None,
    ) -> None:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        loaded = resolve_google_credentials(
            env_var=credentials_env_var,
            explicit_path=credentials_path,
        )
        self.client_email = loaded.client_email
        creds = service_account.Credentials.from_service_account_info(
            loaded.info,
            scopes=self.SCOPES,
        )
        self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)

    def inspect_spreadsheet(self, spreadsheet_id: str) -> tuple[str, list[str]]:
        """Non-destructively read remote spreadsheet title and worksheet titles via live Google Sheets API v4."""
        try:
            meta = (
                self._service.spreadsheets()
                .get(spreadsheetId=spreadsheet_id, fields="properties.title,sheets.properties.title")
                .execute()
            )
            title = str(meta.get("properties", {}).get("title") or spreadsheet_id)
            tabs = [
                str(s.get("properties", {}).get("title", ""))
                for s in meta.get("sheets", [])
                if s.get("properties", {}).get("title")
            ]
            return title, tabs
        except Exception as exc:
            raise _classify_google_exception(exc) from exc

    def ensure_tabs(self, spreadsheet_id: str, tab_names: list[str]) -> None:
        try:
            meta = self._service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
            existing = {
                s.get("properties", {}).get("title", "")
                for s in meta.get("sheets", [])
            }
            requests = [
                {"addSheet": {"properties": {"title": name}}}
                for name in tab_names
                if name and name not in existing
            ]
            if requests:
                self._service.spreadsheets().batchUpdate(
                    spreadsheetId=spreadsheet_id,
                    body={"requests": requests},
                ).execute()
        except Exception as exc:
            raise _classify_google_exception(exc) from exc

    def get_column_values(self, spreadsheet_id: str, tab_name: str, col_letter: str = "A") -> list[str]:
        col = col_letter.strip().upper() or "A"
        try:
            res = (
                self._service.spreadsheets()
                .values()
                .get(spreadsheetId=spreadsheet_id, range=f"'{tab_name}'!{col}1:{col}")
                .execute()
            )
            values = res.get("values", [])
            return [str(row[0]) if row else "" for row in values]
        except Exception as exc:
            raise _classify_google_exception(exc) from exc

    def get_column_a(self, spreadsheet_id: str, tab_name: str) -> list[str]:
        return self.get_column_values(spreadsheet_id, tab_name, "A")

    def batch_update_values(
        self,
        spreadsheet_id: str,
        data_ranges: list[dict[str, Any]],
    ) -> int:
        if not data_ranges:
            return 0
        try:
            res = (
                self._service.spreadsheets()
                .values()
                .batchUpdate(
                    spreadsheetId=spreadsheet_id,
                    body={
                        "valueInputOption": "RAW",
                        "data": data_ranges,
                    },
                )
                .execute()
            )
            return int(res.get("totalUpdatedRows", 0))
        except Exception as exc:
            raise _classify_google_exception(exc) from exc


def _classify_google_exception(exc: Exception) -> SheetsSyncError:
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status in (429, 500, 502, 503, 504):
        return TransientSheetsSyncError(f"Google Sheets transient HTTP {status}: {exc}", status_code=status)
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return TransientSheetsSyncError(f"Google Sheets network interruption: {exc}")
    return SheetsSyncError(f"Google Sheets permanent API error: {exc}")


_A1_RANGE_RE = re.compile(r"^'?(?P<tab>[^'!]+)'?!A(?P<start_row>\d+)(?::[A-Z]+(?P<end_row>\d+))?$")


class LocalInMemorySheetsTransport:
    """In-memory Google Sheets v4 grid emulator supporting fault and ambiguous post-write drop simulation."""

    def __init__(self) -> None:
        self.spreadsheets: dict[str, dict[str, list[list[Any]]]] = {}
        self.api_calls: int = 0
        self.transient_failures_to_inject: list[int] = []
        self.permanent_failure_message: str | None = None
        # Simulates ambiguous failures where the server applied the write BEFORE the network connection dropped
        self.ambiguous_post_write_drops: int = 0

    def _maybe_fail_before_write(self) -> None:
        self.api_calls += 1
        if self.permanent_failure_message:
            raise SheetsSyncError(self.permanent_failure_message)
        if self.transient_failures_to_inject:
            code = self.transient_failures_to_inject.pop(0)
            raise TransientSheetsSyncError(f"Simulated HTTP {code} from Google Sheets API", status_code=code)

    def ensure_tabs(self, spreadsheet_id: str, tab_names: list[str]) -> None:
        self._maybe_fail_before_write()
        book = self.spreadsheets.setdefault(spreadsheet_id, {})
        for name in tab_names:
            if name:
                book.setdefault(name, [])

    def inspect_spreadsheet(self, spreadsheet_id: str) -> tuple[str, list[str]]:
        self._maybe_fail_before_write()
        book = self.spreadsheets.setdefault(spreadsheet_id, {})
        return spreadsheet_id, list(book.keys())

    def get_column_values(self, spreadsheet_id: str, tab_name: str, col_letter: str = "A") -> list[str]:
        self._maybe_fail_before_write()
        col_idx = _col_letter_to_index(col_letter)
        grid = self.spreadsheets.setdefault(spreadsheet_id, {}).setdefault(tab_name, [])
        return [str(row[col_idx]) if len(row) > col_idx and row[col_idx] is not None else "" for row in grid]

    def get_column_a(self, spreadsheet_id: str, tab_name: str) -> list[str]:
        return self.get_column_values(spreadsheet_id, tab_name, "A")

    def batch_update_values(
        self,
        spreadsheet_id: str,
        data_ranges: list[dict[str, Any]],
    ) -> int:
        self._maybe_fail_before_write()
        book = self.spreadsheets.setdefault(spreadsheet_id, {})
        updated_rows = 0
        for entry in data_ranges:
            rng = entry["range"]
            values: list[list[Any]] = entry.get("values", [])
            m = _A1_RANGE_RE.match(rng)
            if not m:
                raise SheetsSyncError(f"Unsupported A1 range syntax: {rng!r}")
            tab = m.group("tab")
            start_row_1based = int(m.group("start_row"))
            grid = book.setdefault(tab, [])
            needed_len = (start_row_1based - 1) + len(values)
            if len(grid) < needed_len:
                grid.extend([[] for _ in range(needed_len - len(grid))])
            for offset, row_vals in enumerate(values):
                grid[(start_row_1based - 1) + offset] = list(row_vals)
                updated_rows += 1

        is_header_only = len(data_ranges) == 1 and str(data_ranges[0].get("range", "")).endswith("!A1")
        if not is_header_only and self.ambiguous_post_write_drops > 0:
            self.ambiguous_post_write_drops -= 1
            raise TransientSheetsSyncError(
                "Simulated ambiguous connection drop after remote Sheets write completed",
                status_code=503,
            )
        return updated_rows

    def get_tab_rows(self, spreadsheet_id: str, tab_name: str) -> list[list[Any]]:
        return list(self.spreadsheets.get(spreadsheet_id, {}).get(tab_name, []))


@dataclass(slots=True)
class SiteSyncResult:
    site_id: str
    sheet_tab: str
    tabs_used: list[str] = field(default_factory=list)
    rows_appended: int = 0
    rows_updated: int = 0
    rows_reconciled: int = 0
    batches_sent: int = 0
    retries_used: int = 0
    duration_ms: float = 0.0


@dataclass(slots=True)
class FullSyncReport:
    spreadsheet_id: str
    total_appended: int = 0
    total_updated: int = 0
    total_reconciled: int = 0
    total_retries: int = 0
    duration_ms: float = 0.0
    per_site: list[SiteSyncResult] = field(default_factory=list)
    fallback_csv_path: str | None = None
    fallback_xlsx_path: str | None = None


class GoogleSheetsSynchronizer:
    """Idempotent batched synchronizer with exact column ordering, quota pacing, ledger reconciliation, and fallback export."""

    def __init__(
        self,
        storage: StorageEngine,
        sheets_config: SheetsSyncConfig,
        sites: list[SiteConfig],
        transport: SheetsTransport | None = None,
        log_dir: str | None = None,
        max_workbook_cells: int = GOOGLE_SHEETS_MAX_WORKBOOK_CELLS,
        enforce_quota_pacing: bool | None = None,
    ) -> None:
        self.storage = storage
        self.sheets_config = sheets_config
        self.sites_by_id = {s.site_id: s for s in sites}
        self.max_workbook_cells = max_workbook_cells
        self.logger = get_structured_logger("dataharvest.sheets_sync", log_dir=log_dir)
        self.transport: SheetsTransport = transport or GoogleSheetsApiTransport(
            credentials_env_var=sheets_config.credentials_env_var,
            credentials_path=sheets_config.credentials_path,
        )
        self.enforce_quota_pacing = (
            enforce_quota_pacing
            if enforce_quota_pacing is not None
            else isinstance(self.transport, GoogleSheetsApiTransport)
        )
        self._write_timestamps: deque[float] = deque()

    def close(self) -> None:
        close_structured_logger(self.logger)

    def _pace_write_quota(self) -> None:
        """Enforce Google Sheets per-minute write quota to avoid HTTP 429 burst throttling."""
        if not self.enforce_quota_pacing:
            return
        max_per_min = max(1, self.sheets_config.quota_writes_per_minute)
        now = time.monotonic()
        while self._write_timestamps and (now - self._write_timestamps[0]) >= 60.0:
            self._write_timestamps.popleft()
        if len(self._write_timestamps) >= max_per_min:
            wait_s = 60.05 - (now - self._write_timestamps[0])
            if wait_s > 0:
                time.sleep(wait_s)
            now = time.monotonic()
            while self._write_timestamps and (now - self._write_timestamps[0]) >= 60.0:
                self._write_timestamps.popleft()
        self._write_timestamps.append(time.monotonic())

    def test_connection(self, spreadsheet_id: str | None = None) -> tuple[bool, str]:
        """Non-destructively verify Google Sheets connectivity and target spreadsheet permissions."""
        target_id = (spreadsheet_id or self.sheets_config.spreadsheet_id or "").strip()
        if not target_id:
            return False, "No Google Spreadsheet ID provided."
        try:
            if hasattr(self.transport, "inspect_spreadsheet"):
                (title, tabs), _ = self._call_with_backoff(
                    getattr(self.transport, "inspect_spreadsheet"),
                    target_id,
                )
                return True, f"Connected to spreadsheet '{title}' ({len(tabs)} worksheet tab(s))."
            self._call_with_backoff(self.transport.ensure_tabs, target_id, [])
            return True, f"Connected to spreadsheet '{target_id}'."
        except Exception as exc:
            return False, str(exc)

    def _resolve_site_columns(self, site_cfg: SiteConfig) -> tuple[list[str], list[str], str, str | None]:
        """Return (field_names, headers, key_col_letter, key_field_name_if_no_metadata)."""
        col_map = self.sheets_config.column_mapping
        if self.sheets_config.ordered_columns:
            field_names = [f for f in self.sheets_config.ordered_columns if col_map.get(f, f) != ""]
        else:
            field_names = [f.name for f in site_cfg.fields if col_map.get(f.name, f.name) != ""]

        display_field_headers = [col_map.get(fname, fname) for fname in field_names]

        if self.sheets_config.include_metadata_columns:
            headers = [
                "record_uid",
                col_map.get("external_id", "external_id"),
                col_map.get("source_url", "source_url"),
                col_map.get("last_extracted_at", "last_extracted_at"),
                *display_field_headers,
            ]
            return field_names, headers, "A", None

        headers = display_field_headers
        key_field = self.sheets_config.unique_key_column or (
            site_cfg.unique_key_fields[0] if site_cfg.unique_key_fields else (field_names[0] if field_names else None)
        )
        if key_field and key_field in field_names:
            key_letter = _col_index_to_letter(field_names.index(key_field))
        else:
            key_letter = "A"
        return field_names, headers, key_letter, key_field

    def _check_workbook_capacity(self) -> None:
        estimated_cells = 0
        for site_id, site_cfg in self.sites_by_id.items():
            row_count = self.storage.count_records(site_id)
            _, headers, _, _ = self._resolve_site_columns(site_cfg)
            col_count = max(1, len(headers))
            estimated_cells += (row_count + 1) * col_count
        if estimated_cells > self.max_workbook_cells:
            raise SheetsCapacityError(
                f"Estimated {estimated_cells:,} cells exceeds Google Sheets workbook limit of "
                f"{self.max_workbook_cells:,} cells. Split across multiple spreadsheets or export CSV/XLSX."
            )

    def _call_with_backoff(self, fn: Any, *args: Any, is_write: bool = False, **kwargs: Any) -> tuple[Any, int]:
        retries = 0
        while True:
            try:
                if is_write:
                    self._pace_write_quota()
                result = fn(*args, **kwargs)
                return result, retries
            except TransientSheetsSyncError as exc:
                if retries >= self.sheets_config.max_retries:
                    raise
                delay = min(
                    self.sheets_config.max_backoff_s,
                    self.sheets_config.base_backoff_s * (2 ** retries),
                ) * random.uniform(0.8, 1.2)
                retries += 1
                log_event(
                    self.logger,
                    logging.WARNING,
                    "Retrying transient Google Sheets API error with exponential backoff",
                    retry_attempt=retries,
                    backoff_s=round(delay, 3),
                    status_code=exc.status_code,
                    error=str(exc),
                )
                time.sleep(delay)

    def sync_all(
        self,
        run_id: str | None = None,
        quality_summary_rows: list[list[Any]] | None = None,
    ) -> FullSyncReport:
        self._check_workbook_capacity()
        spreadsheet_id = self.sheets_config.spreadsheet_id or "local-preview-spreadsheet"
        overall_start = time.perf_counter()
        report = FullSyncReport(spreadsheet_id=spreadsheet_id)

        tab_names = [
            (self.sheets_config.target_worksheet_name or s.effective_sheet_tab())
            for s in self.sites_by_id.values()
        ]
        tab_names = list(dict.fromkeys(tab_names))
        if quality_summary_rows is not None:
            tab_names.append(self.sheets_config.summary_tab_name)

        _, init_retries = self._call_with_backoff(
            self.transport.ensure_tabs,
            spreadsheet_id,
            tab_names,
            is_write=True,
        )
        report.total_retries += init_retries

        for site_cfg in self.sites_by_id.values():
            site_res = self.sync_site(site_cfg=site_cfg, spreadsheet_id=spreadsheet_id, run_id=run_id)
            report.per_site.append(site_res)
            report.total_appended += site_res.rows_appended
            report.total_updated += site_res.rows_updated
            report.total_reconciled += site_res.rows_reconciled
            report.total_retries += site_res.retries_used

        if quality_summary_rows:
            safe_summary = [
                [sanitize_spreadsheet_cell(cell) for cell in row]
                for row in quality_summary_rows
            ]
            _, sum_retries = self._call_with_backoff(
                self.transport.batch_update_values,
                spreadsheet_id,
                [
                    {
                        "range": f"'{self.sheets_config.summary_tab_name}'!A1",
                        "values": safe_summary,
                    }
                ],
                is_write=True,
            )
            report.total_retries += sum_retries

        report.duration_ms = (time.perf_counter() - overall_start) * 1000.0
        return report

    def sync_all_with_fallback(
        self,
        fallback_dir: str | Path,
        run_id: str | None = None,
        quality_summary_rows: list[list[Any]] | None = None,
    ) -> tuple[FullSyncReport | None, dict[str, Any]]:
        """Attempt Google Sheets sync; if unavailable, preserve PENDING state and export local CSV + XLSX fallbacks."""
        try:
            rep = self.sync_all(run_id=run_id, quality_summary_rows=quality_summary_rows)
            return rep, {"status": "SYNCED", "error": None, "csv_path": None, "xlsx_path": None}
        except Exception as exc:
            out_dir = Path(fallback_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            tag = run_id or f"fallback_{int(time.time())}"
            csv_path = out_dir / f"{tag}_fallback.csv"
            xlsx_path = out_dir / f"{tag}_fallback.xlsx"
            ordered = self.sheets_config.ordered_columns
            inc_meta = self.sheets_config.include_metadata_columns
            col_map = self.sheets_config.column_mapping or None
            csv_rows = self.storage.export_csv(
                csv_path,
                column_mapping=col_map,
                ordered_columns=ordered,
                include_metadata=inc_meta,
            )
            xlsx_rows = self.storage.export_xlsx(
                xlsx_path,
                column_mapping=col_map,
                ordered_columns=ordered,
                include_metadata=inc_meta,
            )
            log_event(
                self.logger,
                logging.ERROR,
                "Google Sheets unavailable; preserved PENDING records and exported local CSV/XLSX fallbacks",
                run_id=run_id,
                error=str(exc),
                csv_path=str(csv_path),
                xlsx_path=str(xlsx_path),
                exported_rows=csv_rows,
            )
            return None, {
                "status": "FALLBACK_EXPORTED",
                "error": str(exc),
                "csv_path": str(csv_path),
                "xlsx_path": str(xlsx_path),
                "csv_rows": csv_rows,
                "xlsx_rows": xlsx_rows,
            }

    def _read_remote_column(self, spreadsheet_id: str, tab_name: str, col_letter: str) -> tuple[list[str], int]:
        if col_letter == "A" or not hasattr(self.transport, "get_column_values"):
            return self._call_with_backoff(self.transport.get_column_a, spreadsheet_id, tab_name)
        return self._call_with_backoff(
            getattr(self.transport, "get_column_values"),
            spreadsheet_id,
            tab_name,
            col_letter,
        )

    def _load_or_init_tab_index(
        self,
        site_cfg: SiteConfig,
        spreadsheet_id: str,
        tab_name: str,
        headers: list[str],
        key_col_letter: str,
        key_field_name: str | None,
        result: SiteSyncResult,
    ) -> tuple[dict[str, int], int]:
        _, e_ret = self._call_with_backoff(self.transport.ensure_tabs, spreadsheet_id, [tab_name], is_write=True)
        result.retries_used += e_ret
        col_vals, r_used = self._read_remote_column(spreadsheet_id, tab_name, key_col_letter)
        result.retries_used += r_used

        col_a_len = len(col_vals)
        if key_col_letter != "A":
            col_a, ra_used = self._read_remote_column(spreadsheet_id, tab_name, "A")
            result.retries_used += ra_used
            col_a_len = len(col_a)

        uid_to_row: dict[str, int] = {}
        # Never overwrite unrelated existing customer rows — start appending strictly after the last non-empty row!
        for idx_0, cell_val in enumerate(col_vals):
            if idx_0 == 0 or not cell_val:
                continue
            if self.sheets_config.include_metadata_columns or key_field_name is None:
                uid_to_row[cell_val] = idx_0 + 1
            else:
                derived_uid, _ = compute_record_uid(
                    site_id=site_cfg.site_id,
                    normalized_data={key_field_name: cell_val},
                    unique_key_fields=[key_field_name],
                )
                if derived_uid:
                    uid_to_row[derived_uid] = idx_0 + 1

        occupied_rows = max(len(col_vals), col_a_len)
        next_free_row = max(occupied_rows + 1, 2)
        if occupied_rows == 0:
            _, h_ret = self._call_with_backoff(
                self.transport.batch_update_values,
                spreadsheet_id,
                [{"range": f"'{tab_name}'!A1", "values": [headers]}],
                is_write=True,
            )
            result.retries_used += h_ret

        if tab_name not in result.tabs_used:
            result.tabs_used.append(tab_name)
        return uid_to_row, next_free_row

    def _reconcile_inflight_ledger(
        self,
        site_cfg: SiteConfig,
        spreadsheet_id: str,
        tab_indices: dict[str, dict[str, int]],
        headers: list[str],
        key_col_letter: str,
        key_field_name: str | None,
        result: SiteSyncResult,
    ) -> int:
        """Reconcile ambiguous IN_FLIGHT entries by checking remote key column before sending new writes."""
        inflight = self.storage.get_inflight_ledger_entries(spreadsheet_id)
        if not inflight:
            return 0

        reconciled_db: list[tuple[str, int, str, str]] = []
        confirmed_uids: list[str] = []
        touched_tabs = {row["sheet_tab"] for row in inflight}

        for tname in touched_tabs:
            uid_map, _ = self._load_or_init_tab_index(
                site_cfg, spreadsheet_id, tname, headers, key_col_letter, key_field_name, result
            )
            tab_indices[tname] = uid_map

        for entry in inflight:
            uid = entry["record_uid"]
            tname = entry["sheet_tab"]
            remote_row = tab_indices.get(tname, {}).get(uid)
            if remote_row is not None:
                reconciled_db.append((tname, remote_row, entry["synced_hash"], uid))
                confirmed_uids.append(uid)

        if reconciled_db:
            self.storage.mark_records_synced_batch(reconciled_db)
            self.storage.confirm_sync_ledger_entries(spreadsheet_id, confirmed_uids)
        return len(reconciled_db)

    def sync_site(
        self,
        site_cfg: SiteConfig,
        spreadsheet_id: str,
        run_id: str | None = None,
    ) -> SiteSyncResult:
        base_tab = (self.sheets_config.target_worksheet_name or "").strip() or site_cfg.effective_sheet_tab()
        site_start = time.perf_counter()
        result = SiteSyncResult(site_id=site_cfg.site_id, sheet_tab=base_tab)

        field_names, headers, key_col_letter, key_field_name = self._resolve_site_columns(site_cfg)

        tab_indices: dict[str, dict[str, int]] = {}
        tab_next_row: dict[str, int] = {}

        def _ensure_part_loaded(part_idx: int) -> str:
            tname = base_tab if part_idx == 1 else f"{base_tab}_Part{part_idx}"
            if tname not in tab_indices:
                u_map, n_row = self._load_or_init_tab_index(
                    site_cfg, spreadsheet_id, tname, headers, key_col_letter, key_field_name, result
                )
                tab_indices[tname] = u_map
                tab_next_row[tname] = n_row
            return tname

        current_part = 1
        active_tab = _ensure_part_loaded(current_part)
        result.rows_reconciled += self._reconcile_inflight_ledger(
            site_cfg, spreadsheet_id, tab_indices, headers, key_col_letter, key_field_name, result
        )

        max_rows_cap = self.sheets_config.max_rows_per_tab

        while True:
            pending = self.storage.fetch_unsynced_records(
                site_id=site_cfg.site_id,
                limit=self.sheets_config.batch_size,
            )
            if not pending:
                break

            batch_start = time.perf_counter()
            value_ranges: list[dict[str, Any]] = []
            appends_by_tab: dict[str, tuple[int, list[list[Any]]]] = {}
            ledger_stage: list[tuple[str, str, int, str]] = []
            synced_db_updates: list[tuple[str, int, str, str]] = []

            b_appended = 0
            b_updated = 0

            for rec in pending:
                uid = rec["record_uid"]
                row_values = _format_sheet_row(
                    rec,
                    field_names,
                    include_metadata=self.sheets_config.include_metadata_columns,
                )

                found_tab: str | None = None
                found_row: int | None = None
                prev_tab = rec.get("sheet_tab")
                if prev_tab and prev_tab not in tab_indices:
                    u_map, n_row = self._load_or_init_tab_index(
                        site_cfg, spreadsheet_id, prev_tab, headers, key_col_letter, key_field_name, result
                    )
                    tab_indices[prev_tab] = u_map
                    tab_next_row[prev_tab] = n_row

                for tname, u_map in tab_indices.items():
                    if uid in u_map:
                        found_tab = tname
                        found_row = u_map[uid]
                        break

                if found_tab is not None and found_row is not None and found_row >= 2:
                    value_ranges.append({"range": f"'{found_tab}'!A{found_row}", "values": [row_values]})
                    b_updated += 1
                    target_tab = found_tab
                    target_row = found_row
                else:
                    while (tab_next_row[active_tab] - 1) >= max_rows_cap:
                        current_part += 1
                        active_tab = _ensure_part_loaded(current_part)

                    target_tab = active_tab
                    target_row = tab_next_row[target_tab]
                    tab_next_row[target_tab] = target_row + 1
                    tab_indices[target_tab][uid] = target_row

                    if target_tab not in appends_by_tab:
                        appends_by_tab[target_tab] = (target_row, [row_values])
                    else:
                        appends_by_tab[target_tab][1].append(row_values)
                    b_appended += 1

                ledger_stage.append((uid, target_tab, target_row, rec["content_hash"]))
                synced_db_updates.append((target_tab, target_row, rec["content_hash"], uid))

            for tname, (start_r, rows_buf) in appends_by_tab.items():
                value_ranges.append({"range": f"'{tname}'!A{start_r}", "values": rows_buf})

            # Payload-aware batch splitting so wide text rows never exceed Google Sheets API request byte limits
            payload_chunks = _split_value_ranges_by_payload_bytes(
                value_ranges,
                max_bytes=self.sheets_config.max_batch_payload_bytes,
            )

            # Persist IN_FLIGHT ledger entries BEFORE executing remote network write
            self.storage.stage_sync_ledger_inflight(spreadsheet_id, ledger_stage)

            b_retries = 0
            try:
                for chunk_ranges in payload_chunks:
                    _, c_retries = self._call_with_backoff(
                        self._write_or_reconcile_batch,
                        site_cfg,
                        spreadsheet_id,
                        chunk_ranges,
                        tab_indices,
                        headers,
                        key_col_letter,
                        key_field_name,
                        result,
                        is_write=True,
                    )
                    b_retries += c_retries
                    result.batches_sent += 1
            except Exception as exc:
                b_dur = (time.perf_counter() - batch_start) * 1000.0
                self.storage.record_sync_batch_audit(
                    site_id=site_cfg.site_id,
                    sheet_tab=active_tab,
                    rows_appended=0,
                    rows_updated=0,
                    retries_used=result.retries_used,
                    duration_ms=b_dur,
                    status="FAILED",
                    run_id=run_id,
                    error_message=str(exc)[:500],
                )
                raise

            b_dur = (time.perf_counter() - batch_start) * 1000.0
            self.storage.mark_records_synced_batch(synced_db_updates)
            self.storage.confirm_sync_ledger_entries(spreadsheet_id, [u for u, _, _, _ in ledger_stage])
            self.storage.record_sync_batch_audit(
                site_id=site_cfg.site_id,
                sheet_tab=active_tab,
                rows_appended=b_appended,
                rows_updated=b_updated,
                retries_used=b_retries,
                duration_ms=b_dur,
                status="SUCCESS",
                run_id=run_id,
            )

            result.rows_appended += b_appended
            result.rows_updated += b_updated
            result.retries_used += b_retries

        result.duration_ms = (time.perf_counter() - site_start) * 1000.0
        return result

    def _write_or_reconcile_batch(
        self,
        site_cfg: SiteConfig,
        spreadsheet_id: str,
        value_ranges: list[dict[str, Any]],
        tab_indices: dict[str, dict[str, int]],
        headers: list[str],
        key_col_letter: str,
        key_field_name: str | None,
        result: SiteSyncResult,
    ) -> int:
        try:
            return self.transport.batch_update_values(spreadsheet_id, value_ranges)
        except TransientSheetsSyncError:
            reconciled = self._reconcile_inflight_ledger(
                site_cfg, spreadsheet_id, tab_indices, headers, key_col_letter, key_field_name, result
            )
            result.rows_reconciled += reconciled
            if reconciled > 0:
                still_inflight = self.storage.get_inflight_ledger_entries(spreadsheet_id)
                if not still_inflight:
                    return reconciled
            raise


def _estimate_row_bytes(row: list[Any]) -> int:
    total = 8
    for cell in row:
        if isinstance(cell, str):
            total += len(cell.encode("utf-8", errors="ignore")) + 4
        else:
            total += 12
    return total


def _split_value_ranges_by_payload_bytes(
    value_ranges: list[dict[str, Any]],
    max_bytes: int = 2_000_000,
) -> list[list[dict[str, Any]]]:
    """Split Google Sheets value_ranges cleanly so each API request stays under max_bytes."""
    if not value_ranges:
        return []

    chunks: list[list[dict[str, Any]]] = []
    current_chunk: list[dict[str, Any]] = []
    current_bytes = 0

    for entry in value_ranges:
        rng = str(entry["range"])
        values: list[list[Any]] = entry.get("values", [])
        if not values:
            continue

        m = _A1_RANGE_RE.match(rng)
        if not m or len(values) == 1:
            entry_bytes = sum(_estimate_row_bytes(r) for r in values) + 48
            if current_chunk and (current_bytes + entry_bytes) > max_bytes:
                chunks.append(current_chunk)
                current_chunk = []
                current_bytes = 0
            current_chunk.append(entry)
            current_bytes += entry_bytes
            continue

        tab = m.group("tab")
        row_cursor = int(m.group("start_row"))
        buf_rows: list[list[Any]] = []
        buf_start = row_cursor

        for r_vals in values:
            r_bytes = _estimate_row_bytes(r_vals)
            if (current_bytes + r_bytes) > max_bytes and (buf_rows or current_chunk):
                if buf_rows:
                    current_chunk.append({"range": f"'{tab}'!A{buf_start}", "values": buf_rows})
                    buf_rows = []
                    buf_start = row_cursor
                if current_chunk:
                    chunks.append(current_chunk)
                    current_chunk = []
                    current_bytes = 0
            buf_rows.append(r_vals)
            current_bytes += r_bytes
            row_cursor += 1

        if buf_rows:
            current_chunk.append({"range": f"'{tab}'!A{buf_start}", "values": buf_rows})

    if current_chunk:
        chunks.append(current_chunk)
    return chunks


def _format_sheet_row(
    rec: dict[str, Any],
    field_names: list[str],
    include_metadata: bool = True,
) -> list[Any]:
    data = rec.get("data", {})
    row: list[Any] = []
    if include_metadata:
        row.extend(
            [
                rec["record_uid"],
                sanitize_spreadsheet_cell(rec.get("external_id")) if rec.get("external_id") is not None else "",
                sanitize_spreadsheet_cell(rec["source_url"]),
                rec["last_extracted_at"],
            ]
        )
    for fname in field_names:
        val = data.get(fname)
        if val is None:
            row.append("")
        elif isinstance(val, (int, float, bool)):
            row.append(val)
        else:
            row.append(sanitize_spreadsheet_cell(str(val)))
    return row
