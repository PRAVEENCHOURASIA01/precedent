"""Background ingestion worker (arq). Run with ``precedent worker``.

Transient provider errors are retried with exponential backoff up to ``worker_max_tries``;
anything else fails the job permanently and records the error on the job and the document.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from arq import Retry
from arq.connections import RedisSettings
from arq.worker import func
from prometheus_client import start_http_server

from precedent.config import Settings, get_settings
from precedent.container import Container, build_container
from precedent.domain.errors import NotFoundError, ProviderError
from precedent.infrastructure.queue import INGEST_FUNCTION
from precedent.observability.logging import configure_logging, get_logger
from precedent.observability.tracing import configure_tracing, shutdown_tracing

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

log = get_logger(__name__)

MAX_BACKOFF_S = 120


def backoff_seconds(attempt: int) -> int:
    """Exponential backoff: 2, 4, 8, ... seconds, capped at ``MAX_BACKOFF_S``."""
    return int(min(2**attempt, MAX_BACKOFF_S))


async def ingest_document(ctx: dict[str, Any], job_id: str) -> str:
    container: Container = ctx["container"]
    settings: Settings = ctx["settings"]
    attempt: int = ctx.get("job_try", 1)
    job_uuid = UUID(job_id)
    try:
        job = await container.ingestion.process(job_uuid)
    except ProviderError as exc:
        if exc.transient and attempt < settings.worker_max_tries:
            delay = backoff_seconds(attempt)
            log.warning("ingest.retrying", job_id=job_id, attempt=attempt, delay_s=delay)
            await container.ingestion.retry_later(job_uuid, exc.message)
            raise Retry(defer=delay) from exc
        await container.ingestion.fail(job_uuid, exc.message)
        return "failed"
    except NotFoundError:
        log.warning("ingest.job_missing", job_id=job_id)
        return "missing"
    except Exception as exc:
        log.exception("ingest.crashed", job_id=job_id)
        await container.ingestion.fail(job_uuid, f"{type(exc).__name__}: {exc}")
        return "failed"
    return job.status.value


def build_worker_settings(settings: Settings) -> type:
    """Builds the arq ``WorkerSettings`` class from application settings."""
    if not settings.redis_url:
        raise RuntimeError("the worker requires PRECEDENT_REDIS_URL")

    async def on_startup(ctx: dict[str, Any]) -> None:
        configure_logging(settings.log_level, json_output=settings.log_json)
        configure_tracing(settings, component="worker")
        if settings.worker_metrics_port and settings.metrics_enabled:
            start_http_server(settings.worker_metrics_port)
        ctx["settings"] = settings
        ctx["container"] = await build_container(settings)
        log.info("worker.started", concurrency=settings.worker_concurrency)

    async def on_shutdown(ctx: dict[str, Any]) -> None:
        container: Container | None = ctx.get("container")
        if container is not None:
            await container.aclose()
        shutdown_tracing()
        log.info("worker.stopped")

    functions: list[Callable[..., Coroutine[Any, Any, Any]] | Any] = [
        func(
            ingest_document,
            name=INGEST_FUNCTION,
            max_tries=settings.worker_max_tries,
            timeout=settings.worker_job_timeout_s,
        )
    ]
    return type(
        "WorkerSettings",
        (),
        {
            "functions": functions,
            "on_startup": on_startup,
            "on_shutdown": on_shutdown,
            "redis_settings": RedisSettings.from_dsn(settings.redis_url),
            "max_jobs": settings.worker_concurrency,
            "job_timeout": settings.worker_job_timeout_s,
            "keep_result": 3600,
            "handle_signals": True,
            "health_check_interval": 30,
        },
    )


def main() -> None:  # pragma: no cover - exercised by the container smoke test
    from arq import run_worker  # noqa: PLC0415

    run_worker(build_worker_settings(get_settings()))
