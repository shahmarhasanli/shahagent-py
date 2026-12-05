"""OpenTelemetry tracing, off by default.

Tracing turns on when `OTEL_EXPORTER_OTLP_ENDPOINT` is set and the `observability` dependency group
is installed (`uv sync --group observability`). Spans then go over OTLP/HTTP to any backend you run
(self-hosted Langfuse, Phoenix, Jaeger, Grafana Tempo). Without it, `span()` is a cheap no-op and
nothing leaves the server.

What is traced: FastAPI requests, SQLAlchemy queries and outgoing httpx calls (instrumented), plus
our own spans for each agent run, model call (GenAI semantic conventions), tool call, knowledge
search and ingestion job. Every span carries `tenant.id` and `ai.run_id` when known.

Prompts, replies and tool arguments are left out unless `OTEL_CAPTURE_CONTENT=true`. Turning that
on sends customer conversations to the tracing backend.
"""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.config import get_settings
from app.core import observability

log = logging.getLogger(__name__)

try:  # the API package comes with the observability group
    from opentelemetry import trace as _otel
except ImportError:  # pragma: no cover - the group isn't installed
    _otel = None

_CONTENT_CHARS = 8000


class _NoSpan:
    def set_attribute(self, key: str, value: Any) -> None:
        pass

    def set_attributes(self, attributes: dict) -> None:
        pass

    def record_exception(self, exception: BaseException) -> None:
        pass

    def is_recording(self) -> bool:
        return False


_NO_SPAN = _NoSpan()


def capture_content() -> bool:
    return get_settings().otel_capture_content


def content(value: Any) -> str:
    """A prompt, reply or tool input as a span attribute (JSON, cut to a size backends accept)."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text[:_CONTENT_CHARS]


@contextmanager
def span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """A span with the workspace and run IDs; a no-op without OpenTelemetry. Exceptions are
    recorded on the span and re-raised."""
    if _otel is None:
        yield _NO_SPAN
        return
    attrs = {k: v for k, v in (attributes or {}).items() if v is not None}
    if tenant := observability.tenant_id.get():
        attrs["tenant.id"] = tenant
    if run := observability.run_id.get():
        attrs["ai.run_id"] = run
    with _otel.get_tracer("shahagent").start_as_current_span(name, attributes=attrs) as current:
        yield current


def setup_tracing(app, engine) -> bool:
    """Export spans when an OTLP endpoint is configured. Returns whether tracing is on."""
    s = get_settings()
    if not s.otel_exporter_otlp_endpoint:
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but tracing isn't installed: uv sync --group observability")
        return False
    provider = TracerProvider(resource=Resource.create({"service.name": s.otel_service_name}))
    endpoint = s.otel_exporter_otlp_endpoint.rstrip("/")
    if not endpoint.endswith("/v1/traces"):
        endpoint += "/v1/traces"
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    _otel.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
    HTTPXClientInstrumentor().instrument()
    log.info("Tracing to %s", endpoint)
    return True
