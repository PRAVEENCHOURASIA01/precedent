"""Document ingestion and management."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from precedent.api.deps import ContainerDep, Reader, Writer
from precedent.api.schemas import (
    DocumentIn,
    DocumentOut,
    DocumentPage,
    IngestResponse,
    JobOut,
    Problem,
)
from precedent.domain.errors import NotFoundError
from precedent.domain.models import DocumentKind

router = APIRouter(prefix="/v1", tags=["documents"])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": Problem},
    403: {"model": Problem},
    429: {"model": Problem},
}


@router.post(
    "/documents",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit a document for indexing",
    description=(
        "Creates or updates the document identified by `source_uri` and schedules indexing. "
        "Returns **202** with a job to poll, or **200** with `unchanged: true` if identical "
        "content is already indexed."
    ),
    responses={200: {"model": IngestResponse}, 422: {"model": Problem}, **_ERRORS},
)
async def submit_document(
    body: DocumentIn, principal: Writer, container: ContainerDep, response: Response
) -> IngestResponse:
    result = await container.ingestion.submit(principal.workspace_id, body.to_domain())
    if result.unchanged:
        response.status_code = status.HTTP_200_OK
    return IngestResponse(
        document=DocumentOut.of(result.document),
        job=JobOut.of(result.job) if result.job else None,
        unchanged=result.unchanged,
    )


@router.get("/documents", summary="List documents", responses=_ERRORS)
async def list_documents(
    principal: Reader,
    container: ContainerDep,
    kind: DocumentKind | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentPage:
    items, total = await container.documents.list_documents(
        principal.workspace_id, kind=kind, limit=limit, offset=offset
    )
    return DocumentPage(
        items=[DocumentOut.of(d) for d in items], total=total, limit=limit, offset=offset
    )


@router.get(
    "/documents/{document_id}",
    summary="Get a document",
    responses={404: {"model": Problem}, **_ERRORS},
)
async def get_document(
    document_id: UUID,
    principal: Reader,
    container: ContainerDep,
    include_content: bool = False,
) -> DocumentOut:
    document = await container.documents.get(principal.workspace_id, document_id)
    if document is None:
        raise NotFoundError(f"document {document_id} not found")
    return DocumentOut.of(document, include_content=include_content)


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document and its chunks",
    responses={404: {"model": Problem}, **_ERRORS},
)
async def delete_document(document_id: UUID, principal: Writer, container: ContainerDep) -> None:
    if not await container.documents.delete(principal.workspace_id, document_id):
        raise NotFoundError(f"document {document_id} not found")


@router.get(
    "/jobs/{job_id}",
    summary="Get an ingestion job",
    tags=["jobs"],
    responses={404: {"model": Problem}, **_ERRORS},
)
async def get_job(job_id: UUID, principal: Reader, container: ContainerDep) -> JobOut:
    job = await container.jobs.get(job_id)
    if job is None or job.workspace_id != principal.workspace_id:
        raise NotFoundError(f"job {job_id} not found")
    return JobOut.of(job)
