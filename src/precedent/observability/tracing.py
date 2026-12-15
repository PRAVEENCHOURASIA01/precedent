"""OpenTelemetry tracing.

When ``PRECEDENT_TRACING_ENABLED`` is false the OpenTelemetry API stays a no-op, so the spans in
the service code cost almost nothing. When enabled, spans are exported over OTLP/HTTP to
``PRECEDENT_OTLP_ENDPOINT`` (or the standard ``OTEL_EXPORTER_OTLP_*`` variables).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from precedent import __version__

if TYPE_CHECKING:
    from precedent.config import Settings

tracer = trace.get_tracer("precedent")

_provider: TracerProvider | None = None


def configure_tracing(settings: Settings, *, component: str) -> TracerProvider | None:
    """Install a tracer provider if tracing is enabled. Idempotent."""
    global _provider  # noqa: PLW0603 - process-wide provider, installed once
    if not settings.tracing_enabled or _provider is not None:
        return _provider
    resource = Resource.create(
        {
            SERVICE_NAME: f"{settings.service_name}-{component}",
            SERVICE_VERSION: __version__,
            "deployment.environment": settings.env,
        }
    )
    provider = TracerProvider(resource=resource)
    endpoint = f"{settings.otlp_endpoint.rstrip('/')}/v1/traces" if settings.otlp_endpoint else None
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    _provider = provider
    return provider


def shutdown_tracing() -> None:
    global _provider  # noqa: PLW0603
    if _provider is not None:
        _provider.shutdown()
        _provider = None
