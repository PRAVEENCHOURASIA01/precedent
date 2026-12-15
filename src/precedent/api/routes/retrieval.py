"""Search, grounded answers and similar incidents."""

from __future__ import annotations

from fastapi import APIRouter

from precedent.api.deps import ContainerDep, Reader
from precedent.api.schemas import (
    AnswerRequest,
    AnswerResponse,
    Problem,
    SearchHitOut,
    SearchRequest,
    SearchResponse,
    SimilarIncidentOut,
    SimilarIncidentsRequest,
    SimilarIncidentsResponse,
    UsageOut,
)
from precedent.domain.models import DocumentKind, SearchFilters

router = APIRouter(prefix="/v1", tags=["retrieval"])


def _filters(kinds: list[DocumentKind], services: list[str]) -> SearchFilters:
    return SearchFilters(kinds=tuple(kinds), services=tuple(s.lower() for s in services))


_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": Problem},
    403: {"model": Problem},
    422: {"model": Problem},
    429: {"model": Problem},
    503: {"model": Problem},
}


@router.post("/search", summary="Hybrid search over indexed knowledge", responses=_ERRORS)
async def search(body: SearchRequest, principal: Reader, container: ContainerDep) -> SearchResponse:
    result = await container.retrieval.search(
        principal.workspace_id,
        body.query,
        limit=body.limit,
        filters=_filters(body.kinds, body.services),
        error_text=body.error_text,
    )
    return SearchResponse(
        hits=[SearchHitOut.of(hit) for hit in result.hits],
        reranker=result.reranker,
        query_signatures=list(result.query_signatures),
        usage=UsageOut.of(result.usage),
    )


@router.post(
    "/answers",
    summary="Answer a question with citations",
    description=(
        "Retrieves relevant sources and generates an answer grounded only in them. Every "
        "citation is validated; `grounded` is false if none survive validation."
    ),
    responses=_ERRORS,
)
async def answer(body: AnswerRequest, principal: Reader, container: ContainerDep) -> AnswerResponse:
    result = await container.answers.ask(
        principal.workspace_id,
        body.question,
        limit=body.limit,
        filters=_filters(body.kinds, body.services),
        use_cache=body.use_cache,
    )
    return AnswerResponse.of(result)


@router.post(
    "/incidents/similar",
    summary="Find past incidents similar to an error",
    description=(
        "Fingerprints the error lines in `error_text` and ranks past incidents and postmortems "
        "by shared error signatures and semantic similarity."
    ),
    responses=_ERRORS,
)
async def similar_incidents(
    body: SimilarIncidentsRequest, principal: Reader, container: ContainerDep
) -> SimilarIncidentsResponse:
    result = await container.incidents.similar(
        principal.workspace_id,
        body.error_text,
        limit=body.limit,
        services=tuple(s.lower() for s in body.services),
    )
    return SimilarIncidentsResponse(
        incidents=[SimilarIncidentOut.of(i) for i in result.incidents],
        query_signatures=list(result.query_templates),
        usage=UsageOut.of(result.usage),
    )
