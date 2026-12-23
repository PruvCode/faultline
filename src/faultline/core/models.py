"""Shared data contracts. SCHEMA_VERSION changes when stored meaning changes."""

from __future__ import annotations

import datetime as dt
import os
from enum import StrEnum
from functools import cached_property
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


def new_trace_id() -> str:
    # os.urandom, never `random`: recording must not disturb a seeded program.
    return os.urandom(16).hex()


def new_span_id() -> str:
    return os.urandom(8).hex()


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class SpanKind(StrEnum):
    TASK = "task"
    AGENT = "agent"
    TOOL = "tool"
    LLM = "llm"
    RETRIEVAL = "retrieval"
    MEMORY_READ = "memory_read"
    MEMORY_WRITE = "memory_write"
    HANDOFF = "handoff"
    STATE = "state"
    CUSTOM = "custom"


#: Spans that cross out of orchestration code, i.e. what replay intercepts.
BOUNDARY_KINDS = frozenset(
    {SpanKind.TOOL, SpanKind.LLM, SpanKind.RETRIEVAL, SpanKind.MEMORY_READ, SpanKind.MEMORY_WRITE}
)
#: Spans that only group other spans.
CONTAINER_KINDS = frozenset({SpanKind.TASK, SpanKind.AGENT, SpanKind.CUSTOM})


class EventType(StrEnum):
    TRACE_START = "trace.start"
    TRACE_END = "trace.end"
    SPAN_START = "span.start"
    SPAN_END = "span.end"
    SPAN_EVENT = "span.event"


class Status(StrEnum):
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    INTERRUPTED = "interrupted"


