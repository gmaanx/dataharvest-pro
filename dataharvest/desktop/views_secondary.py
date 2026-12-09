"""Secondary views and dialogs: Database-Paginated Data Explorer, Project History, Settings, and Safe Diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QClipboard, QDesktopServices, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dataharvest.desktop import theme
from dataharvest.desktop.components import (
    CenteredStage,
    GhostLinkButton,
    IconWell,
    PrimaryButton,
    RoomyCard,
    ScreenHeader,
    SecondaryButton,
    StatusPill,
)
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.logging_utils import redact_sensitive


# ======================================================================
# DATA EXPLORER (Database-Backed Pagination — Never Loads Full Dataset into RAM)
# ======================================================================
class DataExplorerView(CenteredStage):
    PAGE_SIZE = 50

    def __init__(
        self,
        vm: AppViewModel,
        on_retry_failed: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.EXPLORER_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_retry_failed = on_retry_failed
        self._page_index = 0
        self._hidden_columns: set[str] = set()

        self.header = ScreenHeader(
            "Data Explorer",
            "Browse, search, and export validated records or inspect failed pages using instant database-backed pages.",
        )
        self.column_layout.addWidget(self.header)

        # Filter & Search Toolbar Card
        filter_card = RoomyCard(radius=14, padding=(18, 14, 18, 14))
        f_row = QHBoxLayout()
        f_row.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search by ID, text, or URL...")
        self.search_input.textChanged.connect(self._reset_and_refresh)

        self.site_filter = QComboBox()
        self.site_filter.currentIndexChanged.connect(self._reset_and_refresh)

        self.mode_filter = QComboBox()
        self.mode_filter.addItem("Validated records", "records")
        self.mode_filter.addItem("Records with warning notes", "suspicious")
        self.mode_filter.addItem("Failed & restricted pages", "failed_pages")
        self.mode_filter.addItem("Excluded invalid rows", "rejected")
        self.mode_filter.currentIndexChanged.connect(self._reset_and_refresh)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Newest first", ("last_extracted_at", True))
        self.sort_combo.addItem("External ID (A–Z)", ("external_id", False))
        self.sort_combo.addItem("Website source", ("site_id", False))
        self.sort_combo.addItem("Sync status", ("sync_status", False))
        self.sort_combo.currentIndexChanged.connect(self._reset_and_refresh)

        f_row.addWidget(self.search_input, 2)
        f_row.addWidget(self.site_filter, 1)
        f_row.addWidget(self.mode_filter, 1)
        f_row.addWidget(self.sort_combo, 1)
        filter_card.body_layout.addLayout(f_row)

        # Column visibility toggles row
        self.col_toggles_row = QHBoxLayout()
        self.col_toggles_row.setSpacing(10)
        filter_card.body_layout.addLayout(self.col_toggles_row)
        self.column_layout.addWidget(filter_card)

        self.table = QTableWidget(0, 0)
        self.table.setMinimumHeight(340)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self._open_url_cell)
        self.column_layout.addWidget(self.table)

        # Pagination & Export Footer
        foot_row = QHBoxLayout()
        foot_row.setSpacing(10)
        self.prev_btn = SecondaryButton("Previous")
        self.prev_btn.clicked.connect(self._prev_page)
        self.page_lbl = QLabel("Page 1")
        self.page_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        self.next_btn = SecondaryButton("Next")
        self.next_btn.clicked.connect(self._next_page)

        self.retry_btn = SecondaryButton("Retry failed pages", icon_name="refresh")
        self.retry_btn.clicked.connect(self._on_retry_failed)

        self.export_csv_btn = SecondaryButton("Export CSV", icon_name="folder")
        self.export_csv_btn.clicked.connect(self._export_csv)

        self.export_xlsx_btn = PrimaryButton("Export Excel (.xlsx)", icon_name="sheet")
        self.export_xlsx_btn.clicked.connect(self._export_xlsx)

        foot_row.addWidget(self.prev_btn)
        foot_row.addWidget(self.page_lbl)
        foot_row.addWidget(self.next_btn)
        foot_row.addStretch(1)
        foot_row.addWidget(self.retry_btn)
        foot_row.addWidget(self.export_csv_btn)
        foot_row.addWidget(self.export_xlsx_btn)
        self.column_layout.addLayout(foot_row)

    def refresh(self) -> None:
        self.site_filter.blockSignals(True)
        cur_site = self.site_filter.currentData()
        self.site_filter.clear()
        self.site_filter.addItem("All websites", None)
        sites = [w.site_config for w in self.vm.websites] or self.vm.storage.load_site_configs()
        for sc in sites:
            self.site_filter.addItem(sc.name, sc.site_id)
        idx = self.site_filter.findData(cur_site)
        self.site_filter.setCurrentIndex(max(0, idx))
        self.site_filter.blockSignals(False)
        self._load_page()

    def _reset_and_refresh(self) -> None:
        self._page_index = 0
        self._load_page()

    def _load_page(self) -> None:
        mode = self.mode_filter.currentData()
        site_id = self.site_filter.currentData()
        search_q = self.search_input.text().strip() or None
        offset = self._page_index * self.PAGE_SIZE

        if mode == "failed_pages":
            failed = self.vm.queue.list_failed_jobs(run_id=self.vm.active_run_id, site_id=site_id, limit=250)
            self._render_failed_table(failed)
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            self.page_lbl.setText(f"{len(failed):,} failed / restricted page(s)")
            self.retry_btn.setVisible(True)
            return

        self.retry_btn.setVisible(False)

        if mode == "rejected":
            total = self.vm.storage.count_rejected_records(run_id=self.vm.active_run_id, site_id=site_id)
            rows = self.vm.storage.list_rejected_records(
                run_id=self.vm.active_run_id,
                site_id=site_id,
                limit=self.PAGE_SIZE,
                offset=offset,
            )
            self._render_rejected_table(rows)
        else:
            only_susp = mode == "suspicious"
            sort_col, sort_desc = self.sort_combo.currentData() or ("last_extracted_at", True)
            total = self.vm.storage.count_filtered_records(
                site_id=site_id,
                search_query=search_q,
                only_suspicious=only_susp,
            )
            rows = self.vm.storage.query_records_page(
                offset=offset,
                limit=self.PAGE_SIZE,
                site_id=site_id,
                search_query=search_q,
                only_suspicious=only_susp,
                sort_by=sort_col,
                sort_desc=sort_desc,
            )
            self._render_records_table(rows)

        max_page = max(1, (total + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.prev_btn.setEnabled(self._page_index > 0)
        self.next_btn.setEnabled((self._page_index + 1) < max_page)
        self.page_lbl.setText(f"Page {self._page_index + 1:,} of {max_page:,} ({total:,} matching rows)")

    def _render_records_table(self, rows: list[dict]) -> None:
        sites = [w.site_config for w in self.vm.websites] or self.vm.storage.load_site_configs()
        all_dyn: list[str] = []
        for s in sites:
            for f in s.fields:
                if f.name not in all_dyn:
                    all_dyn.append(f.name)
        if not all_dyn and rows:
            all_dyn = list(rows[0]["data"].keys())

        self._rebuild_column_toggles(all_dyn)
        visible_dyn = [c for c in all_dyn if c not in self._hidden_columns]

        headers = ["Website", *visible_dyn, "Status", "Sync", "Source URL"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))

        for r_idx, rec in enumerate(rows):
            self.table.setItem(r_idx, 0, QTableWidgetItem(str(rec["site_id"])))
            for c_off, fname in enumerate(visible_dyn):
                val = rec["data"].get(fname)
                self.table.setItem(r_idx, 1 + c_off, QTableWidgetItem("—" if val is None else str(val)))
            flags = rec.get("suspicious_flags") or []
            status_txt = f"Note ({len(flags)})" if flags else "Validated"
            self.table.setItem(r_idx, 1 + len(visible_dyn), QTableWidgetItem(status_txt))
            self.table.setItem(r_idx, 2 + len(visible_dyn), QTableWidgetItem(str(rec.get("sync_status", "PENDING"))))
            self.table.setItem(r_idx, 3 + len(visible_dyn), QTableWidgetItem(str(rec["source_url"])))

        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)

    def _rebuild_column_toggles(self, dyn_cols: list[str]) -> None:
        if self.col_toggles_row.count() == len(dyn_cols) + 1:
            return
        while self.col_toggles_row.count():
            item = self.col_toggles_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for col in dyn_cols[:8]:
            cb = QCheckBox(col)
            cb.setChecked(col not in self._hidden_columns)
            cb.toggled.connect(lambda checked, c=col: self._toggle_col(c, checked))
            self.col_toggles_row.addWidget(cb)
        self.col_toggles_row.addStretch(1)

    def _toggle_col(self, col: str, visible: bool) -> None:
        if visible:
            self._hidden_columns.discard(col)
        else:
            self._hidden_columns.add(col)
        self._load_page()

    def _render_failed_table(self, failed_rows: list[dict]) -> None:
        headers = ["Website", "Status", "Attempts", "Reason", "URL"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(failed_rows))
        for i, row in enumerate(failed_rows):
            self.table.setItem(i, 0, QTableWidgetItem(str(row.get("site_id", ""))))
            self.table.setItem(i, 1, QTableWidgetItem(str(row.get("status", ""))))
            self.table.setItem(i, 2, QTableWidgetItem(str(row.get("attempt_count", 0))))
            self.table.setItem(i, 3, QTableWidgetItem(str(row.get("error_type") or "")))
            self.table.setItem(i, 4, QTableWidgetItem(str(row.get("url", ""))))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)

    def _render_rejected_table(self, rows: list[dict]) -> None:
        headers = ["Website", "Validation issues", "Extracted data", "Source URL"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(str(row.get("site_id", ""))))
            self.table.setItem(i, 1, QTableWidgetItem(", ".join(row.get("validation_errors", []))))
            self.table.setItem(i, 2, QTableWidgetItem(str(row.get("data", {}))))
            self.table.setItem(i, 3, QTableWidgetItem(str(row.get("source_url", ""))))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)

    def _prev_page(self) -> None:
        if self._page_index > 0:
            self._page_index -= 1
            self._load_page()

    def _next_page(self) -> None:
        self._page_index += 1
        self._load_page()

    def _open_url_cell(self, row: int, col: int) -> None:
        item = self.table.item(row, col)
        if item and item.text().startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(item.text()))

    def _export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export CSV",
            str(self.vm.exports_dir / "extracted_records.csv"),
            "CSV Spreadsheet (*.csv)",
        )
        if path:
            self.vm.storage.export_csv(path, site_id=self.site_filter.currentData())

    def _export_xlsx(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Excel Workbook",
            str(self.vm.exports_dir / "extracted_records.xlsx"),
            "Excel Workbook (*.xlsx)",
        )
        if path:
            self.vm.storage.export_xlsx(path, site_id=self.site_filter.currentData())


# ======================================================================
# PROJECT HISTORY
# ======================================================================
class ProjectHistoryView(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_run_incremental: Callable[[dict], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_run_incremental = on_run_incremental

        self.header = ScreenHeader(
            "Previous projects",
            "Reopen saved extraction setups, duplicate configurations for new tasks, or run incremental updates.",
        )
        self.column_layout.addWidget(self.header)

        self.list_widget = QWidget()
        self.list_layout = QVBoxLayout(self.list_widget)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.column_layout.addWidget(self.list_widget)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        projects = self.vm.storage.list_projects(limit=30)
        if not projects:
            empty = RoomyCard()
            lbl = QLabel("No saved projects yet. Start a new extraction to save reusable website configurations.")
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
            empty.body_layout.addWidget(lbl)
            self.list_layout.addWidget(empty)
            return

        for proj in projects:
            card = RoomyCard(radius=14, padding=(20, 16, 20, 16))
            top = QHBoxLayout()
            top.addWidget(IconWell("folder", size=34))
            t_col = QVBoxLayout()
            n_lbl = QLabel(str(proj["name"]))
            n_lbl.setFont(theme.make_font(14, QFont.Weight.DemiBold))
            sites_cnt = len((proj.get("config") or {}).get("sites", []))
            sub_lbl = QLabel(
                f"{sites_cnt} website(s) · Destination: {str(proj.get('destination_type', '')).upper()} · Updated {str(proj.get('updated_at', ''))[:19]}"
            )
            sub_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            t_col.addWidget(n_lbl)
            t_col.addWidget(sub_lbl)
            top.addLayout(t_col, 1)

            st = str(proj.get("status") or "SAVED")
            variant = "success" if st == "COMPLETED" else ("amber" if st in {"PAUSED", "RUNNING"} else "neutral")
            top.addWidget(StatusPill(st.capitalize(), variant))
            card.body_layout.addLayout(top)

            btns = QHBoxLayout()
            reopen_btn = SecondaryButton("Reopen setup")
            reopen_btn.clicked.connect(lambda _=False, p=proj: self._reopen(p))
            inc_btn = SecondaryButton("Run incremental update", icon_name="refresh")
            inc_btn.clicked.connect(lambda _=False, p=proj: self._on_run_incremental(p))
            dup_btn = GhostLinkButton("Duplicate")
            dup_btn.clicked.connect(lambda _=False, p=proj: self._duplicate(p))

            btns.addWidget(reopen_btn)
            btns.addWidget(inc_btn)
            btns.addWidget(dup_btn)
            btns.addStretch(1)
            card.body_layout.addLayout(btns)
            self.list_layout.addWidget(card)

    def _reopen(self, proj: dict) -> None:
        self.vm.load_saved_project(proj)
        self.vm.navigate("review")

    def _duplicate(self, proj: dict) -> None:
        copy_proj = dict(proj)
        copy_proj["project_id"] = None
        copy_proj["name"] = f"{proj['name']} (Copy)"
        copy_proj["status"] = "DRAFT"
        self.vm.storage.save_project(copy_proj)
        self.refresh()


# ======================================================================
# SETTINGS VIEW
# ======================================================================
class SettingsView(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_open_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_open_diagnostics = on_open_diagnostics

        self.header = ScreenHeader(
            "Settings",
            "Sensible defaults are active out of the box. All data stays locally on your computer unless you connect Google Sheets.",
        )
        self.column_layout.addWidget(self.header)

        form_card = RoomyCard()
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)

        self.reduced_motion_cb = QCheckBox("Reduce interface animations")
        self.default_fmt_combo = QComboBox()
        for label, val in (
            ("Google Sheets", "google_sheets"),
            ("Excel Workbook (.xlsx)", "xlsx"),
            ("CSV File (.csv)", "csv"),
            ("Local SQLite Database", "sqlite"),
        ):
            self.default_fmt_combo.addItem(label, val)

        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 128)

        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.5, 200.0)
        self.rate_spin.setSuffix(" req/sec")

        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)

        self.cred_path_edit = QLineEdit()
        self.cred_path_edit.setPlaceholderText("Google Service Account JSON file path")
        cred_browse = SecondaryButton("Browse...", icon_name="folder")
        cred_browse.clicked.connect(self._pick_cred)
        cred_box = QHBoxLayout()
        cred_box.addWidget(self.cred_path_edit, 1)
        cred_box.addWidget(cred_browse)

        self.storage_lbl = QLabel(str(self.vm.db_path.parent))
        self.storage_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")

        grid.addWidget(QLabel("Appearance & motion"), 0, 0)
        grid.addWidget(self.reduced_motion_cb, 0, 1)
        grid.addWidget(QLabel("Default output format"), 1, 0)
        grid.addWidget(self.default_fmt_combo, 1, 1)
        grid.addWidget(QLabel("Google Sheets key file"), 2, 0)
        grid.addLayout(cred_box, 2, 1)
        grid.addWidget(QLabel("Safe default request rate"), 3, 0)
        grid.addWidget(self.rate_spin, 3, 1)
        grid.addWidget(QLabel("Background concurrency"), 4, 0)
        grid.addWidget(self.concurrency_spin, 4, 1)
        grid.addWidget(QLabel("Automatic retry limit"), 5, 0)
        grid.addWidget(self.retries_spin, 5, 1)
        grid.addWidget(QLabel("Local storage directory"), 6, 0)
        grid.addWidget(self.storage_lbl, 6, 1)

        form_card.body_layout.addLayout(grid)
        self.column_layout.addWidget(form_card)

        privacy_card = RoomyCard(radius=14, padding=(20, 16, 20, 16))
        priv_lbl = QLabel(
            "Privacy & Local-First Promise: DataHarvest Pro v2.0 uses zero telemetry, zero user accounts, and zero paid AI APIs. "
            "Extracted data is stored locally in SQLite WAL on your PC and is transmitted externally only when you synchronize with your own Google Sheet."
        )
        priv_lbl.setWordWrap(True)
        priv_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        privacy_card.body_layout.addWidget(priv_lbl)
        self.column_layout.addWidget(privacy_card)

        act_row = QHBoxLayout()
        self.save_btn = PrimaryButton("Save settings", icon_name="check")
        self.save_btn.clicked.connect(self._save)
        self.diag_btn = SecondaryButton("Open safe diagnostics", icon_name="sliders")
        self.diag_btn.clicked.connect(self._show_recent_logs)
        self.saved_note = QLabel("")
        self.saved_note.setStyleSheet(f"color: {theme.STATUS_SUCCESS}; font-size: 13px;")

        act_row.addWidget(self.save_btn)
        act_row.addWidget(self.diag_btn)
        act_row.addWidget(self.saved_note)
        act_row.addStretch(1)
        self.column_layout.addLayout(act_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        s = self.vm.user_settings
        self.reduced_motion_cb.setChecked(bool(s.get("reduced_motion", False)))
        idx = self.default_fmt_combo.findData(s.get("default_export_format", "csv"))
        self.default_fmt_combo.setCurrentIndex(max(0, idx))
        self.cred_path_edit.setText(str(s.get("credentials_file_path") or ""))
        self.rate_spin.setValue(float(s.get("safe_rate_limit_rps") or 15.0))
        self.concurrency_spin.setValue(int(s.get("global_max_concurrency") or 32))
        self.retries_spin.setValue(int(s.get("max_retries") or 3))
        self.saved_note.setText("")

    def _pick_cred(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "Select Google Service Account JSON", str(Path.home()), "JSON (*.json)")
        if fp:
            self.cred_path_edit.setText(fp)

    def _save(self) -> None:
        self.vm.save_settings(
            {
                "reduced_motion": self.reduced_motion_cb.isChecked(),
                "default_export_format": self.default_fmt_combo.currentData(),
                "credentials_file_path": self.cred_path_edit.text().strip(),
                "safe_rate_limit_rps": float(self.rate_spin.value()),
                "global_max_concurrency": int(self.concurrency_spin.value()),
                "max_retries": int(self.retries_spin.value()),
            }
        )
        self.saved_note.setText("Saved")

    def _show_recent_logs(self) -> None:
        log_file = self.vm.logs_dir / "dataharvest.jsonl"
        if log_file.exists():
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            text = "\n".join(str(redact_sensitive(ln)) for ln in lines)
        else:
            text = f"Database: {self.vm.db_path}\nExports: {self.vm.exports_dir}\nNo diagnostic errors logged."
        self._on_open_diagnostics(text)


# ======================================================================
# SAFE DIAGNOSTICS & QUALITY REPORT DIALOGS
# ======================================================================
class TextInspectionDialog(QDialog):
    """Minimal dark dialog for copying redacted diagnostics or reading full quality reports."""

    def __init__(self, title: str, subtitle: str, content: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(680, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        t_lbl = QLabel(title)
        t_lbl.setFont(theme.make_font(20, QFont.Weight.Bold))
        s_lbl = QLabel(subtitle)
        s_lbl.setWordWrap(True)
        s_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")

        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setPlainText(str(redact_sensitive(content)))

        btns = QHBoxLayout()
        copy_btn = SecondaryButton("Copy to clipboard")
        copy_btn.clicked.connect(self._copy)
        close_btn = PrimaryButton("Done")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(copy_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)

        layout.addWidget(t_lbl)
        layout.addWidget(s_lbl)
        layout.addWidget(self.viewer, 1)
        layout.addLayout(btns)

    def _copy(self) -> None:
        cb: QClipboard = QGuiApplication.clipboard()
        cb.setText(self.viewer.toPlainText())
