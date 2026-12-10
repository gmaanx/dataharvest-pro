"""Screens 7, 8, and 9: Live Extraction Progress, Results Review, and Completion."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from dataharvest.desktop import theme
from dataharvest.desktop.components import (
    AnimatedCounterLabel,
    AnimatedProgressBar,
    CenteredStage,
    ExpandableSection,
    FriendlyAlertCard,
    GhostLinkButton,
    IconWell,
    PrimaryButton,
    RoomyCard,
    ScreenHeader,
    SecondaryButton,
    StatusPill,
)
from dataharvest.desktop.viewmodel import AppViewModel, LiveProgressSnapshot
from dataharvest.desktop.workers import AsyncServiceWorker
from dataharvest.quality import AuditSummary, QualityAnalyzer


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "Estimating..."
    secs = int(round(seconds))
    if secs < 1:
        return "< 1s"
    mins, rem = divmod(secs, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m {rem}s"
    if mins > 0:
        return f"{mins}m {rem}s"
    return f"{rem}s"


# ======================================================================
# SCREEN 7 — EXTRACTION IN PROGRESS
# ======================================================================
class ExtractionProgressScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_retry_resume: Callable[[], None],
        on_show_diagnostics: Callable[[str], None],
        on_retry_failed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_retry_resume = on_retry_resume
        self._on_retry_failed = on_retry_failed
        self._export_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "We're collecting your data.",
            "You can minimize this window or pause whenever you need. Checkpoints are saved automatically.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        # Primary Roomy Hero Progress Card
        self.hero_card = RoomyCard(radius=16, padding=(26, 24, 26, 24))
        top_row = QHBoxLayout()
        top_row.addWidget(IconWell("globe", color=theme.ACCENT_PROGRESS))
        t_box = QVBoxLayout()
        t_box.setSpacing(2)
        self.proj_title_lbl = QLabel("Website Data Collection")
        self.proj_title_lbl.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.validated_sub_lbl = QLabel("0 validated records collected")
        self.validated_sub_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        t_box.addWidget(self.proj_title_lbl)
        t_box.addWidget(self.validated_sub_lbl)
        top_row.addLayout(t_box, 1)

        self.run_pill = StatusPill("Collecting", "amber")
        top_row.addWidget(self.run_pill)
        self.hero_card.body_layout.addLayout(top_row)

        count_row = QHBoxLayout()
        self.counter_lbl = AnimatedCounterLabel(0, size_px=42, reduced_motion=self.vm.reduced_motion)
        self.total_context_lbl = QLabel("pages processed")
        self.total_context_lbl.setFont(theme.make_font(15, QFont.Weight.Normal))
        self.total_context_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        count_row.addWidget(self.counter_lbl)
        count_row.addSpacing(8)
        count_row.addWidget(self.total_context_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        self.hero_card.body_layout.addLayout(count_row)

        self.progress_bar = AnimatedProgressBar(reduced_motion=self.vm.reduced_motion)
        self.hero_card.body_layout.addWidget(self.progress_bar)

        bottom_cap = QHBoxLayout()
        self.human_status_lbl = QLabel("Preparing your websites...")
        self.human_status_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        self.speed_eta_lbl = QLabel("—")
        self.speed_eta_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        bottom_cap.addWidget(self.human_status_lbl, 1)
        bottom_cap.addWidget(self.speed_eta_lbl, 0)
        self.hero_card.body_layout.addLayout(bottom_cap)
        self.column_layout.addWidget(self.hero_card)

        # Controls row placed directly beneath hero card so operational controls never scroll off laptop screens
        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(0, 2, 0, 2)
        ctrl_row.setSpacing(8)
        self.pause_resume_btn = PrimaryButton("Pause", icon_name="pause")
        self.pause_resume_btn.clicked.connect(self._toggle_pause_resume)
        self.stop_btn = SecondaryButton("Cancel", icon_name="stop")
        self.cancel_btn = self.stop_btn
        self.stop_btn.clicked.connect(self._stop_clicked)
        self.retry_failed_btn = SecondaryButton("Retry failed tasks", icon_name="refresh")
        self.retry_failed_btn.setEnabled(False)
        self.retry_failed_btn.clicked.connect(self._retry_failed_clicked)
        self.export_btn = SecondaryButton("Export", icon_name="folder")
        self.export_btn.clicked.connect(self._export_live_clicked)
        self.results_btn = SecondaryButton("Review results", icon_name="check")
        self.results_btn.setVisible(False)
        self.results_btn.clicked.connect(lambda: self.vm.navigate("results"))

        ctrl_row.addWidget(self.pause_resume_btn)
        ctrl_row.addWidget(self.stop_btn)
        ctrl_row.addWidget(self.retry_failed_btn)
        ctrl_row.addWidget(self.export_btn)
        ctrl_row.addWidget(self.results_btn)
        ctrl_row.addStretch(1)
        self.column_layout.addLayout(ctrl_row)

        sub_link_row = QHBoxLayout()
        sub_link_row.setContentsMargins(0, 0, 0, 0)
        self.explore_btn = GhostLinkButton("View collected rows in Data Explorer", icon_name="sheet")
        self.explore_btn.clicked.connect(lambda: self.vm.navigate("explorer"))
        sub_link_row.addWidget(self.explore_btn)
        sub_link_row.addStretch(1)
        self.column_layout.addLayout(sub_link_row)

        # Individual website progress cards container
        self.sites_box = QWidget()
        self.sites_layout = QVBoxLayout(self.sites_box)
        self.sites_layout.setContentsMargins(0, 0, 0, 0)
        self.sites_layout.setSpacing(8)
        self.column_layout.addWidget(self.sites_box)

        # Google Sheets sync status compact card
        self.sync_card = RoomyCard(radius=14, padding=(20, 14, 20, 14))
        sync_row = QHBoxLayout()
        self.sync_title_lbl = QLabel("Output synchronization")
        self.sync_title_lbl.setFont(theme.make_font(13, QFont.Weight.DemiBold))
        self.sync_detail_lbl = QLabel("Ready once collection completes")
        self.sync_detail_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        sync_row.addWidget(self.sync_title_lbl)
        sync_row.addStretch(1)
        sync_row.addWidget(self.sync_detail_lbl)
        self.sync_card.body_layout.addLayout(sync_row)
        self.column_layout.addWidget(self.sync_card)

        # Expandable technical/detailed metrics (collapsed by default)
        self.details_section = ExpandableSection("View detailed metrics")
        self.details_lbl = QLabel("")
        self.details_lbl.setWordWrap(True)
        self.details_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        self.details_section.content_layout.addWidget(self.details_lbl)
        self.column_layout.addWidget(self.details_section)
        self.column_layout.addStretch(1)

        self._is_paused = False
        self.vm.progress_updated.connect(self.apply_snapshot)

    def refresh(self) -> None:
        self.counter_lbl.reduced_motion = self.vm.reduced_motion
        self.progress_bar.reduced_motion = self.vm.reduced_motion
        self.proj_title_lbl.setText(self.vm.project_name + (" (Synthetic Demo)" if self.vm.demo_mode else ""))

    def apply_snapshot(self, snap: LiveProgressSnapshot) -> None:
        self.proj_title_lbl.setText(self.vm.project_name + (" (Synthetic Demo)" if self.vm.demo_mode else ""))
        failed_total = snap.rejected_records + snap.failed_pages
        self.validated_sub_lbl.setText(
            f"{snap.validated_records:,} successful records · "
            f"{failed_total:,} failed · "
            f"{snap.recoverable_errors:,} recoverable"
        )
        self.counter_lbl.set_value(snap.pages_processed, animate=True)

        if snap.estimated_total_pages and snap.estimated_total_pages > 0:
            pct_val = min(1.0, snap.pages_processed / snap.estimated_total_pages)
            self.total_context_lbl.setText(
                f"of {snap.estimated_total_pages:,} pages ({int(round(pct_val * 100))}%)"
            )
            self.progress_bar.set_progress(pct_val, animate=True)
        else:
            self.total_context_lbl.setText("pages processed")
            if snap.status == "RUNNING":
                self.progress_bar.set_indeterminate(True)
            else:
                self.progress_bar.set_progress(1.0 if snap.status == "COMPLETED" else 0.0, animate=False)

        self.human_status_lbl.setText(snap.human_message)
        eta_part = f" · ~{_fmt_duration(snap.eta_seconds)} remaining" if snap.eta_seconds is not None else ""
        self.speed_eta_lbl.setText(f"{snap.pages_per_sec:,.1f} pages/sec{eta_part}")

        if snap.status == "PAUSED":
            self._is_paused = True
            self.run_pill.set_status("Paused", "neutral")
            self.pause_resume_btn.setText("Resume")
            self.results_btn.setVisible(True)
        elif snap.status in {"STOPPED", "COMPLETED"}:
            self._is_paused = False
            self.run_pill.set_status("Finished" if snap.status == "COMPLETED" else "Stopped", "success")
            self.pause_resume_btn.setEnabled(False)
            self.stop_btn.setEnabled(False)
            self.results_btn.setVisible(True)
        else:
            self._is_paused = False
            self.run_pill.set_status("Demo active" if self.vm.demo_mode else "Collecting", "amber")
            self.pause_resume_btn.setText("Pause")
            self.pause_resume_btn.setEnabled(True)
            self.stop_btn.setEnabled(True)
            self.results_btn.setVisible(False)

        self.retry_failed_btn.setEnabled(snap.failed_pages > 0 or snap.recoverable_errors > 0)
        self.export_btn.setEnabled(snap.validated_records > 0)

        if self.vm.destination_type == "google_sheets":
            self.sync_detail_lbl.setText(
                f"{snap.sheets_synced_records:,} synced · {snap.sheets_pending_records:,} queued for Google Sheets"
            )
        else:
            self.sync_detail_lbl.setText(
                f"Destination: {self.vm.destination_type.upper()} · Ready on completion"
            )

        self.details_lbl.setText(
            f"Successful records: {snap.validated_records:,}   |   "
            f"Duplicates skipped: {snap.duplicates_removed:,}   |   "
            f"Failed validation: {snap.rejected_records:,}   |   "
            f"Failed pages: {snap.failed_pages:,}   |   "
            f"Recoverable errors: {snap.recoverable_errors:,}   |   "
            f"Policy-restricted: {snap.policy_blocked_pages:,}"
        )

        if snap.structure_warnings:
            fe = self.vm.raise_friendly_error(snap.structure_warnings[-1])
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        self._render_per_site_bars(snap.per_site_progress)

    def _render_per_site_bars(self, per_site: list[dict]) -> None:
        while self.sites_layout.count():
            item = self.sites_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for s in per_site[:6]:
            card = RoomyCard(radius=12, padding=(18, 12, 18, 12))
            row = QHBoxLayout()
            n_lbl = QLabel(str(s["name"]))
            n_lbl.setFont(theme.make_font(13, QFont.Weight.Medium))
            fail_suffix = f" · {s['failed']:,} failed" if s.get("failed") else ""
            r_lbl = QLabel(f"{s['records']:,} records · {s['done']:,}/{max(s['done'], s['total']):,} pages{fail_suffix}")
            r_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            row.addWidget(n_lbl, 1)
            row.addWidget(r_lbl, 0)
            card.body_layout.addLayout(row)

            mini_bar = AnimatedProgressBar(fill_color="#F4F4F5", height=5, reduced_motion=True)
            frac = (s["done"] / s["total"]) if s["total"] > 0 else 0.0
            mini_bar.set_progress(frac, animate=False)
            card.body_layout.addWidget(mini_bar)
            self.sites_layout.addWidget(card)

    def _toggle_pause_resume(self) -> None:
        if self._is_paused:
            self._on_retry_resume()
        else:
            self.vm.pause_active_run()

    def _stop_clicked(self) -> None:
        self.vm.stop_active_run()
        self.vm.navigate("results")

    def _retry_failed_clicked(self) -> None:
        if self._on_retry_failed is not None:
            self._on_retry_failed()

    def _export_live_clicked(self) -> None:
        fmt = "csv" if self.vm.destination_type == "csv" else "xlsx"
        self.export_btn.setEnabled(False)
        worker = AsyncServiceWorker(sync_fn=lambda: self.vm.export_live_snapshot(fmt=fmt))

        def _done(res: tuple[Path, int]) -> None:
            out_path, count = res
            self.export_btn.setEnabled(True)
            self.human_status_lbl.setText(f"Exported {count:,} validated records to {out_path.name}")

        def _err(exc: Exception) -> None:
            self.export_btn.setEnabled(True)
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.succeeded.connect(_done)
        worker.failed.connect(_err)
        self._export_worker = worker
        worker.start()


# ======================================================================
# SCREEN 8 — RESULTS REVIEW
# ======================================================================
class ResultsReviewScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_retry_failed: Callable[[], None],
        on_deliver_and_complete: Callable[[], None],
        on_open_report_dialog: Callable[[], None],
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_retry_failed = on_retry_failed
        self._on_deliver = on_deliver_and_complete
        self._on_open_report = on_open_report_dialog
        self._audit_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "Your data is ready.",
            "Review what was collected, validated, and excluded before organizing your final output.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        self.metrics_card = RoomyCard()
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(22)
        self.grid.setVerticalSpacing(12)
        self.metrics_card.body_layout.addLayout(self.grid)

        self.distinction_note = QLabel(
            "Note: Schema validation confirms structural/type compliance only — not independent factual accuracy. "
            "Missing/unavailable source fields remain empty (never fabricated), separate from malformed records and processing errors."
        )
        self.distinction_note.setWordWrap(True)
        self.distinction_note.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        self.metrics_card.body_layout.addWidget(self.distinction_note)
        self.column_layout.addWidget(self.metrics_card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.deliver_btn = PrimaryButton("Deliver and verify package", icon_name="check")
        self.deliver_btn.clicked.connect(self._on_deliver)

        self.destination_btn = SecondaryButton("Output destination", icon_name="sliders")
        self.destination_btn.clicked.connect(lambda: self.vm.navigate("destination"))

        self.retry_failed_btn = SecondaryButton("Retry failed pages", icon_name="refresh")
        self.retry_failed_btn.clicked.connect(self._on_retry_failed)

        self.audit_btn = SecondaryButton("Verify random sample", icon_name="search")
        self.audit_btn.clicked.connect(self._run_sample_audit)

        btn_row.addWidget(self.deliver_btn)
        btn_row.addWidget(self.destination_btn)
        btn_row.addWidget(self.retry_failed_btn)
        btn_row.addWidget(self.audit_btn)
        btn_row.addStretch(1)
        self.column_layout.addLayout(btn_row)

        sec_row = QHBoxLayout()
        sec_row.setSpacing(12)
        self.explore_btn = GhostLinkButton("Inspect data and failed pages", icon_name="sheet")
        self.explore_btn.clicked.connect(lambda: self.vm.navigate("explorer"))

        self.report_btn = GhostLinkButton("View full quality report", icon_name="external")
        self.report_btn.clicked.connect(self._on_open_report)

        sec_row.addWidget(self.explore_btn)
        sec_row.addWidget(self.report_btn)
        sec_row.addStretch(1)
        self.column_layout.addLayout(sec_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        self.alert_card.clear_alert()
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        rep = self.vm.generate_current_quality_report()
        sync_rows = self.vm.storage.get_sync_summary()
        synced_cnt = sum(int(r.get("synced_count") or 0) for r in sync_rows)

        cov_str = f"{rep.overall_coverage_rate * 100:.1f}%" if rep.overall_coverage_rate is not None else "Indeterminate (open pagination)"
        if rep.accuracy_audit.measured_record_accuracy is not None:
            acc_str = (
                f"{rep.accuracy_audit.measured_record_accuracy * 100:.1f}% "
                f"({rep.accuracy_audit.audited_records:,} audited records)"
            )
        else:
            acc_str = "Not yet audited — click Verify random sample"

        fa = rep.field_availability
        missing_cells = fa.missing_fields + fa.unavailable_fields
        malformed_summary = f"{rep.rejected_records_count:,} rejected rows · {fa.invalid_fields:,} invalid cells cleared"
        proc_errors_summary = f"{rep.pages_failed:,} failed pages · {rep.processing_errors_count:,} import/parse errors"

        stats = [
            ("Validated unique records", f"{rep.total_valid_records:,} ({rep.schema_compliance_rate * 100:.1f}% schema compliant)"),
            ("Field completeness (avg)", f"{rep.overall_field_completeness * 100:.1f}% · {missing_cells:,} missing/unavailable cells"),
            ("Malformed / invalid data", malformed_summary),
            ("Processing / page errors", proc_errors_summary),
            ("Duplicate records removed", f"{rep.duplicates_skipped:,}"),
            ("Extraction coverage / destination", f"{cov_str} · {self.vm.destination_type.upper()}"),
            ("Synchronized to Google Sheets", f"{synced_cnt:,} records"),
            ("Audited accuracy", acc_str),
        ]

        for idx, (label, val) in enumerate(stats):
            r, c = divmod(idx, 2)
            cell = QWidget()
            cl = QVBoxLayout(cell)
            cl.setContentsMargins(0, 2, 0, 2)
            cl.setSpacing(2)
            k = QLabel(label)
            k.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
            v = QLabel(val)
            v.setFont(theme.make_font(14.5, QFont.Weight.DemiBold, tabular=True))
            v.setWordWrap(True)
            cl.addWidget(k)
            cl.addWidget(v)
            self.grid.addWidget(cell, r, c)

        self.retry_failed_btn.setEnabled(rep.pages_failed > 0)
        self.audit_btn.setVisible(not self.vm.is_import_workflow)
        if rep.pages_failed > 0 or rep.processing_errors_count > 0:
            self.alert_card.show_friendly_error(
                what_happened=(
                    f"Detected {rep.pages_failed:,} failed page(s) and {rep.processing_errors_count:,} processing/parse error(s)."
                ),
                data_safety=f"All {rep.total_valid_records:,} validated records are safe and reconciled for export.",
                what_to_do_next="Review details in View full quality report, retry failed pages if applicable, or click Deliver and verify package.",
                variant="amber",
            )

    def _run_sample_audit(self) -> None:
        self.audit_btn.setEnabled(False)
        sites = [w.site_config for w in self.vm.websites] or self.vm.storage.load_site_configs()
        analyzer = QualityAnalyzer(self.vm.storage, sites)
        worker = AsyncServiceWorker(
            coro_factory=lambda: analyzer.audit_random_sample_against_live_source(sample_size=30)
        )

        def _done(summary: AuditSummary) -> None:
            self.audit_btn.setEnabled(True)
            self.vm.last_audit_summary = summary
            self.refresh()

        def _err(exc: Exception) -> None:
            self.audit_btn.setEnabled(True)
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.succeeded.connect(_done)
        worker.failed.connect(_err)
        self._audit_worker = worker
        worker.start()


# ======================================================================
# SCREEN 9 — COMPLETION
# ======================================================================
class CompletionScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_open_report_dialog: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_open_report = on_open_report_dialog
        self.delivery_summary_text = ""

        self.header = ScreenHeader(
            "Everything is organized.",
            "Your validated data has been delivered and your project configuration is saved for future updates.",
        )
        self.column_layout.addWidget(self.header)

        self.done_card = RoomyCard(radius=16, padding=(26, 24, 26, 24))
        top = QHBoxLayout()
        self.badge_icon = IconWell("check", color=theme.STATUS_SUCCESS)
        top.addWidget(self.badge_icon)
        t_col = QVBoxLayout()
        self.dest_title_lbl = QLabel("Delivered")
        self.dest_title_lbl.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.dest_title_lbl.setWordWrap(True)
        self.elapsed_lbl = QLabel("")
        self.elapsed_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        t_col.addWidget(self.dest_title_lbl)
        t_col.addWidget(self.elapsed_lbl)
        top.addLayout(t_col, 1)
        self.done_pill = StatusPill("Complete", "success")
        top.addWidget(self.done_pill)
        self.done_card.body_layout.addLayout(top)

        hero = QHBoxLayout()
        self.delivered_num_lbl = QLabel("0")
        self.delivered_num_lbl.setFont(theme.make_font(40, QFont.Weight.Bold, tabular=True))
        self.delivered_unit_lbl = QLabel("validated records delivered")
        self.delivered_unit_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 15px;")
        hero.addWidget(self.delivered_num_lbl)
        hero.addSpacing(8)
        hero.addWidget(self.delivered_unit_lbl, 1)
        self.done_card.body_layout.addLayout(hero)

        self.narrative_lbl = QLabel("")
        self.narrative_lbl.setWordWrap(True)
        self.narrative_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        self.done_card.body_layout.addWidget(self.narrative_lbl)
        self.column_layout.addWidget(self.done_card)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.primary_open_btn = PrimaryButton("Open exported file", icon_name="external")
        self.primary_open_btn.clicked.connect(self._open_primary_output)

        self.open_pkg_folder_btn = SecondaryButton("Open delivery folder", icon_name="folder")
        self.open_pkg_folder_btn.clicked.connect(self._open_delivery_folder)

        self.export_fallback_btn = SecondaryButton("Save Excel (.xlsx) copy", icon_name="folder")
        self.export_fallback_btn.clicked.connect(self._save_xlsx_copy)

        self.report_btn = SecondaryButton("View quality report", icon_name="sheet")
        self.report_btn.clicked.connect(self._on_open_report)

        actions.addWidget(self.primary_open_btn)
        actions.addWidget(self.open_pkg_folder_btn)
        actions.addWidget(self.export_fallback_btn)
        actions.addWidget(self.report_btn)
        actions.addStretch(1)
        self.column_layout.addLayout(actions)

        nav_links = QHBoxLayout()
        nav_links.setSpacing(14)
        self.another_btn = GhostLinkButton("Start another extraction", icon_name="plus")
        self.another_btn.clicked.connect(self._start_another)

        self.home_btn = GhostLinkButton("Return home")
        self.home_btn.clicked.connect(lambda: self.vm.navigate("welcome"))

        nav_links.addWidget(self.another_btn)
        nav_links.addWidget(self.home_btn)
        nav_links.addStretch(1)
        self.column_layout.addLayout(nav_links)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        rep = self.vm.generate_current_quality_report()
        unresolved = rep.pages_failed
        total_delivered = rep.total_valid_records

        if self.vm.last_delivery_has_pending_sheets:
            self.header.headline_label.setText("Saved locally — Google Sheets sync pending.")
            self.done_pill.set_status("Google Sheets pending", "amber")
        elif unresolved > 0 or total_delivered == 0:
            self.header.headline_label.setText("Delivered with items to review.")
            self.done_pill.set_status(f"{unresolved} unresolved page(s)", "amber")
        else:
            self.header.headline_label.setText("Everything is organized.")
            self.done_pill.set_status("Simulated Demo Complete" if self.vm.demo_mode else "Complete", "success")

        self.dest_title_lbl.setText(self.delivery_summary_text or f"Output: {self.vm.destination_type.upper()}")
        self.elapsed_lbl.setText(f"Total elapsed time: {_fmt_duration(self.vm.last_elapsed_s)}")
        self.delivered_num_lbl.setText(f"{total_delivered:,}")

        narrative = rep.to_customer_narrative()
        pkg = self.vm.last_delivery_package
        pkg_line = ""
        if pkg is not None:
            ver_badge = "VERIFIED" if pkg.verified else "VERIFICATION WARNING"
            pkg_line = (
                f"• Delivery package ({ver_badge}): {pkg.xlsx_verified_rows:,} XLSX rows & "
                f"{pkg.csv_verified_rows:,} CSV rows × {len(pkg.expected_columns)} columns + SHA-256 manifest in {pkg.package_dir.name}\n"
            )
            self.open_pkg_folder_btn.setVisible(True)
        else:
            self.open_pkg_folder_btn.setVisible(False)
        self.narrative_lbl.setText(
            f"{pkg_line}"
            f"• {narrative['what_was_collected']}\n"
            f"• {narrative['what_was_validated']}\n"
            f"• {narrative['what_was_excluded']}\n"
            f"• {narrative['what_was_audited']}\n"
            f"• Remaining notes: {narrative['what_remains_uncertain']}"
        )

        if self.vm.destination_type == "google_sheets" and not self.vm.last_delivery_has_pending_sheets:
            self.primary_open_btn.setText("Open Google Sheets")
        elif self.vm.exported_file_path:
            self.primary_open_btn.setText("Open exported file")
        else:
            self.primary_open_btn.setText("Browse in Data Explorer")

    def _open_primary_output(self) -> None:
        if (
            self.vm.destination_type == "google_sheets"
            and not self.vm.last_delivery_has_pending_sheets
        ):
            if not self.vm.demo_mode and self.vm.spreadsheet_id and not self.vm.spreadsheet_id.startswith("local-"):
                QDesktopServices.openUrl(QUrl(f"https://docs.google.com/spreadsheets/d/{self.vm.spreadsheet_id}/edit"))
            else:
                self.vm.navigate("explorer")
        elif self.vm.exported_file_path and self.vm.exported_file_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.vm.exported_file_path)))
        else:
            self.vm.navigate("explorer")

    def _open_delivery_folder(self) -> None:
        pkg = self.vm.last_delivery_package
        if pkg is not None and pkg.package_dir.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(pkg.package_dir)))
        elif self.vm.exports_dir.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.vm.exports_dir)))

    def _save_xlsx_copy(self) -> None:
        default_file = str(self.vm.exports_dir / f"{self.vm.project_id}_organized.xlsx")
        target, _ = QFileDialog.getSaveFileName(self, "Save Excel Workbook (.xlsx)", default_file, "Excel Workbook (*.xlsx)")
        if target:
            self.vm.storage.export_xlsx(target, column_mapping=self.vm.column_mapping or None)
            if Path(target).exists() and os.name == "nt":
                QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _start_another(self) -> None:
        self.vm.start_new_project_draft()
        self.vm.navigate("add_websites")
