"""Hybrid retrieval (ADR 0004).

Dense, lexical and error-signature channels, fused with RRF, then reranked.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from precedent import _core
from precedent.domain.errors import ValidationError
from precedent.domain.models import SearchFilters, SearchHit, TokenUsage
from precedent.observability.metrics import RETRIEVAL_LATENCY
from precedent.observability.tracing import tracer
from precedent.services.fusion import reciprocal_rank_fusion

if TYPE_CHECKING:
    from uuid import UUID

    from precedent.domain.models import ChannelHit
    from precedent.domain.ports import EmbeddingProvider, Reranker, SearchIndex

MAX_QUERY_CHARS = 8_000
MAX_QUERY_SIGNATURES = 16


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    candidate_pool: int = 40
    rrf_k: int = 60
    weight_dense: float = 1.0
    weight_lexical: float = 1.0
    weight_signature: float = 1.5


@dataclass(frozen=True, slots=True)
class SearchResult:
    hits: list[SearchHit]
    usage: TokenUsage
    query_signatures: tuple[str, ...]
    reranker: str


class RetrievalService:
    def __init__(
        self,
        index: SearchIndex,
        embedder: EmbeddingProvider,
        reranker: Reranker,
        config: RetrievalConfig,
    ) -> None:
        self._index = index
        self._embedder = embedder
        self._reranker = reranker
        self._config = config

    @property
    def embedder(self) -> EmbeddingProvider:
        return self._embedder

    async def search(
        self,
        workspace_id: UUID,
        query: str,
        *,
        limit: int,
        filters: SearchFilters | None = None,
        error_text: str | None = None,
    ) -> SearchResult:
        query = query.strip()
        if not query and not (error_text and error_text.strip()):
            raise ValidationError("query must not be empty")
        combined = "\n".join(part for part in (query, error_text or "") if part.strip())
        if len(combined) > MAX_QUERY_CHARS:
            raise ValidationError(
                f"query and error_text together exceed {MAX_QUERY_CHARS} characters"
            )
        filters = filters or SearchFilters()
        pool = max(self._config.candidate_pool, limit)

        with tracer.start_as_current_span("retrieval.search") as span:
            span.set_attribute("precedent.limit", limit)
            started = time.perf_counter()
            signatures = _core.extract_signatures(combined, MAX_QUERY_SIGNATURES)
            fingerprints = [s.fingerprint for s in signatures]
            terms = _core.tokenize(combined)

            embedding = await self._embedder.embed([combined])
            RETRIEVAL_LATENCY.labels("embed").observe(time.perf_counter() - started)

            channel_started = time.perf_counter()
            dense, lexical, signature = await asyncio.gather(
                self._index.dense(workspace_id, embedding.vectors[0], filters, pool),
                self._lexical(workspace_id, terms, filters, pool),
                self._signature(workspace_id, fingerprints, filters, pool),
            )
            RETRIEVAL_LATENCY.labels("channels").observe(time.perf_counter() - channel_started)
            span.set_attribute("precedent.candidates.dense", len(dense))
            span.set_attribute("precedent.candidates.lexical", len(lexical))
            span.set_attribute("precedent.candidates.signature", len(signature))

            fused = reciprocal_rank_fusion(
                {"dense": dense, "lexical": lexical, "signature": signature},
                k=self._config.rrf_k,
                weights={
                    "dense": self._config.weight_dense,
                    "lexical": self._config.weight_lexical,
                    "signature": self._config.weight_signature,
                },
            )[:pool]
            records = {
                r.chunk_id: r
                for r in await self._index.fetch(workspace_id, [c.chunk_id for c in fused])
            }
            query_fps = set(fingerprints)
            hits = [
                SearchHit(
                    chunk=records[c.chunk_id],
                    score=c.score,
                    ranks=dict(c.ranks),
                    matched_signatures=tuple(
                        fp for fp in records[c.chunk_id].signatures if fp in query_fps
                    ),
                )
                for c in fused
                if c.chunk_id in records
            ]

            rerank_started = time.perf_counter()
            reranked = await self._reranker.rerank(combined, hits)
            RETRIEVAL_LATENCY.labels("rerank").observe(time.perf_counter() - rerank_started)
            RETRIEVAL_LATENCY.labels("total").observe(time.perf_counter() - started)

        return SearchResult(
            hits=reranked.hits[:limit],
            usage=embedding.usage + reranked.usage,
            query_signatures=tuple(fingerprints),
            reranker=self._reranker.name,
        )

    async def _lexical(
        self, workspace_id: UUID, terms: list[str], filters: SearchFilters, pool: int
    ) -> list[ChannelHit]:
        if not terms:
            return []
        return await self._index.lexical(workspace_id, terms, filters, pool)

    async def _signature(
        self, workspace_id: UUID, fingerprints: list[str], filters: SearchFilters, pool: int
    ) -> list[ChannelHit]:
        if not fingerprints:
            return []
        return await self._index.signature(workspace_id, fingerprints, filters, pool)
