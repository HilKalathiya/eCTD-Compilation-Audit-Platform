"""Records one run as OpenTelemetry spans (GenAI names, hashes only), saves them as a canonical trace.jsonl and copies them to Langfuse."""
import hashlib
import os
import time
from decimal import Decimal
from pathlib import Path

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.id_generator import IdGenerator

from ectd_engine.ledger import core
from ectd_engine.tracing import langfuse

TRACE_FILE = "trace.jsonl"
NS = Decimal(10) ** 9


class _RunIds(IdGenerator):
    """Trace id = first 128 bits of sha256(run id), so the trace of a run can be looked up by its run id. Span ids are random."""

    def __init__(self, run_id):
        self.trace = int(hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32], 16) or 1

    def generate_trace_id(self):
        return self.trace

    def generate_span_id(self):
        return int.from_bytes(os.urandom(8), "big") or 1


class _Collector(SpanExporter):
    """Keeps every finished span in memory, so the same spans go to the file and to Langfuse."""

    def __init__(self):
        self.spans = []

    def export(self, spans):
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass


def trace_id_of(run_id):
    """The trace id (32 hex characters) a run gets."""
    return format(_RunIds(run_id).trace, "032x")


def span_record(span):
    """One finished span as plain data (ints and strings only; no prompt or draft text ever)."""
    ctx = span.get_span_context()
    return {"trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x"),
            "parent_id": format(span.parent.span_id, "016x") if span.parent else None,
            "name": span.name, "kind": span.kind.name, "start_ns": span.start_time, "end_ns": span.end_time,
            "status": span.status.status_code.name, "attributes": dict(span.attributes or {})}


def trace_bytes(spans):
    """The canonical file content: one sorted-key JSON line per span, ordered by start time, LF line ends."""
    records = sorted((span_record(s) for s in spans), key=lambda r: (r["start_ns"], r["span_id"]))
    return "".join(core.canonical_json(r) + "\n" for r in records).encode("ascii")


class RunTracer:
    """One root span for the run, one child span per model call. finish() writes trace.jsonl and tells Langfuse."""

    def __init__(self, run_id, out_dir, lf="auto"):
        self.run_id, self.path = run_id, Path(out_dir) / TRACE_FILE
        self.trace_id = trace_id_of(run_id)
        self.cfg = langfuse.from_env() if lf == "auto" else (lf or None)       # lf=False: never send (tests)
        self.collector = _Collector()
        self.provider = TracerProvider(resource=Resource.create({"service.name": "ectd-engine"}), id_generator=_RunIds(run_id))
        self.provider.add_span_processor(SimpleSpanProcessor(self.collector))
        self.tracer = self.provider.get_tracer("ectd_engine.tracing")
        self.root = self.tracer.start_span("ectd.run", attributes={"ectd.run_id": run_id, "gen_ai.operation.name": "workflow"})
        self.ctx = otel_trace.set_span_in_context(self.root)
        self.info = None
        self.note = ""

    def describe(self, mode, model):
        """Say what kind of run this is (on the root span)."""
        self.root.set_attribute("ectd.mode", mode)
        self.root.set_attribute("gen_ai.request.model", model)
        self.model, self.mode = model, mode

    def writer_call(self, payload, attempt):
        """One span for one draft. payload = the WRITER_CALL ledger payload (hashes); attempt = the saved attempt record (seconds, tokens)."""
        now = time.time_ns()
        seconds = attempt.get("seconds")
        dur = int(Decimal(str(seconds)) * NS) if isinstance(seconds, (int, float, str)) and not isinstance(seconds, bool) else 0
        attrs = {"gen_ai.system": "mock" if payload["model"] == "mock" else "ollama", "gen_ai.request.model": payload["model"],
                 "gen_ai.operation.name": "chat", "ectd.run_id": self.run_id, "ectd.unit_id": payload["unit_id"],
                 "ectd.attempt": int(payload["attempt"]), "ectd.passed": bool(payload["passed"]),
                 "ectd.prompt_sha256": payload["prompt_sha256"], "ectd.messages_sha256": payload["messages_sha256"],
                 "ectd.draft_sha256": payload["draft_sha256"]}
        tokens = attempt.get("output_tokens")
        if isinstance(tokens, int) and not isinstance(tokens, bool):         # only if the model gave it
            attrs["gen_ai.usage.output_tokens"] = tokens
        span = self.tracer.start_span("writer_call", context=self.ctx, start_time=now - max(dur, 0), attributes=attrs)
        span.end(end_time=now)

    def finish(self, status):
        """End the run span, write trace.jsonl (once), send a copy to Langfuse. Returns the facts the ledger stores."""
        if self.info:
            return self.info
        self.root.set_attribute("ectd.status", status)
        self.root.end()
        data = trace_bytes(self.collector.spans)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "xb") as f:                         # bytes with LF; never overwrite a saved trace
            f.write(data)
        self.info = {"trace_sha256": hashlib.sha256(data).hexdigest(), "span_count": len(self.collector.spans), "trace_id": self.trace_id}
        _, self.note = langfuse.send(self.cfg, list(self.collector.spans))
        return self.info
