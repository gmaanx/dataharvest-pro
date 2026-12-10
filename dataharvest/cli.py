"""CLI entrypoint for DataHarvest Pro (also invoked as background worker by Streamlit dashboard)."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from dataharvest.config import PlatformConfig
from dataharvest.pipeline import ExtractionPipeline
from dataharvest.quality import QualityAnalyzer
from dataharvest.security import has_configured_google_credentials
from dataharvest.sheets_sync import GoogleSheetsSynchronizer, LocalInMemorySheetsTransport
from dataharvest.storage import StorageEngine


async def _cmd_run(args: argparse.Namespace) -> None:
    cfg = PlatformConfig.from_file(args.config)
    if args.db_path:
        cfg.db_path = args.db_path

    # Allow database-saved site edits from dashboard to override config file if requested
    if args.use_db_sites:
        temp_storage = StorageEngine(cfg.db_path)
        db_sites = temp_storage.load_site_configs()
        temp_storage.close()
        if db_sites:
            cfg.sites = db_sites

    pipeline = ExtractionPipeline(cfg)
    try:
        summary = await pipeline.run(
            run_id=args.run_id,
            resume=not args.fresh,
            incremental=not args.no_incremental,
        )
        print(
            json.dumps(
                {
                    "run_id": summary.run_id,
                    "final_status": summary.final_status,
                    "elapsed_s": round(summary.elapsed_s, 3),
                    "pages_attempted": summary.pages_attempted,
                    "pages_succeeded": summary.pages_succeeded,
                    "pages_failed": summary.pages_failed,
                    "records_inserted": summary.records_inserted,
                    "records_updated": summary.records_updated,
                    "duplicates_skipped": summary.duplicates_skipped,
                },
                indent=2,
            )
        )
    finally:
        await pipeline.close()


def _cmd_signal(args: argparse.Namespace) -> None:
    storage = StorageEngine(args.db_path)
    try:
        storage.send_control_signal(args.run_id, args.signal)
        print(json.dumps({"run_id": args.run_id, "signal_sent": args.signal}))
    finally:
        storage.close()


async def _cmd_audit(args: argparse.Namespace) -> None:
    cfg = PlatformConfig.from_file(args.config)
    if args.db_path:
        cfg.db_path = args.db_path
    storage = StorageEngine(cfg.db_path)
    try:
        sites = storage.load_site_configs() or cfg.sites
        analyzer = QualityAnalyzer(storage=storage, sites=sites)
        audit = await analyzer.audit_random_sample_against_live_source(sample_size=args.sample_size)
        report = analyzer.generate_report(run_id=args.run_id, audit_summary=audit)
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if out_path.suffix.lower() == ".md":
                out_path.write_text(report.to_markdown(), encoding="utf-8")
            else:
                out_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        print(report.to_markdown())
    finally:
        storage.close()


def _cmd_sync_sheets(args: argparse.Namespace) -> None:
    cfg = PlatformConfig.from_file(args.config)
    if args.db_path:
        cfg.db_path = args.db_path
    storage = StorageEngine(cfg.db_path)
    try:
        sites = storage.load_site_configs() or cfg.sites
        # Production mode NEVER silently substitutes an in-memory mock unless --dry-run is explicitly requested
        use_local = bool(args.dry_run)
        transport = LocalInMemorySheetsTransport() if use_local else None

        analyzer = QualityAnalyzer(storage=storage, sites=sites)
        report = analyzer.generate_report()

        syncer = GoogleSheetsSynchronizer(
            storage=storage,
            sheets_config=cfg.sheets,
            sites=sites,
            transport=transport,
            log_dir=cfg.log_dir,
        )
        try:
            sync_res = syncer.sync_all(quality_summary_rows=report.to_sheets_summary_rows())
            print(
                json.dumps(
                    {
                        "mode": "local_emulator_dry_run" if use_local else "google_sheets_api_v4",
                        "spreadsheet_id": sync_res.spreadsheet_id,
                        "total_appended": sync_res.total_appended,
                        "total_updated": sync_res.total_updated,
                        "total_retries": sync_res.total_retries,
                        "duration_ms": round(sync_res.duration_ms, 2),
                    },
                    indent=2,
                )
            )
        finally:
            syncer.close()
    finally:
        storage.close()


def _cmd_export_csv(args: argparse.Namespace) -> None:
    storage = StorageEngine(args.db_path)
    try:
        count = storage.export_csv(args.output, site_id=args.site_id)
        print(json.dumps({"exported_rows": count, "output": str(args.output)}))
    finally:
        storage.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dataharvest", description="DataHarvest Pro CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Start or resume extraction run")
    p_run.add_argument("--config", required=True, help="Path to YAML/JSON PlatformConfig")
    p_run.add_argument("--db-path", default=None, help="Override SQLite DB path")
    p_run.add_argument("--run-id", default=None, help="Explicit run_id to create or resume")
    p_run.add_argument("--fresh", action="store_true", help="Do not resume prior queue state")
    p_run.add_argument("--no-incremental", action="store_true", help="Disable ETag/304 conditional caching")
    p_run.add_argument("--use-db-sites", action="store_true", help="Load site configs from SQLite if present")

    p_sig = sub.add_parser("signal", help="Send RUN/PAUSE/STOP control signal to active run")
    p_sig.add_argument("--db-path", required=True)
    p_sig.add_argument("--run-id", required=True)
    p_sig.add_argument("--signal", choices=["RUN", "PAUSE", "STOP"], required=True)

    p_aud = sub.add_parser("audit", help="Run random-sample live audit and generate quality report")
    p_aud.add_argument("--config", required=True)
    p_aud.add_argument("--db-path", default=None)
    p_aud.add_argument("--run-id", default=None)
    p_aud.add_argument("--sample-size", type=int, default=50)
    p_aud.add_argument("--output", default=None)

    p_sync = sub.add_parser("sync-sheets", help="Synchronize pending records to Google Sheets")
    p_sync.add_argument("--config", required=True)
    p_sync.add_argument("--db-path", default=None)
    p_sync.add_argument("--dry-run", action="store_true", help="Force local emulator dry-run")

    p_csv = sub.add_parser("export-csv", help="Export validated records to CSV")
    p_csv.add_argument("--db-path", required=True)
    p_csv.add_argument("--output", required=True)
    p_csv.add_argument("--site-id", default=None)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "run":
        asyncio.run(_cmd_run(args))
    elif args.command == "signal":
        _cmd_signal(args)
    elif args.command == "audit":
        asyncio.run(_cmd_audit(args))
    elif args.command == "sync-sheets":
        _cmd_sync_sheets(args)
    elif args.command == "export-csv":
        _cmd_export_csv(args)


if __name__ == "__main__":
    main()
