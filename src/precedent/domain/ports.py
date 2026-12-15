"""Ports: the interfaces the services depend on.

Infrastructure adapters (Postgres, Redis, OpenAI, the offline provider) implement these
protocols; tests substitute in-memory fakes. Services never import an adapter directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from uuid import UUID

    from precedent.domain.models import (
        ChannelHit,
        ChunkDraft,
        ChunkRecord,
        CreatedApiKey,
        Document,
        DocumentInput,
        DocumentKind,
        IngestionJob,
        JobStatus,
        Principal,
        Scope,
        SearchFilters,
        SearchHit,
        TokenUsage,
        UsageSummary,
        Workspace,
    )


# --------------------------------------------------------------------------- model providers


@dataclass(frozen=True, slots=True)
class EmbeddingBatch:
    vectors: list[list[float]]
    usage: TokenUsage
    model: str


class EmbeddingProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch: ...


@dataclass(frozen=True, slots=True)
class SourceContext:
    """A numbered source handed to the answer generator."""

    index: int
    hit: SearchHit


@dataclass(frozen=True, slots=True)
class Generation:
    text: str
    usage: TokenUsage
    model: str


class AnswerGenerator(Protocol):
    @property
    def model(self) -> str: ...

    async def generate(self, question: str, sources: Sequence[SourceContext]) -> Generation: ...


@dataclass(frozen=True, slots=True)
class RerankResult:
    hits: list[SearchHit]
    usage: TokenUsage
    model: str | None = None


class Reranker(Protocol):
    @property
    def name(self) -> str: ...

    async def rerank(self, query: str, hits: list[SearchHit]) -> RerankResult: ...


# --------------------------------------------------------------------------- persistence


class WorkspaceRepository(Protocol):
    async def ensure(self, slug: str) -> Workspace: ...

    async def get(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_by_slug(self, slug: str) -> Workspace | None: ...

    async def delete(self, workspace_id: UUID) -> None: ...


class ApiKeyRepository(Protocol):
    async def authenticate(self, key_hash: str) -> Principal | None: ...

    async def create(
        self,
        workspace: Workspace,
        name: str,
        scopes: frozenset[Scope],
        key_hash: str,
        key_prefix: str,
        secret: str,
    ) -> CreatedApiKey: ...

    async def exists(self, key_hash: str) -> bool: ...


class DocumentRepository(Protocol):
    async def upsert(
        self, workspace_id: UUID, document: DocumentInput, content_hash: str
    ) -> tuple[Document, bool]:
        """Insert or update by ``(workspace, source_uri)``; returns ``(document, changed)``."""
        ...

    async def get(self, workspace_id: UUID, document_id: UUID) -> Document | None: ...

    async def get_by_id(self, document_id: UUID) -> Document | None: ...

    async def list_documents(
        self,
        workspace_id: UUID,
        *,
        kind: DocumentKind | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Document], int]: ...

    async def delete(self, workspace_id: UUID, document_id: UUID) -> bool: ...

    async def replace_chunks(
        self,
        document_id: UUID,
        content_hash: str,
        chunks: Sequence[ChunkDraft],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        """Atomically swap a document's chunks and mark it indexed.

        Raises ``SupersededError`` if the document's content hash no longer matches.
        """
        ...

    async def mark_failed(self, document_id: UUID, error: str) -> None: ...

    async def ids_for_reindex(
        self, workspace_id: UUID | None, *, pending_only: bool
    ) -> list[UUID]: ...


class SearchIndex(Protocol):
    async def dense(
        self, workspace_id: UUID, embedding: Sequence[float], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]: ...

    async def lexical(
        self, workspace_id: UUID, terms: Sequence[str], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]: ...

    async def signature(
        self, workspace_id: UUID, fingerprints: Sequence[str], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]: ...

    async def fetch(self, workspace_id: UUID, chunk_ids: Sequence[UUID]) -> list[ChunkRecord]: ...


class JobRepository(Protocol):
    async def create(
        self, workspace_id: UUID, document_id: UUID, content_hash: str
    ) -> IngestionJob: ...

    async def get(self, job_id: UUID) -> IngestionJob | None: ...

    async def active_for_document(
        self, document_id: UUID, content_hash: str
    ) -> IngestionJob | None: ...

    async def start(self, job_id: UUID) -> IngestionJob | None:
        """Mark a queued job as running and count the attempt. Terminal jobs are returned as-is."""
        ...

    async def finish(
        self, job_id: UUID, status: JobStatus, error: str | None = None
    ) -> IngestionJob: ...

    async def requeue(self, job_id: UUID, error: str) -> None: ...


class UsageRepository(Protocol):
    async def record(
        self, workspace_id: UUID, operation: str, model: str, usage: TokenUsage
    ) -> None: ...

    async def summary(self, workspace_id: UUID, since: datetime) -> list[UsageSummary]: ...


# --------------------------------------------------------------------------- messaging and caching


class JobQueue(Protocol):
    async def enqueue(self, job_id: UUID) -> None: ...


class Cache(Protocol):
    async def get(self, key: str) -> bytes | None: ...

    async def set(self, key: str, value: bytes, ttl_s: int) -> None: ...

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]: ...

    async def set_many(self, items: Sequence[tuple[str, bytes]], ttl_s: int) -> None: ...
