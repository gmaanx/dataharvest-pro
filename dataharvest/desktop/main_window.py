"""Main desktop window shell orchestrating navigation, screen transitions, workers, and close protection."""

from __future__ import annotations

import ctypes
import os
import uuid
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dataharvest.desktop import theme
from dataharvest.desktop.components import (
    GhostLinkButton,
    HeaderIconButton,
    PrimaryButton,
    SecondaryButton,
    StatusPill,
)
from dataharvest.desktop.icons import render_brand_icon, render_brand_pixmap
from dataharvest.desktop.screens_execution import (
    CompletionScreen,
    ExtractionProgressScreen,
    ResultsReviewScreen,
)
from dataharvest.desktop.screens_intake import ImportDataScreen
from dataharvest.desktop.screens_setup import (
    AddWebsitesScreen,
    ConfigureExtractionScreen,
    DataPreviewScreen,
    OutputDestinationScreen,
    ReviewConfirmScreen,
    WelcomeScreen,
)
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.desktop.views_secondary import (
    DataExplorerView,
    ProjectHistoryView,
    SettingsView,
    TextInspectionDialog,
)
from dataharvest.desktop.workers import AsyncServiceWorker, ExtractionRunWorker
from dataharvest.pipeline import PipelineRunSummary


_BACK_MAP = {
    "add_websites": "welcome",
    "import_data": "welcome",
    "configure_fields": "add_websites",
    "preview": "configure_fields",
    "destination": "preview",
    "review": "destination",
    "results": "progress",
    "completion": "results",
    "explorer": "welcome",
    "history": "welcome",
    "settings": "welcome",
}


def apply_windows_dark_titlebar(hwnd: int) -> None:
    """Enable Windows 10/11 immersive dark title bar while keeping native Aero Snap and DPI behavior."""
    if os.name != "nt":
        return
    try:
        value = ctypes.c_int(1)
        # Attribute 20 = DWMWA_USE_IMMERSIVE_DARK_MODE on Windows 10 20H1+ and Windows 11
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_int(20),
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
    except Exception:
        pass


