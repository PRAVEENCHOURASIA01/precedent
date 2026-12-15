""" "Has this happened before?": rank past incidents and postmortems for an error."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from precedent import _core
from precedent.domain.errors import ValidationError
from precedent.domain.models import DocumentKind, SearchFilters, SimilarIncident, TokenUsage

if TYPE_CHECKING:
    from uuid import UUID

    from precedent.domain.models import SearchHit
    from precedent.services.retrieval import RetrievalService

INCIDENT_KINDS = (DocumentKind.INCIDENT, DocumentKind.POSTMORTEM)
SNIPPET_CHARS = 400


@dataclass(frozen=True, slots=True)
class SimilarIncidentsResult:
    incidents: list[SimilarIncident]
    query_templates: tuple[str, ...]
    usage: TokenUsage


class IncidentService:
    def __init__(self, retrieval: RetrievalService) -> None:
        self._retrieval = retrieval

    async def similar(
        self,
        workspace_id: UUID,
        error_text: str,
        *,
        limit: int,
        services: tuple[str, ...] = (),
    ) -> SimilarIncidentsResult:
        if not error_text.strip():
            raise ValidationError("error_text must not be empty")
        signatures = _core.extract_signatures(error_text, 16)
        template_by_fp = {s.fingerprint: s.template for s in signatures}

        result = await self._retrieval.search(
            workspace_id,
            "",
            error_text=error_text,
            limit=max(limit * 5, 20),
            filters=SearchFilters(kinds=INCIDENT_KINDS, services=services),
        )

        best: dict[UUID, SearchHit] = {}
        matched: dict[UUID, set[str]] = {}
        for hit in result.hits:
            doc_id = hit.chunk.document_id
            matched.setdefault(doc_id, set()).update(hit.matched_signatures)
            if doc_id not in best or hit.score > best[doc_id].score:
                best[doc_id] = hit

        incidents = [
            SimilarIncident(
                document_id=doc_id,
                title=hit.chunk.document_title,
                kind=hit.chunk.document_kind,
                source_uri=hit.chunk.source_uri,
                severity=hit.chunk.severity,
                occurred_at=hit.chunk.occurred_at,
                services=hit.chunk.services,
                # Documents sharing an error signature with the query rank first.
                score=hit.score + (1.0 if matched[doc_id] else 0.0),
                matched_signatures=tuple(
                    sorted(template_by_fp.get(fp, fp) for fp in matched[doc_id])
                ),
                snippet=hit.chunk.text[:SNIPPET_CHARS],
            )
            for doc_id, hit in best.items()
        ]
        incidents.sort(key=lambda i: i.score, reverse=True)
        return SimilarIncidentsResult(
            incidents=incidents[:limit],
            query_templates=tuple(s.template for s in signatures),
            usage=result.usage,
        )
