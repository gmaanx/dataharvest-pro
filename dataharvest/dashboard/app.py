"""Local Streamlit control and monitoring dashboard for DataHarvest Pro."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
import yaml

from dataharvest.config import PlatformConfig, SiteConfig
from dataharvest.quality import AuditSummary, QualityAnalyzer
from dataharvest.queue import PersistentJobQueue
from dataharvest.security import has_configured_google_credentials
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.storage import StorageEngine


DEFAULT_CONFIG_PATH = os.environ.get("DATAHARVEST_CONFIG", "configs/mock_sites.yaml")


def _load_platform_config(config_path: str) -> PlatformConfig:
    path = Path(config_path)
    if path.exists():
        return PlatformConfig.from_file(path)
    return PlatformConfig()


def _format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds > 86400 * 30:
        return "—"
    if seconds < 1:
        return "< 1s"
    mins, secs = divmod(int(seconds), 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m {secs}s"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def _spawn_worker_process(config_path: str, db_path: str, run_id: str, fresh: bool = False) -> int:
    cmd = [
        sys.executable,
        "-m",
        "dataharvest.cli",
        "run",
        "--config",
        config_path,
        "--db-path",
        db_path,
        "--run-id",
        run_id,
        "--use-db-sites",
    ]
    if fresh:
        cmd.append("--fresh")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )
    return proc.pid


def render_dashboard() -> None:
    st.set_page_config(
        page_title="DataHarvest Pro — Extraction Control Center",
        layout="wide",
    )

    st.title("DataHarvest Pro — Extraction & Quality Control Center")
    st.caption(
        "Configurable multi-site extraction pipeline | SQLite WAL Queue | Pydantic Quality Engine | Google Sheets Sync"
    )

    with st.sidebar:
        st.header("Runtime Settings")
        config_path = st.text_input("Configuration YAML Path", value=DEFAULT_CONFIG_PATH)
        cfg = _load_platform_config(config_path)
        db_path = st.text_input("SQLite WAL Database Path", value=cfg.db_path)
        auto_refresh = st.checkbox("Live Auto-Refresh (2s)", value=False)
        if st.button("Refresh Snapshot"):
            st.rerun()

    storage = StorageEngine(db_path)
    queue = PersistentJobQueue(db_path)

    try:
        stored_sites = storage.load_site_configs()
        if not stored_sites and cfg.sites:
            storage.save_site_configs(cfg.sites)
            stored_sites = cfg.sites
        active_sites = stored_sites or cfg.sites

        latest_run = storage.get_latest_run()
        active_run_id = str(latest_run["run_id"]) if latest_run else None
        run_status = str(latest_run["status"]) if latest_run else "IDLE"

        # ------------------------------------------------------------------
        # Top Control Bar: Start / Pause / Resume / Stop
        # ------------------------------------------------------------------
        st.subheader("Run Lifecycle Controls")
        ctrl_cols = st.columns([1.2, 1.2, 1.2, 1.2, 2.5])

        with ctrl_cols[0]:
            if st.button("Start New Run", type="primary", use_container_width=True):
                new_run_id = f"run_{uuid.uuid4().hex[:10]}"
                pid = _spawn_worker_process(config_path, db_path, new_run_id, fresh=True)
                st.session_state["worker_pid"] = pid
                st.toast(f"Started extraction run {new_run_id} (PID {pid})")
                time.sleep(0.3)
                st.rerun()

        with ctrl_cols[1]:
            pause_disabled = active_run_id is None or run_status != "RUNNING"
            if st.button("Pause", disabled=pause_disabled, use_container_width=True):
                assert active_run_id is not None
                storage.send_control_signal(active_run_id, "PAUSE")
                st.toast(f"Sent PAUSE signal to {active_run_id}")
                time.sleep(0.2)
                st.rerun()

        with ctrl_cols[2]:
            resume_disabled = active_run_id is None or run_status not in {"PAUSED", "STOPPED", "RUNNING"}
            if st.button("Resume / Recover", disabled=resume_disabled, use_container_width=True):
                assert active_run_id is not None
                storage.send_control_signal(active_run_id, "RUN")
                pid = _spawn_worker_process(config_path, db_path, active_run_id, fresh=False)
                st.session_state["worker_pid"] = pid
                st.toast(f"Resumed run {active_run_id} (PID {pid})")
                time.sleep(0.3)
                st.rerun()

        with ctrl_cols[3]:
            stop_disabled = active_run_id is None or run_status in {"COMPLETED", "STOPPED", "IDLE"}
            if st.button("Stop", disabled=stop_disabled, use_container_width=True):
                assert active_run_id is not None
                storage.send_control_signal(active_run_id, "STOP")
                st.toast(f"Sent STOP signal to {active_run_id}")
                time.sleep(0.2)
                st.rerun()

        with ctrl_cols[4]:
            st.info(f"**Active Run**: `{active_run_id or 'None'}`  |  **Status**: `{run_status}`")

        # ------------------------------------------------------------------
        # Live Extraction Progress, Pages/sec, ETA, Success & Failure Counts
        # ------------------------------------------------------------------
        q_counts = queue.get_status_counts(active_run_id) if active_run_id else {
            "PENDING": 0,
            "IN_PROGRESS": 0,
            "COMPLETED": 0,
            "SKIPPED_NOT_MODIFIED": 0,
            "RETRY_WAIT": 0,
            "FAILED_PERMANENT": 0,
            "BLOCKED_POLICY": 0,
        }
        total_enqueued = sum(q_counts.values())
        done_jobs = (
            q_counts["COMPLETED"]
            + q_counts["SKIPPED_NOT_MODIFIED"]
            + q_counts["FAILED_PERMANENT"]
            + q_counts["BLOCKED_POLICY"]
        )
        remaining_jobs = q_counts["PENDING"] + q_counts["IN_PROGRESS"] + q_counts["RETRY_WAIT"]
        progress_ratio = (done_jobs / total_enqueued) if total_enqueued > 0 else 0.0

        elapsed_s = float(latest_run["active_elapsed_s"]) if latest_run else 0.0
        pages_attempted = int(latest_run["pages_attempted"]) if latest_run else 0
        pages_succeeded = int(latest_run["pages_succeeded"]) if latest_run else 0
        pages_failed = int(latest_run["pages_failed"]) if latest_run else 0
        pages_blocked = int(latest_run["pages_policy_blocked"]) if latest_run else 0
        pages_pps = (pages_attempted / elapsed_s) if elapsed_s > 0 else 0.0
        eta_s = (remaining_jobs / pages_pps) if (pages_pps > 0 and remaining_jobs > 0) else (0.0 if remaining_jobs == 0 and total_enqueued > 0 else None)

        st.progress(
            min(1.0, progress_ratio),
            text=f"Queue Progress: {done_jobs:,} / {total_enqueued:,} URLs processed ({progress_ratio * 100:.1f}%) — Remaining: {remaining_jobs:,}",
        )

        kpi1, kpi2, kpi3, kpi4, kpi5, kpi6 = st.columns(6)
        kpi1.metric("Throughput (Pages/sec)", f"{pages_pps:,.1f}")
        kpi2.metric("Estimated Completion (ETA)", _format_eta(eta_s))
        kpi3.metric("Pages Succeeded", f"{pages_succeeded:,}")
        kpi4.metric("Pages Failed / Blocked", f"{pages_failed:,} / {pages_blocked:,}")
        kpi5.metric("Valid Stored Records", f"{storage.count_records():,}")
        kpi6.metric(
            "Duplicates Skipped",
            f"{int(latest_run['duplicates_skipped']) if latest_run else 0:,}",
        )

        # ------------------------------------------------------------------
        # Workspace Tabs
        # ------------------------------------------------------------------
        tab_quality, tab_failed, tab_sheets, tab_sites, tab_export = st.tabs(
            [
                "Data Quality & Auditing",
                "Failed-Page Inspection",
                "Google Sheets Sync",
                "Website Configuration",
                "CSV & Quality Reports",
            ]
        )

        analyzer = QualityAnalyzer(storage=storage, sites=active_sites)
        cached_audit: AuditSummary | None = st.session_state.get("last_audit_summary")
        quality_report = analyzer.generate_report(run_id=active_run_id, audit_summary=cached_audit)

        # TAB 1: DATA QUALITY & AUDITING
        with tab_quality:
            st.markdown(
                "> **Key Distinction**: *Extraction Success Rate* measures HTTP + parser mechanics. "
                "*Measured Accuracy* verifies stored fields against live source pages via random-sample auditing."
            )
            q_col1, q_col2, q_col3, q_col4 = st.columns(4)
            esr_disp = (
                f"{quality_report.extraction_success_rate * 100:.2f}%"
                if quality_report.extraction_success_rate is not None
                else "—"
            )
            cov_disp = (
                f"{quality_report.overall_coverage_rate * 100:.2f}%"
                if quality_report.overall_coverage_rate is not None
                else "—"
            )
            acc_disp = (
                f"{quality_report.accuracy_audit.measured_record_accuracy * 100:.2f}%"
                if quality_report.accuracy_audit.measured_record_accuracy is not None
                else "Run Sample Audit"
            )
            q_col1.metric("Extraction Success Rate", esr_disp)
            q_col2.metric("Measured Record Accuracy", acc_disp)
            q_col3.metric("Dataset Coverage", cov_disp)
            q_col4.metric("Field Completeness", f"{quality_report.overall_field_completeness * 100:.2f}%")

            aud_c1, aud_c2 = st.columns([1.5, 3.5])
            with aud_c1:
                sample_n = st.number_input("Audit Sample Size", min_value=10, max_value=1000, value=50, step=10)
                if st.button("Run Live Random-Sample Source Audit"):
                    with st.spinner(f"Re-fetching and auditing {sample_n} random records against live source URLs..."):
                        audit_res = asyncio.run(
                            analyzer.audit_random_sample_against_live_source(sample_size=int(sample_n))
                        )
                        st.session_state["last_audit_summary"] = audit_res
                        st.rerun()

            with aud_c2:
                if cached_audit and cached_audit.audited_records > 0:
                    st.success(
                        f"Audited **{cached_audit.audited_records}** sampled records ({cached_audit.audit_mode}): "
                        f"Record Accuracy = **{(cached_audit.measured_record_accuracy or 0) * 100:.2f}%** | "
                        f"Field Accuracy = **{(cached_audit.measured_field_accuracy or 0) * 100:.2f}%**"
                    )

            if quality_report.per_site:
                site_df = pd.DataFrame(
                    [
                        {
                            "Site ID": s.site_id,
                            "Site Name": s.site_name,
                            "Valid Records": s.unique_valid_records,
                            "Expected Records": s.expected_records,
                            "Coverage (%)": round(s.coverage_rate * 100, 2) if s.coverage_rate is not None else None,
                            "Completeness (%)": round(s.overall_completeness * 100, 2),
                            "Suspicious Records": s.suspicious_records_count,
                        }
                        for s in quality_report.per_site
                    ]
                )
                st.dataframe(site_df, use_container_width=True, hide_index=True)

        # TAB 2: FAILED-PAGE INSPECTION
        with tab_failed:
            st.markdown("Inspect URLs in `FAILED_PERMANENT`, `BLOCKED_POLICY`, or `RETRY_WAIT` state.")
            f_col1, f_col2 = st.columns([1.5, 4])
            with f_col1:
                filter_site = st.selectbox(
                    "Filter by Site",
                    options=["ALL", *[s.site_id for s in active_sites]],
                )
                if st.button("Requeue Permanent Failed Pages", disabled=active_run_id is None):
                    assert active_run_id is not None
                    requeued = queue.requeue_failed_pages(
                        run_id=active_run_id,
                        site_id=None if filter_site == "ALL" else filter_site,
                        include_policy_blocked=False,
                    )
                    st.success(f"Moved {requeued} failed pages back to PENDING queue (policy blocks preserved).")
                    time.sleep(0.2)
                    st.rerun()

            failed_rows = queue.list_failed_jobs(
                run_id=active_run_id,
                site_id=None if filter_site == "ALL" else filter_site,
                limit=300,
            )
            if failed_rows:
                st.dataframe(pd.DataFrame(failed_rows), use_container_width=True, hide_index=True)
            else:
                st.info("No failed, retrying, or policy-blocked pages recorded for the current selection.")

        # TAB 3: GOOGLE SHEETS SYNCHRONIZATION
        with tab_sheets:
            creds_ready = has_configured_google_credentials(cfg.sheets.credentials_env_var)
            s_col1, s_col2 = st.columns(2)
            s_col1.metric(
                "Google Credentials Status",
                "Configured (Live API v4)" if creds_ready else "Dry-Run / Local Emulator (Env Not Set)",
            )
            s_col2.metric("Target Spreadsheet ID", cfg.sheets.spreadsheet_id or "local-preview-spreadsheet")

            sync_summary = storage.get_sync_summary()
            if sync_summary:
                st.dataframe(pd.DataFrame(sync_summary), use_container_width=True, hide_index=True)

            if st.button("Synchronize Pending Records to Google Sheets"):
                with st.spinner("Executing batched idempotent Google Sheets synchronization..."):
                    transport = None if creds_ready else LocalInMemorySheetsTransport()
                    syncer = GoogleSheetsSynchronizer(
                        storage=storage,
                        sheets_config=cfg.sheets,
                        sites=active_sites,
                        transport=transport,
                        log_dir=cfg.log_dir,
                    )
                    sync_rep = syncer.sync_all(
                        run_id=active_run_id,
                        quality_summary_rows=quality_report.to_sheets_summary_rows(),
                    )
                    st.success(
                        f"Synced spreadsheet `{sync_rep.spreadsheet_id}` in {sync_rep.duration_ms:.1f} ms: "
                        f"Appended {sync_rep.total_appended:,}, Updated {sync_rep.total_updated:,}, "
                        f"Retries {sync_rep.total_retries}."
                    )
                    time.sleep(0.3)
                    st.rerun()

            batch_history = storage.list_sync_batches(limit=25)
            if batch_history:
                st.markdown("**Recent Sync Batch Audit Log**")
                st.dataframe(pd.DataFrame(batch_history), use_container_width=True, hide_index=True)

        # TAB 4: WEBSITE CONFIGURATION
        with tab_sites:
            st.markdown(
                "Edit declarative site configurations (adapters, selectors, rate limits, concurrency). "
                "Changes persist directly to SQLite and YAML without code modifications."
            )
            sites_payload = [s.model_dump(mode="json") for s in active_sites]
            edited_yaml = st.text_area(
                "Declarative Sites YAML",
                value=yaml.safe_dump(sites_payload, sort_keys=False),
                height=380,
            )
            if st.button("Validate & Save Website Configuration"):
                try:
                    parsed_list: list[dict[str, Any]] = yaml.safe_load(edited_yaml) or []
                    validated_sites = [SiteConfig.model_validate(item) for item in parsed_list]
                    storage.save_site_configs(validated_sites)
                    cfg.sites = validated_sites
                    cfg.to_yaml(config_path)
                    st.success(f"Validated and saved {len(validated_sites)} website configurations.")
                except Exception as exc:
                    st.error(f"Configuration validation error: {exc}")

        # TAB 5: CSV EXPORT & DOWNLOADABLE QUALITY REPORTS
        with tab_export:
            ex_col1, ex_col2, ex_col3 = st.columns(3)

            with ex_col1:
                st.markdown("**Export Extracted Records (CSV)**")
                export_site = st.selectbox(
                    "CSV Scope",
                    options=["ALL", *[s.site_id for s in active_sites]],
                )
                if st.button("Prepare CSV Download"):
                    tmp_csv = Path(tempfile.gettempdir()) / f"dataharvest_export_{export_site}.csv"
                    row_cnt = storage.export_csv(
                        tmp_csv,
                        site_id=None if export_site == "ALL" else export_site,
                    )
                    st.session_state["prepared_csv_path"] = str(tmp_csv)
                    st.session_state["prepared_csv_rows"] = row_cnt

                csv_path_str = st.session_state.get("prepared_csv_path")
                if csv_path_str and Path(csv_path_str).exists():
                    st.download_button(
                        label=f"Download CSV ({st.session_state.get('prepared_csv_rows', 0):,} rows)",
                        data=Path(csv_path_str).read_bytes(),
                        file_name=f"dataharvest_records_{export_site.lower()}.csv",
                        mime="text/csv",
                    )

            with ex_col2:
                st.markdown("**Quality Report (Markdown)**")
                st.download_button(
                    label="Download Quality Report (.md)",
                    data=quality_report.to_markdown().encode("utf-8"),
                    file_name="dataharvest_quality_report.md",
                    mime="text/markdown",
                )

            with ex_col3:
                st.markdown("**Quality Report (JSON)**")
                st.download_button(
                    label="Download Quality Report (.json)",
                    data=quality_report.model_dump_json(indent=2).encode("utf-8"),
                    file_name="dataharvest_quality_report.json",
                    mime="application/json",
                )

    finally:
        queue.close()
        storage.close()

    if auto_refresh:
        time.sleep(2.0)
        st.rerun()


if __name__ == "__main__":
    render_dashboard()
