"""In-memory adapters for every port, used by unit tests.

They follow the contracts of the Postgres adapters (idempotent upserts, superseded writes,
corpus-version bumps, job state transitions) closely enough that services, the worker and the
API can be tested without a database. ``tests/integration`` checks the real adapters against the
same behaviours.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from precedent import _core
from precedent.config import Settings
from precedent.container import Container, Infrastructure, wire
from precedent.domain.errors import NotFoundError, SupersededError
from precedent.domain.models import (
    ChannelHit,
    ChunkRecord,
    CreatedApiKey,
    Document,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Principal,
    TokenUsage,
    UsageSummary,
    Workspace,
)
from precedent.domain.ports import EmbeddingBatch, Generation
from precedent.infrastructure.cache import NullCache
from precedent.infrastructure.llm.offline import OfflineAnswerGenerator, OfflineEmbeddingProvider
from precedent.infrastructure.queue import InProcessJobQueue
from precedent.infrastructure.ratelimit import InMemoryRateLimiter
from precedent.services.reranking import Bm25Reranker

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from precedent.domain.models import (
        ChunkDraft,
        DocumentInput,
        DocumentKind,
        Scope,
        SearchFilters,
    )
    from precedent.domain.ports import Cache, JobQueue, SourceContext


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class StoredChunk:
    record: ChunkRecord
    workspace_id: UUID
    embedding: list[float]


@dataclass
class Store:
    workspaces: dict[UUID, Workspace] = field(default_factory=dict)
    keys: dict[str, tuple[Principal, bool]] = field(default_factory=dict)  # hash -> (p, revoked)
    documents: dict[UUID, Document] = field(default_factory=dict)
    chunks: dict[UUID, StoredChunk] = field(default_factory=dict)
    jobs: dict[UUID, IngestionJob] = field(default_factory=dict)
    usage: list[tuple[UUID, str, str, TokenUsage, datetime]] = field(default_factory=list)

    def bump(self, workspace_id: UUID) -> None:
        ws = self.workspaces[workspace_id]
        self.workspaces[workspace_id] = replace(ws, corpus_version=ws.corpus_version + 1)


class FakeWorkspaces:
    def __init__(self, store: Store) -> None:
        self.s = store

    async def ensure(self, slug: str) -> Workspace:
        found = await self.get_by_slug(slug)
        if found:
            return found
        ws = Workspace(id=uuid.uuid4(), slug=slug, corpus_version=0)
        self.s.workspaces[ws.id] = ws
        return ws

    async def get(self, workspace_id: UUID) -> Workspace | None:
        return self.s.workspaces.get(workspace_id)

    async def get_by_slug(self, slug: str) -> Workspace | None:
        return next((w for w in self.s.workspaces.values() if w.slug == slug), None)

    async def delete(self, workspace_id: UUID) -> None:
        self.s.workspaces.pop(workspace_id, None)
        for doc_id in [d.id for d in self.s.documents.values() if d.workspace_id == workspace_id]:
            del self.s.documents[doc_id]
        for chunk_id in [c for c, v in self.s.chunks.items() if v.workspace_id == workspace_id]:
            del self.s.chunks[chunk_id]


class FakeApiKeys:
    def __init__(self, store: Store) -> None:
        self.s = store

    async def authenticate(self, key_hash: str) -> Principal | None:
        found = self.s.keys.get(key_hash)
        if found is None or found[1]:
            return None
        return found[0]

    async def create(
        self,
        workspace: Workspace,
        name: str,
        scopes: frozenset[Scope],
        key_hash: str,
        key_prefix: str,
        secret: str,
    ) -> CreatedApiKey:
        principal = Principal(
            key_id=uuid.uuid4(),
            name=name,
            workspace_id=workspace.id,
            workspace_slug=workspace.slug,
            scopes=scopes,
        )
        self.s.keys[key_hash] = (principal, False)
        return CreatedApiKey(
            id=principal.key_id,
            name=name,
            workspace_slug=workspace.slug,
            scopes=scopes,
            secret=secret,
            created_at=now(),
        )

    async def exists(self, key_hash: str) -> bool:
        return key_hash in self.s.keys


class FakeDocuments:
    def __init__(self, store: Store) -> None:
        self.s = store

    async def upsert(
        self, workspace_id: UUID, document: DocumentInput, content_hash: str
    ) -> tuple[Document, bool]:
        existing = next(
            (
                d
                for d in self.s.documents.values()
                if d.workspace_id == workspace_id and d.source_uri == document.source_uri
            ),
            None,
        )
        if existing is not None and existing.content_hash == content_hash:
            return existing, False
        stamp = now()
        stored = Document(
            id=existing.id if existing else uuid.uuid4(),
            workspace_id=workspace_id,
            source_uri=document.source_uri,
            kind=document.kind,
            title=document.title,
            content=document.content,
            content_hash=content_hash,
            services=document.services,
            tags=document.tags,
            severity=document.severity,
            occurred_at=document.occurred_at,
            attributes=dict(document.attributes),
            status=DocumentStatus.PENDING,
            chunk_count=existing.chunk_count if existing else 0,
            error=None,
            created_at=existing.created_at if existing else stamp,
            updated_at=stamp,
            indexed_at=existing.indexed_at if existing else None,
        )
        self.s.documents[stored.id] = stored
        return stored, True

    async def get(self, workspace_id: UUID, document_id: UUID) -> Document | None:
        doc = self.s.documents.get(document_id)
        return doc if doc and doc.workspace_id == workspace_id else None

    async def get_by_id(self, document_id: UUID) -> Document | None:
        return self.s.documents.get(document_id)

    async def list_documents(
        self, workspace_id: UUID, *, kind: DocumentKind | None, limit: int, offset: int
    ) -> tuple[list[Document], int]:
        docs = [
            d
            for d in self.s.documents.values()
            if d.workspace_id == workspace_id and (kind is None or d.kind == kind)
        ]
        docs.sort(key=lambda d: d.updated_at, reverse=True)
        return docs[offset : offset + limit], len(docs)

    async def delete(self, workspace_id: UUID, document_id: UUID) -> bool:
        if await self.get(workspace_id, document_id) is None:
            return False
        del self.s.documents[document_id]
        for chunk_id in [
            c for c, v in self.s.chunks.items() if v.record.document_id == document_id
        ]:
            del self.s.chunks[chunk_id]
        self.s.bump(workspace_id)
        return True

    async def replace_chunks(
        self,
        document_id: UUID,
        content_hash: str,
        chunks: Sequence[ChunkDraft],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        doc = self.s.documents.get(document_id)
        if doc is None:
            raise NotFoundError(f"document {document_id} does not exist")
        if doc.content_hash != content_hash:
            raise SupersededError("document content changed while indexing")
        for chunk_id in [
            c for c, v in self.s.chunks.items() if v.record.document_id == document_id
        ]:
            del self.s.chunks[chunk_id]
        for draft, vector in zip(chunks, embeddings, strict=True):
            record = ChunkRecord(
                chunk_id=uuid.uuid4(),
                document_id=doc.id,
                ordinal=draft.ordinal,
                text=draft.text,
                heading_path=draft.heading_path,
                start_line=draft.start_line,
                end_line=draft.end_line,
                signatures=draft.signatures,
                flagged=draft.flagged,
                document_title=doc.title,
                document_kind=doc.kind,
                source_uri=doc.source_uri,
                services=doc.services,
                severity=doc.severity,
                occurred_at=doc.occurred_at,
            )
            self.s.chunks[record.chunk_id] = StoredChunk(record, doc.workspace_id, list(vector))
        self.s.documents[document_id] = replace(
            doc,
            status=DocumentStatus.INDEXED,
            chunk_count=len(chunks),
            indexed_at=now(),
            error=None,
        )
        self.s.bump(doc.workspace_id)

    async def mark_failed(self, document_id: UUID, error: str) -> None:
        doc = self.s.documents.get(document_id)
        if doc is not None:
            self.s.documents[document_id] = replace(
                doc, status=DocumentStatus.FAILED, error=error[:2_000]
            )

    async def ids_for_reindex(self, workspace_id: UUID | None, *, pending_only: bool) -> list[UUID]:
        return [
            d.id
            for d in self.s.documents.values()
            if (workspace_id is None or d.workspace_id == workspace_id)
            and (not pending_only or d.status is not DocumentStatus.INDEXED)
        ]


class FakeSearchIndex:
    """Brute-force channels: cosine similarity, term overlap and signature overlap."""

    def __init__(self, store: Store) -> None:
        self.s = store

    def _candidates(self, workspace_id: UUID, filters: SearchFilters) -> list[StoredChunk]:
        return [
            c
            for c in self.s.chunks.values()
            if c.workspace_id == workspace_id
            and (not filters.kinds or c.record.document_kind in filters.kinds)
            and (not filters.services or set(filters.services) & set(c.record.services))
        ]

    @staticmethod
    def _top(scored: list[tuple[float, UUID]], limit: int) -> list[ChannelHit]:
        scored.sort(key=lambda item: (-item[0], str(item[1])))
        return [ChannelHit(chunk_id=cid, score=score) for score, cid in scored[:limit]]

    async def dense(
        self, workspace_id: UUID, embedding: Sequence[float], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]:
        norm = math.sqrt(sum(v * v for v in embedding)) or 1.0
        scored = []
        for c in self._candidates(workspace_id, filters):
            other = math.sqrt(sum(v * v for v in c.embedding)) or 1.0
            cosine = sum(a * b for a, b in zip(embedding, c.embedding, strict=True))
            scored.append((cosine / (norm * other), c.record.chunk_id))
        return self._top(scored, limit)

    async def lexical(
        self, workspace_id: UUID, terms: Sequence[str], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]:
        wanted = set(terms)
        scored = []
        for c in self._candidates(workspace_id, filters):
            overlap = len(wanted & set(_core.tokenize(c.record.text)))
            if overlap:
                scored.append((float(overlap), c.record.chunk_id))
        return self._top(scored, limit)

    async def signature(
        self, workspace_id: UUID, fingerprints: Sequence[str], filters: SearchFilters, limit: int
    ) -> list[ChannelHit]:
        wanted = set(fingerprints)
        scored = []
        for c in self._candidates(workspace_id, filters):
            overlap = len(wanted & set(c.record.signatures))
            if overlap:
                scored.append((float(overlap), c.record.chunk_id))
        return self._top(scored, limit)

    async def fetch(self, workspace_id: UUID, chunk_ids: Sequence[UUID]) -> list[ChunkRecord]:
        return [
            self.s.chunks[cid].record
            for cid in chunk_ids
            if cid in self.s.chunks and self.s.chunks[cid].workspace_id == workspace_id
        ]


_ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)


class FakeJobs:
    def __init__(self, store: Store) -> None:
        self.s = store

    async def create(
        self, workspace_id: UUID, document_id: UUID, content_hash: str
    ) -> IngestionJob:
        job = IngestionJob(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            document_id=document_id,
            content_hash=content_hash,
            status=JobStatus.QUEUED,
            attempts=0,
            error=None,
            created_at=now(),
            started_at=None,
            finished_at=None,
        )
        self.s.jobs[job.id] = job
        return job

    async def get(self, job_id: UUID) -> IngestionJob | None:
        return self.s.jobs.get(job_id)

    async def active_for_document(
        self, document_id: UUID, content_hash: str
    ) -> IngestionJob | None:
        return next(
            (
                j
                for j in self.s.jobs.values()
                if j.document_id == document_id
                and j.content_hash == content_hash
                and j.status in _ACTIVE
            ),
            None,
        )

    async def start(self, job_id: UUID) -> IngestionJob | None:
        job = self.s.jobs.get(job_id)
        if job is None:
            return None
        if job.status in _ACTIVE:
            job = replace(
                job, status=JobStatus.RUNNING, attempts=job.attempts + 1, started_at=now()
            )
            self.s.jobs[job_id] = job
        return job

    async def finish(
        self, job_id: UUID, status: JobStatus, error: str | None = None
    ) -> IngestionJob:
        job = self.s.jobs.get(job_id)
        if job is None:
            raise NotFoundError(f"job {job_id} does not exist")
        job = replace(job, status=status, error=error, finished_at=now())
        self.s.jobs[job_id] = job
        return job

    async def requeue(self, job_id: UUID, error: str) -> None:
        self.s.jobs[job_id] = replace(self.s.jobs[job_id], status=JobStatus.QUEUED, error=error)


class FakeUsage:
    def __init__(self, store: Store) -> None:
        self.s = store

    async def record(
        self, workspace_id: UUID, operation: str, model: str, usage: TokenUsage
    ) -> None:
        self.s.usage.append((workspace_id, operation, model, usage, now()))

    async def summary(self, workspace_id: UUID, since: datetime) -> list[UsageSummary]:
        groups: dict[tuple[str, str], list[TokenUsage]] = defaultdict(list)
        for ws, operation, model, usage, at in self.s.usage:
            if ws == workspace_id and at >= since:
                groups[operation, model].append(usage)
        return [
            UsageSummary(
                operation=operation,
                model=model,
                requests=len(items),
                prompt_tokens=sum(u.prompt_tokens for u in items),
                completion_tokens=sum(u.completion_tokens for u in items),
                estimated_cost_usd=None,
            )
            for (operation, model), items in sorted(groups.items())
        ]


class DictCache:
    """A dict-backed cache that ignores TTLs."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    async def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    async def set(self, key: str, value: bytes, ttl_s: int) -> None:
        self.data[key] = value

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        return [self.data.get(k) for k in keys]

    async def set_many(self, items: Sequence[tuple[str, bytes]], ttl_s: int) -> None:
        self.data.update(items)


