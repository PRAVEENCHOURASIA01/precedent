"""API + arq worker + Redis + Postgres: the production topology in one process."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx
import pytest
from arq.worker import Worker

from precedent.api.app import create_app
from precedent.container import build_container
from precedent.domain.models import Scope
from precedent.worker import build_worker_settings
from tests.fakes import test_settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

DOC = {
    "source_uri": "test://redis/runbook",
    "kind": "runbook",
    "title": "Kafka lag",
    "content": "# Kafka lag\n\n## Mitigation\n\nReduce max.poll.records from 500 to 100 and "
    "restart the notification-worker deployment.",
    "services": ["notification-worker"],
}


@pytest.fixture
async def stack(migrated_database_url: str, redis_url: str) -> AsyncIterator[tuple]:
    settings = test_settings(
        database_url=migrated_database_url,
        redis_url=redis_url,
        rate_limit_per_minute=1_000,
        worker_metrics_port=None,
        answer_cache_ttl_s=60,
    )
    container = await build_container(settings)
    key = await container.api_keys.create("redis-stack", "test", frozenset({Scope.WRITE}))
    app = create_app(settings, container=container)
    app.state.container = container
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {key.secret}"},
    )
    yield settings, container, client
    await client.aclose()
    await container.aclose()


async def run_worker_burst(settings) -> None:
    cls = build_worker_settings(settings)
    worker = Worker(
        functions=cls.functions,
        on_startup=cls.on_startup,
        on_shutdown=cls.on_shutdown,
        redis_settings=cls.redis_settings,
        burst=True,
        poll_delay=0.05,
        handle_signals=False,
    )
    try:
        await worker.async_run()
    finally:
        await worker.close()


async def test_ingest_through_the_queue(stack) -> None:
    settings, _, client = stack
    response = await client.post("/v1/documents", json=DOC)
    assert response.status_code in {200, 202}
    body = response.json()
    if body["job"] is not None:
        await asyncio.wait_for(run_worker_burst(settings), timeout=60)
        job = (await client.get(f"/v1/jobs/{body['job']['id']}")).json()
        assert job["status"] == "succeeded"

    first = (await client.post("/v1/answers", json={"question": "How do I fix Kafka lag?"})).json()
    assert first["grounded"]
    assert first["cached"] is False
    second = (await client.post("/v1/answers", json={"question": "how do i fix kafka lag?"})).json()
    assert second["cached"] is True
    assert second["answer"] == first["answer"]


async def test_readiness_and_rate_limit_headers(stack) -> None:
    _, container, client = stack
    assert await container.check_readiness() == {"database": "ok", "redis": "ok"}
    response = await client.get("/v1/documents")
    assert response.headers["X-RateLimit-Limit"] == "1000"
