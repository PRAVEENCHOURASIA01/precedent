from __future__ import annotations

from datetime import UTC, datetime

import pytest

from precedent.domain.errors import AuthenticationError, ValidationError
from precedent.domain.models import Scope, TokenUsage
from precedent.services.keys import ApiKeyService, generate_key, hash_key
from tests.fakes import FakeApiKeys, FakeUsage, FakeWorkspaces, Store
from tests.unit.corpus import POOL_ERROR, load


class TestSimilarIncidents:
    async def test_signature_matches_rank_first(self, container) -> None:
        ws = await load(container)
        error = f"2025-01-01T00:00:00Z {POOL_ERROR}"
        result = await container.incidents.similar(ws, error, limit=5)
        assert result.incidents[0].source_uri == "test://incidents/INC-1"
        assert result.incidents[0].matched_signatures == result.query_templates
        assert result.incidents[0].severity == "SEV1"
        # Only incidents and postmortems are returned, never runbooks.
        assert {i.kind.value for i in result.incidents} <= {"incident", "postmortem"}

    async def test_filters_and_validation(self, container) -> None:
        ws = await load(container)
        none = await container.incidents.similar(ws, POOL_ERROR, limit=5, services=("nope",))
        assert none.incidents == []
        with pytest.raises(ValidationError):
            await container.incidents.similar(ws, " ", limit=5)


class TestApiKeys:
    @pytest.fixture
    def service(self) -> ApiKeyService:
        store = Store()
        return ApiKeyService(FakeApiKeys(store), FakeWorkspaces(store))

    def test_key_format(self) -> None:
        key = generate_key()
        assert key.startswith("pk_")
        assert len(key) > 40
        assert hash_key(key) == hash_key(key) != hash_key(generate_key())

    async def test_create_and_authenticate(self, service: ApiKeyService) -> None:
        created = await service.create("team-a", " laptop ", frozenset({Scope.WRITE}))
        assert created.name == "laptop"
        principal = await service.authenticate(created.secret)
        assert principal.workspace_slug == "team-a"
        assert principal.has_scope(Scope.READ)
        assert principal.has_scope(Scope.WRITE)
        assert not principal.has_scope(Scope.ADMIN)
        assert await service.authenticate(created.secret) is principal  # cached

    @pytest.mark.parametrize("secret", [None, "", "pk_unknown", "x" * 300])
    async def test_rejects_bad_keys(self, service: ApiKeyService, secret: str | None) -> None:
        with pytest.raises(AuthenticationError):
            await service.authenticate(secret)

    async def test_create_validation(self, service: ApiKeyService) -> None:
        with pytest.raises(ValidationError):
            await service.create("w", "name", frozenset())
        with pytest.raises(ValidationError):
            await service.create("w", " ", frozenset({Scope.READ}))

    async def test_bootstrap_is_idempotent(self, service: ApiKeyService) -> None:
        secret = generate_key()
        assert await service.bootstrap("default", secret)
        assert not await service.bootstrap("default", secret)
        assert (await service.authenticate(secret)).has_scope(Scope.ADMIN)


async def test_usage_costs(container) -> None:
    from precedent.services.usage import UsageService  # noqa: PLC0415

    store = Store()
    repo = FakeUsage(store)
    ws = (await FakeWorkspaces(store).ensure("w")).id
    await repo.record(ws, "answer", "gpt-5-mini", TokenUsage(1_000_000, 100_000))
    await repo.record(ws, "answer", "gpt-5-mini", TokenUsage(1_000_000, 100_000))
    await repo.record(ws, "embed_query", "unpriced", TokenUsage(10, 0))
    rows = await UsageService(repo, {"gpt-5-mini": (0.25, 2.0)}).summary(ws, days=30)
    priced = next(r for r in rows if r.model == "gpt-5-mini")
    assert priced.requests == 2
    assert priced.estimated_cost_usd == pytest.approx(2 * (0.25 + 0.2))
    assert next(r for r in rows if r.model == "unpriced").estimated_cost_usd is None
    assert await repo.summary(ws, datetime.now(UTC)) == []
