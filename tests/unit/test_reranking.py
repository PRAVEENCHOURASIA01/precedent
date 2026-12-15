from __future__ import annotations

import pytest

from precedent.services.reranking import Bm25Reranker, NoopReranker
from tests.factories import hit


async def test_noop_keeps_order() -> None:
    hits = [hit("a", 0.2), hit("b", 0.9)]
    result = await NoopReranker().rerank("q", hits)
    assert result.hits == hits
    assert NoopReranker().name == "none"


async def test_bm25_promotes_exact_matches() -> None:
    hits = [
        hit("general advice about databases", 1.0),
        hit("raise default_pool_size in pgbouncer", 0.8),
    ]
    result = await Bm25Reranker(blend=0.6).rerank("pgbouncer default_pool_size", hits)
    assert "pgbouncer" in result.hits[0].chunk.text
    assert result.hits[0].score >= result.hits[1].score


async def test_bm25_blend_zero_keeps_fused_order() -> None:
    hits = [hit("unrelated", 1.0), hit("pgbouncer", 0.5)]
    result = await Bm25Reranker(blend=0.0).rerank("pgbouncer", hits)
    assert result.hits[0].chunk.text == "unrelated"


async def test_bm25_empty_and_validation() -> None:
    assert (await Bm25Reranker().rerank("q", [])).hits == []
    assert Bm25Reranker().name == "bm25"
    with pytest.raises(ValueError, match="blend"):
        Bm25Reranker(blend=1.5)
