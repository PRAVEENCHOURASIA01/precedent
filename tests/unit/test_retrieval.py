from __future__ import annotations

import pytest

from precedent.domain.errors import ValidationError
from precedent.domain.models import DocumentKind, SearchFilters
from tests.unit.corpus import POOL_ERROR, load


async def test_hybrid_search_uses_all_channels(container) -> None:
    ws = await load(container)
    result = await container.retrieval.search(
        ws, "pgbouncer pool size", limit=5, error_text=POOL_ERROR
    )
    assert result.reranker == "bm25"
    assert result.query_signatures
    top = result.hits[0]
    assert top.chunk.source_uri in {"test://runbooks/pool", "test://incidents/INC-1"}
    channels = {name for h in result.hits for name in h.ranks}
    assert channels == {"dense", "lexical", "signature"}
    assert any(h.matched_signatures for h in result.hits)
    assert [h.score for h in result.hits] == sorted((h.score for h in result.hits), reverse=True)


async def test_filters(container) -> None:
    ws = await load(container)
    by_kind = await container.retrieval.search(
        ws, "pool", limit=10, filters=SearchFilters(kinds=(DocumentKind.INCIDENT,))
    )
    assert {h.chunk.document_kind for h in by_kind.hits} == {DocumentKind.INCIDENT}
    by_service = await container.retrieval.search(
        ws, "certificate", limit=10, filters=SearchFilters(services=("edge-proxy",))
    )
    assert {h.chunk.source_uri for h in by_service.hits} == {"test://postmortems/tls"}


async def test_limit_and_workspace_isolation(container) -> None:
    ws = await load(container)
    assert len((await container.retrieval.search(ws, "pool", limit=1)).hits) == 1
    other = await container.workspaces.ensure("other")
    assert (await container.retrieval.search(other.id, "pool", limit=5)).hits == []


@pytest.mark.parametrize(
    ("query", "error_text", "message"),
    [("  ", None, "must not be empty"), ("x" * 9_000, None, "exceed")],
)
async def test_validation(container, query: str, error_text: str | None, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        await container.retrieval.search(
            await load(container), query, limit=5, error_text=error_text
        )