class MainWindow(QMainWindow):
    """Minimalist Roomy-inspired desktop utility window for DataHarvest Pro."""

    def __init__(self, vm: AppViewModel) -> None:
        super().__init__()
        self.vm = vm
        self._run_worker: ExtractionRunWorker | None = None
        self._aux_worker: AsyncServiceWorker | None = None
        self._current_screen_key = "welcome"
        self._previous_workflow_key = "welcome"
        self._force_close = False

        self.setWindowTitle("DataHarvest Pro")
        self.setWindowIcon(render_brand_icon())
        self.resize(1120, 740)
        self.setMinimumSize(780, 560)

        central = QWidget()
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Minimal Top Identity & Utility Bar (No sidebar, no tab bar clutter)
        top_bar = QWidget()
        top_bar.setFixedHeight(48)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(22, 8, 20, 4)
        top_layout.setSpacing(10)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(render_brand_pixmap(22))
        logo_lbl.setFixedSize(22, 22)

        brand_btn = GhostLinkButton("DataHarvest Pro")
        brand_btn.setFont(theme.make_font(13, QFont.Weight.DemiBold))
        brand_btn.setStyleSheet(
            f"QPushButton {{ color: {theme.TEXT_PRIMARY}; background: transparent; border: none; padding: 2px 4px; }}"
        )
        brand_btn.clicked.connect(lambda: self.navigate_to("welcome"))

        self.back_btn = GhostLinkButton("Back", icon_name="arrow_left")
        self.back_btn.setVisible(False)
        self.back_btn.clicked.connect(self._go_back)

        self.demo_badge = StatusPill("Demo Mode · Synthetic Data", "amber")
        self.demo_badge.setVisible(self.vm.demo_mode)

        self.explorer_nav_btn = HeaderIconButton("sheet", "Data Explorer")
        self.explorer_nav_btn.clicked.connect(lambda: self.navigate_to("explorer"))

        self.history_nav_btn = HeaderIconButton("history", "Previous Projects")
        self.history_nav_btn.clicked.connect(lambda: self.navigate_to("history"))

        self.settings_nav_btn = HeaderIconButton("gear", "Settings")
        self.settings_nav_btn.clicked.connect(lambda: self.navigate_to("settings"))

        top_layout.addWidget(logo_lbl)
        top_layout.addWidget(brand_btn)
        top_layout.addSpacing(8)
        top_layout.addWidget(self.back_btn)
        top_layout.addWidget(self.demo_badge)
        top_layout.addStretch(1)
        top_layout.addWidget(self.explorer_nav_btn)
        top_layout.addWidget(self.history_nav_btn)
        top_layout.addWidget(self.settings_nav_btn)

        root_layout.addWidget(top_bar)

        # Stacked Screen Stage
        self.stack = QStackedWidget()
        root_layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self._screens: dict[str, QWidget] = {
            "welcome": WelcomeScreen(
                vm=self.vm,
                on_start_demo=self.launch_interactive_demo,
                on_resume_run=self.resume_existing_run_by_id,
            ),
            "add_websites": AddWebsitesScreen(vm=self.vm, on_show_diagnostics=self.show_diagnostics_dialog),
            "import_data": ImportDataScreen(vm=self.vm, on_show_diagnostics=self.show_diagnostics_dialog),
            "configure_fields": ConfigureExtractionScreen(
                vm=self.vm,
                on_show_diagnostics=self.show_diagnostics_dialog,
            ),
            "preview": DataPreviewScreen(vm=self.vm, on_show_diagnostics=self.show_diagnostics_dialog),
            "destination": OutputDestinationScreen(vm=self.vm, on_show_diagnostics=self.show_diagnostics_dialog),
            "review": ReviewConfirmScreen(
                vm=self.vm,
                on_start_extraction=self.start_full_extraction,
                on_show_diagnostics=self.show_diagnostics_dialog,
            ),
            "progress": ExtractionProgressScreen(
                vm=self.vm,
                on_retry_resume=self.resume_current_paused_extraction,
                on_show_diagnostics=self.show_diagnostics_dialog,
                on_retry_failed=self.retry_failed_pages_only,
            ),
            "results": ResultsReviewScreen(
                vm=self.vm,
                on_retry_failed=self.retry_failed_pages_only,
                on_deliver_and_complete=self.deliver_and_finish,
                on_open_report_dialog=self.show_quality_report_dialog,
                on_show_diagnostics=self.show_diagnostics_dialog,
            ),
            "completion": CompletionScreen(
                vm=self.vm,
                on_open_report_dialog=self.show_quality_report_dialog,
            ),
            "explorer": DataExplorerView(vm=self.vm, on_retry_failed=self.retry_failed_pages_only),
            "history": ProjectHistoryView(vm=self.vm, on_run_incremental=self.run_incremental_for_project),
            "settings": SettingsView(vm=self.vm, on_open_diagnostics=self.show_diagnostics_dialog),
        }

        for widget in self._screens.values():
            self.stack.addWidget(widget)

        self.stack.setObjectName("MainScreenStack")
        self.stack.setStyleSheet(f"QStackedWidget#MainScreenStack {{ background-color: {theme.BG_WINDOW}; }}")
        self.vm.screen_changed.connect(self.navigate_to)
        self.navigate_to("welcome", animate=False)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_windows_dark_titlebar(int(self.winId()))

    def navigate_to(self, screen_key: str, animate: bool = True) -> None:
        if screen_key not in self._screens:
            return
        if self._current_screen_key not in {"explorer", "history", "settings"}:
            self._previous_workflow_key = self._current_screen_key

        self._current_screen_key = screen_key
        self.demo_badge.setVisible(self.vm.demo_mode)
        self.back_btn.setVisible(screen_key not in {"welcome", "progress"})

        target = self._screens[screen_key]
        if hasattr(target, "refresh"):
            target.refresh()  # type: ignore[attr-defined]
        self.stack.setCurrentWidget(target)
        if hasattr(target, "play_entrance_transition"):
            target.play_entrance_transition(animate=bool(animate and not self.vm.reduced_motion))  # type: ignore[attr-defined]
        target.update()
        self.stack.update()

    def _go_back(self) -> None:
        if self._current_screen_key in {"explorer", "history", "settings"}:
            self.navigate_to(self._previous_workflow_key or "welcome")
            return
        if self._current_screen_key == "results" and self.vm.is_import_workflow:
            self.navigate_to("import_data")
            return
        if self._current_screen_key == "destination" and self.vm.is_import_workflow:
            self.navigate_to("results")
            return
        prev = _BACK_MAP.get(self._current_screen_key, "welcome")
        self.navigate_to(prev)

    # ------------------------------------------------------------------
    # Extraction Workflow Actions (Strictly Non-Blocking via QThreads)
    # ------------------------------------------------------------------
    def launch_interactive_demo(self) -> None:
        worker = AsyncServiceWorker(coro_factory=self.vm.prepare_demo_environment)

        def _ready(_: Any) -> None:
            self.demo_badge.setVisible(True)
            self.navigate_to("preview")

        worker.succeeded.connect(_ready)
        worker.failed.connect(self.vm.raise_friendly_error)
        self._aux_worker = worker
        worker.start()

    def start_full_extraction(self, incremental: bool = True) -> None:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        self.vm.active_run_id = run_id
        self.vm.persist_current_project(status="RUNNING")
        cfg = self.vm.build_platform_config()

        self.navigate_to("progress")
        self.vm.begin_progress_polling(run_id)
        self._spawn_extraction_worker(cfg=cfg, run_id=run_id, resume=False, incremental=incremental)

    def resume_existing_run_by_id(self, run_id: str) -> None:
        stored_sites = self.vm.storage.load_site_configs()
        if stored_sites and not self.vm.websites:
            from dataharvest.desktop.viewmodel import DraftWebsiteEntry

            self.vm.websites = [DraftWebsiteEntry(site_config=s) for s in stored_sites]

        self.vm.active_run_id = run_id
        self.vm.storage.send_control_signal(run_id, "RUN")
        cfg = self.vm.build_platform_config()

        self.navigate_to("progress")
        self.vm.begin_progress_polling(run_id)
        self._spawn_extraction_worker(cfg=cfg, run_id=run_id, resume=True, incremental=True)

    def resume_current_paused_extraction(self) -> None:
        if not self.vm.active_run_id:
            return
        self.vm.resume_active_run()
        if self._run_worker is None or not self._run_worker.isRunning():
            cfg = self.vm.build_platform_config()
            self._spawn_extraction_worker(cfg=cfg, run_id=self.vm.active_run_id, resume=True, incremental=True)

    def retry_failed_pages_only(self) -> None:
        if not self.vm.active_run_id:
            return
        requeued = self.vm.queue.requeue_failed_pages(self.vm.active_run_id, include_policy_blocked=False)
        if requeued <= 0:
            return
        self.vm.storage.send_control_signal(self.vm.active_run_id, "RUN")
        cfg = self.vm.build_platform_config()
        self.navigate_to("progress")
        self.vm.begin_progress_polling(self.vm.active_run_id)
        self._spawn_extraction_worker(cfg=cfg, run_id=self.vm.active_run_id, resume=True, incremental=True)

    def run_incremental_for_project(self, project_row: dict[str, Any]) -> None:
        self.vm.load_saved_project(project_row)
        self.start_full_extraction(incremental=True)

    def _spawn_extraction_worker(self, cfg, run_id: str, resume: bool, incremental: bool) -> None:
        worker = ExtractionRunWorker(config=cfg, run_id=run_id, resume=resume, incremental=incremental)

        def _finished(summary: PipelineRunSummary) -> None:
            self.vm.stop_progress_polling()
            self.vm.persist_current_project(status=summary.final_status)
            if summary.final_status == "COMPLETED":
                self.navigate_to("results")

        def _failed(exc: Exception) -> None:
            self.vm.stop_progress_polling()
            fe = self.vm.raise_friendly_error(exc)
            prog_screen: ExtractionProgressScreen = self._screens["progress"]  # type: ignore[assignment]
            prog_screen.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.completed.connect(_finished)
        worker.failed.connect(_failed)
        self._run_worker = worker
        worker.start()

    def deliver_and_finish(self) -> None:
        worker = AsyncServiceWorker(sync_fn=self.vm.execute_output_delivery)

        def _delivered(summary_msg: str) -> None:
            self.vm.persist_current_project(status="COMPLETED")
            comp: CompletionScreen = self._screens["completion"]  # type: ignore[assignment]
            comp.delivery_summary_text = summary_msg
            self.navigate_to("completion")

        def _err(exc: Exception) -> None:
            fe = self.vm.raise_friendly_error(exc)
            res_screen: ResultsReviewScreen = self._screens["results"]  # type: ignore[assignment]
            res_screen.alert_card.show_friendly_error(
                fe.what_happened, fe.data_safety, fe.what_to_do_next, fe.technical_detail, fe.variant
            )

        worker.succeeded.connect(_delivered)
        worker.failed.connect(_err)
        self._aux_worker = worker
        worker.start()

    # ------------------------------------------------------------------
    # Dialogs & Honest Close-During-Extraction Protection
    # ------------------------------------------------------------------
    def show_diagnostics_dialog(self, technical_text: str) -> None:
        dlg = TextInspectionDialog(
            title="Safe Technical Diagnostics",
            subtitle="Sensitive keys and tokens are automatically redacted before display or copying.",
            content=technical_text,
            parent=self,
        )
        dlg.exec()

    def show_quality_report_dialog(self) -> None:
        rep = self.vm.generate_current_quality_report()
        dlg = TextInspectionDialog(
            title="Data Quality & Verification Report",
            subtitle="Separates page collection mechanics from validated records, exclusions, and audited accuracy.",
            content=rep.to_markdown(),
            parent=self,
        )
        dlg.exec()

    def closeEvent(self, event: QCloseEvent) -> None:
        import_screen: ImportDataScreen = self._screens["import_data"]  # type: ignore[assignment]
        worker_running = (
            (self._run_worker is not None and self._run_worker.isRunning())
            or import_screen.is_import_running()
        )
        if not self._force_close and (worker_running or self.vm.is_extraction_active()):
            dlg = QDialog(self)
            dlg.setWindowTitle("Pause and exit?")
            dlg.setModal(True)
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(24, 22, 24, 20)
            lay.setSpacing(14)

            h_lbl = QLabel("Extraction will pause when you close DataHarvest Pro.")
            h_lbl.setFont(theme.make_font(17, QFont.Weight.Bold))
            h_lbl.setWordWrap(True)

            b_lbl = QLabel(
                "Collection does not continue in the background after the app exits. "
                "Every record collected so far is safely saved, and you can resume right where you left off next time."
            )
            b_lbl.setWordWrap(True)
            b_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")

            row = QHBoxLayout()
            keep_btn = SecondaryButton("Keep collecting")
            keep_btn.clicked.connect(dlg.reject)
            exit_btn = PrimaryButton("Save checkpoint & exit")
            exit_btn.clicked.connect(dlg.accept)
            row.addStretch(1)
            row.addWidget(keep_btn)
            row.addWidget(exit_btn)

            lay.addWidget(h_lbl)
            lay.addWidget(b_lbl)
            lay.addLayout(row)

            if dlg.exec() != QDialog.DialogCode.Accepted:
                event.ignore()
                return

            self.vm.pause_active_run()
            import_screen.request_pause_if_running()
            if self._run_worker is not None and self._run_worker.isRunning():
                self.vm.stop_active_run()
                self._run_worker.wait(3000)

        self.vm.close()
        super().closeEvent(event)
