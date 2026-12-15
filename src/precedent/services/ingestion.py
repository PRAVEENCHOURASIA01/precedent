"""Document ingestion: submit (API side) and process (worker side). See ADR 0009."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from precedent import _core
from precedent.domain.errors import NotFoundError, SupersededError, ValidationError
from precedent.domain.models import (
    ChunkDraft,
    Document,
    DocumentInput,
    DocumentKind,
    DocumentStatus,
    IngestionJob,
    JobStatus,
)
from precedent.observability.logging import get_logger
from precedent.observability.metrics import FLAGGED_CHUNKS, INGESTION_CHUNKS, INGESTION_JOBS
from precedent.observability.tracing import tracer

if TYPE_CHECKING:
    from uuid import UUID

    from precedent.domain.ports import (
        DocumentRepository,
        EmbeddingProvider,
        JobQueue,
        JobRepository,
        UsageRepository,
    )
    from precedent.services.guard import InjectionGuard

log = get_logger(__name__)

MAX_TITLE_CHARS = 300
MAX_SOURCE_URI_CHARS = 1_000
MAX_LABELS = 32


@dataclass(frozen=True, slots=True)
class IngestionConfig:
    chunk_max_tokens: int = 350
    chunk_overlap_tokens: int = 40
    max_document_bytes: int = 2_000_000
    max_signatures_per_chunk: int = 16


@dataclass(frozen=True, slots=True)
class SubmitResult:
    document: Document
    job: IngestionJob | None
    unchanged: bool


def contextual_text(document: Document, chunk: ChunkDraft) -> str:
    """The text that is embedded: the chunk prefixed with its document title and section path.

    Prefixing gives short chunks ("Restart the pool.") the context they need to be retrieved by
    questions that mention the service or the incident.
    """
    header = document.title
    if chunk.heading_path:
        header = f"{header} > {' > '.join(chunk.heading_path)}"
    if document.services:
        header = f"{header}\nservices: {', '.join(document.services)}"
    return f"{header}\n\n{chunk.text}"


def _validate(document: DocumentInput, max_bytes: int) -> None:
    if not document.content.strip():
        raise ValidationError("content must not be empty")
    size = len(document.content.encode())
    if size > max_bytes:
        raise ValidationError(f"content is {size} bytes; the limit is {max_bytes}")
    if not document.title.strip() or len(document.title) > MAX_TITLE_CHARS:
        raise ValidationError(f"title must be 1-{MAX_TITLE_CHARS} characters")
    if not document.source_uri.strip() or len(document.source_uri) > MAX_SOURCE_URI_CHARS:
        raise ValidationError(f"source_uri must be 1-{MAX_SOURCE_URI_CHARS} characters")
    if len(document.services) > MAX_LABELS or len(document.tags) > MAX_LABELS:
        raise ValidationError(f"at most {MAX_LABELS} services and {MAX_LABELS} tags are allowed")


class IngestionService:
    def __init__(
        self,
        documents: DocumentRepository,
        jobs: JobRepository,
        queue: JobQueue,
        embedder: EmbeddingProvider,
        usage: UsageRepository,
        guard: InjectionGuard,
        config: IngestionConfig,
    ) -> None:
        self._documents = documents
        self._jobs = jobs
        self._queue = queue
        self._embedder = embedder
        self._usage = usage
        self._guard = guard
        self._config = config

    # ------------------------------------------------------------------ API side

    async def submit(
        self, workspace_id: UUID, document: DocumentInput, *, enqueue: bool = True
    ) -> SubmitResult:
        """Stores the document and schedules indexing. Idempotent per content hash."""
        _validate(document, self._config.max_document_bytes)
        content_hash = document.content_hash()
        stored, changed = await self._documents.upsert(workspace_id, document, content_hash)

        if not changed and stored.status is DocumentStatus.INDEXED:
            return SubmitResult(document=stored, job=None, unchanged=True)

        active = await self._jobs.active_for_document(stored.id, content_hash)
        if active is not None:
            return SubmitResult(document=stored, job=active, unchanged=not changed)

        job = await self._jobs.create(workspace_id, stored.id, content_hash)
        if enqueue:
            await self._queue.enqueue(job.id)
        log.info(
            "document.submitted",
            document_id=str(stored.id),
            job_id=str(job.id),
            kind=stored.kind.value,
            changed=changed,
        )
        return SubmitResult(document=stored, job=job, unchanged=False)

    async def ingest_now(self, workspace_id: UUID, document: DocumentInput) -> SubmitResult:
        """Submits and indexes in-process (CLI, evaluation). Bypasses the queue."""
        submitted = await self.submit(workspace_id, document, enqueue=False)
        if submitted.job is None:
            return submitted
        job = await self.process(submitted.job.id)
        refreshed = await self._documents.get(workspace_id, submitted.document.id)
        return SubmitResult(document=refreshed or submitted.document, job=job, unchanged=False)

    async def reindex(self, workspace_id: UUID | None, *, pending_only: bool) -> list[IngestionJob]:
        """Re-enqueues documents (all, or only those not yet indexed)."""
        jobs = []
        for document_id in await self._documents.ids_for_reindex(
            workspace_id, pending_only=pending_only
        ):
            document = await self._documents.get_by_id(document_id)
            if document is None:
                continue
            job = await self._jobs.create(document.workspace_id, document.id, document.content_hash)
            await self._queue.enqueue(job.id)
            jobs.append(job)
        return jobs

    # ------------------------------------------------------------------ worker side

    async def process(self, job_id: UUID) -> IngestionJob:
        """Indexes the document a job refers to.

        Raises ``ProviderError`` for transient provider failures so the caller can retry;
        every other outcome is recorded on the job.
        """
        job = await self._jobs.start(job_id)
        if job is None:
            raise NotFoundError(f"job {job_id} does not exist")
        if job.status.is_terminal:
            return job  # duplicate delivery

        with tracer.start_as_current_span("ingestion.process") as span:
            span.set_attribute("precedent.job_id", str(job_id))
            document = await self._documents.get_by_id(job.document_id)
            if document is None:
                return await self._finish(job_id, JobStatus.FAILED, "document was deleted")
            if document.content_hash != job.content_hash:
                return await self._finish(job_id, JobStatus.SUPERSEDED)

            drafts = await asyncio.to_thread(self.chunk_document, document)
            span.set_attribute("precedent.chunks", len(drafts))
            embedding = await self._embedder.embed([contextual_text(document, d) for d in drafts])
            if embedding.usage.total_tokens:
                await self._usage.record(
                    document.workspace_id, "embed_document", embedding.model, embedding.usage
                )
            try:
                await self._documents.replace_chunks(
                    document.id, job.content_hash, drafts, embedding.vectors
                )
            except SupersededError:
                return await self._finish(job_id, JobStatus.SUPERSEDED)

        INGESTION_CHUNKS.inc(len(drafts))
        FLAGGED_CHUNKS.inc(sum(d.flagged for d in drafts))
        log.info(
            "document.indexed",
            document_id=str(document.id),
            job_id=str(job_id),
            chunks=len(drafts),
            flagged=sum(d.flagged for d in drafts),
        )
        return await self._finish(job_id, JobStatus.SUCCEEDED)

    async def fail(self, job_id: UUID, error: str) -> IngestionJob:
        """Records a permanent failure on the job and its document."""
        job = await self._finish(job_id, JobStatus.FAILED, error)
        await self._documents.mark_failed(job.document_id, error)
        return job

    async def retry_later(self, job_id: UUID, error: str) -> None:
        await self._jobs.requeue(job_id, error)

    def chunk_document(self, document: Document) -> list[ChunkDraft]:
        """CPU-bound: chunking and signature extraction run in Rust without the GIL."""
        max_tokens = self._config.chunk_max_tokens
        if document.kind is DocumentKind.LOG:
            # Logs have no structure worth preserving and benefit from tighter chunks.
            max_tokens = min(max_tokens, 200)
        chunks = _core.chunk_markdown(
            document.content, max_tokens, min(self._config.chunk_overlap_tokens, max_tokens - 1)
        )
        drafts = []
        for ordinal, chunk in enumerate(chunks):
            signatures = (
                _core.extract_signatures(chunk.text, self._config.max_signatures_per_chunk)
                if self._config.max_signatures_per_chunk
                else []
            )
            verdict = self._guard.scan(chunk.text)
            drafts.append(
                ChunkDraft(
                    ordinal=ordinal,
                    text=chunk.text,
                    heading_path=tuple(chunk.heading_path),
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    token_estimate=chunk.token_estimate,
                    signatures=tuple(s.fingerprint for s in signatures),
                    flagged=verdict.flagged,
                )
            )
        return drafts

    async def _finish(
        self, job_id: UUID, status: JobStatus, error: str | None = None
    ) -> IngestionJob:
        INGESTION_JOBS.labels(status.value).inc()
        return await self._jobs.finish(job_id, status, error)
