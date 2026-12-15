"""Builders for domain objects used across tests."""

from __future__ import annotations

import uuid

from precedent.domain.models import ChunkRecord, DocumentKind, SearchHit
from precedent.domain.ports import SourceContext


def chunk(
    text: str = "Roll back the deploy.",
    *,
    title: str = "Runbook",
    kind: DocumentKind = DocumentKind.RUNBOOK,
    heading_path: tuple[str, ...] = ("Runbook", "Mitigation"),
    flagged: bool = False,
    signatures: tuple[str, ...] = (),
    source_uri: str | None = None,
) -> ChunkRecord:
    return ChunkRecord(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        ordinal=0,
        text=text,
        heading_path=heading_path,
        start_line=1,
        end_line=3,
        signatures=signatures,
        flagged=flagged,
        document_title=title,
        document_kind=kind,
        source_uri=source_uri or f"test://{uuid.uuid4().hex[:8]}",
        services=("checkout-api",),
        severity=None,
        occurred_at=None,
    )


def hit(text: str = "Roll back the deploy.", score: float = 1.0, **kwargs: object) -> SearchHit:
    return SearchHit(chunk=chunk(text, **kwargs), score=score, ranks={"dense": 1})


def source(index: int, text: str, **kwargs: object) -> SourceContext:
    return SourceContext(index=index, hit=hit(text, **kwargs))
