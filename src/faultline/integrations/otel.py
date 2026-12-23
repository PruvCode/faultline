"""OpenTelemetry interoperability (OTLP/JSON), without needing the OTel SDK.

Attribute names follow open-telemetry/semantic-conventions-genai v0.1.0, where
every ``gen_ai.*`` attribute still has Development status. Older names are read
but never written. See docs/research-decisions.md.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from ..core.errors import ImportFormatError
from ..core.models import Event, EventType, Span, SpanKind, Status, TraceBundle

_OPERATION = {
    SpanKind.LLM: "chat", SpanKind.TOOL: "execute_tool", SpanKind.RETRIEVAL: "retrieval", SpanKind.AGENT: "invoke_agent",
    SpanKind.TASK: "invoke_workflow", SpanKind.MEMORY_READ: "search_memory", SpanKind.MEMORY_WRITE: "upsert_memory",
}  # fmt: skip
_KIND = {
    "chat": SpanKind.LLM, "generate_content": SpanKind.LLM, "text_completion": SpanKind.LLM, "fetch_response": SpanKind.LLM,
    "realtime_inference": SpanKind.LLM, "execute_tool": SpanKind.TOOL, "retrieval": SpanKind.RETRIEVAL,
    "invoke_agent": SpanKind.AGENT, "create_agent": SpanKind.AGENT, "invoke_workflow": SpanKind.TASK, "invoke_runner": SpanKind.TASK,
    "plan": SpanKind.TASK, "search_memory": SpanKind.MEMORY_READ, "create_memory": SpanKind.MEMORY_WRITE,
    "update_memory": SpanKind.MEMORY_WRITE, "upsert_memory": SpanKind.MEMORY_WRITE, "delete_memory": SpanKind.MEMORY_WRITE,
}  # fmt: skip
_USAGE = {
    "input_tokens": ("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"),
    "output_tokens": ("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens"),
    "cached_tokens": ("gen_ai.usage.cache_read.input_tokens",),
    "reasoning_tokens": ("gen_ai.usage.reasoning.output_tokens",),
}
_REQUEST = ("temperature", "top_p", "top_k", "max_tokens", "seed", "frequency_penalty", "presence_penalty")


# -- export ------------------------------------------------------------------------


def to_otlp(bundle: TraceBundle) -> dict[str, Any]:
    """An OTLP/JSON ``ExportTraceServiceRequest``. Ids must be hex to survive
    other OTel tools; foreign ids are kept in ``faultline.span_id``."""
    t = bundle.trace
    root = _hex(t.trace_id, 16)
    trace_id = t.trace_id if _is_hex(t.trace_id, 32) else _hex(t.trace_id, 32)
    end = t.started_at + (t.duration_ms or 0) / 1e3
    spans = [{
        "traceId": trace_id, "spanId": root, "name": f"invoke_workflow {t.name}", "kind": 1,
        "startTimeUnixNano": _nanos(t.started_at), "endTimeUnixNano": _nanos(end),
        "attributes": _attrs({
            "gen_ai.operation.name": "invoke_workflow", "gen_ai.agent.name": t.name, "gen_ai.conversation.id": t.session_id,
            "faultline.root": True, "faultline.input": _json(t.input), "faultline.output": _json(t.output),
            "faultline.outcome": t.outcome.status.value, "faultline.outcome.detail": t.outcome.detail,
        }),
        "status": {"code": 2 if t.status is Status.ERROR else 1},
    }]  # fmt: skip
    for s in bundle.spans:
        op = _OPERATION.get(s.kind)
        spans.append({
            "traceId": trace_id, "spanId": s.span_id if _is_hex(s.span_id, 16) else _hex(s.span_id, 16),
            "parentSpanId": (s.parent_id if _is_hex(s.parent_id, 16) else _hex(s.parent_id, 16)) if s.parent_id else root,
            "name": f"{op} {_span_target(s)}" if op else s.name, "kind": 3 if s.kind is SpanKind.LLM else 1,
            "startTimeUnixNano": _nanos(s.started_at), "endTimeUnixNano": _nanos(s.started_at + (s.duration_ms or 0) / 1e3),
            "attributes": _attrs(_span_attributes(s, op)),
            "status": {"code": 2, "message": s.error.message if s.error else ""} if s.status is Status.ERROR else {"code": 1},
        })  # fmt: skip
    return {"resourceSpans": [{
        "resource": {"attributes": _attrs({"service.name": t.project})},
        "scopeSpans": [{"scope": {"name": "faultline"}, "spans": spans}],
    }]}  # fmt: skip


def _span_target(s: Span) -> str:
    return (s.model.model if s.model and s.model.model else s.name) if s.kind is SpanKind.LLM else s.name


def _span_attributes(s: Span, op: str | None) -> dict[str, Any]:
    a: dict[str, Any] = {
        "gen_ai.operation.name": op, "faultline.kind": s.kind.value, "faultline.name": s.name, "faultline.seq": s.start_seq,
        "faultline.side_effect": s.side_effect or None, "faultline.attempt": s.attempt if s.attempt > 1 else None,
        "error.type": s.error.type if s.error else None,
    }  # fmt: skip
    if s.kind is SpanKind.LLM:
        m = s.model
        a |= {
            "gen_ai.request.model": m.model if m else None,
            "gen_ai.provider.name": m.provider if m else None,
        }
        a |= {f"gen_ai.request.{k}": m.config.get(k) for k in _REQUEST} if m else {}
        for field, names in _USAGE.items():
            a[names[0]] = getattr(s.usage, field) if s.usage else None
        # Requests and responses keep their provider's shape, which is not the
        # message schema gen_ai.input.messages requires.
        a |= {"faultline.input": _json(s.input), "faultline.output": _json(s.output)}
    elif s.kind in (SpanKind.TOOL, SpanKind.RETRIEVAL):
        a |= {"gen_ai.tool.name": s.name, "gen_ai.tool.call.arguments": _json(s.input)}
        if s.output is not None:
            a["gen_ai.tool.call.result"] = _json({"value": s.output})
    else:
        a |= {"gen_ai.agent.name": s.name if s.kind in (SpanKind.AGENT, SpanKind.TASK) else None}
        a |= {"faultline.input": _json(s.input), "faultline.output": _json(s.output)}
    return a


def _attrs(d: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for k, v in d.items():
        if v is None:
            continue
        if isinstance(v, bool):
            value: dict[str, Any] = {"boolValue": v}
        elif isinstance(v, int):
            value = {"intValue": str(v)}
        elif isinstance(v, float):
            value = {"doubleValue": v}
        else:
            value = {"stringValue": str(v)}
        out.append({"key": k, "value": value})
    return out


def _json(v: Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


def _nanos(seconds: float) -> str:
    return str(int(seconds * 1e9))


def _is_hex(s: str | None, n: int) -> bool:
    return s is not None and len(s) == n and all(c in "0123456789abcdef" for c in s)


def _hex(s: str | None, n: int) -> str:
    import hashlib

    return hashlib.sha256((s or "").encode()).hexdigest()[:n]


# -- import ---------------------------------------------------------------------------


def from_otlp(data: Any) -> list[list[Event]]:
    """Convert OTLP/JSON to event lists, one per trace."""
    if not isinstance(data, dict) or not isinstance(data.get("resourceSpans"), list):
        raise ImportFormatError("Not an OTLP/JSON trace export (no resourceSpans).")
    traces: dict[str, list[dict[str, Any]]] = {}
    try:
        for rs in data["resourceSpans"]:
            for ss in rs.get("scopeSpans") or []:
                for s in ss.get("spans") or []:
                    traces.setdefault(str(s["traceId"]).lower(), []).append(
                        {"id": str(s["spanId"]).lower(), "parent": str(s.get("parentSpanId") or "").lower() or None,
                         "name": str(s.get("name") or "unnamed"), "start": int(s["startTimeUnixNano"]),
                         "end": int(s.get("endTimeUnixNano") or 0), "attrs": _read_attrs(s.get("attributes")),
                         "status": s.get("status") or {}}
                    )  # fmt: skip
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise ImportFormatError(f"Malformed OTLP/JSON: {e!r}") from e
    return [spans_to_events(tid, spans) for tid, spans in traces.items()]


def spans_to_events(trace_id: str, spans: Iterable[Mapping[str, Any]]) -> list[Event]:
    """OTel spans carry times, not a sequence: order events by time, parents
    outermost. Equal timestamps are common, so depth breaks ties."""
    items = {s["id"]: s for s in spans}
    root = next((s for s in items.values() if s["attrs"].get("faultline.root")), None)
    body = [s for s in items.values() if s is not root]
    depth: dict[str, int] = {}
    for s in body:
        d, cur, seen = 0, s, {s["id"]}
        while (p := items.get(cur["parent"])) is not None and p["id"] not in seen:
            seen.add(p["id"])
            cur, d = p, d + 1
        depth[s["id"]] = d
    marks = []
    for s in body:
        seq = s["attrs"].get("faultline.seq", 0)
        marks.append((s["start"], 1, depth[s["id"]], seq, s["id"], s))
        if s["end"]:
            marks.append((s["end"], 0 if s["end"] > s["start"] else 2, -depth[s["id"]], seq, s["id"], s))
    marks.sort(key=lambda m: m[:5])
    top = root or min(body, key=lambda s: s["start"])
    a = top["attrs"]
    start, end = min(s["start"] for s in items.values()), max(s["end"] or s["start"] for s in items.values())
    name = a.get("gen_ai.agent.name") or a.get("gen_ai.workflow.name") or top["name"]

    def event(seq: int, type: EventType, ns: int, data: dict[str, Any], sid: str | None = None) -> Event:
        return Event(
            event_id=f"{trace_id[:12]}-{seq:x}",
            trace_id=trace_id,
            span_id=sid,
            seq=seq,
            type=type,
            ts=ns / 1e9,
            mono_ns=ns,
            data=data,
        )

    events = [event(0, EventType.TRACE_START, start, {
        "name": str(name), "input": _parse(a.get("faultline.input")), "session_id": a.get("gen_ai.conversation.id"),
        "tags": ["otel"], "metadata": {"imported_from": "otlp"},
    })]  # fmt: skip
    for n, (ns, phase, *_, s) in enumerate(marks, 1):
        if phase == 1:
            events.append(event(n, EventType.SPAN_START, ns, _start_data(s, root), s["id"]))
        else:
            events.append(event(n, EventType.SPAN_END, ns, _end_data(s), s["id"]))
    failed = top["status"].get("code") in (2, "STATUS_CODE_ERROR")
    outcome = a.get("faultline.outcome")
    events.append(event(len(marks) + 1, EventType.TRACE_END, end, {
        "status": "error" if failed else "ok", "output": _parse(a.get("faultline.output")),
        "outcome": {"status": outcome, "detail": a.get("faultline.outcome.detail"), "source": "imported"} if outcome else {},
    }))  # fmt: skip
    return events


def _start_data(s: Mapping[str, Any], root: Mapping[str, Any] | None) -> dict[str, Any]:
    a = s["attrs"]
    kind = _kind_of(a)
    if kind in (SpanKind.TOOL, SpanKind.RETRIEVAL):
        name = a.get("gen_ai.tool.name")
        given = a.get("gen_ai.tool.call.arguments") or a.get("gen_ai.retrieval.query.text")
    else:
        name = a.get("gen_ai.agent.name") if kind in (SpanKind.AGENT, SpanKind.TASK) else None
        given = a.get("faultline.input") or a.get("gen_ai.input.messages") or a.get("gen_ai.prompt")
    d: dict[str, Any] = {
        "parent_id": None if root is not None and s["parent"] == root["id"] else s["parent"], "kind": kind.value,
        "name": str(a.get("faultline.name") or name or s["name"]), "input": _parse(given),
        "side_effect": bool(a.get("faultline.side_effect")), "attempt": a.get("faultline.attempt") or 1,
        "attributes": {k: v for k, v in a.items() if not k.startswith(("gen_ai.", "faultline."))},
    }  # fmt: skip
    if kind is SpanKind.LLM:
        d["model"] = {
            "provider": a.get("gen_ai.provider.name") or a.get("gen_ai.system"),
            "model": a.get("gen_ai.request.model") or a.get("gen_ai.response.model"),
            "config": {k: a[f"gen_ai.request.{k}"] for k in _REQUEST if f"gen_ai.request.{k}" in a},
        }  # fmt: skip
    return d


def _end_data(s: Mapping[str, Any]) -> dict[str, Any]:
    a = s["attrs"]
    failed = s["status"].get("code") in (2, "STATUS_CODE_ERROR")
    result = _parse(a.get("gen_ai.tool.call.result"))
    if isinstance(result, dict) and set(result) == {"value"}:
        result = result["value"]
    if result is None:
        result = _parse(
            a.get("faultline.output")
            or a.get("gen_ai.output.messages")
            or a.get("gen_ai.retrieval.documents")
            or a.get("gen_ai.completion")
        )
    d: dict[str, Any] = {"status": "error" if failed else "ok", "output": result}
    if failed:
        d["error"] = {
            "type": str(a.get("error.type") or "Error"),
            "message": str(s["status"].get("message") or ""),
        }
    usage = {f: next((a[n] for n in names if isinstance(a.get(n), int)), None) for f, names in _USAGE.items()}
    if _kind_of(a) is SpanKind.LLM and any(v is not None for v in usage.values()):
        # Agent spans may repeat their children's totals; counting both would double them.
        d["usage"] = usage
    return d


def _kind_of(a: Mapping[str, Any]) -> SpanKind:
    if (own := a.get("faultline.kind")) in {k.value for k in SpanKind}:
        return SpanKind(own)
    return _KIND.get(
        str(a.get("gen_ai.operation.name")), SpanKind.TOOL if a.get("gen_ai.tool.name") else SpanKind.CUSTOM
    )


def _read_attrs(items: Any) -> dict[str, Any]:
    return {str(i["key"]): _value(i.get("value") or {}) for i in items or []}


def _value(v: Mapping[str, Any]) -> Any:
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_value(x) for x in v["arrayValue"].get("values") or []]
    if "kvlistValue" in v:
        return _read_attrs(v["kvlistValue"].get("values"))
    return next((v[k] for k in ("stringValue", "boolValue", "doubleValue", "bytesValue") if k in v), None)


def _parse(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


class FaultlineSpanExporter:
    """An OTel SDK ``SpanExporter`` that stores finished traces locally.

    Spans are held until their root span ends. Use with ``BatchSpanProcessor``.
    """

    def __init__(self, store: Any = None, *, max_pending: int = 50_000) -> None:
        self._store = store
        self._pending: dict[str, dict[str, dict[str, Any]]] = {}
        self.max_pending = max_pending
        self.dropped = 0

    def export(self, spans: Iterable[Any]) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        for s in spans:
            tid, attrs = f"{s.context.trace_id:032x}", dict(s.attributes or {})
            item = {
                "id": f"{s.context.span_id:016x}", "parent": f"{s.parent.span_id:016x}" if s.parent else None, "name": s.name,
                "start": s.start_time, "end": s.end_time or 0, "attrs": {k: list(v) if isinstance(v, tuple) else v for k, v in attrs.items()},
                "status": {"code": s.status.status_code.value, "message": s.status.description},
            }  # fmt: skip
            if sum(map(len, self._pending.values())) >= self.max_pending:
                self.dropped += 1
                continue
            self._pending.setdefault(tid, {})[item["id"]] = item
            if s.parent is None or s.parent.is_remote:
                self._save(tid)
        return SpanExportResult.SUCCESS

    def _save(self, tid: str) -> None:
        from ..sdk.runtime import runtime
        from ..storage.transfer import store_events

        events = spans_to_events(tid, self._pending.pop(tid).values())
        for e in events:
            e.data = runtime.policy.clean(e.data)
        store_events(self._store or runtime.store, events)

    def shutdown(self) -> None:
        for tid in list(self._pending):
            self._save(tid)

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True
