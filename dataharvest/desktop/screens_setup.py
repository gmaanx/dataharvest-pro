"""Screens 1 through 6 of the guided Roomy-inspired DataHarvest Pro desktop workflow."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dataharvest.config import FieldRule, PaginationRule
from dataharvest.desktop import theme
from dataharvest.desktop.components import (
    AnimatedProgressBar,
    CenteredStage,
    ExpandableSection,
    FriendlyAlertCard,
    GhostLinkButton,
    HeaderIconButton,
    IconWell,
    PrimaryActionRow,
    RoomyCard,
    ScreenHeader,
    SecondaryButton,
    StatusPill,
)
from dataharvest.desktop.viewmodel import AppViewModel, DraftWebsiteEntry
from dataharvest.desktop.workers import AsyncServiceWorker
from dataharvest.security import has_configured_google_credentials
from dataharvest.services.preflight import (
    PreflightReport,
    SheetsPreflightCheck,
    check_sheets_preflight,
    run_preflight_validation,
)
from dataharvest.services.website_inspector import (
    DiscoveredMappingSuggestion,
    PreviewBatchOutcome,
    WebsiteCheckResult,
    check_website_accessibility,
    discover_fields_for_site,
    extract_representative_preview,
    validate_url_syntax,
)
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


def extract_spreadsheet_id(raw_input: str) -> str:
    """Allow customers to paste either a raw Google Spreadsheet ID or a full browser URL."""
    cleaned = raw_input.strip()
    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", cleaned)
    if match:
        return match.group(1)
    return cleaned


# ======================================================================
# SCREEN 1 — WELCOME
# ======================================================================
class WelcomeScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_start_demo: Callable[[], None],
        on_resume_run: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_start_demo = on_start_demo
        self._on_resume_run = on_resume_run
        self._has_unfinished = False
        self._unfinished_run_id: str | None = None

        self.header = ScreenHeader(
            "Let's put your data to work.",
            "Collect thousands of pages and organize your data without the endless copying and pasting.",
        )
        self.column_layout.addWidget(self.header)

        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 6, 0, 4)
        self.cards_layout.setSpacing(12)
        self.column_layout.addWidget(self.cards_container)

        self.action_row = PrimaryActionRow(
            "New extraction",
            "Preview a small sample first. Nothing runs until you confirm.",
            icon_name="plus",
        )
        self.action_row.primary_btn.clicked.connect(self._handle_primary)
        self.column_layout.addWidget(self.action_row)

        sec_row = QHBoxLayout()
        sec_row.setContentsMargins(0, 6, 0, 0)
        sec_row.setSpacing(10)
        self.new_secondary_btn = SecondaryButton("New extraction", icon_name="plus")
        self.new_secondary_btn.clicked.connect(self._start_fresh)
        self.import_files_btn = SecondaryButton("Import data files", icon_name="folder")
        self.import_files_btn.clicked.connect(self._start_import_workflow)
        self.demo_btn = SecondaryButton("Try interactive demo", icon_name="sparkles")
        self.demo_btn.clicked.connect(self._on_start_demo)
        self.history_btn = GhostLinkButton("Previous projects", icon_name="history")
        self.history_btn.clicked.connect(lambda: self.vm.navigate("history"))
        self.explorer_btn = GhostLinkButton("Browse saved data", icon_name="sheet")
        self.explorer_btn.clicked.connect(lambda: self.vm.navigate("explorer"))

        sec_row.addWidget(self.new_secondary_btn)
        sec_row.addWidget(self.import_files_btn)
        sec_row.addWidget(self.demo_btn)
        sec_row.addWidget(self.history_btn)
        sec_row.addWidget(self.explorer_btn)
        sec_row.addStretch(1)
        self.column_layout.addLayout(sec_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        info = self.vm.get_welcome_overview()
        unfinished = info["unfinished_run"]
        recent = info["recent_project"]
        sheets_ok = info["sheets_connected"]

        if unfinished:
            self._has_unfinished = True
            self._unfinished_run_id = unfinished["run_id"]
            card = RoomyCard()
            top = QHBoxLayout()
            top.addWidget(IconWell("refresh", color=theme.ACCENT_PROGRESS))
            title_box = QVBoxLayout()
            title_box.setSpacing(2)
            t_lbl = QLabel(recent["name"] if recent else "Unfinished extraction")
            t_lbl.setFont(theme.make_font(15, QFont.Weight.DemiBold))
            s_lbl = QLabel(f"{info['configured_websites_count']} websites configured")
            s_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            title_box.addWidget(t_lbl)
            title_box.addWidget(s_lbl)
            top.addLayout(title_box, 1)
            top.addWidget(StatusPill("Saved checkpoint", "amber"))
            card.body_layout.addLayout(top)

            hero_row = QHBoxLayout()
            hero_num = QLabel(f"{unfinished['records']:,}")
            hero_num.setFont(theme.make_font(38, QFont.Weight.Bold, tabular=True))
            hero_unit = QLabel("validated records saved so far")
            hero_unit.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 15px;")
            hero_row.addWidget(hero_num)
            hero_row.addSpacing(8)
            hero_row.addWidget(hero_unit, 1)
            card.body_layout.addLayout(hero_row)

            bar = AnimatedProgressBar(reduced_motion=self.vm.reduced_motion)
            tot = max(1, unfinished["total"])
            frac = min(1.0, unfinished["done"] / tot)
            bar.set_progress(frac, animate=False)
            card.body_layout.addWidget(bar)

            cap_row = QHBoxLayout()
            c_left = QLabel(f"{unfinished['done']:,} of {unfinished['total']:,} discovered pages processed")
            c_left.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            c_right = QLabel(f"{int(round(frac * 100))}% complete")
            c_right.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            cap_row.addWidget(c_left)
            cap_row.addStretch(1)
            cap_row.addWidget(c_right)
            card.body_layout.addLayout(cap_row)
            self.cards_layout.addWidget(card)

            self.action_row.primary_btn.setText("Resume extraction")
            self.action_row.note_label.setText("Pick up right where you left off without repeating finished pages.")
            self.new_secondary_btn.setVisible(True)
        else:
            self._has_unfinished = False
            self._unfinished_run_id = None
            self.new_secondary_btn.setVisible(False)
            self.action_row.primary_btn.setText("New extraction")
            self.action_row.note_label.setText("Preview a small sample first. Nothing runs until you confirm.")

            if recent or info["total_saved_records"] > 0:
                card = RoomyCard()
                top = QHBoxLayout()
                top.addWidget(IconWell("folder", color=theme.TEXT_PRIMARY))
                t_col = QVBoxLayout()
                t_col.setSpacing(2)
                p_title = QLabel(recent["name"] if recent else "Recent workspace")
                p_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
                w_cnt = info["configured_websites_count"]
                workload = info["estimated_workload"]
                w_text = f"{w_cnt} websites configured"
                if workload:
                    w_text += f" · ~{workload:,} expected records"
                p_sub = QLabel(w_text)
                p_sub.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
                t_col.addWidget(p_title)
                t_col.addWidget(p_sub)
                top.addLayout(t_col, 1)
                top.addWidget(StatusPill("Ready", "success"))
                card.body_layout.addLayout(top)

                hero_row = QHBoxLayout()
                h_num = QLabel(f"{info['total_saved_records']:,}")
                h_num.setFont(theme.make_font(36, QFont.Weight.Bold, tabular=True))
                h_sub = QLabel("validated records in local storage")
                h_sub.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 15px;")
                hero_row.addWidget(h_num)
                hero_row.addSpacing(8)
                hero_row.addWidget(h_sub, 1)
                card.body_layout.addLayout(hero_row)
                self.cards_layout.addWidget(card)
            else:
                empty_card = RoomyCard()
                top = QHBoxLayout()
                top.addWidget(IconWell("globe", color=theme.TEXT_PRIMARY))
                t_col = QVBoxLayout()
                t_col.setSpacing(4)
                e_title = QLabel("Ready for your first collection")
                e_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
                e_sub = QLabel(
                    "Add your public website addresses, preview a sample of extracted rows, "
                    "and send validated records straight to Google Sheets, Excel, or CSV."
                )
                e_sub.setWordWrap(True)
                e_sub.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
                t_col.addWidget(e_title)
                t_col.addWidget(e_sub)
                top.addLayout(t_col, 1)
                empty_card.body_layout.addLayout(top)
                self.cards_layout.addWidget(empty_card)

        sheets_card = RoomyCard(radius=14, padding=(20, 15, 20, 15))
        s_row = QHBoxLayout()
        s_title = QLabel("Google Sheets integration")
        s_title.setFont(theme.make_font(13, QFont.Weight.DemiBold))
        s_pill = StatusPill(
            "Connected" if sheets_ok else "Not connected yet (CSV & Excel ready)",
            "success" if sheets_ok else "neutral",
        )
        s_row.addWidget(s_title)
        s_row.addStretch(1)
        s_row.addWidget(s_pill)
        sheets_card.body_layout.addLayout(s_row)
        self.cards_layout.addWidget(sheets_card)

    def _start_fresh(self) -> None:
        self.vm.start_new_project_draft()
        self.vm.navigate("add_websites")

    def _start_import_workflow(self) -> None:
        self.vm.start_new_project_draft()
        self.vm.is_import_workflow = True
        self.vm.navigate("import_data")

    def _handle_primary(self) -> None:
        if self._has_unfinished and self._unfinished_run_id:
            self._on_resume_run(self._unfinished_run_id)
        else:
            self._start_fresh()


# ======================================================================
# SCREEN 2 — ADD WEBSITES
# ======================================================================
class AddWebsitesScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._active_workers: list[AsyncServiceWorker] = []

        self.header = ScreenHeader(
            "Where should we collect your data from?",
            "Add the public pages, directories, or feeds you want to organize. We check website access policies before collecting anything.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        # Project title + Add Website input card
        add_card = RoomyCard(radius=16, padding=(22, 18, 22, 18))
        proj_row = QHBoxLayout()
        proj_lbl = QLabel("Project name")
        proj_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        self.project_name_input = QLineEdit(self.vm.project_name)
        self.project_name_input.setPlaceholderText("For example: Q4 Supplier Directory")
        self.project_name_input.textChanged.connect(self._on_project_name_changed)
        proj_row.addWidget(proj_lbl)
        proj_row.addSpacing(10)
        proj_row.addWidget(self.project_name_input, 1)
        add_card.body_layout.addLayout(proj_row)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)
        self.source_name_input = QLineEdit()
        self.source_name_input.setPlaceholderText("Source label (optional)")
        self.source_name_input.setMaximumWidth(190)

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://example.com/catalog?page=1")
        self.url_input.returnPressed.connect(self._on_add_clicked)

        self.add_btn = SecondaryButton("Add website", icon_name="plus")
        self.add_btn.clicked.connect(self._on_add_clicked)

        input_row.addWidget(self.source_name_input)
        input_row.addWidget(self.url_input, 1)
        input_row.addWidget(self.add_btn)
        add_card.body_layout.addLayout(input_row)
        self.column_layout.addWidget(add_card)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.column_layout.addWidget(self.list_container)

        self.action_row = PrimaryActionRow(
            "Continue",
            "Only public websites permitted by robots.txt and site policies will be collected.",
        )
        self.action_row.primary_btn.clicked.connect(self._on_continue)
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        self.project_name_input.setText(self.vm.project_name)
        self.alert_card.clear_alert()
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self.vm.websites:
            hint_card = RoomyCard(radius=14, padding=(20, 18, 20, 18))
            lbl = QLabel(
                "No websites added yet. Paste a public URL above to check accessibility and robots.txt rules."
            )
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 13px;")
            hint_card.body_layout.addWidget(lbl)
            self.list_layout.addWidget(hint_card)
        else:
            for idx, entry in enumerate(self.vm.websites):
                self.list_layout.addWidget(self._build_website_card(idx, entry))

        has_usable = any(
            (w.check_result is None or w.check_result.status_label not in {"Access restricted", "Unavailable"})
            for w in self.vm.websites
        ) and len(self.vm.websites) > 0
        self.action_row.primary_btn.setEnabled(has_usable)

    def _build_website_card(self, idx: int, entry: DraftWebsiteEntry) -> RoomyCard:
        card = RoomyCard(radius=14, padding=(20, 16, 20, 16))
        top = QHBoxLayout()
        top.addWidget(IconWell("globe", size=34))

        meta = QVBoxLayout()
        meta.setSpacing(2)
        name_lbl = QLabel(entry.site_config.name)
        name_lbl.setFont(theme.make_font(14, QFont.Weight.DemiBold))
        disp_url = (
            entry.site_config.seed_urls[0]
            if entry.site_config.seed_urls
            else (entry.site_config.sitemap_url or entry.site_config.base_url)
        )
        url_lbl = QLabel(disp_url)
        url_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        meta.addWidget(name_lbl)
        meta.addWidget(url_lbl)
        top.addLayout(meta, 1)

        if entry.check_result:
            pill = StatusPill(entry.check_result.status_label, entry.check_result.status_variant)
        else:
            pill = StatusPill("Configuration needed", "neutral")
        top.addWidget(pill)

        recheck_btn = HeaderIconButton("refresh", "Re-check website accessibility")
        recheck_btn.clicked.connect(lambda _=False, i=idx: self._trigger_check(i))
        del_btn = HeaderIconButton("trash", "Remove website")
        del_btn.clicked.connect(lambda _=False, i=idx: self._remove_site(i))
        top.addWidget(recheck_btn)
        top.addWidget(del_btn)
        card.body_layout.addLayout(top)

        summary_text = (
            entry.check_result.summary
            if entry.check_result
            else "Click Check to verify reachability and robots.txt permissions."
        )
        sum_lbl = QLabel(summary_text)
        sum_lbl.setWordWrap(True)
        sum_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        card.body_layout.addWidget(sum_lbl)

        adv = ExpandableSection("Source pace and format settings")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        fmt_combo = QComboBox()
        fmt_items = [
            ("Static web page / sitemap", "static_html"),
            ("Multi-page listing / table", "paginated_html"),
            ("Public JSON API feed", "json_api"),
            ("JavaScript-rendered page (Browser)", "js_spa"),
        ]
        for label, val in fmt_items:
            fmt_combo.addItem(label, val)
        cur_idx = next((i for i, (_, v) in enumerate(fmt_items) if v == entry.site_config.adapter_type), 0)
        fmt_combo.setCurrentIndex(cur_idx)

        def _on_fmt_change(new_i: int, e: DraftWebsiteEntry = entry) -> None:
            chosen = fmt_combo.itemData(new_i)
            e.site_config.adapter_type = chosen
            e.site_config.fetcher_type = "playwright_auto" if chosen == "js_spa" else "httpx"

        fmt_combo.currentIndexChanged.connect(_on_fmt_change)

        rps_spin = QDoubleSpinBox()
        rps_spin.setRange(0.5, 500.0)
        rps_spin.setSingleStep(1.0)
        rps_spin.setSuffix(" req/sec")
        rps_spin.setValue(min(entry.site_config.rate_limit_rps, 500.0))
        rps_spin.valueChanged.connect(lambda v, e=entry: setattr(e.site_config, "rate_limit_rps", float(v)))

        grid.addWidget(QLabel("Source structure"), 0, 0)
        grid.addWidget(fmt_combo, 0, 1)
        grid.addWidget(QLabel("Polite request limit"), 1, 0)
        grid.addWidget(rps_spin, 1, 1)
        adv.content_layout.addLayout(grid)
        card.body_layout.addWidget(adv)
        return card

    def _on_project_name_changed(self, text: str) -> None:
        self.vm.project_name = text.strip() or "Website Data Collection"

    def _on_add_clicked(self) -> None:
        raw_url = self.url_input.text().strip()
        ok, canon_url, err = validate_url_syntax(raw_url)
        if not ok:
            self.alert_card.show_friendly_error(
                what_happened=err,
                data_safety="No changes were made to your project.",
                what_to_do_next="Enter a valid public website address such as https://example.com/catalog.",
                variant="amber",
            )
            return

        self.alert_card.clear_alert()
        label = self.source_name_input.text().strip()
        self.vm.add_website_url(label, canon_url)
        self.source_name_input.clear()
        self.url_input.clear()
        new_idx = len(self.vm.websites) - 1
        self._trigger_check(new_idx)

    def _trigger_check(self, idx: int) -> None:
        if not (0 <= idx < len(self.vm.websites)):
            return
        entry = self.vm.websites[idx]
        target_url = (
            entry.site_config.seed_urls[0]
            if entry.site_config.seed_urls
            else (entry.site_config.sitemap_url or entry.site_config.base_url)
        )
        entry.check_result = WebsiteCheckResult(
            url=target_url,
            canonical_url=target_url,
            status_label="Checking",
            status_variant="amber",
            summary="Verifying website accessibility and robots.txt rules...",
        )
        self.refresh()

        worker = AsyncServiceWorker(coro_factory=lambda u=target_url: check_website_accessibility(u))

        def _done(res: WebsiteCheckResult, e: DraftWebsiteEntry = entry, w: AsyncServiceWorker = worker) -> None:
            e.check_result = res
            if res.status_label in {"Ready", "Configuration needed"}:
                e.site_config.adapter_type = res.adapter_type  # type: ignore[assignment]
                e.site_config.fetcher_type = res.fetcher_type  # type: ignore[assignment]
                if res.sitemap_url:
                    e.site_config.sitemap_url = res.sitemap_url
                    e.site_config.seed_urls = []
            if w in self._active_workers:
                self._active_workers.remove(w)
            self.refresh()

        worker.succeeded.connect(_done)
        worker.failed.connect(lambda exc: self.vm.raise_friendly_error(exc))
        self._active_workers.append(worker)
        worker.start()

    def _remove_site(self, idx: int) -> None:
        self.vm.remove_website(idx)
        self.refresh()

    def _on_continue(self) -> None:
        self.vm.navigate("configure_fields")


# ======================================================================
# SCREEN 3 — CONFIGURE EXTRACTION
# ======================================================================
class ConfigureExtractionScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._selected_site_idx = 0
        self._discover_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "What information do you need?",
            "Choose the columns you want in your spreadsheet. We can scan a sample page to suggest fields automatically, or you can customize them.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        # Source selector + Assisted Discovery trigger card
        top_card = RoomyCard(radius=14, padding=(20, 16, 20, 16))
        bar_row = QHBoxLayout()
        bar_row.addWidget(QLabel("Website source:"))
        self.site_selector = QComboBox()
        self.site_selector.currentIndexChanged.connect(self._on_site_switched)
        bar_row.addWidget(self.site_selector, 1)

        self.suggest_btn = SecondaryButton("Suggest fields from page", icon_name="sparkles")
        self.suggest_btn.clicked.connect(self._run_assisted_discovery)
        bar_row.addWidget(self.suggest_btn)
        top_card.body_layout.addLayout(bar_row)

        self.discovery_note = QLabel("")
        self.discovery_note.setWordWrap(True)
        self.discovery_note.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        self.discovery_note.setVisible(False)
        top_card.body_layout.addWidget(self.discovery_note)
        self.column_layout.addWidget(top_card)

        # Fields editor card
        self.fields_card = RoomyCard(radius=16, padding=(22, 18, 22, 18))
        f_head = QHBoxLayout()
        f_title = QLabel("Columns to collect")
        f_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.client_preset_btn = SecondaryButton("14-column profile preset", icon_name="sheet")
        self.client_preset_btn.clicked.connect(self._apply_client_preset)
        self.add_field_btn = SecondaryButton("Add field", icon_name="plus")
        self.add_field_btn.clicked.connect(self._add_blank_field)
        f_head.addWidget(f_title)
        f_head.addStretch(1)
        f_head.addWidget(self.client_preset_btn)
        f_head.addWidget(self.add_field_btn)
        self.fields_card.body_layout.addLayout(f_head)

        self.fields_rows_widget = QWidget()
        self.fields_rows_layout = QVBoxLayout(self.fields_rows_widget)
        self.fields_rows_layout.setContentsMargins(0, 4, 0, 0)
        self.fields_rows_layout.setSpacing(8)
        self.fields_card.body_layout.addWidget(self.fields_rows_widget)
        self.column_layout.addWidget(self.fields_card)

        # Collapsed Advanced Technical Rules (progressive disclosure)
        self.adv_section = ExpandableSection("Advanced selectors and pagination rules")
        adv_grid = QGridLayout()
        adv_grid.setHorizontalSpacing(12)
        adv_grid.setVerticalSpacing(10)

        self.container_input = QLineEdit()
        self.container_input.setPlaceholderText("Repeating item selector or JSON list path (e.g. article.card or data.items)")
        self.container_input.textEdited.connect(self._sync_advanced_to_model)

        self.pag_mode_combo = QComboBox()
        for label, mode in (
            ("Single page or sitemap", "none"),
            ("Follow 'Next page' link", "next_selector"),
            ("Increment ?page= number", "page_param"),
            ("JSON API cursor", "json_cursor"),
        ):
            self.pag_mode_combo.addItem(label, mode)
        self.pag_mode_combo.currentIndexChanged.connect(self._sync_advanced_to_model)

        self.next_sel_input = QLineEdit()
        self.next_sel_input.setPlaceholderText("Next-page selector or JSON cursor path (e.g. a.next-page or pagination.next_cursor)")
        self.next_sel_input.textEdited.connect(self._sync_advanced_to_model)

        adv_grid.addWidget(QLabel("Record container"), 0, 0)
        adv_grid.addWidget(self.container_input, 0, 1)
        adv_grid.addWidget(QLabel("Pagination"), 1, 0)
        adv_grid.addWidget(self.pag_mode_combo, 1, 1)
        adv_grid.addWidget(QLabel("Next link / cursor"), 2, 0)
        adv_grid.addWidget(self.next_sel_input, 2, 1)
        self.adv_section.content_layout.addLayout(adv_grid)
        self.column_layout.addWidget(self.adv_section)

        self.action_row = PrimaryActionRow(
            "Preview sample data",
            "We'll test these fields on a small live sample before starting the full run.",
            icon_name="eye",
        )
        self.action_row.primary_btn.clicked.connect(lambda: self.vm.navigate("preview"))
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        self.site_selector.blockSignals(True)
        self.site_selector.clear()
        for entry in self.vm.websites:
            self.site_selector.addItem(entry.site_config.name)
        if self._selected_site_idx >= len(self.vm.websites):
            self._selected_site_idx = 0
        self.site_selector.setCurrentIndex(self._selected_site_idx)
        self.site_selector.blockSignals(False)
        self._render_active_site_fields()

    def _current_entry(self) -> DraftWebsiteEntry | None:
        if 0 <= self._selected_site_idx < len(self.vm.websites):
            return self.vm.websites[self._selected_site_idx]
        return None

    def _on_site_switched(self, idx: int) -> None:
        self._selected_site_idx = max(0, idx)
        self.discovery_note.setVisible(False)
        self._render_active_site_fields()

    def _render_active_site_fields(self) -> None:
        while self.fields_rows_layout.count():
            item = self.fields_rows_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        entry = self._current_entry()
        if entry is None:
            return
        sc = entry.site_config

        self.container_input.setText(sc.item_container_selector or "")
        modes = ["none", "next_selector", "page_param", "json_cursor"]
        p_idx = modes.index(sc.pagination.mode) if sc.pagination.mode in modes else 0
        self.pag_mode_combo.blockSignals(True)
        self.pag_mode_combo.setCurrentIndex(p_idx)
        self.pag_mode_combo.blockSignals(False)
        self.next_sel_input.setText(sc.pagination.next_selector or sc.pagination.json_next_path or "")

        type_choices = [
            ("Text", "str"),
            ("Decimal / Price", "float"),
            ("Whole number", "int"),
            ("Social count (K/M)", "compact_int"),
            ("Email", "email"),
            ("Phone", "phone"),
            ("Yes / No", "bool"),
            ("Date", "iso_date"),
            ("Web link", "url"),
        ]

        for f_idx, rule in enumerate(sc.fields):
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(8)

            name_ed = QLineEdit(rule.name)
            name_ed.setPlaceholderText("Column name")
            name_ed.setMaximumWidth(155)
            name_ed.textEdited.connect(lambda txt, r=rule: setattr(r, "name", txt.strip() or "field"))

            sel_ed = QLineEdit(rule.selector or "")
            sel_ed.setPlaceholderText("CSS selector or JSON field (e.g. h2.title)")
            sel_ed.textEdited.connect(lambda txt, r=rule: setattr(r, "selector", txt.strip() or None))

            t_combo = QComboBox()
            for lbl, code in type_choices:
                t_combo.addItem(lbl, code)
            c_i = next((i for i, (_, c) in enumerate(type_choices) if c == rule.field_type), 0)
            t_combo.setCurrentIndex(c_i)
            t_combo.currentIndexChanged.connect(
                lambda new_i, tc=t_combo, r=rule: setattr(r, "field_type", tc.itemData(new_i))
            )

            req_cb = QCheckBox("Required")
            req_cb.setChecked(rule.required)
            req_cb.toggled.connect(lambda checked, r=rule: setattr(r, "required", checked))

            del_btn = HeaderIconButton("trash", "Remove field")
            del_btn.clicked.connect(lambda _=False, idx=f_idx: self._delete_field(idx))

            row_l.addWidget(name_ed)
            row_l.addWidget(sel_ed, 1)
            row_l.addWidget(t_combo)
            row_l.addWidget(req_cb)
            row_l.addWidget(del_btn)
            self.fields_rows_layout.addWidget(row_w)

    def _apply_client_preset(self) -> None:
        self.vm.apply_client_14col_schema_preset(site_index=None)
        self.discovery_note.setText(
            "Applied exact 14-column profile schema (Source Website, City, Profile URL, Name, Email, Phone Number, "
            "Personal Website, OnlyFans Link, OnlyFans Likes, Instagram Link, Instagram Followers, Other Social Links, "
            "Other Profile Data, Date Scraped) across configured sources."
        )
        self.discovery_note.setVisible(True)
        self._render_active_site_fields()

    def _add_blank_field(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        next_num = len(entry.site_config.fields) + 1
        entry.site_config.fields.append(FieldRule(name=f"field_{next_num}", selector="", field_type="str", required=False))
        self.vm.preview_approved = False
        self._render_active_site_fields()

    def _delete_field(self, idx: int) -> None:
        entry = self._current_entry()
        if entry and len(entry.site_config.fields) > 1 and 0 <= idx < len(entry.site_config.fields):
            entry.site_config.fields.pop(idx)
            self.vm.preview_approved = False
            self._render_active_site_fields()

    def _sync_advanced_to_model(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        sc = entry.site_config
        sc.item_container_selector = self.container_input.text().strip() or None
        mode = self.pag_mode_combo.currentData()
        nxt = self.next_sel_input.text().strip() or None
        sc.pagination = PaginationRule(
            mode=mode,
            next_selector=nxt if mode == "next_selector" else None,
            json_next_path=nxt if mode == "json_cursor" else None,
        )
        self.vm.preview_approved = False

    def _run_assisted_discovery(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        self.suggest_btn.setEnabled(False)
        self.discovery_note.setText("Inspecting sample page structure...")
        self.discovery_note.setVisible(True)

        site_copy = entry.site_config.model_copy(deep=True)
        worker = AsyncServiceWorker(coro_factory=lambda: discover_fields_for_site(site_copy))

        def _on_done(sugg: DiscoveredMappingSuggestion) -> None:
            self.suggest_btn.setEnabled(True)
            self.discovery_note.setText(sugg.explanation)
            self.discovery_note.setVisible(True)
            if sugg.fields:
                entry.site_config.adapter_type = sugg.adapter_type  # type: ignore[assignment]
                entry.site_config.fetcher_type = sugg.fetcher_type  # type: ignore[assignment]
                entry.site_config.item_container_selector = sugg.item_container_selector
                entry.site_config.wait_for_selector = sugg.wait_for_selector
                entry.site_config.pagination = sugg.pagination
                entry.site_config.fields = sugg.fields
                key_names = [f.name for f in sugg.fields if f.name == "external_id"]
                entry.site_config.unique_key_fields = key_names or [sugg.fields[0].name]
                self.vm.preview_approved = False
                self._render_active_site_fields()

        def _on_err(exc: Exception) -> None:
            self.suggest_btn.setEnabled(True)
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened,
                fe.data_safety,
                fe.what_to_do_next,
                fe.technical_detail,
                fe.variant,
            )

        worker.succeeded.connect(_on_done)
        worker.failed.connect(_on_err)
        self._discover_worker = worker
        worker.start()


# ======================================================================
# SCREEN 4 — DATA PREVIEW
# ======================================================================
class DataPreviewScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=920, parent=parent)
        self.vm = vm
        self._preview_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "Here's a preview of what we found.",
            "Review a small live sample before processing the full dataset. A sample confirms your field setup — full quality is audited across the run.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        self.summary_card = RoomyCard(radius=14, padding=(20, 14, 20, 14))
        sum_row = QHBoxLayout()
        self.summary_lbl = QLabel("Collecting a live representative sample...")
        self.summary_lbl.setFont(theme.make_font(13, QFont.Weight.Medium))
        self.summary_pill = StatusPill("Sampling", "amber")
        self.retry_btn = SecondaryButton("Retry preview", icon_name="refresh")
        self.retry_btn.clicked.connect(self.run_preview)
        self.edit_fields_btn = SecondaryButton("Adjust fields", icon_name="sliders")
        self.edit_fields_btn.clicked.connect(lambda: self.vm.navigate("configure_fields"))

        sum_row.addWidget(self.summary_lbl, 1)
        sum_row.addWidget(self.summary_pill)
        sum_row.addWidget(self.retry_btn)
        sum_row.addWidget(self.edit_fields_btn)
        self.summary_card.body_layout.addLayout(sum_row)
        self.column_layout.addWidget(self.summary_card)

        self.table = QTableWidget(0, 0)
        self.table.setMinimumHeight(270)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self._open_clicked_url)
        self.column_layout.addWidget(self.table)

        # Optional column rename & visibility disclosure
        self.rename_section = ExpandableSection("Rename or hide output columns")
        self.rename_grid = QGridLayout()
        self.rename_grid.setHorizontalSpacing(12)
        self.rename_grid.setVerticalSpacing(8)
        self.rename_section.content_layout.addLayout(self.rename_grid)
        self.column_layout.addWidget(self.rename_section)

        self.action_row = PrimaryActionRow(
            "Looks good, continue",
            "Double-click any Source URL cell to inspect the original page in your browser.",
            icon_name="check",
        )
        self.action_row.primary_btn.clicked.connect(self._approve_and_continue)
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        if self.vm.preview_outcome is not None and self.vm.preview_outcome.rows:
            self._populate_outcome(self.vm.preview_outcome)
        else:
            self.run_preview()

    def run_preview(self) -> None:
        self.alert_card.clear_alert()
        self.summary_lbl.setText("Extracting a small sample from your configured websites...")
        self.summary_pill.set_status("Sampling", "amber")
        self.action_row.primary_btn.setEnabled(False)

        sites = [w.site_config.model_copy(deep=True) for w in self.vm.websites]
        worker = AsyncServiceWorker(coro_factory=lambda: extract_representative_preview(sites, max_records_per_site=5))

        def _done(res: PreviewBatchOutcome) -> None:
            self.vm.preview_outcome = res
            self._populate_outcome(res)

        def _err(exc: Exception) -> None:
            self.summary_pill.set_status("Needs review", "error")
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened,
                fe.data_safety,
                fe.what_to_do_next,
                fe.technical_detail,
                fe.variant,
            )

        worker.succeeded.connect(_done)
        worker.failed.connect(_err)
        self._preview_worker = worker
        worker.start()

    def _populate_outcome(self, outcome: PreviewBatchOutcome) -> None:
        rows = outcome.rows
        cols = outcome.detected_columns
        valid_cnt = sum(1 for r in rows if r.is_valid)
        warn_cnt = sum(1 for r in rows if r.warnings or r.missing_fields)
        dup_cnt = sum(1 for r in rows if r.is_duplicate)

        if not rows:
            self.summary_lbl.setText("No records matched the current extraction rules.")
            self.summary_pill.set_status("0 sample rows", "error")
            self.action_row.primary_btn.setEnabled(False)
            if outcome.notes:
                self.alert_card.show_friendly_error(
                    what_happened="We couldn't find matching records on the sample page.",
                    data_safety="No extraction has been started.",
                    what_to_do_next=" ".join(outcome.notes) + " Click Adjust fields to refine your column rules.",
                    variant="amber",
                )
            self.table.setRowCount(0)
            return

        self.summary_lbl.setText(
            f"Found {len(rows)} sample rows across {outcome.total_pages_probed} probed page(s) · "
            f"{valid_cnt} valid · {warn_cnt} with missing/warning notes · {dup_cnt} duplicate(s)"
        )
        self.summary_pill.set_status("Sample ready", "success" if valid_cnt > 0 else "amber")
        self.action_row.primary_btn.setEnabled(valid_cnt > 0)

        active_cols = [c for c in cols if self.vm.column_mapping.get(c, c) != ""]
        headers = [
            "Website",
            *[self.vm.column_mapping.get(c, c) for c in active_cols],
            "Validation",
            "Source URL",
        ]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))

        for r_idx, sample in enumerate(rows):
            self.table.setItem(r_idx, 0, QTableWidgetItem(sample.site_name))
            for c_offset, fname in enumerate(active_cols):
                val = sample.data.get(fname)
                disp = "— (missing)" if val is None else str(val)
                cell = QTableWidgetItem(disp)
                if val is None:
                    cell.setForeground( Qt.GlobalColor.gray )
                self.table.setItem(r_idx, 1 + c_offset, cell)

            if sample.is_duplicate:
                v_text = "Duplicate"
            elif not sample.is_valid:
                v_text = "Invalid: " + ", ".join(sample.warnings[:2])
            elif sample.warnings:
                v_text = "Note: " + ", ".join(sample.warnings[:1])
            else:
                v_text = "Valid"
            self.table.setItem(r_idx, 1 + len(active_cols), QTableWidgetItem(v_text))
            self.table.setItem(r_idx, 2 + len(active_cols), QTableWidgetItem(sample.source_url))

        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self._rebuild_rename_controls(cols)

    def _rebuild_rename_controls(self, cols: list[str]) -> None:
        while self.rename_grid.count():
            item = self.rename_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for i, col in enumerate(cols):
            cb = QCheckBox(col)
            current_label = self.vm.column_mapping.get(col, col)
            cb.setChecked(current_label != "")
            ed = QLineEdit(current_label if current_label != "" else col)
            ed.setPlaceholderText("Output column header")

            def _apply_col(c_name: str = col, box: QCheckBox = cb, line: QLineEdit = ed) -> None:
                if not box.isChecked():
                    self.vm.column_mapping[c_name] = ""
                else:
                    self.vm.column_mapping[c_name] = line.text().strip() or c_name
                if self.vm.preview_outcome:
                    self._populate_outcome(self.vm.preview_outcome)

            cb.toggled.connect(lambda _=False, fn=_apply_col: fn())
            ed.editingFinished.connect(_apply_col)
            self.rename_grid.addWidget(cb, i, 0)
            self.rename_grid.addWidget(ed, i, 1)

    def _open_clicked_url(self, row: int, col: int) -> None:
        item = self.table.item(row, col)
        if item and item.text().startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(item.text()))

    def _approve_and_continue(self) -> None:
        self.vm.preview_approved = True
        self.vm.navigate("destination")


# ======================================================================
# SCREEN 5 — OUTPUT DESTINATION
# ======================================================================
class OutputDestinationScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_show_diagnostics: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._conn_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "Where should your data go?",
            "Send organized rows directly to Google Sheets, or export clean Excel and CSV files on your computer.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        dest_card = RoomyCard()
        self.rb_sheets = QRadioButton("Google Sheets — Organized worksheets per website + quality summary")
        self.rb_xlsx = QRadioButton("Excel Workbook (.xlsx) — Multi-tab spreadsheet saved locally")
        self.rb_csv = QRadioButton("CSV File (.csv) — Universal comma-separated spreadsheet")
        self.rb_sqlite = QRadioButton("Local Database Only — Keep in DataHarvest Pro's built-in explorer")

        for rb, code in (
            (self.rb_sheets, "google_sheets"),
            (self.rb_xlsx, "xlsx"),
            (self.rb_csv, "csv"),
            (self.rb_sqlite, "sqlite"),
        ):
            rb.setFont(theme.make_font(14, QFont.Weight.Medium))
            rb.toggled.connect(lambda checked, c=code: self._on_dest_toggled(c, checked))
            dest_card.body_layout.addWidget(rb)
        self.column_layout.addWidget(dest_card)

        # Guided Google Sheets Setup Card
        self.sheets_setup_card = RoomyCard(radius=16, padding=(22, 18, 22, 18))
        s_top = QHBoxLayout()
        s_title = QLabel("Google Sheets setup")
        s_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.sheets_status_pill = StatusPill("Setup optional in Demo", "neutral")
        s_top.addWidget(s_title)
        s_top.addStretch(1)
        s_top.addWidget(self.sheets_status_pill)
        self.sheets_setup_card.body_layout.addLayout(s_top)

        self.plain_help_lbl = QLabel(
            "How it works: Choose a Google Cloud Service Account JSON key file on your PC and share your target "
            "Google Sheet with that service account's email address. Existing unrelated tabs and rows are never overwritten."
        )
        self.plain_help_lbl.setWordWrap(True)
        self.plain_help_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        self.sheets_setup_card.body_layout.addWidget(self.plain_help_lbl)

        cred_row = QHBoxLayout()
        self.cred_input = QLineEdit()
        self.cred_input.setPlaceholderText("Google Service Account JSON file path (stored outside project)")
        browse_btn = SecondaryButton("Choose key file...", icon_name="folder")
        browse_btn.clicked.connect(self._browse_credentials)
        cred_row.addWidget(self.cred_input, 1)
        cred_row.addWidget(browse_btn)
        self.sheets_setup_card.body_layout.addLayout(cred_row)

        sheet_row = QHBoxLayout()
        self.sheet_id_input = QLineEdit()
        self.sheet_id_input.setPlaceholderText("Paste Google Sheet URL or Spreadsheet ID")
        self.sheet_id_input.textEdited.connect(self._on_sheet_input_edited)
        self.test_conn_btn = SecondaryButton("Test connection", icon_name="check")
        self.test_conn_btn.clicked.connect(self._test_sheets_connection)
        sheet_row.addWidget(self.sheet_id_input, 1)
        sheet_row.addWidget(self.test_conn_btn)
        self.sheets_setup_card.body_layout.addLayout(sheet_row)

        ws_row = QHBoxLayout()
        ws_lbl = QLabel("Target worksheet:")
        ws_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12.5px;")
        self.worksheet_combo = QComboBox()
        self.worksheet_combo.setEditable(True)
        self.worksheet_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.worksheet_combo.lineEdit() is not None:
            self.worksheet_combo.lineEdit().setPlaceholderText(
                "Auto per-source tab (or select / type a worksheet name to create)"
            )
        self.worksheet_combo.currentTextChanged.connect(
            lambda txt: setattr(self.vm, "target_worksheet_name", txt.strip())
        )
        ws_row.addWidget(ws_lbl)
        ws_row.addWidget(self.worksheet_combo, 1)
        self.sheets_setup_card.body_layout.addLayout(ws_row)

        self.sync_timing_combo = QComboBox()
        self.sync_timing_combo.addItem("Synchronize after extraction completes (Recommended)", False)
        self.sync_timing_combo.addItem("Synchronize continuously during extraction", True)
        self.sync_timing_combo.currentIndexChanged.connect(
            lambda _: setattr(self.vm, "sync_during_extraction", bool(self.sync_timing_combo.currentData()))
        )
        self.sheets_setup_card.body_layout.addWidget(self.sync_timing_combo)

        self.sheets_guide_section = ExpandableSection("How to get a Google Cloud key and share your sheet")
        guide_lbl = QLabel(
            "1. Open Google Cloud Console → APIs & Services → Enable 'Google Sheets API'.\n"
            "2. Go to IAM & Admin → Service Accounts → Create a Service Account → Keys → Add Key (JSON).\n"
            "3. Save the downloaded .json file in a private folder on your PC (never commit it to GitHub).\n"
            "4. Open your target Google Sheet → Share → paste the Service Account client_email as Editor.\n"
            "5. Select the JSON file above, paste the Sheet URL, and click Test connection to load tabs."
        )
        guide_lbl.setWordWrap(True)
        guide_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px;")
        self.sheets_guide_section.content_layout.addWidget(guide_lbl)
        self.sheets_setup_card.body_layout.addWidget(self.sheets_guide_section)
        self.column_layout.addWidget(self.sheets_setup_card)

        self.action_row = PrimaryActionRow(
            "Continue",
            "Existing rows in your spreadsheet are preserved using stable record IDs.",
        )
        self.action_row.primary_btn.clicked.connect(self._save_and_continue)
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        self.alert_card.clear_alert()
        mapping = {
            "google_sheets": self.rb_sheets,
            "xlsx": self.rb_xlsx,
            "csv": self.rb_csv,
            "sqlite": self.rb_sqlite,
        }
        rb = mapping.get(self.vm.destination_type, self.rb_csv)
        rb.setChecked(True)
        self.cred_input.setText(self.vm.credentials_path)
        self.sheet_id_input.setText(self.vm.spreadsheet_id)
        self.worksheet_combo.setCurrentText(self.vm.target_worksheet_name)
        self.sheets_setup_card.setVisible(self.vm.destination_type == "google_sheets")

        if self.vm.demo_mode:
            self.sheets_status_pill.set_status("Demo simulation active", "amber")
            self.plain_help_lbl.setText(
                "Demo Mode is active: synchronization runs against a safe local simulated workbook without touching real Google Sheets."
            )
        elif has_configured_google_credentials(explicit_path=self.vm.credentials_path or None):
            self.sheets_status_pill.set_status("Credentials ready", "success")
            self.plain_help_lbl.setText(
                "Service Account key loaded. Paste your Google Sheet URL or ID and click Test connection to verify live access."
            )
        else:
            self.sheets_status_pill.set_status("Credentials required", "amber")
            self.plain_help_lbl.setText(
                "Select a Google Cloud Service Account JSON key file on your PC and share your target Google Sheet "
                "with the service account email as Editor — or choose Excel (.xlsx) / CSV above for local delivery."
            )

    def _on_dest_toggled(self, code: str, checked: bool) -> None:
        if checked:
            self.vm.destination_type = code
            self.sheets_setup_card.setVisible(code == "google_sheets")

    def _browse_credentials(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Google Service Account JSON Key",
            str(Path.home()),
            "JSON Credentials (*.json)",
        )
        if file_path:
            self.cred_input.setText(file_path)
            self.vm.save_settings({"credentials_file_path": file_path})
            self.refresh()

    def _on_sheet_input_edited(self, text: str) -> None:
        self.vm.spreadsheet_id = extract_spreadsheet_id(text)

    def _test_sheets_connection(self) -> None:
        self.alert_card.clear_alert()
        self.vm.spreadsheet_id = extract_spreadsheet_id(self.sheet_id_input.text())
        if self.cred_input.text().strip():
            self.vm.save_settings({"credentials_file_path": self.cred_input.text().strip()})

        self.test_conn_btn.setEnabled(False)
        self.sheets_status_pill.set_status("Checking...", "amber")

        cfg = self.vm.build_platform_config()
        worker = AsyncServiceWorker(
            coro_factory=lambda: check_sheets_preflight(
                cfg,
                demo_mode=self.vm.demo_mode,
                destination_type="google_sheets",
                credentials_path=self.vm.credentials_path or None,
                spreadsheet_id=self.vm.spreadsheet_id or None,
            )
        )

        def _done(chk: SheetsPreflightCheck) -> None:
            self.test_conn_btn.setEnabled(True)
            if chk.status == "PASS":
                mode_tag = " (Simulated Demo)" if self.vm.demo_mode else " (Live Google Sheets API v4)"
                self.sheets_status_pill.set_status("Verified", "success")
                if chk.existing_tabs:
                    cur_ws = self.worksheet_combo.currentText().strip()
                    self.worksheet_combo.blockSignals(True)
                    self.worksheet_combo.clear()
                    self.worksheet_combo.addItem("")
                    for tab_name in chk.existing_tabs:
                        self.worksheet_combo.addItem(tab_name)
                    if cur_ws:
                        self.worksheet_combo.setCurrentText(cur_ws)
                    self.worksheet_combo.blockSignals(False)
                self.alert_card.show_friendly_error(
                    what_happened="Connection verified" + mode_tag,
                    data_safety=chk.summary,
                    what_to_do_next="Select an existing worksheet or type a new tab name, then click Continue.",
                    variant="success",
                )
            else:
                self.sheets_status_pill.set_status("Needs attention", "error")
                self.alert_card.show_friendly_error(
                    what_happened="Google Sheets live connection is not ready yet.",
                    data_safety=chk.summary,
                    what_to_do_next="Select a valid Service Account JSON key + share your Google Sheet, or choose Excel (.xlsx) / CSV.",
                    technical_detail=chk.error_detail or "",
                    variant="amber",
                )

        def _err(exc: Exception) -> None:
            self.test_conn_btn.setEnabled(True)
            self.sheets_status_pill.set_status("Error", "error")
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.succeeded.connect(_done)
        worker.failed.connect(_err)
        self._conn_worker = worker
        worker.start()

    def _save_and_continue(self) -> None:
        self.vm.spreadsheet_id = extract_spreadsheet_id(self.sheet_id_input.text())
        self.vm.target_worksheet_name = self.worksheet_combo.currentText().strip()
        if self.vm.is_import_workflow:
            self.vm.navigate("results")
        else:
            self.vm.navigate("review")


# ======================================================================
# SCREEN 6 — PREFLIGHT VALIDATION, REVIEW & CONFIRM
# ======================================================================
class ReviewConfirmScreen(CenteredStage):
    def __init__(
        self,
        vm: AppViewModel,
        on_start_extraction: Callable[[], None],
        on_show_diagnostics: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(max_width=theme.CONTENT_MAX_WIDTH, parent=parent)
        self.vm = vm
        self._on_start_extraction = on_start_extraction
        self._preflight_worker: AsyncServiceWorker | None = None

        self.header = ScreenHeader(
            "Preflight check — ready when you are.",
            "We verify robots.txt rules, live network latency, PII safeguards, storage space, and output readiness before starting.",
        )
        self.column_layout.addWidget(self.header)

        self.alert_card = FriendlyAlertCard(on_show_diagnostics=on_show_diagnostics)
        self.column_layout.addWidget(self.alert_card)

        # Live Preflight Validation Card
        self.preflight_card = RoomyCard(radius=16, padding=(22, 18, 22, 18))
        pf_head = QHBoxLayout()
        pf_title = QLabel("Live preflight validation")
        pf_title.setFont(theme.make_font(15, QFont.Weight.DemiBold))
        self.preflight_pill = StatusPill("Checking...", "amber")
        self.rerun_preflight_btn = SecondaryButton("Re-run preflight", icon_name="refresh")
        self.rerun_preflight_btn.clicked.connect(self.run_preflight)
        self.switch_xlsx_btn = SecondaryButton("Switch to Excel (.xlsx)", icon_name="folder")
        self.switch_xlsx_btn.setVisible(False)
        self.switch_xlsx_btn.clicked.connect(self._switch_to_xlsx_fallback)
        pf_head.addWidget(pf_title)
        pf_head.addStretch(1)
        pf_head.addWidget(self.preflight_pill)
        pf_head.addWidget(self.switch_xlsx_btn)
        pf_head.addWidget(self.rerun_preflight_btn)
        self.preflight_card.body_layout.addLayout(pf_head)

        self.preflight_rows_layout = QVBoxLayout()
        self.preflight_rows_layout.setSpacing(6)
        self.preflight_card.body_layout.addLayout(self.preflight_rows_layout)
        self.column_layout.addWidget(self.preflight_card)

        # Configuration & Realistic Estimate Summary Card
        self.summary_card = RoomyCard()
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(10)
        self.summary_card.body_layout.addLayout(self.rows_layout)
        self.column_layout.addWidget(self.summary_card)

        self.action_row = PrimaryActionRow(
            "Start extraction",
            "You can pause anytime. Your progress is saved.",
            icon_name="play",
        )
        self.action_row.primary_btn.clicked.connect(self._on_start_extraction)
        self.column_layout.addWidget(self.action_row)
        self.column_layout.addStretch(1)

    def refresh(self) -> None:
        self.alert_card.clear_alert()
        self.switch_xlsx_btn.setVisible(False)
        self._render_summary_rows(preflight=None)
        self.run_preflight()

    def run_preflight(self) -> None:
        self.alert_card.clear_alert()
        self.preflight_pill.set_status("Checking...", "amber")
        self.rerun_preflight_btn.setEnabled(False)
        self.action_row.primary_btn.setEnabled(False)
        self._clear_layout(self.preflight_rows_layout)

        wait_lbl = QLabel("Running live robots.txt, network latency, storage, and destination checks...")
        wait_lbl.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12.5px;")
        self.preflight_rows_layout.addWidget(wait_lbl)

        cfg = self.vm.build_platform_config()
        worker = AsyncServiceWorker(
            coro_factory=lambda: run_preflight_validation(
                cfg,
                demo_mode=self.vm.demo_mode,
                destination_type=self.vm.destination_type,
                credentials_path=self.vm.credentials_path or None,
                spreadsheet_id=self.vm.spreadsheet_id or None,
                sample_probes=1,
            )
        )

        def _done(report: PreflightReport) -> None:
            self.rerun_preflight_btn.setEnabled(True)
            self.vm.last_preflight_report = report
            self._apply_preflight_report(report)

        def _err(exc: Exception) -> None:
            self.rerun_preflight_btn.setEnabled(True)
            self.preflight_pill.set_status("Check failed", "error")
            fe = self.vm.raise_friendly_error(exc)
            self.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.succeeded.connect(_done)
        worker.failed.connect(_err)
        self._preflight_worker = worker
        worker.start()

    def _apply_preflight_report(self, report: PreflightReport) -> None:
        self._clear_layout(self.preflight_rows_layout)
        self._render_summary_rows(preflight=report)

        if report.overall_status == "READY":
            self.preflight_pill.set_status("All checks passed", "success")
        elif report.overall_status == "READY_WITH_WARNINGS":
            self.preflight_pill.set_status("Ready with notes", "amber")
        else:
            self.preflight_pill.set_status("Blocked", "error")

        for src in report.sources:
            variant = "success" if src.status == "PASS" else ("amber" if src.status == "WARN" else "error")
            self._add_preflight_row(src.site_name, src.summary, src.status, variant)

        sh = report.sheets
        sh_var = "success" if sh.status in {"PASS", "NOT_APPLICABLE"} else ("amber" if sh.status == "WARN" else "error")
        self._add_preflight_row(
            f"Destination ({sh.destination_type.upper()})",
            sh.summary,
            "READY" if sh.status == "NOT_APPLICABLE" else sh.status,
            sh_var,
        )

        st = report.storage
        st_var = "success" if st.status == "PASS" else ("amber" if st.status == "WARN" else "error")
        self._add_preflight_row("Local SQLite WAL Storage", st.summary, st.status, st_var)

        self.action_row.primary_btn.setEnabled(report.can_start)
        only_sheets_blocked = (
            not report.can_start
            and report.sheets.status == "BLOCKED"
            and report.storage.status != "BLOCKED"
            and any(s.status != "BLOCKED" for s in report.sources)
        )
        self.switch_xlsx_btn.setVisible(only_sheets_blocked)

        if not report.can_start and report.blockers:
            self.alert_card.show_friendly_error(
                what_happened="Preflight validation found a blocker before starting.",
                data_safety="No pages have been requested for extraction yet.",
                what_to_do_next=" ".join(report.blockers[:2]),
                technical_detail="\n".join(report.blockers),
                variant="amber" if only_sheets_blocked else "error",
            )

    def _add_preflight_row(self, title: str, detail: str, pill_text: str, variant: str) -> None:
        row_w = QWidget()
        row_l = QHBoxLayout(row_w)
        row_l.setContentsMargins(0, 3, 0, 3)
        row_l.setSpacing(10)
        t_col = QVBoxLayout()
        t_col.setSpacing(1)
        t_lbl = QLabel(title)
        t_lbl.setFont(theme.make_font(13, QFont.Weight.DemiBold))
        d_lbl = QLabel(detail)
        d_lbl.setWordWrap(True)
        d_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px;")
        t_col.addWidget(t_lbl)
        t_col.addWidget(d_lbl)
        row_l.addLayout(t_col, 1)
        row_l.addWidget(StatusPill(pill_text, variant), 0, Qt.AlignmentFlag.AlignTop)
        self.preflight_rows_layout.addWidget(row_w)

    def _switch_to_xlsx_fallback(self) -> None:
        self.vm.destination_type = "xlsx"
        self.run_preflight()

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _render_summary_rows(self, preflight: PreflightReport | None) -> None:
        self._clear_layout(self.rows_layout)
        est = self.vm.compute_review_estimates()
        dest_labels = {
            "google_sheets": f"Google Sheets ({self.vm.spreadsheet_id or 'Not set'})",
            "xlsx": "Excel Workbook (.xlsx)",
            "csv": "CSV File (.csv)",
            "sqlite": "Local SQLite Database",
        }
        pages_str = (
            f"~{est['estimated_pages']:,} pages (Estimated)"
            if est["estimated_pages"] is not None
            else "Indeterminate — pages will be discovered automatically as pagination links are followed"
        )
        recs_str = (
            f"~{est['estimated_records']:,} records (Estimated)"
            if est["estimated_records"] is not None
            else "Indeterminate until discovery finishes"
        )

        if preflight and preflight.aggregate_permitted_rps:
            obs_pace = f"{preflight.aggregate_permitted_rps:.2f} pages/sec (Observed RTT: {preflight.observed_median_rtt_ms:.0f} ms)"
            if preflight.estimated_runtime_expected_s is not None:
                secs = int(max(1, round(preflight.estimated_runtime_expected_s)))
                hrs, rem = divmod(secs, 3600)
                mins, rem_s = divmod(rem, 60)
                dur_txt = f"{hrs}h {mins}m" if hrs else (f"{mins}m {rem_s}s" if mins else f"{rem_s}s")
                rt_str = f"~{dur_txt} at {obs_pace}"
            else:
                rt_str = f"Indeterminate total · Permitted live pace: {obs_pace}"
        elif est["estimated_runtime_s"] is not None:
            secs = int(max(1, round(est["estimated_runtime_s"])))
            mins, rem_s = divmod(secs, 60)
            rt_str = f"~{mins}m {rem_s}s (Estimated at {est['effective_rps']} pages/sec)" if mins else f"~{rem_s}s (Estimated)"
        else:
            rt_str = "Indeterminate until preflight / initial pages complete"

        res_str = (
            "Lightweight HTTP + headless Chromium only for JS-rendered pages"
            if est["uses_browser"]
            else "Lightweight HTTP only (low CPU and memory footprint)"
        )

        items = [
            ("Project", self.vm.project_name + (" (Synthetic Demo)" if self.vm.demo_mode else "")),
            ("Websites configured (Measured)", f"{est['websites_count']} website(s)"),
            ("Required fields (Configured)", ", ".join(est["required_fields"]) or "None marked required"),
            ("Estimated pages", pages_str),
            ("Estimated records", recs_str),
            ("Output destination", dest_labels.get(self.vm.destination_type, self.vm.destination_type)),
            ("Realistic runtime estimate", rt_str),
            ("Resource profile", res_str),
        ]

        for label, value in items:
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 2, 0, 2)
            k_lbl = QLabel(label)
            k_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
            k_lbl.setMinimumWidth(210)
            v_lbl = QLabel(value)
            v_lbl.setFont(theme.make_font(13, QFont.Weight.DemiBold))
            v_lbl.setWordWrap(True)
            row_l.addWidget(k_lbl, 0, Qt.AlignmentFlag.AlignTop)
            row_l.addWidget(v_lbl, 1)
            self.rows_layout.addWidget(row_w)
