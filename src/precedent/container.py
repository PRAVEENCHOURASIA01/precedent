"""Composition root: builds adapters and services from settings.

The API, the worker, the CLI and the evaluation harness all build their object graph here, so
there is exactly one place that decides which adapter implements which port.
"""

from __future__ import annotations

from dataclasses import dataclass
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
    from uuid import UUID

    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

    from precedent.config import Settings
    from precedent.domain.ports import (
        AnswerGenerator,
        Cache,
        EmbeddingProvider,
        JobQueue,
        Reranker,
    )
    from precedent.infrastructure.ratelimit import RateLimiter

log = get_logger(__name__)


@dataclass(slots=True)
class Container:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    redis: ArqRedis | None
    cache: Cache
    queue: JobQueue
    rate_limiter: RateLimiter
    workspaces: PostgresWorkspaceRepository
    documents: PostgresDocumentRepository
    jobs: PostgresJobRepository
    embedder: EmbeddingProvider
    generator: AnswerGenerator
    ingestion: IngestionService
    retrieval: RetrievalService
    answers: AnswerService
    incidents: IncidentService
    api_keys: ApiKeyService
    usage: UsageService

    async def check_readiness(self) -> dict[str, str]:
        """Returns component -> "ok" | error description."""
        status: dict[str, str] = {}
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            status["database"] = "ok"
        except Exception as exc:
            status["database"] = f"error: {type(exc).__name__}"
        if self.redis is not None:
            try:
                await self.redis.ping()
                status["redis"] = "ok"
            except Exception as exc:
                status["redis"] = f"error: {type(exc).__name__}"
        return status

    async def aclose(self) -> None:
        if isinstance(self.queue, InProcessJobQueue):
            await self.queue.drain()
        if self.redis is not None:
            await self.redis.aclose()
        await self.engine.dispose()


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


async def build_container(settings: Settings) -> Container:
    engine = create_engine(settings)
    sessions = create_session_factory(engine)

    redis: ArqRedis | None = None
    if settings.redis_url:
        redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))

    cache: Cache = RedisCache(redis) if redis is not None else NullCache()
    rate_limiter: RateLimiter = (
        RedisRateLimiter(redis, limit_per_minute=settings.rate_limit_per_minute)
        if redis is not None
        else InMemoryRateLimiter(limit_per_minute=settings.rate_limit_per_minute)
    )
    queue: JobQueue = ArqJobQueue(redis) if redis is not None else InProcessJobQueue()

    workspaces = PostgresWorkspaceRepository(sessions)
    documents = PostgresDocumentRepository(sessions)
    jobs = PostgresJobRepository(sessions)
    usage_repo = PostgresUsageRepository(sessions)
    index = PostgresSearchIndex(sessions, ef_search=settings.hnsw_ef_search)

    raw_embedder, generator, reranker = _providers(settings)
    embedder = CachedEmbeddingProvider(raw_embedder, cache, ttl_s=settings.embedding_cache_ttl_s)

    ingestion = IngestionService(
        documents=documents,
        jobs=jobs,
        queue=queue,
        embedder=embedder,
        usage=usage_repo,
        guard=InjectionGuard(),
        config=IngestionConfig(
            chunk_max_tokens=settings.chunk_max_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
            max_document_bytes=settings.max_document_bytes,
            max_signatures_per_chunk=settings.max_signatures_per_chunk,
        ),
    )
    retrieval = RetrievalService(
        index=index,
        embedder=embedder,
        reranker=reranker,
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
        generator=generator,
        workspaces=workspaces,
        usage=usage_repo,
        cache=cache,
        config=AnsweringConfig(
            context_token_budget=settings.context_token_budget,
            cache_ttl_s=settings.answer_cache_ttl_s,
        ),
    )

    if isinstance(queue, InProcessJobQueue):

        async def run_inline(job_id: UUID) -> None:
            try:
                await ingestion.process(job_id)
            except ProviderError as exc:
                await ingestion.fail(job_id, exc.message)

        queue.bind(run_inline)

    return Container(
        settings=settings,
        engine=engine,
        sessions=sessions,
        redis=redis,
        cache=cache,
        queue=queue,
        rate_limiter=rate_limiter,
        workspaces=workspaces,
        documents=documents,
        jobs=jobs,
        embedder=embedder,
        generator=generator,
        ingestion=ingestion,
        retrieval=retrieval,
        answers=answers,
        incidents=IncidentService(retrieval),
        api_keys=ApiKeyService(PostgresApiKeyRepository(sessions), workspaces),
        usage=UsageService(usage_repo, settings.model_prices()),
    )
