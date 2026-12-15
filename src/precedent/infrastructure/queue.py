"""Job queue adapters."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from precedent.observability.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from arq.connections import ArqRedis

log = get_logger(__name__)

INGEST_FUNCTION = "ingest_document"


class ArqJobQueue:
    def __init__(self, pool: ArqRedis) -> None:
        self._pool = pool

    async def enqueue(self, job_id: UUID) -> None:
        # The arq job ID doubles as a deduplication key: enqueueing twice is a no-op.
        await self._pool.enqueue_job(INGEST_FUNCTION, str(job_id), _job_id=f"ingest:{job_id}")


class InProcessJobQueue:
    """Runs jobs as background tasks in the API process (development without Redis, tests)."""

    def __init__(self) -> None:
        self._runner: Callable[[UUID], Awaitable[Any]] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    def bind(self, runner: Callable[[UUID], Awaitable[Any]]) -> None:
        self._runner = runner

    async def enqueue(self, job_id: UUID) -> None:
        if self._runner is None:
            raise RuntimeError("InProcessJobQueue is not bound to a runner")
        task = asyncio.create_task(self._run(job_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, job_id: UUID) -> None:
        assert self._runner is not None  # noqa: S101 - checked in enqueue
        try:
            await self._runner(job_id)
        except Exception:
            log.exception("inprocess_job.failed", job_id=str(job_id))

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
