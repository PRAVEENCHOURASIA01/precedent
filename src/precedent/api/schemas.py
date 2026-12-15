"""Request and response models (the public API contract).

These are deliberately separate from the domain dataclasses: the wire format can evolve
(versioned under ``/v1``) without forcing changes on the services.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from precedent.domain.models import (
    Answer,
    Document,
    DocumentInput,
    DocumentKind,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Scope,
    SearchHit,
    SimilarIncident,
    TokenUsage,
    UsageSummary,
)

Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[\w.:/@-]+$"),
]
"""A service name or tag: letters, digits and ``. _ : / @ -`` (e.g. ``payments-gateway``)."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- shared


class UsageOut(_Model):
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def of(cls, usage: TokenUsage) -> Self:
        return cls(prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens)


class Problem(_Model):
    """RFC 9457 problem details."""

    type: str = Field(examples=["urn:precedent:problem:not_found"])
    title: str
    status: int
    detail: str
    instance: str | None = None
    request_id: str | None = None
    errors: list[dict[str, object]] | None = None


# --------------------------------------------------------------------------- documents and jobs


class DocumentIn(_Model):
    source_uri: str = Field(
        min_length=1,
        max_length=1_000,
        description="Stable source identifier; re-submitting the same URI updates the document.",
        examples=["confluence://SRE/runbooks/payments-db-failover"],
    )
    kind: DocumentKind
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, description="Markdown or plain text.")
    services: list[Label] = Field(default_factory=list, max_length=32)
    tags: list[Label] = Field(default_factory=list, max_length=32)
    severity: Annotated[str, StringConstraints(max_length=32)] | None = None
    occurred_at: AwareDatetime | None = None
    attributes: dict[str, Annotated[str, StringConstraints(max_length=500)]] = Field(
        default_factory=dict, max_length=64
    )

    def to_domain(self) -> DocumentInput:
        return DocumentInput(
            source_uri=self.source_uri,
            kind=self.kind,
            title=self.title,
            content=self.content,
            services=tuple(dict.fromkeys(s.lower() for s in self.services)),
            tags=tuple(dict.fromkeys(t.lower() for t in self.tags)),
            severity=self.severity,
            occurred_at=self.occurred_at,
            attributes=dict(self.attributes),
        )


class DocumentOut(_Model):
    id: UUID
    source_uri: str
    kind: DocumentKind
    title: str
    services: list[str]
    tags: list[str]
    severity: str | None
    occurred_at: datetime | None
    attributes: dict[str, str]
    status: DocumentStatus
    chunk_count: int
    error: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime
    indexed_at: datetime | None
    content: str | None = None

    @classmethod
    def of(cls, doc: Document, *, include_content: bool = False) -> Self:
        return cls(
            id=doc.id,
            source_uri=doc.source_uri,
            kind=doc.kind,
            title=doc.title,
            services=list(doc.services),
            tags=list(doc.tags),
            severity=doc.severity,
            occurred_at=doc.occurred_at,
            attributes=dict(doc.attributes),
            status=doc.status,
            chunk_count=doc.chunk_count,
            error=doc.error,
            content_hash=doc.content_hash,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
            indexed_at=doc.indexed_at,
            content=doc.content if include_content else None,
        )


class JobOut(_Model):
    id: UUID
    document_id: UUID
    status: JobStatus
    attempts: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def of(cls, job: IngestionJob) -> Self:
        return cls(
            id=job.id,
            document_id=job.document_id,
            status=job.status,
            attempts=job.attempts,
            error=job.error,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )


class IngestResponse(_Model):
    document: DocumentOut
    job: JobOut | None
    unchanged: bool = Field(description="True if the content was already indexed; nothing to do.")


class DocumentPage(_Model):
    items: list[DocumentOut]
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------- search and answers


class _Filters(_Model):
    kinds: list[DocumentKind] = Field(default_factory=list, max_length=5)
    services: list[Label] = Field(default_factory=list, max_length=32)


class SearchRequest(_Filters):
    query: str = Field(default="", max_length=4_000, examples=["checkout latency after deploy"])
    error_text: str | None = Field(
        default=None,
        max_length=8_000,
        description="Optional log lines or a stack trace; matched by error signature.",
    )
    limit: int = Field(default=8, ge=1, le=50)

    @model_validator(mode="after")
    def _require_input(self) -> Self:
        if not self.query.strip() and not (self.error_text and self.error_text.strip()):
            raise ValueError("provide query, error_text, or both")
        return self


