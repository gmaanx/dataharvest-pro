"""Roomy-styled Universal Data Intake, Preview, Schema Mapping, and Streaming Validation Screen."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable
import uuid

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dataharvest.desktop import theme
from dataharvest.desktop.components import (
    AnimatedProgressBar,
    CenteredStage,
    ExpandableSection,
    FriendlyAlertCard,
    HeaderIconButton,
    IconWell,
    PrimaryActionRow,
    RoomyCard,
    ScreenHeader,
    SecondaryButton,
    StatusPill,
)
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.desktop.workers import ImportRunWorker
from dataharvest.importer import (
    SUPPORTED_IMPORT_EXTENSIONS,
    FileInspectionResult,
    ImportRunSummary,
    inspect_import_file,
)
from dataharvest.mapping import (
    RESTRICTED_PII_COLUMNS,
    SchemaMappingPreset,
    auto_map_columns,
    load_mapping_presets,
    save_mapping_preset,
)
from dataharvest.schema_client import CLIENT_14_COLUMNS


class FileDropZone(QFrame):
    """Drag-and-drop intake zone accepting CSV, TSV, XLSX, JSON, and JSONL files."""

    files_dropped = Signal(list)

    def __init__(self, on_browse_clicked: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setObjectName("FileDropZone")
        self._set_drag_active(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 22)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon_row = QHBoxLayout()
        icon_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_row.addWidget(IconWell("folder", color=theme.ACCENT_PROGRESS))
        lay.addLayout(icon_row)

        title = QLabel("Drop CSV, Excel (.xlsx), JSON, or JSONL files here")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        lay.addWidget(title)

        sub = QLabel(
            "Supports multi-file streaming batches. Headers, encoding, delimiters, and Excel tabs are detected automatically."
        )
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        sub.setMinimumWidth(540)
        sub.setMinimumHeight(34)
        sub.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        lay.addWidget(sub)

        btn_row = QHBoxLayout()
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.browse_btn = SecondaryButton("Choose files...", icon_name="plus")
        self.browse_btn.clicked.connect(on_browse_clicked)
        btn_row.addWidget(self.browse_btn)
        lay.addLayout(btn_row)

    def _set_drag_active(self, active: bool) -> None:
        border_col = theme.ACCENT_PROGRESS if active else theme.BORDER_HOVER
        bg_col = theme.BG_CARD_SECONDARY if active else theme.BG_CARD
        self.setStyleSheet(
            f"QFrame#FileDropZone {{ "
            f"background-color: {bg_col}; "
            f"border: 1.5px dashed {border_col}; "
            f"border-radius: 16px; "
            f"}}"
        )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            self._set_drag_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[override]
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        self._set_drag_active(False)
        paths: list[str] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local and Path(local).is_file():
                paths.append(local)
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class ImportDataScreen(CenteredStage):
    """Guided Roomy intake flow: Import authorized data -> Preview -> Map columns -> Validate."""

    def __init__(
        self,
        vm: AppViewModel,
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=920, parent=parent)
        self.vm = vm
        self._on_show_diagnostics = on_show_diagnostics
        self._inspections: list[FileInspectionResult] = []
        self._worksheet_overrides: dict[str, str] = {}
        self._presets: list[SchemaMappingPreset] = []
        self._active_preset: SchemaMappingPreset = load_mapping_presets()[0]
        self._mapping_combos: dict[str, QComboBox] = {}
        self._required_checks: dict[str, QCheckBox] = {}
        self._import_worker: ImportRunWorker | None = None
        self._paused_run_id: str | None = None

        self.header = ScreenHeader(
            "Import authorized data.",
            "Bring in CSV, Excel (.xlsx), JSON, or JSONL datasets, map columns to your spreadsheet schema, and validate before delivery.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        # 1. Drag-and-Drop Intake Zone
        self.drop_zone = FileDropZone(on_browse_clicked=self._browse_files)
        self.drop_zone.files_dropped.connect(self.add_files)
        self.column_layout.addWidget(self.drop_zone)

        # 2. Loaded Files Summary List
        self.files_container = QWidget()
        self.files_layout = QVBoxLayout(self.files_container)
        self.files_layout.setContentsMargins(0, 0, 0, 0)
        self.files_layout.setSpacing(8)
        self.column_layout.addWidget(self.files_container)

        # 3. Sample Preview Card
        self.preview_card = RoomyCard(radius=16, padding=(20, 16, 20, 16))
        prev_head = QHBoxLayout()
        prev_title = QLabel("Sample preview")
        prev_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.preview_meta_lbl = QLabel("Add one or more files to preview columns and sample rows.")
        self.preview_meta_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        prev_head.addWidget(prev_title)
        prev_head.addSpacing(8)
        prev_head.addWidget(self.preview_meta_lbl, 1)
        self.preview_card.body_layout.addLayout(prev_head)

        self.preview_table = QTableWidget(0, 0)
        self.preview_table.setMinimumHeight(180)
        self.preview_table.setMaximumHeight(240)
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_card.body_layout.addWidget(self.preview_table)
        self.preview_card.setVisible(False)
        self.column_layout.addWidget(self.preview_card)

        # 4. Schema Mapping & Reusable Presets Card
        self.mapping_card = RoomyCard(radius=16, padding=(20, 18, 20, 18))
        map_head = QHBoxLayout()
        map_title = QLabel("Column mapping (14-column layout)")
        map_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.pii_guard_pill = StatusPill("PII safeguard active", "success")
        map_head.addWidget(map_title)
        map_head.addStretch(1)
        map_head.addWidget(self.pii_guard_pill)
        self.mapping_card.body_layout.addLayout(map_head)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        self.preset_combo = QComboBox()
        self.preset_combo.currentIndexChanged.connect(self._on_preset_selected)
        self.automap_btn = SecondaryButton("Auto-map columns", icon_name="sparkles")
        self.automap_btn.clicked.connect(self._apply_auto_map)
        self.save_preset_btn = SecondaryButton("Save preset...", icon_name="check")
        self.save_preset_btn.clicked.connect(self._save_current_preset)
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(self.automap_btn)
        preset_row.addWidget(self.save_preset_btn)
        self.mapping_card.body_layout.addLayout(preset_row)

        self.preset_desc_lbl = QLabel("")
        self.preset_desc_lbl.setWordWrap(True)
        self.preset_desc_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        self.mapping_card.body_layout.addWidget(self.preset_desc_lbl)

        self.mapping_grid = QGridLayout()
        self.mapping_grid.setHorizontalSpacing(12)
        self.mapping_grid.setVerticalSpacing(6)
        self.mapping_card.body_layout.addLayout(self.mapping_grid)
        self.mapping_card.setVisible(False)
        self.column_layout.addWidget(self.mapping_card)

        # 5. Live Streaming Import Progress Card (visible only while running or paused)
        self.progress_card = RoomyCard(radius=16, padding=(20, 16, 20, 16))
        p_head = QHBoxLayout()
        self.progress_title_lbl = QLabel("Validating and storing records...")
        self.progress_title_lbl.setFont(theme.make_font(14, QFont.Weight.DemiBold))
        self.progress_pill = StatusPill("Importing", "amber")
        self.pause_import_btn = SecondaryButton("Pause", icon_name="pause")
        self.pause_import_btn.clicked.connect(self._pause_active_import)
        p_head.addWidget(self.progress_title_lbl, 1)
        p_head.addWidget(self.progress_pill)
        p_head.addWidget(self.pause_import_btn)
        self.progress_card.body_layout.addLayout(p_head)

        self.import_progress_bar = AnimatedProgressBar(reduced_motion=self.vm.reduced_motion)
        self.progress_card.body_layout.addWidget(self.import_progress_bar)

        self.progress_detail_lbl = QLabel("0 rows read")
        self.progress_detail_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        self.progress_card.body_layout.addWidget(self.progress_detail_lbl)
        self.progress_card.setVisible(False)
        self.column_layout.addWidget(self.progress_card)

        # 6. Primary Action Row
        self.action_row = PrimaryActionRow(
            "Import, validate and review",
            "Records stream directly into SQLite WAL with checkpointed resume and duplicate detection.",
            icon_name="check",
        )
        self.action_row.primary_btn.setEnabled(False)
        self.action_row.primary_btn.clicked.connect(self.start_import)
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

        self._reload_presets()

    def is_import_running(self) -> bool:
        return self._import_worker is not None and self._import_worker.isRunning()

    def request_pause_if_running(self) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
            self._import_worker.request_pause()
            self._import_worker.wait(3000)

    def refresh(self) -> None:
        self.alert_card.clear_alert()
        self._reload_presets()
        self._update_action_state()

    def _reload_presets(self) -> None:
        prev_id = self._active_preset.preset_id if self._active_preset else None
        self._presets = load_mapping_presets()
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        sel_idx = 0
        for idx, p in enumerate(self._presets):
            self.preset_combo.addItem(p.name, p.preset_id)
            if p.preset_id == prev_id:
                sel_idx = idx
        self.preset_combo.setCurrentIndex(sel_idx)
        self.preset_combo.blockSignals(False)
        if self._presets:
            self._active_preset = self._presets[sel_idx].model_copy(deep=True)
            self._refresh_preset_ui_notes()

    def _refresh_preset_ui_notes(self) -> None:
        self.preset_desc_lbl.setText(self._active_preset.description)
        if self._active_preset.allow_synthetic_rfc2606_pii:
            self.pii_guard_pill.set_status("Synthetic RFC 2606 test mode", "amber")
        else:
            self.pii_guard_pill.set_status("PII safeguard active", "success")

    def _browse_files(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_IMPORT_EXTENSIONS))
        selected, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Authorized Data Files",
            str(Path.home()),
            f"Data Files ({exts});;All Files (*.*)",
        )
        if selected:
            self.add_files(selected)

    def add_files(self, file_paths: list[str | Path]) -> None:
        self.alert_card.clear_alert()
        self._paused_run_id = None
        existing_paths = {insp.file_path for insp in self._inspections}
        for raw_p in file_paths:
            fp = str(Path(raw_p).resolve())
            if fp in existing_paths:
                continue
            insp = inspect_import_file(fp, preview_rows=10)
            self._inspections.append(insp)
            existing_paths.add(fp)
            if insp.selected_worksheet:
                self._worksheet_overrides[fp] = insp.selected_worksheet

        self._render_files_list()
        self._render_preview_table()
        self._apply_auto_map()
        self._update_action_state()

    def _remove_file(self, index: int) -> None:
        if 0 <= index < len(self._inspections):
            removed = self._inspections.pop(index)
            self._worksheet_overrides.pop(removed.file_path, None)
            self._paused_run_id = None
            self._render_files_list()
            self._render_preview_table()
            self._rebuild_mapping_grid()
            self._update_action_state()

    def _on_worksheet_changed(self, file_index: int, sheet_name: str) -> None:
        if not (0 <= file_index < len(self._inspections)):
            return
        fp = self._inspections[file_index].file_path
        self._worksheet_overrides[fp] = sheet_name
        self._inspections[file_index] = inspect_import_file(fp, preview_rows=10, worksheet_name=sheet_name)
        self._render_files_list()
        self._render_preview_table()
        self._apply_auto_map()
        self._update_action_state()

    def _all_detected_headers(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for insp in self._inspections:
            for h in insp.headers:
                if h not in seen:
                    seen.add(h)
                    out.append(h)
        return out

    def _render_files_list(self) -> None:
        while self.files_layout.count():
            item = self.files_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for idx, insp in enumerate(self._inspections):
            card = RoomyCard(radius=12, padding=(16, 12, 16, 12))
            row = QHBoxLayout()
            row.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(2)
            name_lbl = QLabel(insp.file_name)
            name_lbl.setFont(theme.make_font(13.5, QFont.Weight.DemiBold))

            size_kb = max(0.1, insp.file_size_bytes / 1024.0)
            meta_parts = [insp.file_format.upper(), f"{size_kb:,.1f} KB", insp.encoding]
            if insp.delimiter:
                delim_label = "TAB" if insp.delimiter == "\t" else repr(insp.delimiter)
                meta_parts.append(f"delim {delim_label}")
            if insp.estimated_rows is not None:
                meta_parts.append(f"~{insp.estimated_rows:,} rows")
            if insp.error_message:
                meta_txt = insp.error_message
            elif insp.warnings:
                meta_txt = " · ".join(meta_parts) + " — " + insp.warnings[0]
            else:
                meta_txt = " · ".join(meta_parts)

            meta_lbl = QLabel(meta_txt)
            meta_lbl.setWordWrap(True)
            meta_lbl.setStyleSheet(
                f"color: {theme.STATUS_ERROR if insp.status == 'ERROR' else theme.TEXT_MUTED}; font-size: 12px;"
            )
            info_col.addWidget(name_lbl)
            info_col.addWidget(meta_lbl)
            row.addLayout(info_col, 1)

            if insp.file_format == "xlsx" and len(insp.worksheet_names) > 1:
                ws_combo = QComboBox()
                for ws in insp.worksheet_names:
                    ws_combo.addItem(ws)
                if insp.selected_worksheet:
                    ws_combo.setCurrentText(insp.selected_worksheet)
                ws_combo.currentTextChanged.connect(
                    lambda txt, i=idx: self._on_worksheet_changed(i, txt)
                )
                row.addWidget(ws_combo)

            variant = "success" if insp.status == "READY" else ("amber" if insp.status == "EMPTY" else "error")
            row.addWidget(StatusPill(insp.status.title(), variant))

            rm_btn = HeaderIconButton("trash", "Remove file")
            rm_btn.clicked.connect(lambda _=False, i=idx: self._remove_file(i))
            row.addWidget(rm_btn)

            card.body_layout.addLayout(row)
            self.files_layout.addWidget(card)

    def _render_preview_table(self) -> None:
        ready = [i for i in self._inspections if i.status == "READY" and i.sample_rows]
        if not ready:
            self.preview_card.setVisible(False)
            self.mapping_card.setVisible(False)
            return

        first = ready[0]
        cols = first.headers
        rows = first.sample_rows[:10]
        self.preview_meta_lbl.setText(
            f"Showing {len(rows)} sample row(s) from {first.file_name} ({len(cols)} columns detected)"
        )

        self.preview_table.clear()
        self.preview_table.setColumnCount(len(cols))
        self.preview_table.setRowCount(len(rows))
        self.preview_table.setHorizontalHeaderLabels(cols)
        for r_idx, row_dict in enumerate(rows):
            for c_idx, col in enumerate(cols):
                val = row_dict.get(col)
                txt = "" if val is None else str(val)
                item = QTableWidgetItem(txt)
                if val is None:
                    item.setForeground(Qt.GlobalColor.darkGray)
                self.preview_table.setItem(r_idx, c_idx, item)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.preview_card.setVisible(True)
        self.mapping_card.setVisible(True)

    def _on_preset_selected(self, idx: int) -> None:
        if 0 <= idx < len(self._presets):
            self._active_preset = self._presets[idx].model_copy(deep=True)
            self._refresh_preset_ui_notes()
            if not any(v for v in self._active_preset.column_map.values()):
                self._apply_auto_map()
            else:
                self._rebuild_mapping_grid()

    def _apply_auto_map(self) -> None:
        headers = self._all_detected_headers()
        if not headers:
            return
        self._active_preset.column_map = auto_map_columns(
            headers,
            self._active_preset.target_columns,
            block_restricted_pii_columns=(
                self._active_preset.block_restricted_pii_columns
                and not self._active_preset.allow_synthetic_rfc2606_pii
            ),
        )
        self._rebuild_mapping_grid()

    def _rebuild_mapping_grid(self) -> None:
        while self.mapping_grid.count():
            item = self.mapping_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._mapping_combos.clear()
        self._required_checks.clear()
        src_headers = self._all_detected_headers()
        req_set = set(self._active_preset.required_fields)

        hdr_t = QLabel("Target Column")
        hdr_s = QLabel("Mapped Source Column")
        hdr_r = QLabel("Required")
        for h in (hdr_t, hdr_s, hdr_r):
            h.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11.5px; font-weight: 600;")
        self.mapping_grid.addWidget(hdr_t, 0, 0)
        self.mapping_grid.addWidget(hdr_s, 0, 1)
        self.mapping_grid.addWidget(hdr_r, 0, 2)

        for row_idx, target_col in enumerate(self._active_preset.target_columns or CLIENT_14_COLUMNS, start=1):
            label_text = target_col
            if target_col in RESTRICTED_PII_COLUMNS and not self._active_preset.allow_synthetic_rfc2606_pii:
                label_text = f"{target_col}  (PII withheld)"
            lbl = QLabel(label_text)
            lbl.setStyleSheet(
                f"color: {theme.TEXT_MUTED if 'PII withheld' in label_text else theme.TEXT_PRIMARY}; font-size: 12.5px;"
            )

            combo = QComboBox()
            combo.addItem("(Leave empty / auto provenance)", None)
            for sh in src_headers:
                combo.addItem(sh, sh)
            mapped_val = self._active_preset.column_map.get(target_col)
            if mapped_val and mapped_val in src_headers:
                combo.setCurrentIndex(src_headers.index(mapped_val) + 1)
            combo.currentIndexChanged.connect(
                lambda _i, tc=target_col, cb=combo: self._set_column_mapping(tc, cb.currentData())
            )

            req_cb = QCheckBox()
            req_cb.setChecked(target_col in req_set)
            req_cb.toggled.connect(lambda checked, tc=target_col: self._set_required_flag(tc, checked))

            self.mapping_grid.addWidget(lbl, row_idx, 0)
            self.mapping_grid.addWidget(combo, row_idx, 1)
            self.mapping_grid.addWidget(req_cb, row_idx, 2, alignment=Qt.AlignmentFlag.AlignCenter)
            self._mapping_combos[target_col] = combo
            self._required_checks[target_col] = req_cb

    def _set_column_mapping(self, target_col: str, source_col: str | None) -> None:
        self._active_preset.column_map[target_col] = source_col

    def _set_required_flag(self, target_col: str, required: bool) -> None:
        reqs = list(self._active_preset.required_fields)
        if required and target_col not in reqs:
            reqs.append(target_col)
        elif not required and target_col in reqs:
            reqs.remove(target_col)
        self._active_preset.required_fields = reqs

    def _save_current_preset(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "Save Mapping Preset",
            "Preset name (reusable for future imports):",
            text="Custom Authorized Import",
        )
        if not ok or not name.strip():
            return
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", name.strip().lower()).strip("_") or "custom"
        new_preset = self._active_preset.model_copy(
            deep=True,
            update={
                "preset_id": f"user_{slug}_{uuid.uuid4().hex[:6]}",
                "name": name.strip(),
                "description": f"Saved custom mapping preset ({sum(1 for v in self._active_preset.column_map.values() if v)} mapped columns).",
            },
        )
        save_mapping_preset(new_preset)
        self._active_preset = new_preset
        self._reload_presets()
        self.alert_card.show_friendly_error(
            what_happened=f"Saved reusable mapping preset '{new_preset.name}'.",
            data_safety="Stored locally in your user presets folder.",
            what_to_do_next="Select it anytime from the preset menu for repeat imports.",
            variant="success",
        )

    def _update_action_state(self) -> None:
        has_ready = any(i.status == "READY" for i in self._inspections)
        running = self.is_import_running()
        self.action_row.primary_btn.setEnabled(has_ready and not running)
        if self._paused_run_id:
            self.action_row.primary_btn.setText("Resume import")
        else:
            self.action_row.primary_btn.setText("Import, validate and review")

    def start_import(self) -> None:
        ready_files = [i.file_path for i in self._inspections if i.status in {"READY", "EMPTY"}]
        if not ready_files:
            return
        self.alert_card.clear_alert()
        self.progress_card.setVisible(True)
        self.progress_pill.set_status("Importing", "amber")
        self.progress_title_lbl.setText("Streaming and validating records into SQLite...")
        self.import_progress_bar.set_indeterminate(True)
        self.pause_import_btn.setEnabled(True)
        self.action_row.primary_btn.setEnabled(False)

        run_id = self._paused_run_id or f"import_{uuid.uuid4().hex[:10]}"
        self.vm.active_run_id = run_id
        self.vm.demo_mode = False
        self.vm.is_import_workflow = True
        self.vm.is_synthetic_test_project = bool(self._active_preset.allow_synthetic_rfc2606_pii)
        self.vm.use_exact_schema_columns = True
        self.vm.project_name = f"Imported Dataset ({len(ready_files)} file{'s' if len(ready_files) != 1 else ''})"

        worker = ImportRunWorker(
            db_path=self.vm.db_path,
            file_paths=ready_files,
            preset=self._active_preset.model_copy(deep=True),
            run_id=run_id,
            worksheet_overrides=dict(self._worksheet_overrides),
            resume=True,
        )

        def _on_progress(payload: dict[str, Any]) -> None:
            self.progress_detail_lbl.setText(
                f"{payload.get('file_name', '')} — "
                f"{payload.get('rows_read', 0):,} rows read · "
                f"{payload.get('inserted', 0):,} valid saved · "
                f"{payload.get('duplicates', 0):,} duplicates · "
                f"{payload.get('rejected', 0):,} invalid · "
                f"{payload.get('errors', 0):,} errors"
            )

        def _on_done(summary: ImportRunSummary) -> None:
            self.pause_import_btn.setEnabled(False)
            self.import_progress_bar.set_progress(1.0, animate=False)
            self.vm.last_import_summary = summary
            self.vm.last_elapsed_s = summary.elapsed_s
            self.vm.active_run_id = summary.run_id
            # Sync websites list from newly persisted import site configs so QualityAnalyzer & Export see them
            from dataharvest.desktop.viewmodel import DraftWebsiteEntry

            loaded_sites = self.vm.storage.load_site_configs()
            imported_set = set(summary.site_ids_imported)
            self.vm.websites = [
                DraftWebsiteEntry(site_config=s) for s in loaded_sites if s.site_id in imported_set
            ]

            if summary.status == "PAUSED":
                self._paused_run_id = summary.run_id
                self.progress_pill.set_status("Paused (checkpoint saved)", "amber")
                self.progress_title_lbl.setText("Import paused safely.")
                self.progress_detail_lbl.setText(
                    f"Committed {summary.records_inserted:,} valid records so far. Click Resume import to continue without duplicates."
                )
                self._update_action_state()
                return

            self._paused_run_id = None
            self.progress_pill.set_status("Validated", "success")
            self.vm.persist_current_project(status="COMPLETED")
            self._update_action_state()
            self.vm.navigate("results")

        def _on_err(exc: Exception) -> None:
            self.pause_import_btn.setEnabled(False)
            self.progress_pill.set_status("Error", "error")
            self._update_action_state()
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.progress_updated.connect(_on_progress)
        worker.completed.connect(_on_done)
        worker.failed.connect(_on_err)
        self._import_worker = worker
        worker.start()

    def _pause_active_import(self) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
            self.pause_import_btn.setEnabled(False)
            self.progress_title_lbl.setText("Saving checkpoint and pausing...")
            self._import_worker.request_pause()
