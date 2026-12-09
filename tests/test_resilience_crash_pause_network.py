"""Tests for network interruptions, HTTP 429 rate limits, process crash lease recovery, pause/resume checkpoints, and ETag 304."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from dataharvest.config import PlatformConfig
from dataharvest.mock_sites.ground_truth import MockDatasetSpec, generate_ground_truth_dataset
from dataharvest.mock_sites.server import ChaosConfig, MockWebsitesServer, build_mock_platform_config
from dataharvest.pipeline import ExtractionPipeline


@pytest.mark.asyncio
async def test_network_interruptions_and_rate_limits_recover_100_percent(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=100,
        site2_count=100,
        site3_count=100,
        site4_count=0,
        site1_page_size=20,
        site2_page_size=20,
        site3_page_size=25,
        inject_cross_page_duplicates=False,
    )
    ds = generate_ground_truth_dataset(spec)
    chaos = ChaosConfig(
        rate_limit_every_n_requests=4,
        rate_limit_retry_after_s=0.05,
        fail_503_once_paths={"/site1/catalog/page-2.html", "/site2/table?page=2"},
        drop_connection_once_paths={"/site1/catalog/page-3.html", "/site3/api/items?cursor=25"},
    )
    server = MockWebsitesServer(dataset=ds, chaos=chaos)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "chaos.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        for s in raw_cfg["sites"]:
            s["max_retries"] = 5
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        pipeline.queue.base_backoff_s = 0.05
        pipeline.queue.max_backoff_s = 0.5
        try:
            summary = await pipeline.run(run_id="chaos_resilience_run")
            assert summary.final_status == "COMPLETED"
            assert summary.pages_failed == 0
            assert pipeline.storage.count_records() == 300
        finally:
            await pipeline.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_process_crash_recovery_and_incremental_etag_304(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=200,
        site2_count=150,
        site3_count=0,
        site4_count=0,
        site1_page_size=25,
        site2_page_size=25,
        inject_cross_page_duplicates=False,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()
    db_file = str(tmp_path / "crash_recovery.db")

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=db_file,
            log_dir=str(tmp_path / "logs"),
            spec=spec,
        )
        cfg = PlatformConfig.model_validate(raw_cfg)

        # Phase 1: Partial run (only 4 pages processed), then lease 3 more jobs and abruptly abandon (simulated SIGKILL crash)
        p1 = ExtractionPipeline(cfg)
        try:
            await p1.run(run_id="crashed_run", max_jobs_limit=4)
            partial_count = p1.storage.count_records()
            assert 0 < partial_count < 350

            # Simulate worker leasing 3 jobs right before process crash
            abandoned = p1.queue.lease_batch("crashed_run", batch_size=3)
            assert len(abandoned) == 3
            counts_at_crash = p1.queue.get_status_counts("crashed_run")
            assert counts_at_crash["IN_PROGRESS"] == 3
        finally:
            await p1.close()

        # Phase 2: New process resumes "crashed_run" — must recover IN_PROGRESS leases & checkpoints cleanly!
        p2 = ExtractionPipeline(cfg)
        try:
            resumed_summary = await p2.run(run_id="crashed_run", resume=True)
            assert resumed_summary.final_status == "COMPLETED"
            assert p2.storage.count_records() == 350
            ckpts = p2.storage.load_checkpoints("crashed_run")
            assert "site1_static_catalog" in ckpts
            assert "site2_paginated_table" in ckpts
        finally:
            await p2.close()

        # Phase 3: Incremental re-crawl on unchanged Site 1 pages -> HTTP 304 Not Modified skips re-parsing!
        p3 = ExtractionPipeline(cfg)
        try:
            inc_summary = await p3.run(run_id="incremental_followup", resume=False, incremental=True)
            assert inc_summary.final_status == "COMPLETED"
            # Site 1's 8 static pages + Site 2's seed page return 304 Not Modified!
            assert inc_summary.pages_not_modified >= 8
            assert p3.storage.count_records() == 350
        finally:
            await p3.close()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_pause_and_resume_lifecycle_controls(tmp_path: Path) -> None:
    spec = MockDatasetSpec(
        site1_count=150,
        site2_count=0,
        site3_count=0,
        site4_count=0,
        site1_page_size=15,
        inject_cross_page_duplicates=False,
    )
    ds = generate_ground_truth_dataset(spec)
    server = MockWebsitesServer(dataset=ds)
    base_url = await server.start()

    try:
        raw_cfg = build_mock_platform_config(
            base_url=base_url,
            db_path=str(tmp_path / "pause_resume.db"),
            log_dir=str(tmp_path / "logs"),
            spec=spec,
            rate_limit_rps=25.0,
        )
        raw_cfg["global_max_concurrency"] = 2
        cfg = PlatformConfig.model_validate(raw_cfg)

        pipeline = ExtractionPipeline(cfg)
        try:
            # Start partially, then send PAUSE signal and run with exit_on_pause=True
            await pipeline.run(run_id="pause_run", max_jobs_limit=2)
            pipeline.storage.send_control_signal("pause_run", "PAUSE")
            paused_summary = await pipeline.run(run_id="pause_run", resume=True, exit_on_pause=True)
            assert paused_summary.final_status == "PAUSED"
            assert pipeline.storage.count_records() < 150

            # Now send RUN signal and resume to completion
            pipeline.storage.send_control_signal("pause_run", "RUN")
            done_summary = await pipeline.run(run_id="pause_run", resume=True)
            assert done_summary.final_status == "COMPLETED"
            assert pipeline.storage.count_records() == 150
        finally:
            await pipeline.close()
    finally:
        await server.stop()
