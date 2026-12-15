from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from arq import Retry

from precedent import worker
from precedent.domain.errors import ProviderError
from precedent.domain.models import DocumentInput, DocumentKind, DocumentStatus, JobStatus
from precedent.infrastructure.queue import INGEST_FUNCTION
from tests.fakes import RecordingQueue, fake_container, test_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from precedent.domain.ports import EmbeddingBatch

DOC = DocumentInput(
    source_uri="test://doc", kind=DocumentKind.DOC, title="Doc", content="# Doc\n\nSome text."
)


class FailingEmbedder:
    def __init__(self, error: Exception) -> None:
        self.error = error

    @property
    def model(self) -> str:
        return "failing"

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        raise self.error


async def submitted_job(error: Exception | None = None):
    settings = test_settings(worker_max_tries=3)
    container, _ = fake_container(
        settings, queue=RecordingQueue(), embedder=FailingEmbedder(error) if error else None
    )
    ws = await container.workspaces.ensure("w")
    result = await container.ingestion.submit(ws.id, DOC)
    assert result.job is not None
    return container, settings, ws.id, result


def test_backoff_is_exponential_and_capped() -> None:
    assert [worker.backoff_seconds(n) for n in (1, 2, 3)] == [2, 4, 8]
    assert worker.backoff_seconds(20) == worker.MAX_BACKOFF_S


async def test_successful_job() -> None:
    container, settings, _, result = await submitted_job()
    ctx = {"container": container, "settings": settings, "job_try": 1}
    assert await worker.ingest_document(ctx, str(result.job.id)) == "succeeded"


async def test_transient_errors_are_retried_with_backoff() -> None:
    container, settings, _, result = await submitted_job(ProviderError("429", transient=True))
    ctx = {"container": container, "settings": settings, "job_try": 2}
    with pytest.raises(Retry) as raised:
        await worker.ingest_document(ctx, str(result.job.id))
    assert raised.value.defer_score == 4_000
    job = await container.jobs.get(result.job.id)
    assert job.status is JobStatus.QUEUED
    assert job.error == "429"


async def test_last_attempt_fails_the_job_and_document() -> None:
    container, settings, ws, result = await submitted_job(ProviderError("429", transient=True))
    ctx = {"container": container, "settings": settings, "job_try": 3}
    assert await worker.ingest_document(ctx, str(result.job.id)) == "failed"
    document = await container.documents.get(ws, result.document.id)
    assert document.status is DocumentStatus.FAILED


async def test_permanent_and_unexpected_errors_fail_immediately() -> None:
    for error in (ProviderError("bad key", transient=False), RuntimeError("bug")):
        container, settings, _, result = await submitted_job(error)
        ctx = {"container": container, "settings": settings, "job_try": 1}
        assert await worker.ingest_document(ctx, str(result.job.id)) == "failed"
        job = await container.jobs.get(result.job.id)
        assert job.status is JobStatus.FAILED


async def test_missing_job() -> None:
    container, settings, _, _ = await submitted_job()
    ctx = {"container": container, "settings": settings}
    assert await worker.ingest_document(ctx, str(uuid.uuid4())) == "missing"


async def test_worker_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="REDIS_URL"):
        worker.build_worker_settings(test_settings())

    settings = test_settings(redis_url="redis://cache:6379/2", worker_metrics_port=None)
    cls = worker.build_worker_settings(settings)
    assert cls.functions[0].name == INGEST_FUNCTION
    assert cls.redis_settings.host == "cache"
    assert cls.redis_settings.database == 2

    container, _ = fake_container()

    async def build(_):
        return container

    monkeypatch.setattr(worker, "build_container", build)
    ctx: dict[str, object] = {}
    await cls.on_startup(ctx)
    assert ctx["container"] is container
    await cls.on_shutdown(ctx)