class ChunkOut(_Model):
    chunk_id: UUID
    document_id: UUID
    title: str
    kind: DocumentKind
    source_uri: str
    heading_path: list[str]
    start_line: int
    end_line: int
    text: str
    services: list[str]
    severity: str | None
    occurred_at: datetime | None
    flagged: bool = Field(description="Quarantined by the prompt-injection guard.")


class SearchHitOut(_Model):
    score: float
    ranks: dict[str, int] = Field(description="Rank of the chunk in each retrieval channel.")
    matched_signatures: list[str]
    chunk: ChunkOut

    @classmethod
    def of(cls, hit: SearchHit) -> Self:
        c = hit.chunk
        return cls(
            score=round(hit.score, 6),
            ranks=dict(hit.ranks),
            matched_signatures=list(hit.matched_signatures),
            chunk=ChunkOut(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                title=c.document_title,
                kind=c.document_kind,
                source_uri=c.source_uri,
                heading_path=list(c.heading_path),
                start_line=c.start_line,
                end_line=c.end_line,
                text=c.text,
                services=list(c.services),
                severity=c.severity,
                occurred_at=c.occurred_at,
                flagged=c.flagged,
            ),
        )


class SearchResponse(_Model):
    hits: list[SearchHitOut]
    reranker: str
    query_signatures: list[str]
    usage: UsageOut


class AnswerRequest(_Filters):
    question: str = Field(
        min_length=1, max_length=2_000, examples=["How do we recover from ledger replication lag?"]
    )
    limit: int = Field(default=6, ge=1, le=20, description="Number of sources to retrieve.")
    use_cache: bool = True


class CitationOut(_Model):
    index: int
    document_id: UUID
    chunk_id: UUID
    title: str
    kind: DocumentKind
    source_uri: str
    heading_path: list[str]
    start_line: int
    end_line: int


class AnswerResponse(_Model):
    question: str
    answer: str
    grounded: bool = Field(description="True if the answer carries at least one valid citation.")
    citations: list[CitationOut]
    warnings: list[str]
    model: str
    cached: bool
    usage: UsageOut

    @classmethod
    def of(cls, answer: Answer) -> Self:
        return cls(
            question=answer.question,
            answer=answer.text,
            grounded=answer.grounded,
            citations=[
                CitationOut(
                    index=c.index,
                    document_id=c.document_id,
                    chunk_id=c.chunk_id,
                    title=c.title,
                    kind=c.kind,
                    source_uri=c.source_uri,
                    heading_path=list(c.heading_path),
                    start_line=c.start_line,
                    end_line=c.end_line,
                )
                for c in answer.citations
            ],
            warnings=list(answer.warnings),
            model=answer.model,
            cached=answer.cached,
            usage=UsageOut.of(answer.usage),
        )


class SimilarIncidentsRequest(_Model):
    error_text: str = Field(min_length=1, max_length=8_000)
    services: list[Label] = Field(default_factory=list, max_length=32)
    limit: int = Field(default=5, ge=1, le=20)


class SimilarIncidentOut(_Model):
    document_id: UUID
    title: str
    kind: DocumentKind
    source_uri: str
    severity: str | None
    occurred_at: datetime | None
    services: list[str]
    score: float
    matched_signatures: list[str]
    snippet: str

    @classmethod
    def of(cls, incident: SimilarIncident) -> Self:
        return cls(
            document_id=incident.document_id,
            title=incident.title,
            kind=incident.kind,
            source_uri=incident.source_uri,
            severity=incident.severity,
            occurred_at=incident.occurred_at,
            services=list(incident.services),
            score=round(incident.score, 6),
            matched_signatures=list(incident.matched_signatures),
            snippet=incident.snippet,
        )


class SimilarIncidentsResponse(_Model):
    incidents: list[SimilarIncidentOut]
    query_signatures: list[str] = Field(
        description="Normalised error templates found in the input."
    )
    usage: UsageOut


# --------------------------------------------------------------------------- admin


class ApiKeyCreate(_Model):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[Scope] = Field(min_length=1, max_length=3)


class ApiKeyCreated(_Model):
    id: UUID
    name: str
    workspace: str
    scopes: list[Scope]
    key: str = Field(description="The API key. Shown only once; store it securely.")
    created_at: datetime


class UsageRowOut(_Model):
    operation: str
    model: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float | None

    @classmethod
    def of(cls, row: UsageSummary) -> Self:
        return cls(
            operation=row.operation,
            model=row.model,
            requests=row.requests,
            prompt_tokens=row.prompt_tokens,
            completion_tokens=row.completion_tokens,
            estimated_cost_usd=row.estimated_cost_usd,
        )


class UsageResponse(_Model):
    workspace: str
    days: int
    rows: list[UsageRowOut]
