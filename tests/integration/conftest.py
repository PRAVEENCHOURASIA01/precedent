"""Integration fixtures: the production container wired to real Postgres and Redis."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from precedent.container import build_container
from tests.fakes import test_settings
from tests.services import database_url, migrated_database_url, redis_url

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from precedent.config import Settings
    from precedent.container import Container

__all__ = ["database_url", "migrated_database_url", "redis_url"]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/integration/" in str(item.path).replace("\\", "/"):
            item.add_marker(pytest.mark.integration)


@pytest.fixture
def pg_settings(migrated_database_url: str) -> Settings:
    """Postgres only: no Redis, so the queue runs in-process and caching is disabled."""
    return test_settings(database_url=migrated_database_url, redis_url=None)


@pytest.fixture
async def pg(pg_settings: Settings) -> AsyncIterator[Container]:
    container = await build_container(pg_settings)
    yield container
    await container.aclose()


@pytest.fixture
async def workspace(pg: Container) -> AsyncIterator[uuid.UUID]:
    """A fresh workspace per test keeps tests independent within one database."""
    ws = await pg.workspaces.ensure(f"it-{uuid.uuid4().hex[:12]}")
    yield ws.id
    await pg.workspaces.delete(ws.id)
