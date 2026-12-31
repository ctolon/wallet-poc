"""Prometheus metrics, Langfuse traces and structured logs."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import AbstractContextManager, nullcontext
from typing import Any

import structlog
from prometheus_client import Counter, Gauge, Histogram, start_http_server

from wallet_assistant.adapters.extras import needs
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.models import Run
from wallet_assistant.domain.pii import redact

HTTP_REQUESTS = Counter("agentburst_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_SECONDS = Histogram(
    "agentburst_http_request_seconds",
    "HTTP request duration",
    ["method", "route"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
RUNS = Counter("agentburst_runs_total", "Finished runs", ["status"])
RUN_SECONDS = Histogram(
    "agentburst_run_seconds",
    "Time spent executing a run, without waiting for the user",
    ["status"],
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 900),
)
TOKENS = Counter("agentburst_tokens_total", "Model tokens", ["direction"])
TOOLS = Counter("agentburst_actions_total", "Calls that change another system", ["tool", "outcome"])
APPROVALS = Counter("agentburst_approvals_total", "User decisions", ["tool", "decision"])
REFUSED = Counter("agentburst_sign_ins_refused_total", "Wrong keys, tokens and passwords", ["method"])
GUARDS = Counter(
    "agentburst_guardrail_verdicts_total", "What guardrails decided", ["guard", "place", "verdict"]
)
JOBS = Counter("agentburst_jobs_total", "Jobs taken from the queue", ["kind", "outcome"])
OPEN_ACTIONS = Gauge(
    "agentburst_actions_open", "Calls without a confirmed outcome", multiprocess_mode="livemostrecent"
)
HELD_FLOWS = Gauge(
    "agentburst_flows_held", "Flows that wait for an operator", multiprocess_mode="livemostrecent"
)
UNFINISHED_JOBS = Gauge(
    "agentburst_jobs_unfinished",
    "Jobs that wait for a worker or are being done",
    ["kind"],
    multiprocess_mode="livemostrecent",
)
DEPENDENCY_UP = Gauge(
    "agentburst_dependency_up", "1 when a dependency answers", ["name"], multiprocess_mode="livemostrecent"
)

# Series exist from the start: increase() cannot see the first event of a series that begins with it.
for _tool in ("send_message",):
    for _outcome in ("succeeded", "failed", "unknown"):
        TOOLS.labels(_tool, _outcome)
for _status in ("succeeded", "failed", "cancelled", "expired"):
    RUNS.labels(_status)
for _kind in ("run.execute", "document.index", "webhook.deliver"):
    for _outcome in ("claimed", "duplicate", "error"):
        JOBS.labels(_kind, _outcome)


def redact_any(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_any(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_any(v) for v in value]
    return value


def configure_logging(level: str, json_output: bool) -> None:
    def scrub(_: Any, __: str, event: Any) -> Any:
        return {k: redact_any(v) for k, v in event.items()}

    shared: list[Any] = [
        structlog.contextvars.merge_contextvars, structlog.stdlib.add_log_level, structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(), structlog.processors.TimeStamper(fmt="iso", utc=True), structlog.processors.format_exc_info, scrub,
    ]  # fmt: skip
    renderer: Any = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if json_output
        else structlog.dev.ConsoleRenderer()
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
        )
    )
    logging.basicConfig(handlers=[handler], level=level, force=True)
    for noisy in (
        "apscheduler.executors.default",
        "apscheduler.scheduler",
        "httpx",
        "httpcore",
        "uvicorn.access",
        "aiokafka",
        "aiormq",
        "nats",
        "openai",
        "anthropic",
        "elastic_transport",
        "botocore",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def serve_metrics(port: int) -> None:
    """Metrics get their own port, so the public API never exposes them."""
    if port:
        start_http_server(port)


def instrument(app: Any, endpoint: str | None) -> None:
    """Export HTTP spans over OTLP. Span attributes carry routes and status codes, not message content."""
    if not endpoint:
        return
    with needs("telemetry.otlp_endpoint", "otel"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "wallet-assistant-api"}))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces"))
    )
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health")


def _mask_spans(*, params: Any) -> Any:
    """Redact every attribute of every span as it leaves the process, whatever object it was recorded from."""
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

    patches = {}
    for identifier, span in params.spans.items():
        changed = {
            k: clean
            for k, v in span.attributes.items()
            if (clean := redact_any(v)) != (list(v) if isinstance(v, tuple) else v)
        }
        if changed:
            patches[identifier] = OtelSpanPatch(set_attributes=changed)
    return MaskOtelSpansResult(span_patches=patches)


class AppTelemetry:
    def __init__(self, settings: Settings) -> None:
        self._langfuse: Any = None
        if settings.features.langfuse:
            with needs("features.langfuse", "langfuse"):
                from langfuse import Langfuse
                from opentelemetry.sdk.trace import TracerProvider

            s, self._provider = settings.telemetry.langfuse, TracerProvider()
            self._langfuse = Langfuse(
                public_key=s.public_key, secret_key=s.secret_key.get_secret_value() if s.secret_key else None, host=s.host,
                environment=settings.environment, mask_otel_spans=_mask_spans, tracer_provider=self._provider,
            )  # fmt: skip

    def run_finished(self, status: str, seconds: float | None, usage: dict[str, int]) -> None:
        RUNS.labels(status).inc()
        if seconds is not None:
            RUN_SECONDS.labels(status).observe(seconds)
        for direction in ("input", "output"):
            TOKENS.labels(direction).inc(usage.get(f"{direction}_tokens", 0))

    def tool_finished(self, tool: str, outcome: str) -> None:
        TOOLS.labels(tool, outcome).inc()

    def flows_held(self, count: int) -> None:
        HELD_FLOWS.set(count)

    def actions_open(self, count: int) -> None:
        OPEN_ACTIONS.set(count)

    def jobs_unfinished(self, kind: str, count: int) -> None:
        UNFINISHED_JOBS.labels(kind).set(count)

    def dependency(self, name: str, up: bool) -> None:
        DEPENDENCY_UP.labels(name).set(up)

    def job_handled(self, kind: str, outcome: str) -> None:
        JOBS.labels(kind, outcome).inc()

    def guard_decided(self, guard: str, place: str, verdict: str) -> None:
        GUARDS.labels(guard, place, verdict).inc()

    def sign_in_refused(self, method: str) -> None:
        REFUSED.labels(method).inc()

    def approval_decided(self, tool: str, decision: str) -> None:
        APPROVALS.labels(tool, decision).inc()

    def instrumentation(self) -> list[Any]:
        """Makes agents record their model and tool calls."""
        if self._langfuse:
            from pydantic_ai.capabilities import Instrumentation
            from pydantic_ai.models.instrumented import InstrumentationSettings

            return [Instrumentation(InstrumentationSettings(tracer_provider=self._provider))]
        return []

    def trace(self, run: Run) -> AbstractContextManager[Any]:
        if not self._langfuse:
            return nullcontext()
        # The trace id follows from the run id, so feedback can find the trace later.
        trace_id = self._langfuse.create_trace_id(seed=run.id)
        return self._langfuse.start_as_current_observation(
            trace_context={"trace_id": trace_id}, name="run", as_type="agent"
        )

    async def score(self, run_id: str, score: int, comment: str | None) -> None:
        if self._langfuse:
            trace_id = self._langfuse.create_trace_id(seed=run_id)
            self._langfuse.create_score(
                trace_id=trace_id,
                name="user-feedback",
                value=float(score),
                comment=redact(comment) if comment else None,
            )

    async def close(self) -> None:
        if self._langfuse:
            await asyncio.to_thread(self._langfuse.shutdown)
