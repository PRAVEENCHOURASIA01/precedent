"""Composition root: builds adapters and services from settings.

The API, the worker, the CLI and the evaluation harness all build their object graph here, so
there is exactly one place that decides which adapter implements which port.

Construction is split in two: :func:`build_container` creates the production adapters
(Postgres, Redis, model providers) as an :class:`Infrastructure`, and :func:`wire` assembles the
services from any ``Infrastructure``. Tests call ``wire`` with in-memory adapters, so they
exercise exactly the production wiring.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text

from precedent.domain.errors import ProviderError
from precedent.infrastructure.cache import CachedEmbeddingProvider, NullCache, RedisCache
from precedent.infrastructure.db.engine import create_engine, create_session_factory
from precedent.infrastructure.db.repositories import (
    PostgresApiKeyRepository,
    PostgresDocumentRepository,
    PostgresJobRepository,
    PostgresSearchIndex,
    PostgresUsageRepository,
    PostgresWorkspaceRepository,
)
from precedent.infrastructure.llm.offline import OfflineAnswerGenerator, OfflineEmbeddingProvider
from precedent.infrastructure.queue import ArqJobQueue, InProcessJobQueue
from precedent.infrastructure.ratelimit import InMemoryRateLimiter, RedisRateLimiter
from precedent.observability.logging import get_logger
from precedent.services.answering import AnsweringConfig, AnswerService
from precedent.services.guard import InjectionGuard
from precedent.services.incidents import IncidentService
from precedent.services.ingestion import IngestionConfig, IngestionService
from precedent.services.keys import ApiKeyService
from precedent.services.reranking import Bm25Reranker, NoopReranker
from precedent.services.retrieval import RetrievalConfig, RetrievalService
from precedent.services.usage import UsageService

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncEngine

    from precedent.config import Settings
    from precedent.domain.ports import (
        AnswerGenerator,
        ApiKeyRepository,
        Cache,
        DocumentRepository,
        EmbeddingProvider,
        JobQueue,
        JobRepository,
        Reranker,
        SearchIndex,
        UsageRepository,
        WorkspaceRepository,
    )
    from precedent.infrastructure.ratelimit import RateLimiter

    Probe = Callable[[], Awaitable[object]]
    Closer = Callable[[], Awaitable[object]]

log = get_logger(__name__)


@dataclass(slots=True)
class Infrastructure:
    """The adapters behind every port, plus health probes and shutdown hooks."""

    workspaces: WorkspaceRepository
    api_keys: ApiKeyRepository
    documents: DocumentRepository
    jobs: JobRepository
    usage: UsageRepository
    index: SearchIndex
    cache: Cache
    queue: JobQueue
    rate_limiter: RateLimiter
    embedder: EmbeddingProvider
    generator: AnswerGenerator
    reranker: Reranker
    probes: dict[str, Probe] = field(default_factory=dict)
    closers: list[Closer] = field(default_factory=list)


@dataclass(slots=True)
class Container:
    settings: Settings
    cache: Cache
    queue: JobQueue
    rate_limiter: RateLimiter
    workspaces: WorkspaceRepository
    documents: DocumentRepository
    jobs: JobRepository
    index: SearchIndex
    embedder: EmbeddingProvider
    generator: AnswerGenerator
    ingestion: IngestionService
    retrieval: RetrievalService
    answers: AnswerService
    incidents: IncidentService
    api_keys: ApiKeyService
    usage: UsageService
    probes: dict[str, Probe] = field(default_factory=dict)
    closers: list[Closer] = field(default_factory=list)

    async def check_readiness(self) -> dict[str, str]:
        """Returns component -> "ok" | error description."""
        status: dict[str, str] = {}
        for name, probe in self.probes.items():
            try:
                await probe()
                status[name] = "ok"
            except Exception as exc:
                status[name] = f"error: {type(exc).__name__}"
        return status

    async def aclose(self) -> None:
        if isinstance(self.queue, InProcessJobQueue):
            await self.queue.drain()
        for close in reversed(self.closers):
            await close()


def _providers(settings: Settings) -> tuple[EmbeddingProvider, AnswerGenerator, Reranker]:
    if settings.llm_provider == "offline":
        embedder: EmbeddingProvider = OfflineEmbeddingProvider()
        generator: AnswerGenerator = OfflineAnswerGenerator()
    else:
        from precedent.infrastructure.llm.openai_provider import (  # noqa: PLC0415 - optional path
            OpenAIAnswerGenerator,
            OpenAIEmbeddingProvider,
            create_client,
        )

        client = create_client(settings)
        embedder = OpenAIEmbeddingProvider(
            client,
            model=settings.openai_embedding_model,
            batch_size=settings.embedding_batch_size,
            max_retries=settings.openai_max_retries,
        )
        generator = OpenAIAnswerGenerator(
            client,
            model=settings.openai_chat_model,
            max_completion_tokens=settings.openai_max_completion_tokens,
            temperature=settings.openai_temperature,
            max_retries=settings.openai_max_retries,
        )

    reranker: Reranker
    if settings.reranker == "bm25":
        reranker = Bm25Reranker(blend=settings.bm25_blend)
    elif settings.reranker == "llm":
        from precedent.infrastructure.llm.openai_provider import (  # noqa: PLC0415
            LLMReranker,
            create_client,
        )

        reranker = LLMReranker(
            create_client(settings),
            model=settings.openai_chat_model,
            max_retries=settings.openai_max_retries,
        )
    else:
        reranker = NoopReranker()
    return embedder, generator, reranker


def _database_probe(engine: AsyncEngine) -> Probe:
    async def probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return probe


async def build_container(settings: Settings) -> Container:
    """Builds the production object graph: Postgres, Redis (if configured) and model providers."""
    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    probes: dict[str, Probe] = {"database": _database_probe(engine)}
    closers: list[Closer] = [engine.dispose]

    redis = None
    if settings.redis_url:
        redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        probes["redis"] = redis.ping
        closers.append(redis.aclose)

    embedder, generator, reranker = _providers(settings)
    infra = Infrastructure(
        workspaces=PostgresWorkspaceRepository(sessions),
        api_keys=PostgresApiKeyRepository(sessions),
        documents=PostgresDocumentRepository(sessions),
        jobs=PostgresJobRepository(sessions),
        usage=PostgresUsageRepository(sessions),
        index=PostgresSearchIndex(sessions, ef_search=settings.hnsw_ef_search),
        cache=RedisCache(redis) if redis is not None else NullCache(),
        queue=ArqJobQueue(redis) if redis is not None else InProcessJobQueue(),
        rate_limiter=(
            RedisRateLimiter(redis, limit_per_minute=settings.rate_limit_per_minute)
            if redis is not None
            else InMemoryRateLimiter(limit_per_minute=settings.rate_limit_per_minute)
        ),
        embedder=embedder,
        generator=generator,
        reranker=reranker,
        probes=probes,
        closers=closers,
    )
    return wire(settings, infra)


def wire(settings: Settings, infra: Infrastructure) -> Container:
    """Assembles the services on top of ``infra``."""
    embedder = CachedEmbeddingProvider(
        infra.embedder, infra.cache, ttl_s=settings.embedding_cache_ttl_s
    )
    ingestion = IngestionService(
        documents=infra.documents,
        jobs=infra.jobs,
        queue=infra.queue,
        embedder=embedder,
        usage=infra.usage,
        guard=InjectionGuard(),
        config=IngestionConfig(
            chunk_max_tokens=settings.chunk_max_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
            max_document_bytes=settings.max_document_bytes,
            max_signatures_per_chunk=settings.max_signatures_per_chunk,
        ),
    )
    retrieval = RetrievalService(
        index=infra.index,
        embedder=embedder,
        reranker=infra.reranker,
        config=RetrievalConfig(
            candidate_pool=settings.candidate_pool,
            rrf_k=settings.rrf_k,
            weight_dense=settings.rrf_weight_dense,
            weight_lexical=settings.rrf_weight_lexical,
            weight_signature=settings.rrf_weight_signature,
        ),
    )
    answers = AnswerService(
        retrieval=retrieval,
        generator=infra.generator,
        workspaces=infra.workspaces,
        usage=infra.usage,
        cache=infra.cache,
        config=AnsweringConfig(
            context_token_budget=settings.context_token_budget,
            cache_ttl_s=settings.answer_cache_ttl_s,
        ),
    )

    if isinstance(infra.queue, InProcessJobQueue):

        async def run_inline(job_id: UUID) -> None:
            try:
                await ingestion.process(job_id)
            except ProviderError as exc:
                await ingestion.fail(job_id, exc.message)

        infra.queue.bind(run_inline)

    return Container(
        settings=settings,
        cache=infra.cache,
        queue=infra.queue,
        rate_limiter=infra.rate_limiter,
        workspaces=infra.workspaces,
        documents=infra.documents,
        jobs=infra.jobs,
        index=infra.index,
        embedder=embedder,
        generator=infra.generator,
        ingestion=ingestion,
        retrieval=retrieval,
        answers=answers,
        incidents=IncidentService(retrieval),
        api_keys=ApiKeyService(infra.api_keys, infra.workspaces),
        usage=UsageService(infra.usage, settings.model_prices()),
        probes=infra.probes,
        closers=infra.closers,
    )
