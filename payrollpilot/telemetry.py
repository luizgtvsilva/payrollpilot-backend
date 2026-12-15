"""OpenTelemetry for the API and the worker. Spans, metrics and logs carry IDs and counts only (design 5.6, 5.7)."""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.celery import CeleryInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider, LogRecordProcessor
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

SERVICE_API = "payrollpilot-api"
SERVICE_WORKER = "payrollpilot-worker"

# Proxies: instruments and spans made before configure() record once it has run.
tracer = trace.get_tracer("payrollpilot")
meter = metrics.get_meter("payrollpilot")

# The GenAI convention's bucket advice.
DURATION_BUCKETS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.28, 2.56, 5.12, 10.24, 20.48, 40.96, 81.92)
TOKEN_BUCKETS = (1, 4, 16, 64, 256, 1024, 4096, 16384, 65536)
# The statuses in which a round waits for the user (R7).
USER_STATUSES = ("awaiting_header_row", "awaiting_mapping", "in_review", "unreadable", "check_failed")

TOKEN_USAGE = meter.create_histogram(
    "gen_ai.client.token.usage", unit="{token}", explicit_bucket_boundaries_advisory=TOKEN_BUCKETS
)
OPERATION_DURATION = meter.create_histogram(
    "gen_ai.client.operation.duration", unit="s", explicit_bucket_boundaries_advisory=DURATION_BUCKETS
)
MODEL_CALLS = meter.create_counter("payrollpilot.model.calls", unit="{call}")
MODEL_COST = meter.create_counter("payrollpilot.model.cost", unit="{USD}")
MODEL_COLUMNS = meter.create_counter("payrollpilot.model.columns", unit="{column}")
UPLOAD_STATUS = meter.create_counter("payrollpilot.upload.status", unit="{event}")
TIME_TO_USER = meter.create_histogram(
    "payrollpilot.round.time_to_user", unit="s", explicit_bucket_boundaries_advisory=DURATION_BUCKETS
)
MATCH_TIER = meter.create_counter("payrollpilot.match.tier", unit="{round}")
FINDINGS = meter.create_counter("payrollpilot.findings", unit="{finding}")
SIGNOFF_ROUNDS = meter.create_histogram("payrollpilot.signoff.rounds", unit="{round}")


def configure(
    service: str, span_processor: SpanProcessor, metric_reader: MetricReader, log_processor: LogRecordProcessor
) -> None:
    """Sets the global providers, instruments psycopg and Celery, and sends root logs to OpenTelemetry. Call once."""
    # The instance ID tells the processes of one service apart (R13).
    resource = Resource.create({"service.name": service, "service.instance.id": str(uuid4())})
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(span_processor)
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[metric_reader]))
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(log_processor)
    set_logger_provider(logger_provider)
    PsycopgInstrumentor().instrument()
    CeleryInstrumentor().instrument()
    logging.getLogger().addHandler(LoggingHandler(logger_provider=logger_provider))


def setup(service: str) -> None:
    """INFO logs on the console; OTLP export as well when OTEL_EXPORTER_OTLP_ENDPOINT is set."""
    # INFO, so every key unwrap shows in the log (design 5.6). Uvicorn configures only its own loggers.
    logging.basicConfig(level=logging.INFO)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        # The exporters and the reader read the endpoint and the export interval from the environment.
        configure(
            service, BatchSpanProcessor(OTLPSpanExporter()), PeriodicExportingMetricReader(OTLPMetricExporter()),
            BatchLogRecordProcessor(OTLPLogExporter()),
        )


@contextmanager
def span(name: str, attributes: dict[str, str | int | float], kind: SpanKind = SpanKind.INTERNAL) -> Iterator[Span]:
    """A span that records the type of an escaping exception, never its message."""
    # Type only: an exception message can quote a cell (design 5.6).
    with tracer.start_as_current_span(
        name, kind=kind, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield current
        except Exception as error:
            current.set_attribute("error.type", type(error).__name__)
            current.set_status(Status(StatusCode.ERROR, type(error).__name__))
            raise
