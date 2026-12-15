"""Workspace administration: API keys and token usage."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from precedent.api.deps import Admin, ContainerDep
from precedent.api.schemas import ApiKeyCreate, ApiKeyCreated, Problem, UsageResponse, UsageRowOut

router = APIRouter(prefix="/v1", tags=["admin"])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": Problem},
    403: {"model": Problem},
    429: {"model": Problem},
}


@router.post(
    "/api-keys",
    status_code=status.HTTP_201_CREATED,
    summary="Create an API key in the caller's workspace",
    responses={422: {"model": Problem}, **_ERRORS},
)
async def create_api_key(
    body: ApiKeyCreate, principal: Admin, container: ContainerDep
) -> ApiKeyCreated:
    created = await container.api_keys.create(
        principal.workspace_slug, body.name, frozenset(body.scopes)
    )
    return ApiKeyCreated(
        id=created.id,
        name=created.name,
        workspace=created.workspace_slug,
        scopes=sorted(created.scopes),
        key=created.secret,
        created_at=created.created_at,
    )


@router.get("/usage", summary="Token usage for the caller's workspace", responses=_ERRORS)
async def usage(
    principal: Admin,
    container: ContainerDep,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
) -> UsageResponse:
    rows = await container.usage.summary(principal.workspace_id, days=days)
    return UsageResponse(
        workspace=principal.workspace_slug, days=days, rows=[UsageRowOut.of(r) for r in rows]
    )
