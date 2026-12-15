"""FastAPI application factory.

Run with ``uvicorn --factory precedent.api.app:create_app`` or ``precedent serve``.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from precedent import __version__
from precedent.api.errors import register_error_handlers
from precedent.api.middleware import RequestContextMiddleware
from precedent.api.routes import admin, documents, health, retrieval
from precedent.config import Settings, get_settings
from precedent.container import Container, build_container
from precedent.observability.logging import configure_logging, get_logger
from precedent.observability.metrics import BUILD_INFO
from precedent.observability.tracing import configure_tracing, shutdown_tracing

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

log = get_logger(__name__)

DESCRIPTION = """\
**Precedent** is incident memory for on-call engineers and AI agents.

Ingest runbooks, postmortems, incident records and logs; then ask *"has this happened before,
and what fixed it?"* and get answers grounded in your own documents, with validated citations.

Authenticate with an API key: `Authorization: Bearer <key>` or `X-API-Key: <key>`.
Errors use [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details.
"""


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    configure_tracing(settings, component="api")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = container is None
        app.state.container = container or await build_container(settings)
        BUILD_INFO.labels(__version__, settings.llm_provider).set(1)
        log.info(
            "api.started", version=__version__, env=settings.env, provider=settings.llm_provider
        )
        try:
            yield
        finally:
            if owned:
                await app.state.container.aclose()
            shutdown_tracing()
            log.info("api.stopped")

    app = FastAPI(
        title="Precedent",
        version=__version__,
        summary="Incident memory for on-call engineers and AI agents.",
        description=DESCRIPTION,
        lifespan=lifespan,
        root_path=settings.api_root_path,
        docs_url="/docs" if settings.expose_docs else None,
        redoc_url="/redoc" if settings.expose_docs else None,
        openapi_url="/openapi.json" if settings.expose_docs else None,
        license_info={"name": "Apache-2.0", "identifier": "Apache-2.0"},
    )

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "X-API-Key", "Content-Type", "X-Request-ID"],
        )
    app.add_middleware(RequestContextMiddleware, max_body_bytes=settings.max_request_bytes)

    if settings.tracing_enabled:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: PLC0415
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # noqa: PLC0415

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
        HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(documents.router)
    app.include_router(retrieval.router)
    app.include_router(admin.router)
    return app
