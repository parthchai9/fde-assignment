"""Tracing (ADR-0010): one OpenTelemetry trace per customer turn.

Code is instrumented with the OpenTelemetry API only. Finished spans go to an in-process buffer
(the dev panel's turn timeline, the bench), optionally to a JSONL file, and, when
OTEL_EXPORTER_OTLP_ENDPOINT is set and the OTLP exporter is installed, to any OpenTelemetry
backend such as Jaeger. No infrastructure is needed by default.

Span attributes carry identifiers and timings, never personal data (ADR-0008).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter, SpanExportResult

log = logging.getLogger("servicing.telemetry")

tracer = trace.get_tracer("servicing")


def span_record(span: ReadableSpan) -> dict[str, Any]:
    """A finished span as plain data: what the buffer, the JSONL file and the bench use."""
    ctx = span.get_span_context()
    return {
        "trace_id": f"{ctx.trace_id:032x}",
        "span_id": f"{ctx.span_id:016x}",
        "parent_id": f"{span.parent.span_id:016x}" if span.parent else None,
        "name": span.name,
        "start_ns": span.start_time,
        "end_ns": span.end_time,
        "ms": round((span.end_time - span.start_time) / 1e6, 3),
        "status": span.status.status_code.name.lower(),
        "attrs": dict(span.attributes or {}),
    }


class SpanBuffer(SpanExporter):
    """Keeps the spans of the most recent traces in memory, by trace (so a turn's timeline is a
    lookup, not a scan), and appends every span to a JSONL file if asked."""

    def __init__(self, max_traces: int = 5_000):
        self._traces: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._max = max_traces
        self._lock = threading.Lock()
        self._file: Path | None = None

    def write_to(self, path: Path | None) -> None:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        records = [span_record(s) for s in spans]
        with self._lock:
            for r in records:
                self._traces.setdefault(r["trace_id"], []).append(r)
                self._traces.move_to_end(r["trace_id"])
            while len(self._traces) > self._max:
                self._traces.popitem(last=False)
            if self._file is not None:
                with self._file.open("a", encoding="utf-8") as f:
                    f.writelines(json.dumps(r) + "\n" for r in records)
        return SpanExportResult.SUCCESS

    def trace(self, trace_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self._traces.get(trace_id, []), key=lambda s: s["start_ns"])

    def clear(self) -> None:
        with self._lock:
            self._traces.clear()


_buffer: SpanBuffer | None = None


def setup() -> SpanBuffer:
    """Install the tracer provider once per process and return the span buffer."""
    global _buffer
    if _buffer is not None:
        return _buffer
    _buffer = SpanBuffer()
    provider = TracerProvider(resource=Resource.create({"service.name": "servicing"}))
    provider.add_span_processor(SimpleSpanProcessor(_buffer))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        except ImportError:
            log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but opentelemetry-exporter-otlp-proto-http isn't installed")
        else:
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            log.info("exporting traces to %s", os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"])
    trace.set_tracer_provider(provider)
    return _buffer


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.is_valid else None


class TraceIdFilter(logging.Filter):
    """Puts the current trace ID on every log record, so a log line leads to its turn's timeline."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = current_trace_id() or "-"
        return True
