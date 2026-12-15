"""Postgres implementations of the persistence ports.

CRUD goes through the ORM; the three retrieval channels are hand-written SQL so the query plans
(HNSW index scan, GIN full-text match, GIN array overlap) are explicit and reviewable.
Each method runs in its own short transaction.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import bindparam, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.types import String, Text

from precedent.domain.errors import NotFoundError, SupersededError
from precedent.domain.models import (
    EMBEDDING_DIM,
    ChannelHit,
    ChunkRecord,
    CreatedApiKey,
    Document,
    DocumentKind,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Principal,
    Scope,
    UsageSummary,
    Workspace,
)
from precedent.infrastructure.db.tables import (
    ApiKeyRow,
    ChunkRow,
    DocumentRow,
    IngestionJobRow,
    LlmUsageRow,
    WorkspaceRow,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from precedent.domain.models import ChunkDraft, DocumentInput, SearchFilters, TokenUsage

    Sessions = async_sessionmaker[AsyncSession]

MAX_LEXICAL_TERMS = 64
_ACTIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)


def _now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- row mapping


def _workspace(row: WorkspaceRow) -> Workspace:
    return Workspace(id=row.id, slug=row.slug, corpus_version=row.corpus_version)


def _document(row: DocumentRow) -> Document:
    return Document(
        id=row.id,
        workspace_id=row.workspace_id,
        source_uri=row.source_uri,
        kind=DocumentKind(row.kind),
        title=row.title,
        content=row.content,
        content_hash=row.content_hash,
        services=tuple(row.services or ()),
        tags=tuple(row.tags or ()),
        severity=row.severity,
        occurred_at=row.occurred_at,
        attributes=dict(row.attributes or {}),
        status=DocumentStatus(row.status),
        chunk_count=row.chunk_count,
        error=row.error,
        created_at=row.created_at,
        updated_at=row.updated_at,
        indexed_at=row.indexed_at,
    )


def _job(row: IngestionJobRow) -> IngestionJob:
    return IngestionJob(
        id=row.id,
        workspace_id=row.workspace_id,
        document_id=row.document_id,
        content_hash=row.content_hash,
        status=JobStatus(row.status),
        attempts=row.attempts,
        error=row.error,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


# --------------------------------------------------------------------------- workspaces and keys


class PostgresWorkspaceRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def ensure(self, slug: str) -> Workspace:
        async with self._sessions() as session, session.begin():
            await session.execute(
                pg_insert(WorkspaceRow)
                .values(id=uuid.uuid4(), slug=slug)
                .on_conflict_do_nothing(index_elements=["slug"])
            )
            row = await session.scalar(select(WorkspaceRow).where(WorkspaceRow.slug == slug))
            if row is None:  # pragma: no cover - the insert above guarantees a row
                raise NotFoundError(f"workspace {slug!r} could not be created")
            return _workspace(row)

    async def get(self, workspace_id: uuid.UUID) -> Workspace | None:
        async with self._sessions() as session:
            row = await session.get(WorkspaceRow, workspace_id)
            return _workspace(row) if row else None

    async def get_by_slug(self, slug: str) -> Workspace | None:
        async with self._sessions() as session:
            row = await session.scalar(select(WorkspaceRow).where(WorkspaceRow.slug == slug))
            return _workspace(row) if row else None

    async def delete(self, workspace_id: uuid.UUID) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(delete(WorkspaceRow).where(WorkspaceRow.id == workspace_id))


class PostgresApiKeyRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def authenticate(self, key_hash: str) -> Principal | None:
        async with self._sessions() as session, session.begin():
            row = (
                await session.execute(
                    select(ApiKeyRow, WorkspaceRow.slug)
                    .join(WorkspaceRow, WorkspaceRow.id == ApiKeyRow.workspace_id)
                    .where(ApiKeyRow.key_hash == key_hash, ApiKeyRow.revoked_at.is_(None))
                )
            ).first()
            if row is None:
                return None
            key, slug = row
            key.last_used_at = _now()
            return Principal(
                key_id=key.id,
                name=key.name,
                workspace_id=key.workspace_id,
                workspace_slug=slug,
                scopes=frozenset(Scope(s) for s in key.scopes),
            )

    async def create(
        self,
        workspace: Workspace,
        name: str,
        scopes: frozenset[Scope],
        key_hash: str,
        key_prefix: str,
        secret: str,
    ) -> CreatedApiKey:
        async with self._sessions() as session, session.begin():
            row = ApiKeyRow(
                id=uuid.uuid4(),
                workspace_id=workspace.id,
                name=name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                scopes=sorted(s.value for s in scopes),
                created_at=_now(),
            )
            session.add(row)
        return CreatedApiKey(
            id=row.id,
            name=name,
            workspace_slug=workspace.slug,
            scopes=scopes,
            secret=secret,
            created_at=row.created_at,
        )

    async def exists(self, key_hash: str) -> bool:
        async with self._sessions() as session:
            found = await session.scalar(
                select(func.count()).select_from(ApiKeyRow).where(ApiKeyRow.key_hash == key_hash)
            )
            return bool(found)


# --------------------------------------------------------------------------- documents


class PostgresDocumentRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def upsert(
        self, workspace_id: uuid.UUID, document: DocumentInput, content_hash: str
    ) -> tuple[Document, bool]:
        values: dict[str, Any] = {
            "kind": document.kind.value,
            "title": document.title,
            "content": document.content,
            "content_hash": content_hash,
            "services": list(document.services),
            "tags": list(document.tags),
            "severity": document.severity,
            "occurred_at": document.occurred_at,
            "attributes": dict(document.attributes),
            "status": DocumentStatus.PENDING.value,
            "error": None,
        }
        stmt = pg_insert(DocumentRow).values(
            id=uuid.uuid4(), workspace_id=workspace_id, source_uri=document.source_uri, **values
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["workspace_id", "source_uri"],
            set_={**{k: stmt.excluded[k] for k in values}, "updated_at": func.now()},
            where=DocumentRow.content_hash != stmt.excluded.content_hash,
        ).returning(DocumentRow)

        async with self._sessions() as session, session.begin():
            row = await session.scalar(upsert, execution_options={"populate_existing": True})
            if row is not None:
                return _document(row), True
            existing = await session.scalar(
                select(DocumentRow).where(
                    DocumentRow.workspace_id == workspace_id,
                    DocumentRow.source_uri == document.source_uri,
                )
            )
            if existing is None:  # pragma: no cover - conflict implies the row exists
                raise NotFoundError("document vanished during upsert")
            return _document(existing), False

    async def get(self, workspace_id: uuid.UUID, document_id: uuid.UUID) -> Document | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(DocumentRow).where(
                    DocumentRow.id == document_id, DocumentRow.workspace_id == workspace_id
                )
            )
            return _document(row) if row else None

    async def get_by_id(self, document_id: uuid.UUID) -> Document | None:
        async with self._sessions() as session:
            row = await session.get(DocumentRow, document_id)
            return _document(row) if row else None

    async def list_documents(
        self,
        workspace_id: uuid.UUID,
        *,
        kind: DocumentKind | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Document], int]:
        conditions = [DocumentRow.workspace_id == workspace_id]
        if kind is not None:
            conditions.append(DocumentRow.kind == kind.value)
        async with self._sessions() as session:
            total = await session.scalar(
                select(func.count()).select_from(DocumentRow).where(*conditions)
            )
            rows = await session.scalars(
                select(DocumentRow)
                .where(*conditions)
                .order_by(DocumentRow.updated_at.desc(), DocumentRow.id)
                .limit(limit)
                .offset(offset)
            )
            return [_document(r) for r in rows], int(total or 0)

    async def delete(self, workspace_id: uuid.UUID, document_id: uuid.UUID) -> bool:
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                delete(DocumentRow)
                .where(DocumentRow.id == document_id, DocumentRow.workspace_id == workspace_id)
                .returning(DocumentRow.id)
            )
            deleted = result.first() is not None
            if deleted:
                await _bump_corpus_version(session, workspace_id)
            return deleted

    async def replace_chunks(
        self,
        document_id: uuid.UUID,
        content_hash: str,
        chunks: Sequence[ChunkDraft],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(DocumentRow).where(DocumentRow.id == document_id).with_for_update()
            )
            if row is None:
                raise NotFoundError(f"document {document_id} does not exist")
            if row.content_hash != content_hash:
                raise SupersededError("document content changed while indexing")
            await session.execute(delete(ChunkRow).where(ChunkRow.document_id == document_id))
            if chunks:
                await session.execute(
                    insert(ChunkRow),
                    [
                        {
                            "id": uuid.uuid4(),
                            "document_id": document_id,
                            "workspace_id": row.workspace_id,
                            "ordinal": chunk.ordinal,
                            "text": chunk.text,
                            "heading_path": list(chunk.heading_path),
                            "start_line": chunk.start_line,
                            "end_line": chunk.end_line,
                            "token_estimate": chunk.token_estimate,
                            "signatures": list(chunk.signatures),
                            "flagged": chunk.flagged,
                            "kind": row.kind,
                            "services": list(row.services or ()),
                            "embedding": list(vector),
                        }
                        for chunk, vector in zip(chunks, embeddings, strict=True)
                    ],
                )
            row.status = DocumentStatus.INDEXED.value
            row.chunk_count = len(chunks)
            row.indexed_at = _now()
            row.error = None
            await _bump_corpus_version(session, row.workspace_id)

    async def mark_failed(self, document_id: uuid.UUID, error: str) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(
                update(DocumentRow)
                .where(DocumentRow.id == document_id)
                .values(status=DocumentStatus.FAILED.value, error=error[:2_000])
            )

    async def ids_for_reindex(
        self, workspace_id: uuid.UUID | None, *, pending_only: bool
    ) -> list[uuid.UUID]:
        stmt = select(DocumentRow.id).order_by(DocumentRow.created_at)
        if workspace_id is not None:
            stmt = stmt.where(DocumentRow.workspace_id == workspace_id)
        if pending_only:
            stmt = stmt.where(DocumentRow.status != DocumentStatus.INDEXED.value)
        async with self._sessions() as session:
            return list(await session.scalars(stmt))


async def _bump_corpus_version(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    """Invalidates cached answers for the workspace (the version is part of the cache key)."""
    await session.execute(
        update(WorkspaceRow)
        .where(WorkspaceRow.id == workspace_id)
        .values(corpus_version=WorkspaceRow.corpus_version + 1)
    )


# --------------------------------------------------------------------------- search


class PostgresSearchIndex:
    def __init__(self, sessions: Sessions, *, ef_search: int = 100) -> None:
        self._sessions = sessions
        self._ef_search = int(ef_search)

    @staticmethod
    def _filters(filters: SearchFilters) -> tuple[str, dict[str, Any], list[Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        binds: list[Any] = []
        if filters.kinds:
            clauses.append("AND kind = ANY(:kinds)")
            params["kinds"] = [k.value for k in filters.kinds]
            binds.append(bindparam("kinds", type_=ARRAY(String)))
        if filters.services:
            clauses.append("AND services && :services")
            params["services"] = list(filters.services)
            binds.append(bindparam("services", type_=ARRAY(Text)))
        return " ".join(clauses), params, binds

    async def dense(
        self,
        workspace_id: uuid.UUID,
        embedding: Sequence[float],
        filters: SearchFilters,
        limit: int,
    ) -> list[ChannelHit]:
        where, params, binds = self._filters(filters)
        # `where` is assembled from constant fragments only; all values are bound parameters.
        sql = text(
            f"""
            SELECT id, 1 - (embedding <=> :embedding) AS score
            FROM chunks
            WHERE workspace_id = :workspace_id {where}
            ORDER BY embedding <=> :embedding
            LIMIT :limit
            """  # noqa: S608
        ).bindparams(bindparam("embedding", type_=VECTOR(EMBEDDING_DIM)), *binds)
        async with self._sessions() as session, session.begin():
            # Iterative scans keep returning rows when the workspace/kind filters discard many
            # HNSW candidates (pgvector >= 0.8). Results may come back slightly out of order,
            # so they are re-sorted below.
            await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
            await session.execute(text(f"SET LOCAL hnsw.ef_search = {self._ef_search}"))
            rows = (
                await session.execute(
                    sql,
                    {
                        "embedding": list(embedding),
                        "workspace_id": workspace_id,
                        "limit": limit,
                        **params,
                    },
                )
            ).all()
        hits = [ChannelHit(chunk_id=row.id, score=float(row.score)) for row in rows]
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits

    async def lexical(
        self,
        workspace_id: uuid.UUID,
        terms: Sequence[str],
        filters: SearchFilters,
        limit: int,
    ) -> list[ChannelHit]:
        # Terms come from the Rust tokenizer, so they are purely alphanumeric and safe to join
        # into an OR query; dedupe while keeping order.
        unique = list(dict.fromkeys(t for t in terms if t.isalnum()))[:MAX_LEXICAL_TERMS]
        if not unique:
            return []
        where, params, binds = self._filters(filters)
        sql = text(
            f"""
            SELECT id, ts_rank_cd(search_vector, query, 32) AS score
            FROM chunks, to_tsquery('english', :tsquery) AS query
            WHERE workspace_id = :workspace_id AND search_vector @@ query {where}
            ORDER BY score DESC, id
            LIMIT :limit
            """  # noqa: S608
        ).bindparams(*binds)
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    sql,
                    {
                        "tsquery": " | ".join(unique),
                        "workspace_id": workspace_id,
                        "limit": limit,
                        **params,
                    },
                )
            ).all()
        return [ChannelHit(chunk_id=row.id, score=float(row.score)) for row in rows]

    async def signature(
        self,
        workspace_id: uuid.UUID,
        fingerprints: Sequence[str],
        filters: SearchFilters,
        limit: int,
    ) -> list[ChannelHit]:
        if not fingerprints:
            return []
        where, params, binds = self._filters(filters)
        sql = text(
            f"""
            SELECT id,
                   cardinality(ARRAY(
                       SELECT unnest(signatures) INTERSECT SELECT unnest(:fingerprints)
                   )) AS score
            FROM chunks
            WHERE workspace_id = :workspace_id AND signatures && :fingerprints {where}
            ORDER BY score DESC, id
            LIMIT :limit
            """  # noqa: S608
        ).bindparams(bindparam("fingerprints", type_=ARRAY(Text)), *binds)
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    sql,
                    {
                        "fingerprints": list(fingerprints),
                        "workspace_id": workspace_id,
                        "limit": limit,
                        **params,
                    },
                )
            ).all()
        return [ChannelHit(chunk_id=row.id, score=float(row.score)) for row in rows]

    async def fetch(
        self, workspace_id: uuid.UUID, chunk_ids: Sequence[uuid.UUID]
    ) -> list[ChunkRecord]:
        if not chunk_ids:
            return []
        stmt = (
            select(ChunkRow, DocumentRow)
            .join(DocumentRow, DocumentRow.id == ChunkRow.document_id)
            .where(ChunkRow.workspace_id == workspace_id, ChunkRow.id.in_(list(chunk_ids)))
        )
        async with self._sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            ChunkRecord(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                ordinal=chunk.ordinal,
                text=chunk.text,
                heading_path=tuple(chunk.heading_path),
                start_line=chunk.start_line,
                end_line=chunk.end_line,
                signatures=tuple(chunk.signatures),
                flagged=chunk.flagged,
                document_title=document.title,
                document_kind=DocumentKind(document.kind),
                source_uri=document.source_uri,
                services=tuple(document.services or ()),
                severity=document.severity,
                occurred_at=document.occurred_at,
            )
            for chunk, document in rows
        ]


# --------------------------------------------------------------------------- jobs and usage


class PostgresJobRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def create(
        self, workspace_id: uuid.UUID, document_id: uuid.UUID, content_hash: str
    ) -> IngestionJob:
        async with self._sessions() as session, session.begin():
            row = IngestionJobRow(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                document_id=document_id,
                content_hash=content_hash,
                status=JobStatus.QUEUED.value,
                attempts=0,
                created_at=_now(),
            )
            session.add(row)
        return _job(row)

    async def get(self, job_id: uuid.UUID) -> IngestionJob | None:
        async with self._sessions() as session:
            row = await session.get(IngestionJobRow, job_id)
            return _job(row) if row else None

    async def active_for_document(
        self, document_id: uuid.UUID, content_hash: str
    ) -> IngestionJob | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(IngestionJobRow)
                .where(
                    IngestionJobRow.document_id == document_id,
                    IngestionJobRow.content_hash == content_hash,
                    IngestionJobRow.status.in_(_ACTIVE_JOB_STATUSES),
                )
                .order_by(IngestionJobRow.created_at.desc())
                .limit(1)
            )
            return _job(row) if row else None

    async def start(self, job_id: uuid.UUID) -> IngestionJob | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                update(IngestionJobRow)
                .where(
                    IngestionJobRow.id == job_id,
                    IngestionJobRow.status.in_(_ACTIVE_JOB_STATUSES),
                )
                .values(
                    status=JobStatus.RUNNING.value,
                    attempts=IngestionJobRow.attempts + 1,
                    started_at=func.now(),
                )
                .returning(IngestionJobRow),
                execution_options={"populate_existing": True},
            )
            if row is None:
                row = await session.get(IngestionJobRow, job_id)
            return _job(row) if row else None

    async def finish(
        self, job_id: uuid.UUID, status: JobStatus, error: str | None = None
    ) -> IngestionJob:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                update(IngestionJobRow)
                .where(IngestionJobRow.id == job_id)
                .values(
                    status=status.value,
                    error=error[:2_000] if error else None,
                    finished_at=func.now(),
                )
                .returning(IngestionJobRow),
                execution_options={"populate_existing": True},
            )
            if row is None:
                raise NotFoundError(f"job {job_id} does not exist")
            return _job(row)

    async def requeue(self, job_id: uuid.UUID, error: str) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(
                update(IngestionJobRow)
                .where(IngestionJobRow.id == job_id)
                .values(status=JobStatus.QUEUED.value, error=error[:2_000])
            )


class PostgresUsageRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def record(
        self, workspace_id: uuid.UUID, operation: str, model: str, usage: TokenUsage
    ) -> None:
        async with self._sessions() as session, session.begin():
            session.add(
                LlmUsageRow(
                    workspace_id=workspace_id,
                    operation=operation,
                    model=model,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                )
            )

    async def summary(self, workspace_id: uuid.UUID, since: datetime) -> list[UsageSummary]:
        stmt = (
            select(
                LlmUsageRow.operation,
                LlmUsageRow.model,
                func.count(),
                func.coalesce(func.sum(LlmUsageRow.prompt_tokens), 0),
                func.coalesce(func.sum(LlmUsageRow.completion_tokens), 0),
            )
            .where(LlmUsageRow.workspace_id == workspace_id, LlmUsageRow.created_at >= since)
            .group_by(LlmUsageRow.operation, LlmUsageRow.model)
            .order_by(LlmUsageRow.operation, LlmUsageRow.model)
        )
        async with self._sessions() as session:
            rows = (await session.execute(stmt)).all()
        return [
            UsageSummary(
                operation=operation,
                model=model,
                requests=int(count),
                prompt_tokens=int(prompt),
                completion_tokens=int(completion),
                estimated_cost_usd=None,
            )
            for operation, model, count, prompt, completion in rows
        ]
