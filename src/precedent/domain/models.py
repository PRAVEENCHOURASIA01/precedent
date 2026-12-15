"""Entities and value objects.

Domain objects are immutable dataclasses: they are created by repositories and services and are
never mutated in place, which keeps reasoning about concurrent requests simple.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Self
from uuid import UUID

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

EMBEDDING_DIM: Final = 1536
"""Dimension of every stored embedding (ADR 0007)."""


class DocumentKind(StrEnum):
    RUNBOOK = "runbook"
    POSTMORTEM = "postmortem"
    INCIDENT = "incident"
    DOC = "doc"
    LOG = "log"


class DocumentStatus(StrEnum):
    PENDING = "pending"
    INDEXED = "indexed"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SUPERSEDED = "superseded"

    @property
    def is_terminal(self) -> bool:
        return self in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.SUPERSEDED}


class Scope(StrEnum):
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


_IMPLIED_SCOPES: Final[Mapping[Scope, frozenset[Scope]]] = {
    Scope.READ: frozenset({Scope.READ}),
    Scope.WRITE: frozenset({Scope.READ, Scope.WRITE}),
    Scope.ADMIN: frozenset({Scope.READ, Scope.WRITE, Scope.ADMIN}),
}


@dataclass(frozen=True, slots=True)
class Workspace:
    id: UUID
    slug: str
    corpus_version: int


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller: an API key bound to one workspace."""

    key_id: UUID
    name: str
    workspace_id: UUID
    workspace_slug: str
    scopes: frozenset[Scope]

    def has_scope(self, scope: Scope) -> bool:
        return any(scope in _IMPLIED_SCOPES[granted] for granted in self.scopes)


@dataclass(frozen=True, slots=True)
class DocumentInput:
    """A document as submitted for ingestion."""

    source_uri: str
    kind: DocumentKind
    title: str
    content: str
    services: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    severity: str | None = None
    occurred_at: datetime | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)

    def content_hash(self) -> str:
        """SHA-256 over every indexed field, so any change triggers re-indexing."""
        canonical = json.dumps(
            {
                "kind": self.kind.value,
                "title": self.title,
                "content": self.content,
                "services": sorted(self.services),
                "tags": sorted(self.tags),
                "severity": self.severity,
                "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
                "attributes": dict(sorted(self.attributes.items())),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Document:
    id: UUID
    workspace_id: UUID
    source_uri: str
    kind: DocumentKind
    title: str
    content: str
    content_hash: str
    services: tuple[str, ...]
    tags: tuple[str, ...]
    severity: str | None
    occurred_at: datetime | None
    attributes: Mapping[str, str]
    status: DocumentStatus
    chunk_count: int
    error: str | None
    created_at: datetime
    updated_at: datetime
    indexed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """A chunk produced by the ingestion pipeline, before it is stored."""

    ordinal: int
    text: str
    heading_path: tuple[str, ...]
    start_line: int
    end_line: int
    token_estimate: int
    signatures: tuple[str, ...]
    flagged: bool


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    """A stored chunk joined with the document fields retrieval needs."""

    chunk_id: UUID
    document_id: UUID
    ordinal: int
    text: str
    heading_path: tuple[str, ...]
    start_line: int
    end_line: int
    signatures: tuple[str, ...]
    flagged: bool
    document_title: str
    document_kind: DocumentKind
    source_uri: str
    services: tuple[str, ...]
    severity: str | None
    occurred_at: datetime | None


@dataclass(frozen=True, slots=True)
class SearchFilters:
    kinds: tuple[DocumentKind, ...] = ()
    services: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChannelHit:
    """One candidate from a single retrieval channel, with the channel's raw score."""

    chunk_id: UUID
    score: float


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk: ChunkRecord
    score: float
    ranks: Mapping[str, int]
    """1-based rank of the chunk in each channel that returned it (for debugging)."""
    matched_signatures: tuple[str, ...] = ()

    def with_score(self, score: float) -> SearchHit:
        return replace(self, score=score)


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
        )

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class Citation:
    index: int
    chunk_id: UUID
    document_id: UUID
    title: str
    source_uri: str
    kind: DocumentKind
    heading_path: tuple[str, ...]
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class Answer:
    question: str
    text: str
    citations: tuple[Citation, ...]
    grounded: bool
    warnings: tuple[str, ...]
    model: str
    usage: TokenUsage
    cached: bool = False

    def to_json(self) -> str:
        return json.dumps(_answer_to_dict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str | bytes) -> Self:
        data = json.loads(raw)
        return cls(
            question=data["question"],
            text=data["text"],
            citations=tuple(
                Citation(
                    index=c["index"],
                    chunk_id=UUID(c["chunk_id"]),
                    document_id=UUID(c["document_id"]),
                    title=c["title"],
                    source_uri=c["source_uri"],
                    kind=DocumentKind(c["kind"]),
                    heading_path=tuple(c["heading_path"]),
                    start_line=c["start_line"],
                    end_line=c["end_line"],
                )
                for c in data["citations"]
            ),
            grounded=data["grounded"],
            warnings=tuple(data["warnings"]),
            model=data["model"],
            usage=TokenUsage(**data["usage"]),
            cached=data.get("cached", False),
        )


def _answer_to_dict(answer: Answer) -> dict[str, Any]:
    return {
        "question": answer.question,
        "text": answer.text,
        "citations": [
            {
                "index": c.index,
                "chunk_id": str(c.chunk_id),
                "document_id": str(c.document_id),
                "title": c.title,
                "source_uri": c.source_uri,
                "kind": c.kind.value,
                "heading_path": list(c.heading_path),
                "start_line": c.start_line,
                "end_line": c.end_line,
            }
            for c in answer.citations
        ],
        "grounded": answer.grounded,
        "warnings": list(answer.warnings),
        "model": answer.model,
        "usage": {
            "prompt_tokens": answer.usage.prompt_tokens,
            "completion_tokens": answer.usage.completion_tokens,
        },
        "cached": answer.cached,
    }


@dataclass(frozen=True, slots=True)
class IngestionJob:
    id: UUID
    workspace_id: UUID
    document_id: UUID
    content_hash: str
    status: JobStatus
    attempts: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class SimilarIncident:
    document_id: UUID
    title: str
    kind: DocumentKind
    source_uri: str
    severity: str | None
    occurred_at: datetime | None
    services: tuple[str, ...]
    score: float
    matched_signatures: tuple[str, ...]
    snippet: str


@dataclass(frozen=True, slots=True)
class UsageSummary:
    operation: str
    model: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float | None


@dataclass(frozen=True, slots=True)
class CreatedApiKey:
    """A newly created key. ``secret`` is shown exactly once and never stored."""

    id: UUID
    name: str
    workspace_slug: str
    scopes: frozenset[Scope]
    secret: str
    created_at: datetime