class OutcomeStatus(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    UNKNOWN = "unknown"


class ErrorCategory(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    PROVIDER = "provider"
    INVALID_ARGUMENTS = "invalid_arguments"
    PERMISSION = "permission"
    PARSE = "parse"
    CANCELLED = "cancelled"
    EXCEPTION = "exception"


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore", protected_namespaces=())


class Event(Model):
    schema_version: int = SCHEMA_VERSION
    event_id: str
    trace_id: str
    span_id: str | None = None
    seq: int
    type: EventType
    ts: float
    """Wall clock, seconds since the epoch. Never used for ordering."""
    mono_ns: int
    """Monotonic clock, comparable only within one trace."""
    data: dict[str, Any] = Field(default_factory=dict)


class ErrorInfo(Model):
    type: str
    message: str = ""
    category: ErrorCategory = ErrorCategory.EXCEPTION
    handled: bool | None = None


class Usage(Model):
    """Token counts as reported by the provider. None means not reported."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None

    @property
    def total(self) -> int | None:
        if self.input_tokens is None and self.output_tokens is None:
            return None
        return (self.input_tokens or 0) + (self.output_tokens or 0)


class Cost(Model):
    usd: float | None = None
    source: Literal["provider", "estimated", "missing"] = "missing"


class ModelInfo(Model):
    provider: str | None = None
    model: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    prompt_version: str | None = None


class Outcome(Model):
    status: OutcomeStatus = OutcomeStatus.UNKNOWN
    detail: str | None = None
    source: Literal["asserted", "exception", "rules", "imported", "none"] = "none"
    """Who decided. ``asserted`` means application code said so."""


class SpanEvent(Model):
    seq: int
    name: str
    mono_ns: int = 0
    data: Any = None


class Span(Model):
    span_id: str
    trace_id: str
    parent_id: str | None = None
    kind: SpanKind = SpanKind.CUSTOM
    name: str
    start_seq: int
    end_seq: int | None = None
    started_at: float
    duration_ms: float | None = None
    status: Status = Status.RUNNING
    input: Any = None
    output: Any = None
    output_fidelity: Literal["exact", "typed", "lossy"] = "exact"
    streamed: bool = False
    error: ErrorInfo | None = None
    model: ModelInfo | None = None
    usage: Usage | None = None
    cost: Cost | None = None
    side_effect: bool = False
    attempt: int = 1
    depends_on: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    events: list[SpanEvent] = Field(default_factory=list)

    @property
    def is_boundary(self) -> bool:
        return self.kind in BOUNDARY_KINDS


class Trace(Model):
    schema_version: int = SCHEMA_VERSION
    trace_id: str
    project: str = "default"
    name: str
    label: str | None = None
    session_id: str | None = None
    experiment_id: str | None = None
    started_at: float
    ended_at: float | None = None
    duration_ms: float | None = None
    status: Status = Status.RUNNING
    outcome: Outcome = Field(default_factory=Outcome)
    input: Any = None
    output: Any = None
    environment: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    dropped_events: int = 0
    replay_of: str | None = None


class Totals(Model):
    spans: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    errors: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_usd: float | None = None
    cost_source: Literal["provider", "estimated", "mixed", "missing"] = "missing"

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None and self.output_tokens is None:
            return None
        return (self.input_tokens or 0) + (self.output_tokens or 0)


class TraceBundle(Model):
    """One execution, loaded: the unit every analysis engine works on.

    ``spans`` are ordered by ``start_seq``.
    """

    trace: Trace
    spans: list[Span] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    """Integrity issues found while folding events (never silently repaired)."""

    @cached_property
    def by_id(self) -> dict[str, Span]:
        return {s.span_id: s for s in self.spans}

    @cached_property
    def children(self) -> dict[str | None, list[Span]]:
        out: dict[str | None, list[Span]] = {}
        for s in self.spans:
            parent = s.parent_id if s.parent_id in self.by_id else None
            out.setdefault(parent, []).append(s)
        return out

    def of_kind(self, *kinds: SpanKind) -> list[Span]:
        return [s for s in self.spans if s.kind in kinds]

    @property
    def tools(self) -> list[Span]:
        return self.of_kind(SpanKind.TOOL, SpanKind.RETRIEVAL)

    @property
    def llms(self) -> list[Span]:
        return self.of_kind(SpanKind.LLM)

    def ancestors(self, span: Span) -> list[Span]:
        """Nearest first. Safe on cyclic parent references."""
        out: list[Span] = []
        seen = {span.span_id}
        cur = self.by_id.get(span.parent_id or "")
        while cur is not None and cur.span_id not in seen:
            seen.add(cur.span_id)
            out.append(cur)
            cur = self.by_id.get(cur.parent_id or "")
        return out

    @cached_property
    def totals(self) -> Totals:
        return compute_totals(self.spans)


def compute_totals(spans: list[Span]) -> Totals:
    t = Totals(spans=len(spans))
    sources: set[str] = set()
    for s in spans:
        if s.kind in (SpanKind.TOOL, SpanKind.RETRIEVAL):
            t.tool_calls += 1
        elif s.kind is SpanKind.LLM:
            t.llm_calls += 1
        if s.status is Status.ERROR:
            t.errors += 1
        if s.usage:
            for f in ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens"):
                v = getattr(s.usage, f)
                if v is not None:
                    setattr(t, f, (getattr(t, f) or 0) + v)
        if s.cost and s.cost.usd is not None:
            t.cost_usd = (t.cost_usd or 0.0) + s.cost.usd
            sources.add(s.cost.source)
        elif s.kind is SpanKind.LLM:
            sources.add("missing")
    if t.cost_usd is not None:
        t.cost_source = sources.pop() if len(sources) == 1 else "mixed"  # type: ignore[assignment]
    return t


Severity = Literal["info", "low", "medium", "high", "critical"]
Confidence = Literal["low", "medium", "high"]


class Finding(Model):
    """Output of a failure detector."""

    detector: str
    severity: Severity
    title: str
    explanation: str
    evidence: list[str] = Field(default_factory=list)
    span_ids: list[str] = Field(default_factory=list)
    confidence: Confidence = "medium"
    remediation: str = ""
    limitations: str = ""


class RuleResult(Model):
    rule: str
    status: Literal["pass", "fail", "unknown", "error"]
    """``unknown``: the trace lacks the data needed to decide."""
    message: str = ""
    expected: Any = None
    measured: Any = None
    span_ids: list[str] = Field(default_factory=list)


class EvaluationResult(Model):
    trace_id: str
    passed: bool
    results: list[RuleResult] = Field(default_factory=list)

    @property
    def failures(self) -> list[RuleResult]:
        return [r for r in self.results if r.status != "pass"]
