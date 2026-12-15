"""Rerankers that need no external model.

The GPT listwise reranker lives with the OpenAI adapter.
"""

from __future__ import annotations

from precedent import _core
from precedent.domain.models import SearchHit, TokenUsage
from precedent.domain.ports import RerankResult


def _normalise(values: list[float]) -> list[float]:
    top = max(values, default=0.0)
    return [v / top for v in values] if top > 0 else [0.0 for _ in values]


class NoopReranker:
    """Keeps the fused order."""

    @property
    def name(self) -> str:
        return "none"

    async def rerank(self, query: str, hits: list[SearchHit]) -> RerankResult:
        return RerankResult(hits=list(hits), usage=TokenUsage())


class Bm25Reranker:
    """Blends the fused RRF score with BM25 computed over the candidate set (Rust kernel).

    ``final = (1 - blend) * fused / max(fused) + blend * bm25 / max(bm25)``
    """

    def __init__(self, blend: float = 0.35) -> None:
        if not 0.0 <= blend <= 1.0:
            raise ValueError("blend must be within [0, 1]")
        self._blend = blend

    @property
    def name(self) -> str:
        return "bm25"

    async def rerank(self, query: str, hits: list[SearchHit]) -> RerankResult:
        if not hits:
            return RerankResult(hits=[], usage=TokenUsage())
        texts = [f"{h.chunk.document_title}\n{h.chunk.text}" for h in hits]
        bm25 = _normalise(_core.bm25_scores(query, texts))
        fused = _normalise([h.score for h in hits])
        rescored = [
            hit.with_score((1 - self._blend) * f + self._blend * b)
            for hit, f, b in zip(hits, fused, bm25, strict=True)
        ]
        rescored.sort(key=lambda h: h.score, reverse=True)
        return RerankResult(hits=rescored, usage=TokenUsage())
