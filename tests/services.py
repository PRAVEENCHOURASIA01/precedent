"""Postgres (pgvector) and Redis for integration and end-to-end tests.

By default each test session starts throw-away containers with Testcontainers. Set
``TEST_DATABASE_URL`` (an asyncpg URL) and ``TEST_REDIS_URL`` to reuse running services instead;
the database must be empty or already migrated by Precedent.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

POSTGRES_IMAGE = "pgvector/pgvector:pg17"
REDIS_IMAGE = "redis:7.4-alpine"


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    from testcontainers.postgres import PostgresContainer  # noqa: PLC0415

    with PostgresContainer(
        POSTGRES_IMAGE, username="precedent", password="precedent", dbname="precedent",
        driver="asyncpg",
    ) as postgres:  # fmt: skip
        yield postgres.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    if url := os.environ.get("TEST_REDIS_URL"):
        yield url
        return
    from testcontainers.redis import RedisContainer  # noqa: PLC0415

    with RedisContainer(REDIS_IMAGE) as redis:
        host = redis.get_container_host_ip()
        yield f"redis://{host}:{redis.get_exposed_port(6379)}/0"


@pytest.fixture(scope="session")
def migrated_database_url(database_url: str) -> str:
    from alembic import command  # noqa: PLC0415

    from precedent.infrastructure.db.schema import alembic_config  # noqa: PLC0415

    command.upgrade(alembic_config(database_url), "head")
    return database_url
