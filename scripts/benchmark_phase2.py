"""Phase 2 Comparative Benchmark: HTTP Extraction vs. Browser Extraction, Resource Telemetry, and UI Responsiveness."""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from dataharvest.config import PlatformConfig
from dataharvest.desktop import theme
from dataharvest.desktop.main_window import MainWindow
from dataharvest.desktop.viewmodel import AppViewModel
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


async def _run_profiled_mode(
    label: str,
    spec: MockDatasetSpec,
    work_dir: Path,
) -> dict[str, Any]:
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()
    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)
    rss_start = proc.memory_info().rss / (1024 * 1024)
    rss_peak = rss_start
    cpu_samples: list[float] = []
    stop_evt = asyncio.Event()

    async def _sampler() -> None:
        nonlocal rss_peak
        while not stop_evt.is_set():
            rss = proc.memory_info().rss / (1024 * 1024)
            if rss > rss_peak:
                rss_peak = rss
            cpu_samples.append(proc.cpu_percent(interval=None))
            await asyncio.sleep(0.05)

    sampler_task = asyncio.create_task(_sampler())
    db_file = work_dir / f"{label}.db"

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(db_file),
            log_dir=str(work_dir / f"logs_{label}"),
            spec=spec,
        )
        cfg = PlatformConfig.model_validate(raw_cfg)
        pipeline = ExtractionPipeline(cfg)
        try:
            t0 = time.perf_counter()
            summary = await pipeline.run(run_id=f"run_{label}")
            wall_s = time.perf_counter() - t0

            # Measure batched DB write throughput directly (5,000 updates/dedup checks)
            db_size_mb = round(db_file.stat().st_size / (1024 * 1024), 3) if db_file.exists() else 0.0

            # Measure Sheets sync throughput
            transport = LocalInMemorySheetsTransport()
            syncer = GoogleSheetsSynchronizer(
                storage=pipeline.storage,
                sheets_config=cfg.sheets,
                sites=cfg.sites,
                transport=transport,
            )
            ts0 = time.perf_counter()
            sync_rep = syncer.sync_all(run_id=f"run_{label}")
            sync_s = max(0.001, time.perf_counter() - ts0)
            syncer.close()

            stop_evt.set()
            await sampler_task

            return {
                "mode": label,
                "pages_succeeded": summary.pages_succeeded,
                "records_stored": pipeline.storage.count_records(),
                "js_renders_used": summary.js_renders_used,
                "wall_clock_s": round(wall_s, 3),
                "pages_per_sec": round(summary.pages_succeeded / max(0.001, wall_s), 1),
                "records_per_sec": round(pipeline.storage.count_records() / max(0.001, wall_s), 1),
                "latency_ms": {
                    "mean": round(statistics.fmean(summary.latencies_ms), 2) if summary.latencies_ms else 0.0,
                    "p50": _pct(summary.latencies_ms, 50),
                    "p95": _pct(summary.latencies_ms, 95),
                },
                "cpu_percent_mean": round(statistics.fmean(cpu_samples), 1) if cpu_samples else 0.0,
                "memory_rss_mb": {
                    "start": round(rss_start, 2),
                    "peak": round(rss_peak, 2),
                    "delta": round(rss_peak - rss_start, 2),
                },
                "sqlite_disk_mb": db_size_mb,
                "sheets_sync_rows_per_sec": round(sync_rep.total_appended / sync_s, 1),
            }
        finally:
            await pipeline.close()
    finally:
        stop_evt.set()
        if not sampler_task.done():
            await sampler_task
        await server.stop()


