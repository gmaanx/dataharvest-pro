"""MVVM Application State and ViewModel coordinating all 9 workflow screens and secondary views."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from dataharvest.config import FieldRule, PaginationRule, PlatformConfig, SheetsSyncConfig, SiteConfig
from dataharvest.delivery import DeliveryPackageResult, build_verified_delivery_package
from dataharvest.importer import ImportRunSummary
from dataharvest.quality import AuditSummary, QualityAnalyzer, QualityReport
from dataharvest.queue import PersistentJobQueue
from dataharvest.schema_client import CLIENT_14_COLUMNS, build_client_14col_field_rules
from dataharvest.security import has_configured_google_credentials
from dataharvest.services.error_translator import FriendlyError, translate_error
from dataharvest.services.paths import (
    get_default_db_path,
    get_default_exports_dir,
    get_default_logs_dir,
    load_user_settings,
    save_user_settings,
)
from dataharvest.services.website_inspector import PreviewBatchOutcome, WebsiteCheckResult
from dataharvest.sheets_sync import FullSyncReport, GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.storage import StorageEngine


@dataclass(slots=True)
class DraftWebsiteEntry:
    site_config: SiteConfig
    check_result: WebsiteCheckResult | None = None


@dataclass(slots=True)
class LiveProgressSnapshot:
    run_id: str = ""
    status: str = "IDLE"  # IDLE | RUNNING | PAUSED | STOPPED | COMPLETED
    human_message: str = "Preparing your extraction..."
    pages_processed: int = 0
    estimated_total_pages: int | None = None
    percent_complete: float | None = None
    pages_per_sec: float = 0.0
    eta_seconds: float | None = None
    validated_records: int = 0
    duplicates_removed: int = 0
    failed_pages: int = 0
    recoverable_errors: int = 0
    policy_blocked_pages: int = 0
    rejected_records: int = 0
    sheets_synced_records: int = 0
    sheets_pending_records: int = 0
    per_site_progress: list[dict[str, Any]] = field(default_factory=list)
    structure_warnings: list[str] = field(default_factory=list)


class AppViewModel(QObject):
    """Central MVVM ViewModel holding project draft state, active run telemetry, and navigation signals."""

    screen_changed = Signal(str)
    state_updated = Signal()
    progress_updated = Signal(object)  # LiveProgressSnapshot
    alert_raised = Signal(object)  # FriendlyError

    def __init__(self, db_path: str | Path | None = None, demo_mode: bool = False) -> None:
        super().__init__()
        self.user_settings = load_user_settings()
        self.demo_mode = demo_mode
        self.reduced_motion = bool(self.user_settings.get("reduced_motion", False))

        resolved_db = Path(db_path) if db_path else get_default_db_path()
        self.db_path = resolved_db
        self.exports_dir = get_default_exports_dir()
        self.logs_dir = get_default_logs_dir()

        self.storage = StorageEngine(self.db_path)
        self.queue = PersistentJobQueue(self.db_path)

        # Current project draft state
        self.project_id: str = f"proj_{uuid.uuid4().hex[:10]}"
        self.project_name: str = "Website Data Collection"
        self.websites: list[DraftWebsiteEntry] = []
        self.preview_outcome: PreviewBatchOutcome | None = None
        self.preview_approved: bool = False
        self.column_mapping: dict[str, str] = {}
        self.use_exact_schema_columns: bool = False

        # Destination settings (google_sheets | csv | xlsx | sqlite)
        self.destination_type: str = str(self.user_settings.get("default_export_format") or "csv")
        self.spreadsheet_id: str = str(self.user_settings.get("default_spreadsheet_id") or "")
        self.target_worksheet_name: str = ""
        self.credentials_path: str = str(self.user_settings.get("credentials_file_path") or "")
        self.sync_during_extraction: bool = False
        self.exported_file_path: Path | None = None

        # Active run & reporting state
        self.active_run_id: str | None = None
        self.run_started_monotonic: float = 0.0
        self.last_elapsed_s: float = 0.0
        self.last_quality_report: QualityReport | None = None
        self.last_audit_summary: AuditSummary | None = None
        self.last_sync_report: FullSyncReport | None = None
        self.last_preflight_report: Any = None
        self.last_import_summary: ImportRunSummary | None = None
        self.last_delivery_package: DeliveryPackageResult | None = None
        self.is_import_workflow: bool = False
        self.is_synthetic_test_project: bool = False
        self.last_delivery_has_pending_sheets: bool = False
        self.local_sheets_emulator = LocalInMemorySheetsTransport()

        # Demo mode managed mock server & dataset
        self.demo_server: Any = None
        self._demo_loop: asyncio.AbstractEventLoop | None = None
        self._demo_thread: threading.Thread | None = None
        self.demo_dataset: Any = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(250)
        self._poll_timer.timeout.connect(self._poll_live_progress)

    def close(self) -> None:
        self._poll_timer.stop()
        self.stop_demo_environment()
        self.queue.close()
        self.storage.close()

    def navigate(self, screen_key: str) -> None:
        self.screen_changed.emit(screen_key)

    def raise_friendly_error(self, exc: Exception | str) -> FriendlyError:
        saved = self.storage.count_records()
        fe = translate_error(exc, saved_records_count=saved)
        self.alert_raised.emit(fe)
        return fe

    # ------------------------------------------------------------------
    # Welcome & Unfinished Run Discovery
    # ------------------------------------------------------------------
    def get_welcome_overview(self) -> dict[str, Any]:
        latest_run = self.storage.get_latest_run()
        projects = self.storage.list_projects(limit=10)
        stored_sites = self.storage.load_site_configs()
        creds_connected = has_configured_google_credentials(
            explicit_path=self.credentials_path or None
        )

        unfinished_run: dict[str, Any] | None = None
        if latest_run and latest_run.get("status") in {"PAUSED", "RUNNING", "STOPPED"}:
            rid = str(latest_run["run_id"])
            if self.queue.has_remaining_work(rid):
                q_counts = self.queue.get_status_counts(rid)
                unfinished_run = {
                    "run_id": rid,
                    "status": latest_run["status"],
                    "done": q_counts["COMPLETED"] + q_counts["SKIPPED_NOT_MODIFIED"],
                    "total": sum(q_counts.values()),
                    "records": self.storage.count_records(),
                }

        known_expected = [s.expected_total_records for s in stored_sites if s.expected_total_records]
        estimated_workload = sum(known_expected) if known_expected and len(known_expected) == len(stored_sites) else None

        return {
            "recent_project": projects[0] if projects else None,
            "projects_count": len(projects),
            "configured_websites_count": len(self.websites) or len(stored_sites),
            "estimated_workload": estimated_workload,
            "sheets_connected": creds_connected,
            "unfinished_run": unfinished_run,
            "total_saved_records": self.storage.count_records(),
        }

    def start_new_project_draft(self) -> None:
        self.demo_mode = False
        self.project_id = f"proj_{uuid.uuid4().hex[:10]}"
        self.project_name = "Website Data Collection"
        self.websites = []
        self.preview_outcome = None
        self.preview_approved = False
        self.column_mapping = {}
        self.use_exact_schema_columns = False
        self.exported_file_path = None
        self.last_quality_report = None
        self.last_audit_summary = None
        self.last_sync_report = None
        self.last_preflight_report = None
        self.last_import_summary = None
        self.last_delivery_package = None
        self.is_import_workflow = False
        self.is_synthetic_test_project = False
        self.last_delivery_has_pending_sheets = False
        self.state_updated.emit()

    def add_website_url(self, name: str, raw_url: str) -> DraftWebsiteEntry:
        idx = len(self.websites) + 1
        clean_id = f"source_{idx}_{uuid.uuid4().hex[:4]}"
        url_str = raw_url.strip()
        if url_str and "://" not in url_str:
            url_str = "https://" + url_str

        is_sitemap = url_str.lower().endswith(".xml") and "sitemap" in url_str.lower()
        site_cfg = SiteConfig(
            site_id=clean_id,
            name=name.strip() or f"Website {idx}",
            base_url=url_str or "https://example.com",
            seed_urls=[] if is_sitemap else ([url_str] if url_str else []),
            sitemap_url=url_str if is_sitemap else None,
            rate_limit_rps=float(self.user_settings.get("safe_rate_limit_rps") or 15.0),
            max_concurrency=min(16, int(self.user_settings.get("global_max_concurrency") or 32)),
            max_retries=int(self.user_settings.get("max_retries") or 3),
            fields=[
                FieldRule(name="external_id", selector="", field_type="str", required=True),
                FieldRule(name="title", selector="", field_type="str", required=True),
            ],
        )
        entry = DraftWebsiteEntry(site_config=site_cfg)
        self.websites.append(entry)
        self.preview_approved = False
        self.state_updated.emit()
        return entry

    def remove_website(self, index: int) -> None:
        if 0 <= index < len(self.websites):
            self.websites.pop(index)
            self.preview_approved = False
            self.state_updated.emit()

    def apply_client_14col_schema_preset(self, site_index: int | None = None) -> None:
        """Apply the exact 14-column client profile schema to the selected source (or all sources)."""
        targets = (
            [self.websites[site_index]]
            if (site_index is not None and 0 <= site_index < len(self.websites))
            else list(self.websites)
        )
        for entry in targets:
            entry.site_config.fields = build_client_14col_field_rules(entry.site_config.name)
            entry.site_config.unique_key_fields = ["Profile URL"]
        self.use_exact_schema_columns = True
        self.preview_approved = False
        self.state_updated.emit()

    def _effective_exact_columns(self) -> tuple[list[str] | None, bool, str | None]:
        """Return (ordered_columns, include_metadata_columns, unique_key_column)."""
        sites = [w.site_config for w in self.websites]
        matches_client_14 = bool(sites) and all(
            tuple(f.name for f in s.fields) == CLIENT_14_COLUMNS for s in sites
        )
        if self.use_exact_schema_columns or matches_client_14:
            return list(CLIENT_14_COLUMNS), False, "Profile URL"
        return None, True, None

    def build_platform_config(self) -> PlatformConfig:
        sites = [w.site_config for w in self.websites]
        ordered_cols, inc_meta, ukey_col = self._effective_exact_columns()
        return PlatformConfig(
            db_path=str(self.db_path),
            log_dir=str(self.logs_dir),
            export_dir=str(self.exports_dir),
            global_max_concurrency=int(self.user_settings.get("global_max_concurrency") or 32),
            min_free_disk_mb=float(self.user_settings.get("min_free_disk_mb") or 50.0),
            sites=sites,
            sheets=SheetsSyncConfig(
                enabled=(self.destination_type == "google_sheets"),
                spreadsheet_id=self.spreadsheet_id or ("demo-simulated-spreadsheet" if self.demo_mode else None),
                credentials_path=self.credentials_path or None,
                target_worksheet_name=self.target_worksheet_name.strip() or None,
                sync_during_extraction=self.sync_during_extraction,
                column_mapping=dict(self.column_mapping),
                ordered_columns=ordered_cols,
                unique_key_column=ukey_col,
                include_metadata_columns=inc_meta,
            ),
        )

    def persist_current_project(self, status: str = "CONFIGURED") -> None:
        cfg = self.build_platform_config()
        self.storage.save_site_configs(cfg.sites)
        self.storage.save_project(
            {
                "project_id": self.project_id,
                "name": self.project_name,
                "status": status,
                "last_run_id": self.active_run_id,
                "destination_type": self.destination_type,
                "destination_path": str(self.exported_file_path) if self.exported_file_path else None,
                "spreadsheet_id": self.spreadsheet_id,
                "sync_during_extraction": self.sync_during_extraction,
                "column_mapping": self.column_mapping,
                "config": cfg.model_dump(mode="json"),
            }
        )

    def load_saved_project(self, project_row: dict[str, Any]) -> None:
        self.demo_mode = False
        self.project_id = str(project_row["project_id"])
        self.project_name = str(project_row["name"])
        self.active_run_id = project_row.get("last_run_id")
        self.destination_type = str(project_row.get("destination_type") or "csv")
        self.spreadsheet_id = str(project_row.get("spreadsheet_id") or "")
        self.sync_during_extraction = bool(project_row.get("sync_during_extraction", False))
        self.column_mapping = dict(project_row.get("column_mapping") or {})

        cfg_dict = project_row.get("config") or {}
        if cfg_dict and "sites" in cfg_dict:
            cfg = PlatformConfig.model_validate(cfg_dict)
            self.websites = [
                DraftWebsiteEntry(
                    site_config=s,
                    check_result=WebsiteCheckResult(
                        url=s.seed_urls[0] if s.seed_urls else (s.sitemap_url or s.base_url),
                        canonical_url=s.base_url,
                        status_label="Ready",
                        status_variant="success",
                        summary="Loaded from saved project configuration.",
                        adapter_type=s.adapter_type,
                        fetcher_type=s.fetcher_type,
                    ),
                )
                for s in cfg.sites
            ]
        self.preview_approved = True
        self.state_updated.emit()

    # ------------------------------------------------------------------
    # Review & Honest Runtime Estimation (Screen 6)
    # ------------------------------------------------------------------
    def compute_review_estimates(self) -> dict[str, Any]:
        sites = [w.site_config for w in self.websites if w.site_config.enabled]
        required_fields = sorted({f.name for s in sites for f in s.fields if f.required})
        all_fields = sorted({f.name for s in sites for f in s.fields})

        expected_records_list = [s.expected_total_records for s in sites if s.expected_total_records is not None]
        total_expected_records = (
            sum(expected_records_list)
            if expected_records_list and len(expected_records_list) == len(sites)
            else None
        )

        # Estimate pages only when expected records are known; never invent a page count!
        estimated_pages: int | None = None
        if total_expected_records is not None:
            sample_per_page = 25
            if self.preview_outcome and self.preview_outcome.total_pages_probed > 0 and self.preview_outcome.rows:
                sample_per_page = max(1, len(self.preview_outcome.rows) // self.preview_outcome.total_pages_probed)
            estimated_pages = max(len(sites), int(round(total_expected_records / max(1, sample_per_page))))

        permitted_rps = sum(min(s.rate_limit_rps, 50.0) for s in sites) if sites else 10.0
        measured_rps = (
            self.preview_outcome.measured_pages_per_sec
            if (self.preview_outcome and self.preview_outcome.measured_pages_per_sec > 0)
            else None
        )
        effective_rps = min(permitted_rps, measured_rps) if measured_rps else min(permitted_rps, 15.0)
        estimated_runtime_s = (estimated_pages / max(0.5, effective_rps)) if estimated_pages is not None else None

        access_notes: list[str] = []
        uses_browser = any(s.adapter_type == "js_spa" or "playwright" in s.fetcher_type for s in sites)
        for w in self.websites:
            if w.check_result and w.check_result.status_label == "Access restricted":
                access_notes.append(f"{w.site_config.name}: Restricted by website access policy.")
            elif w.check_result and w.check_result.crawl_delay_s:
                access_notes.append(f"{w.site_config.name}: Respects robots.txt {w.check_result.crawl_delay_s}s crawl delay.")

        return {
            "websites_count": len(sites),
            "required_fields": required_fields,
            "all_fields": all_fields,
            "estimated_pages": estimated_pages,
            "estimated_records": total_expected_records,
            "measured_preview_rps": measured_rps,
            "effective_rps": round(effective_rps, 1),
            "estimated_runtime_s": estimated_runtime_s,
            "uses_browser": uses_browser,
            "access_notes": access_notes,
        }

    # ------------------------------------------------------------------
    # Live Extraction Progress Polling & Control Signals (Screen 7)
    # ------------------------------------------------------------------
    def begin_progress_polling(self, run_id: str) -> None:
        self.active_run_id = run_id
        self.run_started_monotonic = time.monotonic()
        self._poll_timer.start()
        self._poll_live_progress()

    def stop_progress_polling(self) -> None:
        self._poll_timer.stop()
        self._poll_live_progress()

    def is_extraction_active(self) -> bool:
        if not self.active_run_id:
            return False
        run_row = self.storage.get_run(self.active_run_id)
        return bool(run_row and run_row.get("status") == "RUNNING")

    def pause_active_run(self) -> None:
        if self.active_run_id:
            self.storage.send_control_signal(self.active_run_id, "PAUSE")
            self._poll_live_progress()

    def resume_active_run(self) -> None:
        if self.active_run_id:
            self.storage.send_control_signal(self.active_run_id, "RUN")
            self._poll_live_progress()

    def stop_active_run(self) -> None:
        if self.active_run_id:
            self.storage.send_control_signal(self.active_run_id, "STOP")
            self._poll_live_progress()

    def _poll_live_progress(self) -> LiveProgressSnapshot:
        if not self.active_run_id:
            snap = LiveProgressSnapshot()
            self.progress_updated.emit(snap)
            return snap

        run_row = self.storage.get_run(self.active_run_id) or {}
        q_counts = self.queue.get_status_counts(self.active_run_id)
        total_enqueued = sum(q_counts.values())
        done_pages = (
            q_counts["COMPLETED"]
            + q_counts["SKIPPED_NOT_MODIFIED"]
            + q_counts["FAILED_PERMANENT"]
            + q_counts["BLOCKED_POLICY"]
        )
        remaining = q_counts["PENDING"] + q_counts["IN_PROGRESS"] + q_counts["RETRY_WAIT"]

        elapsed = max(0.001, float(run_row.get("active_elapsed_s") or (time.monotonic() - self.run_started_monotonic)))
        self.last_elapsed_s = elapsed
        attempted = int(run_row.get("pages_attempted") or done_pages)
        pps = round(attempted / elapsed, 1) if elapsed > 0.05 else 0.0

        has_paginated_unknown = any(
            w.site_config.pagination.mode != "none" and w.site_config.expected_total_records is None
            for w in self.websites
        )
        est_total: int | None
        if total_enqueued == 0:
            est_total = None
        elif has_paginated_unknown and remaining > 0:
            est_total = None
        else:
            est_total = total_enqueued

        pct = (done_pages / est_total) if (est_total and est_total > 0) else None
        eta = (remaining / pps) if (pps > 0 and est_total is not None and remaining > 0) else None

        status = str(run_row.get("status") or "RUNNING")
        if status == "PAUSED":
            human_msg = "Paused. Your progress is safely saved."
        elif status == "STOPPED":
            human_msg = "Extraction stopped. Collected records have been preserved."
        elif status == "COMPLETED":
            human_msg = "Finished collecting and validating your records."
        elif q_counts["RETRY_WAIT"] > 0:
            human_msg = "Retrying a temporarily unavailable page..."
        elif done_pages == 0:
            human_msg = "Checking website access policies and preparing pages..."
        else:
            human_msg = "Collecting data from your websites and saving checkpoints..."

        sync_rows = self.storage.get_sync_summary()
        synced_total = sum(int(r.get("synced_count") or 0) for r in sync_rows)
        pending_total = sum(int(r.get("pending_count") or 0) for r in sync_rows)

        per_site: list[dict[str, Any]] = []
        for w in self.websites:
            sid = w.site_config.site_id
            sc = self.queue.get_status_counts(self.active_run_id, site_id=sid)
            s_tot = sum(sc.values())
            s_done = sc["COMPLETED"] + sc["SKIPPED_NOT_MODIFIED"] + sc["FAILED_PERMANENT"] + sc["BLOCKED_POLICY"]
            per_site.append(
                {
                    "site_id": sid,
                    "name": w.site_config.name,
                    "done": s_done,
                    "total": s_tot,
                    "records": self.storage.count_records(sid),
                    "failed": sc["FAILED_PERMANENT"] + sc["BLOCKED_POLICY"],
                }
            )

        snap = LiveProgressSnapshot(
            run_id=self.active_run_id,
            status=status,
            human_message=human_msg,
            pages_processed=done_pages,
            estimated_total_pages=est_total,
            percent_complete=pct,
            pages_per_sec=pps,
            eta_seconds=eta,
            validated_records=self.storage.count_records(),
            duplicates_removed=int(run_row.get("duplicates_skipped") or 0),
            failed_pages=int(run_row.get("pages_failed") or 0),
            recoverable_errors=int(q_counts["FAILED_PERMANENT"] + q_counts["RETRY_WAIT"]),
            policy_blocked_pages=int(run_row.get("pages_policy_blocked") or 0),
            rejected_records=int(run_row.get("records_rejected") or 0),
            sheets_synced_records=synced_total,
            sheets_pending_records=pending_total,
            per_site_progress=per_site,
            structure_warnings=self.storage.get_structure_warnings(self.active_run_id),
        )
        self.progress_updated.emit(snap)
        return snap

    # ------------------------------------------------------------------
    # Delivery, Synchronization, Quality Reporting & Demo Mode Setup
    # ------------------------------------------------------------------
    def generate_current_quality_report(self) -> QualityReport:
        sites = [w.site_config for w in self.websites] or self.storage.load_site_configs()
        analyzer = QualityAnalyzer(self.storage, sites)
        if self.demo_mode and self.demo_dataset is not None and self.last_audit_summary is None:
            self.last_audit_summary = analyzer.audit_against_ground_truth(self.demo_dataset.ground_truth, sample_size=60)
        proc_errs = self.last_import_summary.processing_errors if self.last_import_summary else 0
        proc_samples = list(self.last_import_summary.error_details) if self.last_import_summary else []
        exported_cnt = (
            self.last_delivery_package.xlsx_verified_rows if self.last_delivery_package is not None else None
        )
        self.last_quality_report = analyzer.generate_report(
            run_id=self.active_run_id,
            audit_summary=self.last_audit_summary,
            processing_errors_count=proc_errs,
            processing_error_samples=proc_samples,
            exported_records_count=exported_cnt,
        )
        return self.last_quality_report

    def export_live_snapshot(self, fmt: str = "xlsx") -> tuple[Path, int]:
        """Immediately export all currently stored validated records without interrupting extraction."""
        ordered_cols, inc_meta, _ = self._effective_exact_columns()
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        if fmt.lower() == "csv":
            out = self.exports_dir / f"{self.project_id}_snapshot.csv"
            cnt = self.storage.export_csv(
                out,
                column_mapping=self.column_mapping or None,
                ordered_columns=ordered_cols,
                include_metadata=inc_meta,
            )
        else:
            out = self.exports_dir / f"{self.project_id}_snapshot.xlsx"
            cnt = self.storage.export_xlsx(
                out,
                column_mapping=self.column_mapping or None,
                ordered_columns=ordered_cols,
                include_metadata=inc_meta,
            )
        self.exported_file_path = out
        return out, cnt

    def execute_output_delivery(self) -> str:
        """Deliver validated records to the selected output destination and build a verified 7-file delivery package.

        Production mode (demo_mode=False) NEVER silently substitutes an in-memory mock transport for Google Sheets.
        """
        cfg = self.build_platform_config()
        if not cfg.sites:
            cfg.sites = self.storage.load_site_configs()
        report = self.generate_current_quality_report()
        ordered_cols, inc_meta, _ = self._effective_exact_columns()
        self.last_delivery_has_pending_sheets = False
        self.last_delivery_package = None
        sheets_auth_err: str | None = None
        sync_rep: FullSyncReport | None = None
        summary_msg = ""

        if self.destination_type == "google_sheets":
            if self.demo_mode:
                syncer = GoogleSheetsSynchronizer(
                    storage=self.storage,
                    sheets_config=cfg.sheets,
                    sites=cfg.sites,
                    transport=self.local_sheets_emulator,
                    log_dir=str(self.logs_dir),
                )
                try:
                    sync_rep = syncer.sync_all(
                        run_id=self.active_run_id,
                        quality_summary_rows=report.to_sheets_summary_rows(),
                    )
                    self.last_sync_report = sync_rep
                    summary_msg = (
                        f"Synchronized {sync_rep.total_appended + sync_rep.total_updated:,} records "
                        f"to {sync_rep.spreadsheet_id} (Simulated Demo Workbook)"
                    )
                finally:
                    syncer.close()
            else:
                # Production path: ALWAYS authenticate against the real Google Sheets API v4 (zero mock fallback!)
                syncer = None
                try:
                    syncer = GoogleSheetsSynchronizer(
                        storage=self.storage,
                        sheets_config=cfg.sheets,
                        sites=cfg.sites,
                        transport=None,
                        log_dir=str(self.logs_dir),
                    )
                    sync_rep, fb_info = syncer.sync_all_with_fallback(
                        fallback_dir=self.exports_dir,
                        run_id=self.active_run_id,
                        quality_summary_rows=report.to_sheets_summary_rows(),
                    )
                    if sync_rep is not None:
                        self.last_sync_report = sync_rep
                        summary_msg = (
                            f"Synchronized {sync_rep.total_appended + sync_rep.total_updated:,} records "
                            f"to live Google Sheet '{sync_rep.spreadsheet_id}'"
                        )
                    else:
                        self.last_delivery_has_pending_sheets = True
                        sheets_auth_err = str(fb_info.get("error") or "Google Sheets synchronization error")
                        summary_msg = (
                            f"Google Sheets sync pending ({sheets_auth_err}); "
                            f"preserved {fb_info['xlsx_rows']:,} PENDING records in SQLite and generated verified local package"
                        )
                except Exception as exc:
                    self.last_delivery_has_pending_sheets = True
                    sheets_auth_err = str(exc)
                    summary_msg = (
                        f"Google Sheets not authenticated ({exc}); kept records PENDING in local database "
                        f"and built verified local delivery package"
                    )
                finally:
                    if syncer is not None:
                        syncer.close()

        # Always generate the verified 7-artifact delivery package (XLSX, CSV, 4 MD reports, SHA-256 manifest)
        pkg = build_verified_delivery_package(
            storage=self.storage,
            output_root=self.exports_dir,
            project_id=self.project_id,
            project_name=self.project_name,
            run_id=self.active_run_id,
            ordered_columns=ordered_cols,
            column_mapping=self.column_mapping or None,
            include_metadata=inc_meta,
            import_summary=self.last_import_summary,
            sync_report=sync_rep,
            sheets_requested=(self.destination_type == "google_sheets"),
            sheets_auth_error=sheets_auth_err,
            is_synthetic_test_project=bool(self.demo_mode or self.is_synthetic_test_project),
        )
        self.last_delivery_package = pkg
        self.exported_file_path = pkg.csv_path if self.destination_type == "csv" else pkg.xlsx_path
        self.generate_current_quality_report()

        if summary_msg:
            return summary_msg
        if self.destination_type == "csv":
            return f"Delivered {pkg.csv_verified_rows:,} verified records to {pkg.package_dir.name} (CSV + XLSX + manifest)"
        if self.destination_type == "xlsx":
            return f"Delivered {pkg.xlsx_verified_rows:,} verified records to {pkg.package_dir.name} (XLSX + CSV + manifest)"
        return f"Stored {pkg.expected_records:,} validated records in SQLite and generated verified package {pkg.package_dir.name}"

    def stop_demo_environment(self) -> None:
        if self.demo_server is not None and self._demo_loop is not None and self._demo_loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self.demo_server.stop(), self._demo_loop)
            try:
                fut.result(timeout=3.0)
            except Exception:
                pass
            self._demo_loop.call_soon_threadsafe(self._demo_loop.stop)
            if self._demo_thread is not None:
                self._demo_thread.join(timeout=2.0)
        self.demo_server = None
        self._demo_loop = None
        self._demo_thread = None

    async def prepare_demo_environment(self) -> None:
        """Boot isolated 4-website synthetic demo environment on a persistent background event loop."""
        import mimetypes

        try:
            mimetypes.init(files=[])
        except Exception:
            mimetypes.inited = True

        from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
        from dataharvest.mock_sites.server import ChaosConfig, MockWebsitesServer, build_mock_platform_config

        self.stop_demo_environment()

        self.demo_mode = True
        self.project_id = f"demo_{uuid.uuid4().hex[:8]}"
        self.project_name = "Multi-Source Product Catalog"

        spec = MockDatasetSpec(
            site1_count=450,
            site2_count=450,
            site3_count=500,
            site4_count=100,
            site1_page_size=25,
            site2_page_size=25,
            site3_page_size=50,
            site4_page_size=50,
            inject_cross_page_duplicates=True,
            inject_invalid_records=3,
        )
        self.demo_dataset = generate_ground_truth_dataset(spec)
        chaos = ChaosConfig(
            fail_503_once_paths={"/site1/catalog/page-3.html"},
            rate_limit_every_n_requests=35,
            rate_limit_retry_after_s=0.05,
        )
        server = MockWebsitesServer(dataset=self.demo_dataset, chaos=chaos)
        ready_evt = threading.Event()
        base_url_holder: list[str] = []

        def _server_thread_main() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._demo_loop = loop
            url = loop.run_until_complete(server.start())
            base_url_holder.append(url)
            ready_evt.set()
            loop.run_forever()
            loop.close()

        t = threading.Thread(target=_server_thread_main, name="DataHarvestDemoServer", daemon=True)
        self._demo_thread = t
        self.demo_server = server
        t.start()
        ready_evt.wait(timeout=10.0)
        base_url = base_url_holder[0]

        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(self.db_path),
            log_dir=str(self.logs_dir),
            spec=spec,
            rate_limit_rps=35.0,
        )
        parsed_cfg = PlatformConfig.model_validate(raw_cfg)
        self.websites = [
            DraftWebsiteEntry(
                site_config=s,
                check_result=WebsiteCheckResult(
                    url=s.seed_urls[0] if s.seed_urls else (s.sitemap_url or s.base_url),
                    canonical_url=s.base_url,
                    status_label="Ready",
                    status_variant="success",
                    summary="Synthetic local demo website ready (no external requests).",
                    adapter_type=s.adapter_type,
                    fetcher_type=s.fetcher_type,
                ),
            )
            for s in parsed_cfg.sites
        ]
        self.destination_type = "google_sheets"
        self.spreadsheet_id = "demo-synthetic-workbook"
        self.sync_during_extraction = False

    def save_settings(self, updates: dict[str, Any]) -> None:
        self.user_settings.update(updates)
        self.reduced_motion = bool(self.user_settings.get("reduced_motion", False))
        self.credentials_path = str(self.user_settings.get("credentials_file_path") or "")
        self.spreadsheet_id = str(self.user_settings.get("default_spreadsheet_id") or self.spreadsheet_id)
        save_user_settings(self.user_settings)
        self.state_updated.emit()
