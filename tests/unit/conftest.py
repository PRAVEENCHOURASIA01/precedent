"""Unit-test fixtures: an in-memory container and an API client bound to it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from precedent.api.app import create_app
from precedent.client import PrecedentClient
from precedent.domain.models import Scope
from tests.fakes import Store, fake_container, test_settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from precedent.container import Container


@pytest.fixture
def store() -> Store:
    return Store()


@pytest.fixture
def container(store: Store) -> Container:
    built, _ = fake_container(store=store)
    return built


@pytest.fixture
async def workspace_id(container: Container) -> object:
    return (await container.workspaces.ensure("unit")).id


class Keys:
    def __init__(self, admin: str, writer: str, reader: str) -> None:
        self.admin, self.writer, self.reader = admin, writer, reader


@pytest.fixture
async def keys(container: Container) -> Keys:
    async def make(scope: Scope) -> str:
        created = await container.api_keys.create("unit", f"{scope.value}-key", frozenset({scope}))
        return created.secret

    return Keys(
        admin=await make(Scope.ADMIN), writer=await make(Scope.WRITE), reader=await make(Scope.READ)
    )


@pytest.fixture
def app(container: Container) -> FastAPI:
    application = create_app(test_settings(), container=container)
    application.state.container = container  # what the lifespan does; ASGITransport skips it
    return application


@pytest.fixture
async def api(app: FastAPI, keys: Keys) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {keys.admin}"},
    ) as client:
        yield client


@pytest.fixture
async def client(app: FastAPI, keys: Keys) -> AsyncIterator[PrecedentClient]:
    """The typed API client, talking to the in-memory app."""
    async with PrecedentClient(
        "http://test/", keys.admin, transport=httpx.ASGITransport(app=app)
    ) as api_client:
        yield api_client