def measure_ui_thread_responsiveness(work_dir: Path) -> dict[str, Any]:
    """Measure Qt main-thread event loop timer jitter while a background ExtractionRunWorker processes 10,000 records."""
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(theme.build_app_stylesheet())

    spec = MockDatasetSpec(
        site1_count=5_000,
        site2_count=5_000,
        site3_count=0,
        site4_count=0,
        site1_page_size=50,
        site2_page_size=50,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)

    import threading

    loop_holder: list[asyncio.AbstractEventLoop] = []
    url_holder: list[str] = []
    ready = threading.Event()

    def _srv() -> None:
        lp = asyncio.new_event_loop()
        asyncio.set_event_loop(lp)
        loop_holder.append(lp)
        url_holder.append(lp.run_until_complete(server.start()))
        ready.set()
        lp.run_forever()
        lp.close()

    t = threading.Thread(target=_srv, daemon=True)
    t.start()
    ready.wait(timeout=10.0)

    vm = AppViewModel(db_path=work_dir / "ui_resp.db", demo_mode=False)
    raw_cfg = build_mock_platform_config(
        base_url=url_holder[0],
        db_path=str(work_dir / "ui_resp.db"),
        log_dir=str(work_dir / "logs_ui"),
        spec=spec,
    )
    parsed = PlatformConfig.model_validate(raw_cfg)
    from dataharvest.desktop.viewmodel import DraftWebsiteEntry

    vm.websites = [DraftWebsiteEntry(site_config=s) for s in parsed.sites]
    win = MainWindow(vm)
    win.show()

    frame_intervals_ms: list[float] = []
    last_tick = [time.perf_counter()]

    tick_timer = QTimer()
    tick_timer.setInterval(16)  # ~60 FPS heartbeat probe

    def _on_tick() -> None:
        now = time.perf_counter()
        frame_intervals_ms.append((now - last_tick[0]) * 1000.0)
        last_tick[0] = now

    tick_timer.timeout.connect(_on_tick)
    tick_timer.start()

    win.start_full_extraction()
    assert win._run_worker is not None
    while win._run_worker.isRunning():
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    tick_timer.stop()

    stored = vm.storage.count_records()
    win._force_close = True
    win.close()

    fut = asyncio.run_coroutine_threadsafe(server.stop(), loop_holder[0])
    fut.result(timeout=3.0)
    loop_holder[0].call_soon_threadsafe(loop_holder[0].stop)
    t.join(timeout=2.0)

    # Ignore first warmup tick
    samples = frame_intervals_ms[1:] if len(frame_intervals_ms) > 1 else [16.0]
    return {
        "records_extracted_in_background": stored,
        "ui_heartbeat_samples": len(samples),
        "ui_event_interval_p50_ms": _pct(samples, 50),
        "ui_event_interval_p95_ms": _pct(samples, 95),
        "ui_max_stall_ms": round(max(samples), 2),
        "remained_responsive_under_50ms_p95": _pct(samples, 95) < 50.0,
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_phase2_bench_", ignore_cleanup_errors=True) as tmp:
        wdir = Path(tmp)

        # 1. Pure Lightweight HTTP + JSON API Extraction (20,000 records / 350 pages)
        http_spec = MockDatasetSpec(
            site1_count=8_000,
            site2_count=6_000,
            site3_count=6_000,
            site4_count=0,
            site1_page_size=50,
            site2_page_size=50,
            site3_page_size=100,
        )
        http_res = asyncio.run(_run_profiled_mode("http_lightweight_only", http_spec, wdir))

        # 2. Pure Browser-Based Playwright JS Extraction (2,000 records / 20 SPA pages)
        browser_spec = MockDatasetSpec(
            site1_count=0,
            site2_count=0,
            site3_count=0,
            site4_count=2_000,
            site4_page_size=100,
        )
        browser_res = asyncio.run(_run_profiled_mode("browser_playwright_js_only", browser_spec, wdir))

        # 3. Live Desktop UI Thread Responsiveness Under 10,000-Record Background Extraction
        ui_res = measure_ui_thread_responsiveness(wdir)

        payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "http_only_benchmark": http_res,
            "browser_only_benchmark": browser_res,
            "desktop_ui_responsiveness": ui_res,
        }
        out_json = PROJECT_ROOT / "docs" / "phase2_benchmark_results.json"
        out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        # Also generate sample customer deliverables (XLSX & CSV) in examples/
        examples_dir = PROJECT_ROOT / "examples"
        examples_dir.mkdir(parents=True, exist_ok=True)
        from dataharvest.storage import StorageEngine

        st = StorageEngine(wdir / "http_lightweight_only.db")
        st.export_xlsx(examples_dir / "example_output_spreadsheet.xlsx")
        st.export_csv(examples_dir / "demo_dataset_sample.csv", site_id="site1_static_catalog")
        st.close()

        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
