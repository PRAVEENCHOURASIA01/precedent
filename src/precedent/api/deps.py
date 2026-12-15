"""FastAPI dependencies: the container, authentication, scopes and rate limiting."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import structlog
from fastapi import Depends, Request, Response
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from precedent.container import Container
from precedent.domain.errors import PermissionDeniedError, RateLimitedError
from precedent.domain.models import Principal, Scope
from precedent.observability.metrics import RATE_LIMITED

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_bearer = HTTPBearer(auto_error=False, description="`Authorization: Bearer <api key>`")
_api_key_header = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="`X-API-Key: <api key>`"
)


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def require(scope: Scope) -> Callable[..., Awaitable[Principal]]:
    async def dependency(
        response: Response,
        container: ContainerDep,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
        header_key: Annotated[str | None, Depends(_api_key_header)],
    ) -> Principal:
        secret = bearer.credentials if bearer is not None else header_key
        principal = await container.api_keys.authenticate(secret)
        structlog.contextvars.bind_contextvars(
            workspace=principal.workspace_slug, api_key=principal.name
        )
        if not principal.has_scope(scope):
            raise PermissionDeniedError(f"this API key lacks the '{scope.value}' scope")

        decision = await container.rate_limiter.hit(str(principal.key_id))
        if decision.limit:
            response.headers["X-RateLimit-Limit"] = str(decision.limit)
            response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
            response.headers["X-RateLimit-Reset"] = str(decision.reset_s)
        if not decision.allowed:
            RATE_LIMITED.inc()
            raise RateLimitedError(
                f"rate limit of {decision.limit} requests per minute exceeded",
                retry_after_s=decision.reset_s,
            )
        return principal

    return dependency


Reader = Annotated[Principal, Depends(require(Scope.READ))]
Writer = Annotated[Principal, Depends(require(Scope.WRITE))]
Admin = Annotated[Principal, Depends(require(Scope.ADMIN))]
