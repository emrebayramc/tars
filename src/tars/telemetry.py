from __future__ import annotations

import os

from opentelemetry import trace

_SETUP_DONE = False


def setup_otel(service_name: str, otlp_endpoint: str | None) -> None:
    global _SETUP_DONE
    if _SETUP_DONE:
        return

    console_enabled = (os.environ.get("TARS_OTEL_CONSOLE") or "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not otlp_endpoint and not console_enabled:
        _SETUP_DONE = True
        return

    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            ConsoleSpanExporter,
            SimpleSpanProcessor,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Tracing is enabled (OTEL_EXPORTER_OTLP_ENDPOINT or TARS_OTEL_CONSOLE) but the "
            "optional dependency is missing: pip install 'tars[otel]'."
        ) from exc

    resource = Resource.create({"service.name": service_name})
    provider = TracerProvider(resource=resource)
    trace.set_tracer_provider(provider)

    if otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=otlp_endpoint)
        provider.add_span_processor(BatchSpanProcessor(exporter))
    else:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    HTTPXClientInstrumentor().instrument()
    _SETUP_DONE = True


def record_llm_usage_attributes(
    *,
    model: str,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    reasoning_tokens: int,
    estimated_cost_usd: float | None,
) -> None:
    """Attach normalized per-call LLM cost data without prompt or response text."""
    span = trace.get_current_span()
    if not span.is_recording():
        return

    uncached_input_tokens = max(0, input_tokens - cached_input_tokens)
    span.set_attribute("openinference.span.kind", "LLM")
    span.set_attribute("gen_ai.operation.name", "chat")
    span.set_attribute("gen_ai.request.model", model)
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    span.set_attribute("tars.llm.cached_input_tokens", cached_input_tokens)
    span.set_attribute("tars.llm.uncached_input_tokens", uncached_input_tokens)
    span.set_attribute("tars.llm.reasoning_tokens", reasoning_tokens)
    if estimated_cost_usd is not None:
        span.set_attribute("tars.llm.estimated_cost_usd", estimated_cost_usd)


def get_tracer():
    return trace.get_tracer("tars")