class RecordingQueue:
    """A queue that only records job ids (the worker is driven explicitly in tests)."""

    def __init__(self) -> None:
        self.enqueued: list[UUID] = []

    async def enqueue(self, job_id: UUID) -> None:
        self.enqueued.append(job_id)


class ScriptedGenerator:
    """An answer generator returning canned text, with token usage."""

    def __init__(self, text: str, usage: TokenUsage | None = None) -> None:
        self.text = text
        self.usage = usage or TokenUsage(prompt_tokens=100, completion_tokens=20)
        self.calls: list[tuple[str, list[SourceContext]]] = []

    @property
    def model(self) -> str:
        return "scripted"

    async def generate(self, question: str, sources: Sequence[SourceContext]) -> Generation:
        self.calls.append((question, list(sources)))
        return Generation(text=self.text, usage=self.usage, model=self.model)


class CountingEmbedder:
    """Wraps the offline embedder and counts the texts it embeds."""

    def __init__(self) -> None:
        self.inner = OfflineEmbeddingProvider()
        self.texts: list[str] = []

    @property
    def model(self) -> str:
        return self.inner.model

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.texts.extend(texts)
        batch = await self.inner.embed(texts)
        return replace(batch, usage=TokenUsage(prompt_tokens=len(texts)))


def test_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "test",
        "llm_provider": "offline",
        "redis_url": None,
        "log_json": False,
        "tracing_enabled": False,
        "bootstrap_api_key": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


test_settings.__test__ = False  # not a pytest test


def fake_container(
    settings: Settings | None = None,
    *,
    store: Store | None = None,
    queue: JobQueue | None = None,
    cache: Cache | None = None,
    embedder: object | None = None,
    generator: object | None = None,
    reranker: object | None = None,
) -> tuple[Container, Store]:
    settings = settings or test_settings()
    store = store or Store()
    infra = Infrastructure(
        workspaces=FakeWorkspaces(store),
        api_keys=FakeApiKeys(store),
        documents=FakeDocuments(store),
        jobs=FakeJobs(store),
        usage=FakeUsage(store),
        index=FakeSearchIndex(store),
        cache=cache or NullCache(),
        queue=queue or InProcessJobQueue(),
        rate_limiter=InMemoryRateLimiter(limit_per_minute=settings.rate_limit_per_minute),
        embedder=embedder or OfflineEmbeddingProvider(),
        generator=generator or OfflineAnswerGenerator(),
        reranker=reranker or Bm25Reranker(blend=settings.bm25_blend),
        probes={"memory": _ok},
    )
    return wire(settings, infra), store


async def _ok() -> None:
    return None
