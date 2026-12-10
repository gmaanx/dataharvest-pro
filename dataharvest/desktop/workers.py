"""Non-blocking background Qt workers keeping all network, browser, and database work off the UI thread."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from typing import Any, Callable, Coroutine

from PySide6.QtCore import QThread, Signal

from dataharvest.config import PlatformConfig
from dataharvest.importer import ImportRunSummary, UniversalDataImporter
from dataharvest.mapping import SchemaMappingPreset
from dataharvest.pipeline import ExtractionPipeline, PipelineRunSummary
from dataharvest.storage import StorageEngine


class AsyncServiceWorker(QThread):
    """Runs an async or sync service callable on a background QThread and emits result/error signals."""

    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(
        self,
        coro_factory: Callable[[], Coroutine[Any, Any, Any]] | None = None,
        sync_fn: Callable[[], Any] | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._coro_factory = coro_factory
        self._sync_fn = sync_fn

    def run(self) -> None:
        try:
            if self._coro_factory is not None:
                res = asyncio.run(self._coro_factory())
            elif self._sync_fn is not None:
                res = self._sync_fn()
            else:
                res = None
            self.succeeded.emit(res)
        except Exception as exc:
            self.failed.emit(exc)


class ExtractionRunWorker(QThread):
    """Executes ExtractionPipeline.run() asynchronously on a background thread without blocking Qt events."""

    completed = Signal(object)  # PipelineRunSummary
    failed = Signal(object)  # Exception

    def __init__(
        self,
        config: PlatformConfig,
        run_id: str,
        resume: bool = True,
        incremental: bool = True,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.run_id = run_id
        self.resume = resume
        self.incremental = incremental

    def run(self) -> None:
        async def _execute() -> PipelineRunSummary:
            pipeline = ExtractionPipeline(self.config)
            try:
                return await pipeline.run(
                    run_id=self.run_id,
                    resume=self.resume,
                    incremental=self.incremental,
                    exit_on_pause=False,
                )
            finally:
                await pipeline.close()

        try:
            summary = asyncio.run(_execute())
            self.completed.emit(summary)
        except Exception as exc:
            self.failed.emit(exc)


class ImportRunWorker(QThread):
    """Streams, maps, validates, and commits local CSV/XLSX/JSON/JSONL files into SQLite WAL off the UI thread."""

    progress_updated = Signal(object)  # dict
    completed = Signal(object)  # ImportRunSummary
    failed = Signal(object)  # Exception

    def __init__(
        self,
        db_path: str | Path,
        file_paths: list[str | Path],
        preset: SchemaMappingPreset,
        *,
        run_id: str | None = None,
        worksheet_overrides: dict[str, str] | None = None,
        resume: bool = True,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.db_path = Path(db_path)
        self.file_paths = [Path(p) for p in file_paths]
        self.preset = preset
        self.run_id = run_id
        self.worksheet_overrides = dict(worksheet_overrides or {})
        self.resume = resume
        self._cancel_event = threading.Event()

    def request_pause(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        storage = StorageEngine(self.db_path)
        try:
            importer = UniversalDataImporter(storage=storage, batch_size=2000)
            summary = importer.import_files(
                file_paths=self.file_paths,
                preset=self.preset,
                run_id=self.run_id,
                worksheet_overrides=self.worksheet_overrides,
                resume=self.resume,
                progress_callback=lambda payload: self.progress_updated.emit(payload),
                cancel_check=self._cancel_event.is_set,
            )
            self.completed.emit(summary)
        except Exception as exc:
            self.failed.emit(exc)
        finally:
            storage.close()
