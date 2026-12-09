"""Non-blocking background Qt workers keeping all network, browser, and database work off the UI thread."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine

from PySide6.QtCore import QThread, Signal

from dataharvest.config import PlatformConfig
from dataharvest.pipeline import ExtractionPipeline, PipelineRunSummary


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
