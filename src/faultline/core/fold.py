"""Folds an event stream into a TraceBundle.

This is the only place events become spans. Loading, crash recovery and import
all use it, so they cannot disagree. It tolerates out-of-order, duplicated,
incomplete and cyclic input and reports each problem it finds.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .errors import SchemaVersionError
from .models import (
    SCHEMA_VERSION,
    Cost,
    ErrorInfo,
    Event,
    EventType,
    ModelInfo,
    Outcome,
    Span,
    SpanEvent,
    SpanKind,
    Status,
    Trace,
    TraceBundle,
    Usage,
)  # fmt: skip


def fold(events: Iterable[Event]) -> TraceBundle:
    problems: list[str] = []
    seen: set[str] = set()
    ordered: list[Event] = []
    for e in events:
        if e.schema_version > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"Trace uses event schema v{e.schema_version}; this build understands up to v{SCHEMA_VERSION}.",
                hint="Upgrade faultline-ai to read this trace.",
            )
        if e.event_id in seen:
            problems.append(f"duplicate event {e.event_id} ignored")
            continue
        seen.add(e.event_id)
        ordered.append(e)
    if any(a.seq > b.seq for a, b in zip(ordered, ordered[1:], strict=False)):
        ordered.sort(key=lambda e: (e.seq, e.mono_ns, e.event_id))

    trace: Trace | None = None
    start_mono = 0
    spans: dict[str, Span] = {}
    mono: dict[str, int] = {}
    late: list[Event] = []
    for e in ordered:
        d = e.data
        if e.type is EventType.TRACE_START:
            if trace is not None:
                problems.append("more than one trace.start event")
                continue
            start_mono = e.mono_ns
            trace = Trace(
                trace_id=e.trace_id, started_at=e.ts, name=d.get("name") or "unnamed",
                **{k: d[k] for k in _TRACE_FIELDS if d.get(k) is not None},
            )  # fmt: skip
        elif e.type is EventType.SPAN_START:
            if not e.span_id or e.span_id in spans:
                problems.append(f"span.start without a unique span id at seq {e.seq}")
                continue
            mono[e.span_id] = e.mono_ns
            spans[e.span_id] = Span(
                span_id=e.span_id, trace_id=e.trace_id, start_seq=e.seq, started_at=e.ts,
                parent_id=d.get("parent_id"), kind=_kind(d.get("kind")), name=d.get("name") or "<anonymous>",
                input=d.get("input"), side_effect=bool(d.get("side_effect")), attempt=d.get("attempt") or 1,
                model=ModelInfo.model_validate(d["model"]) if d.get("model") else None,
                depends_on=list(d.get("depends_on") or []), attributes=dict(d.get("attributes") or {}),
            )  # fmt: skip
        elif e.type in (EventType.SPAN_END, EventType.SPAN_EVENT):
            if not _apply(e, spans, mono):
                late.append(e)
        elif e.type is EventType.TRACE_END:
            late.append(e)
    for e in late:
        if e.type is EventType.TRACE_END:
            if trace is not None:
                _end_trace(trace, e, start_mono)
        elif not _apply(e, spans, mono):
            problems.append(f"{e.type} for unknown span {e.span_id} at seq {e.seq}")

    if trace is None:
        if not ordered:
            raise ValueError("no events")
        problems.append("trace.start is missing")
        first = ordered[0]
        trace = Trace(trace_id=first.trace_id, name="unnamed", started_at=first.ts, status=Status.INTERRUPTED)
    _check_parents(spans, problems)
    if trace.status is not Status.RUNNING:
        for s in spans.values():
            if s.status is Status.RUNNING:
                s.status = Status.INTERRUPTED
    ordered_spans = sorted(spans.values(), key=lambda s: s.start_seq)
    return TraceBundle(trace=trace, spans=ordered_spans, problems=problems)


_TRACE_FIELDS = (
    "project", "label", "session_id", "experiment_id", "input", "environment", "metadata", "tags", "replay_of",
)  # fmt: skip


def _kind(v: Any) -> SpanKind:
    try:
        return SpanKind(v)
    except ValueError:
        return SpanKind.CUSTOM


def _apply(e: Event, spans: dict[str, Span], mono: dict[str, int]) -> bool:
    s = spans.get(e.span_id or "")
    if s is None:
        return False
    d = e.data
    if e.type is EventType.SPAN_EVENT:
        s.events.append(
            SpanEvent(seq=e.seq, name=d.get("name") or "event", mono_ns=e.mono_ns, data=d.get("data"))
        )
        return True
    s.end_seq = e.seq
    s.duration_ms = max(0, e.mono_ns - mono[s.span_id]) / 1e6
    s.status = Status(d.get("status") or "ok")
    s.output = d.get("output")
    s.output_fidelity = d.get("fidelity") or "exact"
    s.streamed = bool(d.get("streamed"))
    if d.get("error"):
        s.error = ErrorInfo.model_validate(d["error"])
    if d.get("usage"):
        s.usage = Usage.model_validate(d["usage"])
    if d.get("cost"):
        s.cost = Cost.model_validate(d["cost"])
    if d.get("model"):
        s.model = ModelInfo.model_validate(d["model"])
    s.depends_on.extend(x for x in d.get("depends_on") or [] if x not in s.depends_on)
    s.attributes.update(d.get("attributes") or {})
    return True


def _end_trace(t: Trace, e: Event, start_mono: int) -> None:
    d = e.data
    t.ended_at = e.ts
    t.duration_ms = max(0, e.mono_ns - start_mono) / 1e6
    t.status = Status(d.get("status") or "ok")
    t.output = d.get("output")
    if d.get("outcome"):
        t.outcome = Outcome.model_validate(d["outcome"])
    t.dropped_events = d.get("dropped_events") or 0
    t.metadata.update(d.get("metadata") or {})


def _check_parents(spans: dict[str, Span], problems: list[str]) -> None:
    for s in spans.values():
        if s.parent_id and s.parent_id not in spans:
            problems.append(f"span {s.span_id} has unknown parent {s.parent_id}")
    safe: set[str] = set()
    for s in spans.values():
        path: list[str] = []
        cur: Span | None = s
        while cur is not None and cur.span_id not in safe:
            if cur.span_id in path:
                problems.append(f"cyclic parent reference broken at span {cur.span_id}")
                cur.parent_id = None
                break
            path.append(cur.span_id)
            cur = spans.get(cur.parent_id or "")
        safe.update(path)
