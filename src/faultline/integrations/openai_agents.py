"""OpenAI Agents SDK, as a tracing processor.

    from faultline.integrations.openai_agents import install

    install()

``install`` *replaces* the SDK's processors. That matters: the default one uploads
every trace, inputs and outputs included, to OpenAI, and ``add_trace_processor``
would leave it in place.

The processor only observes, and each SDK trace becomes its own FAULTLINE trace.
To replay such an agent, wrap its client (``wrap_openai``) and decorate its tools.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from typing import Any

from agents.tracing import TracingProcessor, set_trace_processors

from .otel import spans_to_events


class FaultlineTracingProcessor(TracingProcessor):
    def __init__(self, store: Any = None) -> None:
        self._store = store
        self._spans: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def on_trace_start(self, trace: Any) -> None:
        with self._lock:
            self._spans[trace.trace_id] = []

    def on_span_start(self, span: Any) -> None:
        pass

    def on_span_end(self, span: Any) -> None:
        with self._lock:
            if span.trace_id in self._spans:
                self._spans[span.trace_id].append(_item(span))

    def on_trace_end(self, trace: Any) -> None:
        from ..sdk.runtime import runtime
        from ..storage.transfer import store_events

        with self._lock:
            spans = self._spans.pop(trace.trace_id, [])
        if not spans or not runtime.enabled:
            return
        tid = str(trace.trace_id).removeprefix("trace_")
        events = spans_to_events(tid, spans)
        events[0].data |= {
            "name": trace.name,
            "tags": ["openai-agents"],
            "metadata": {},
            "session_id": trace.group_id,
        }
        for e in events:
            e.data = runtime.policy.clean(e.data)
        store_events(self._store or runtime.store, events)

    def shutdown(self) -> None:
        with self._lock:
            self._spans.clear()

    def force_flush(self) -> None:
        pass


def install(store: Any = None) -> FaultlineTracingProcessor:
    """Record locally and stop the SDK's upload to OpenAI."""
    p = FaultlineTracingProcessor(store)
    set_trace_processors([p])
    return p


def _nanos(iso: str | None) -> int:
    return int(dt.datetime.fromisoformat(iso).timestamp() * 1e9) if iso else 0


def _json(v: Any) -> str | None:
    if v is None or isinstance(v, str):
        return v
    return json.dumps(v, default=lambda x: x.model_dump(mode="json") if hasattr(x, "model_dump") else str(x))


def _item(span: Any) -> dict[str, Any]:
    d = span.span_data
    a: dict[str, Any] = {"faultline.name": getattr(d, "name", None) or d.type}
    if d.type == "function":
        a |= {
            "faultline.kind": "tool",
            "gen_ai.tool.call.arguments": d.input,
            "faultline.output": _json(d.output),
        }
    elif d.type in ("generation", "response"):
        r = getattr(d, "response", None)
        usage = d.usage or (r.usage.model_dump() if r is not None and r.usage else {})
        a |= {
            "faultline.kind": "llm", "gen_ai.provider.name": "openai", "faultline.input": _json(d.input),
            "gen_ai.request.model": r.model if r is not None else getattr(d, "model", None),
            "faultline.output": _json(r.output if r is not None else getattr(d, "output", None)),
            "gen_ai.usage.input_tokens": usage.get("input_tokens"), "gen_ai.usage.output_tokens": usage.get("output_tokens"),
        }  # fmt: skip
    elif d.type == "agent":
        a["faultline.kind"] = "agent"
    elif d.type == "handoff":
        a |= {"faultline.kind": "handoff", "faultline.input": _json({"from": d.from_agent, "to": d.to_agent})}
    elif d.type == "guardrail":
        a |= {"faultline.kind": "validation", "faultline.output": _json({"triggered": d.triggered})}
    else:
        a["faultline.kind"] = "custom"
    error = span.error or None
    return {
        "id": span.span_id, "parent": span.parent_id, "name": a["faultline.name"],
        "start": _nanos(span.started_at), "end": _nanos(span.ended_at),
        "attrs": {k: v for k, v in a.items() if v is not None},
        "status": {"code": 2 if error else 1, "message": (error or {}).get("message")},
    }  # fmt: skip
