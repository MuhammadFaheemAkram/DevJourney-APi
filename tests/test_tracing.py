"""
Phase 8: OpenTelemetry tracing (app/core/tracing.py), with an in-memory
exporter instead of Jaeger: the spans a request and a job produce, and how
a job's span finds the request that queued it.
"""

import pytest
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from sqlalchemy import text

from app.core import queue as queue_module
from app.core import tracing
from app.main import app
from tests.conftest import API, TestSessionLocal, test_engine

# Captured at import, BEFORE the autouse `recorded_jobs` fixture replaces it
# for every test: here we want the real one (with a fake Redis behind it).
REAL_ENQUEUE = queue_module.enqueue


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    tracing.setup_tracing("devjourney-test", [test_engine.sync_engine], exporter=exporter)
    tracing.instrument_app(app)
    yield exporter
    FastAPIInstrumentor.uninstrument_app(app)
    tracing.shutdown_tracing()


def trace_of(exporter, trace_id: int) -> list:
    return [span for span in exporter.get_finished_spans() if span.context.trace_id == trace_id]


class FakeQueue:
    """Stands in for arq's pool: remembers what was enqueued."""

    def __init__(self):
        self.calls = []

    async def enqueue_job(self, function, *args, **kwargs):
        self.calls.append((function, args, kwargs))


async def hello_job(ctx: dict, name: str) -> str:
    async with TestSessionLocal() as db:
        await db.execute(text("SELECT 1"))
    return f"hello {name}"


async def failing_job(ctx: dict) -> None:
    raise RuntimeError("boom")


async def test_a_request_is_one_trace_with_its_sql(user_client, published, spans):
    response = await user_client.get(f"{API}/me/dashboard")
    assert response.status_code == 200
    trace_id = int(response.headers["X-Trace-Id"], 16)

    found = trace_of(spans, trace_id)
    servers = [span for span in found if span.kind == SpanKind.SERVER]
    assert [span.name for span in servers] == ["GET /api/v1/me/dashboard"]
    server = servers[0]
    assert server.attributes["http.status_code"] == 200

    queries = [span for span in found if span.kind == SpanKind.CLIENT and "db.statement" in (span.attributes or {})]
    assert len(queries) >= 3  # the dashboard's queries, each a child in the same trace
    by_id = {span.context.span_id: span for span in found}
    for query in queries:
        # Walk up the parents: every SQL span hangs under the request's span.
        node = query
        while node.parent is not None and node.parent.span_id in by_id:
            node = by_id[node.parent.span_id]
        assert node is server


async def test_health_checks_are_not_traced(client, spans):
    response = await client.get("/health")
    assert response.status_code == 200
    assert "X-Trace-Id" not in response.headers
    assert [span for span in spans.get_finished_spans() if span.kind == SpanKind.SERVER] == []


async def test_a_job_continues_the_trace_of_the_request_that_queued_it(spans, monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(queue_module, "_queue", fake)
    tracer = tracing._provider.get_tracer("test")
    with tracer.start_as_current_span("POST /api/v1/me/exports", kind=SpanKind.SERVER) as request_span:
        assert await REAL_ENQUEUE("hello_job", "sara", job_id="hello:1")
    [(function, args, kwargs)] = fake.calls
    assert (function, args) == ("hello_job", ("sara",))
    assert kwargs["trace_context"]["traceparent"].startswith("00-")

    # ... later, in the worker process:
    result = await tracing.traced_job(hello_job)({"job_id": "hello:1", "job_try": 1}, "sara", trace_context=kwargs["trace_context"])
    assert result == "hello sara"

    found = trace_of(spans, request_span.get_span_context().trace_id)
    [job] = [span for span in found if span.name == "job hello_job"]
    assert job.kind == SpanKind.CONSUMER
    assert job.parent.span_id == request_span.get_span_context().span_id
    assert job.attributes["messaging.message.id"] == "hello:1"
    assert job.attributes["arq.result"] == "hello sara"
    [query] = [span for span in found if "db.statement" in (span.attributes or {})]
    assert query.parent.span_id == job.context.span_id


async def test_a_failing_job_is_an_error_span(spans):
    with pytest.raises(RuntimeError):
        await tracing.traced_job(failing_job)({"job_id": "fail:1"})
    [job] = spans.get_finished_spans()
    assert job.status.status_code == StatusCode.ERROR
    assert job.events[0].name == "exception"


async def test_lonely_database_calls_are_not_traced(spans):
    """A query outside any request or job (a pool ping, a poll) would be a one-span trace: dropped."""
    async with test_engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    assert spans.get_finished_spans() == ()

    with tracing._provider.get_tracer("test").start_as_current_span("job something", kind=SpanKind.CONSUMER):
        async with test_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    names = sorted(span.name for span in spans.get_finished_spans())
    # "connect" when the pool had to open a new connection for it.
    assert names in (["SELECT", "job something"], ["SELECT", "connect", "job something"])


async def test_tracing_off_changes_nothing(client, monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(queue_module, "_queue", fake)
    assert tracing.current_trace_context() == {}
    await REAL_ENQUEUE("hello_job", "sara", job_id="hello:2")
    assert "trace_context" not in fake.calls[0][2]  # the job's arguments are as before
    assert await tracing.traced_job(hello_job)({}, "omar") == "hello omar"
    response = await client.get(f"{API}/catalog")
    assert "X-Trace-Id" not in response.headers
