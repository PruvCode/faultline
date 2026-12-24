"""OTLP/JSON in both directions."""

from __future__ import annotations

import json

import pytest

from faultline.core.errors import ImportFormatError
from faultline.core.fold import fold
from faultline.core.models import SpanKind, Status
from faultline.demo import refund_agent
from faultline.divergence import compare
from faultline.integrations.otel import FaultlineSpanExporter, from_otlp, to_otlp
from faultline.sdk.runner import run_agent

TASK = {"customer_id": "C-7", "order_id": "ORD-1042", "message": "refund"}


def test_round_trip():
    a = run_agent(refund_agent, TASK, {"prompt": "v2"}).bundle
    (events,) = from_otlp(json.loads(json.dumps(to_otlp(a))))
    b = fold(events)
    assert compare(a, b).verdict == "identical" and b.trace.outcome.status == a.trace.outcome.status
    assert [s.kind for s in b.spans] == [
        s.kind for s in a.spans
    ] and b.totals.total_tokens == a.totals.total_tokens


def attr(k, v):
    return {"key": k, "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}}


def foreign(**kw):
    base = {"traceId": "a" * 32, "startTimeUnixNano": "1000", "endTimeUnixNano": "2000", "status": {}}
    spans = [
        {**base, "spanId": "1" * 16, "name": "invoke_agent helper", "attributes": [attr("gen_ai.operation.name", "invoke_agent")]},
        {**base, "spanId": "2" * 16, "parentSpanId": "1" * 16, "name": "chat m", "startTimeUnixNano": "1100", "endTimeUnixNano": "1200",
         "attributes": [attr("gen_ai.operation.name", "chat"), attr("gen_ai.request.model", "m"), attr("gen_ai.usage.prompt_tokens", 7)]},
        {**base, "spanId": "3" * 16, "parentSpanId": "1" * 16, "name": "execute_tool f", "startTimeUnixNano": "1300", "endTimeUnixNano": "1400",
         "status": {"code": 2, "message": "no"}, "attributes": [attr("gen_ai.operation.name", "execute_tool"), attr("gen_ai.tool.name", "f")]},
    ]  # fmt: skip
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}], **kw}


def test_spans_from_other_tools_including_old_names():
    (events,) = from_otlp(foreign())
    b = fold(events)
    llm, tool = b.of_kind(SpanKind.LLM)[0], b.of_kind(SpanKind.TOOL)[0]
    assert llm.model.model == "m" and llm.usage.input_tokens == 7
    assert tool.name == "f" and tool.status is Status.ERROR and not b.problems


@pytest.mark.parametrize("bad", [None, [], {}, {"resourceSpans": {}}, {"resourceSpans": [{"scopeSpans": [{"spans": [{"name": 1}]}]}]},
                                 {"resourceSpans": [{"scopeSpans": 3}]}, {"resourceSpans": [None]}])  # fmt: skip
def test_malformed_input(bad):
    with pytest.raises(ImportFormatError):
        from_otlp(bad)


def test_exporter_receives_spans_from_the_real_sdk(store):
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = sdk.TracerProvider()
    exporter = FaultlineSpanExporter(store)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("t")
    with tracer.start_as_current_span(
        "invoke_agent helper", attributes={"gen_ai.operation.name": "invoke_agent"}
    ):
        with tracer.start_as_current_span(
            "execute_tool f", attributes={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "f"}
        ):
            pass
    provider.shutdown()
    (row,) = store.list_traces().items
    assert [s.name for s in store.load(row.trace_id).of_kind(SpanKind.TOOL)] == ["f"]
