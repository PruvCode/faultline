"""Runs failure detectors over a trace and summarises what they found."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..core.errors import ConfigError
from ..core.models import (
    BOUNDARY_KINDS,
    Confidence,
    EvaluationResult,
    Finding,
    Model,
    OutcomeStatus,
    Severity,
    Span,
    SpanKind,
    Status,
    TraceBundle,
)  # fmt: skip
from ..evaluation.engine import evaluate, suggest
from ..evaluation.spans import call_key, is_opaque, result_key
from .text import names_a_write

_SEVERITY: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_CONFIDENCE: dict[str, int] = {"high": 0, "medium": 1, "low": 2}


class DetectorConfig(BaseModel):
    """Thresholds, and facts about your agent that a trace cannot contain."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    disabled: tuple[str, ...] = ()
    loop_min_cycles: int = Field(default=3, ge=2)
    """Identical cycles needed to call it a loop; one more for a single call."""
    loop_max_period: int = Field(default=8, ge=1, le=64)
    retry_storm_failures: int = Field(default=4, ge=2)
    """Failures of one request, without a success, for possibly transient errors."""
    permanent_retry_failures: int = Field(default=3, ge=2)
    """The same for errors that a retry cannot fix, such as a denied permission."""
    max_context_tokens: int = Field(default=100_000, ge=1)
    prerequisites: dict[str, list[str | dict[str, Any]]] = {}
    """``{tool: [required tool, {"tool": name, "same_args": [...]}]}``"""
    transitions: dict[str, dict[str, Any]] = {}
    """``{state name: {"path": "status", "allowed": {"open": ["paid"], "paid": []}}}``"""
    budgets: dict[Literal["max_tokens", "max_cost_usd", "max_tool_calls", "max_latency_ms"], float] = {}
    model_tiers: list[str] = []
    """Model names from cheapest to most expensive."""


@dataclass(frozen=True)
class Hit:
    """What one detector saw; becomes a ``Finding``."""

    severity: Severity
    title: str
    explanation: str
    evidence: list[str]
    spans: Sequence[Span] = ()
    confidence: Confidence = "medium"
    remediation: str | None = None


@dataclass(frozen=True)
class Detector:
    name: str
    doc: str
    remediation: str
    limitations: str
    run: Callable[[Context], Iterable[Hit]] = field(repr=False)


DETECTORS: dict[str, Detector] = {}


def detector(
    *, remediation: str, limitations: str
) -> Callable[[Callable[[Context], Iterable[Hit]]], Callable[[Context], Iterable[Hit]]]:
    def register(fn: Callable[[Context], Iterable[Hit]]) -> Callable[[Context], Iterable[Hit]]:
        DETECTORS[fn.__name__] = Detector(fn.__name__, fn.__doc__ or "", remediation, limitations, fn)
        return fn

    return register


@dataclass(frozen=True)
class Loop:
    spans: list[Span]
    period: int

    @property
    def cycles(self) -> int:
        return len(self.spans) // self.period


class Context:
    """A trace plus the indexes that several detectors share."""

    def __init__(self, bundle: TraceBundle, config: DetectorConfig) -> None:
        self.bundle, self.config = bundle, config

    @cached_property
    def operations(self) -> list[Span]:
        return [s for s in self.bundle.spans if s.kind in BOUNDARY_KINDS]

    @cached_property
    def call_keys(self) -> dict[str, str]:
        """Request identity per span. An opaque request equals nothing but itself."""
        kinds = BOUNDARY_KINDS | {SpanKind.HANDOFF, SpanKind.STATE}
        return {
            s.span_id: s.span_id if is_opaque(s.input) else call_key(s)
            for s in self.bundle.spans
            if s.kind in kinds
        }

    @cached_property
    def result_keys(self) -> dict[str, str]:
        return {s.span_id: result_key(s) for s in self.bundle.spans if s.span_id in self.call_keys}

    @cached_property
    def requests(self) -> dict[str, list[Span]]:
        """Operations grouped by request identity, in start order."""
        out: dict[str, list[Span]] = defaultdict(list)
        for s in self.operations:
            out[self.call_keys[s.span_id]].append(s)
        return out

    @cached_property
    def _last_success(self) -> dict[str, int]:
        return {self.call_keys[s.span_id]: s.start_seq for s in self.operations if s.status is Status.OK}

    def recovered(self, span: Span) -> bool:
        """The same request succeeded later."""
        return self._last_success.get(self.call_keys[span.span_id], -1) > span.start_seq

    @cached_property
    def agent_of(self) -> dict[str, str]:
        """Name of the nearest enclosing agent span, "" outside any agent."""
        out: dict[str, str] = {}
        for s in self.bundle.spans:  # parents start before their children
            out[s.span_id] = s.name if s.kind is SpanKind.AGENT else out.get(s.parent_id or "", "")
        return out

    @cached_property
    def writes_before(self) -> dict[str, int]:
        """How many operations that may change state had started before each span."""
        count, out = 0, {}
        for s in self.bundle.spans:
            out[s.span_id] = count
            count += (
                s.side_effect
                or s.kind is SpanKind.MEMORY_WRITE
                or (s.kind is SpanKind.TOOL and names_a_write(s.name))
            )
        return out

    @cached_property
    def redundant_groups(self) -> list[list[Span]]:
        """Successful reads that repeated a request of the same agent, got the same
        informative answer, and had no recorded write since the first one."""
        out = []
        for group in self.requests.values():
            if group[0].side_effect or group[0].kind in (SpanKind.LLM, SpanKind.MEMORY_WRITE):
                continue
            ok = [s for s in group if s.status is Status.OK]
            if len(ok) < 2 or not informative(ok[0]):
                continue
            if len({self.result_keys[s.span_id] for s in ok}) > 1:
                continue  # a changing answer means polling, not repetition
            epochs: dict[tuple[int, str], list[Span]] = defaultdict(list)
            for s in ok:
                epochs[self.writes_before[s.span_id], self.agent_of[s.span_id]].append(s)
            out += [g for g in epochs.values() if len(g) > 1]
        return out

    @cached_property
    def loops(self) -> list[Loop]:
        return find_loops(self)


def informative(span: Span) -> bool:
    """False for bare acknowledgements. A tool that only says "ok" was called for
    what it does (wait, click, log), so repeating it may well be intended."""
    out = span.output
    return not (
        out is None
        or out is True
        or isinstance(out, str)
        and out.strip().casefold() in ("", "ok", "done", "success")
    )


def find_loops(ctx: Context) -> list[Loop]:
    """Maximal stretches in which a cycle of operations repeats exactly, results
    included. Model calls are ignored when tools ran, since each request normally
    contains the growing conversation. Linear in trace length per cycle length.
    """
    kinds = {SpanKind.TOOL, SpanKind.RETRIEVAL, SpanKind.MEMORY_READ, SpanKind.MEMORY_WRITE,
             SpanKind.HANDOFF, SpanKind.STATE}  # fmt: skip
    spans = [s for s in ctx.bundle.spans if s.kind in kinds]
    calls = [ctx.call_keys[s.span_id] for s in spans]
    full = [(c, ctx.result_keys[s.span_id]) for c, s in zip(calls, spans, strict=True)]
    n, taken = len(spans), bytearray(len(spans))
    loops = []
    for period in range(1, min(ctx.config.loop_max_period, n // 2) + 1):
        need = ctx.config.loop_min_cycles + (period == 1)
        i = period
        while i < n:
            start = i
            while i < n and full[i] == full[i - period]:
                i += 1
            begin, end = start - period, i
            # The same request with a new answer right after the repetition means
            # the agent was waiting for a change, and got it.
            waited = i < n and calls[i] == calls[i - period]
            if end - begin >= need * period and not waited and not any(taken[begin:end]):
                found = spans[begin:end]
                cycle = found[:period]
                one_call = len(set(full[begin : begin + period])) == 1
                retry_storm = one_call and cycle[0].status is Status.ERROR
                if not retry_storm and any(informative(s) for s in cycle):
                    taken[begin:end] = b"\x01" * (end - begin)
                    loops.append(Loop(found, period))
            i = max(i, start + 1)
    return sorted(loops, key=lambda x: x.spans[0].start_seq)


def redundant_calls(bundle: TraceBundle) -> list[Span]:
    """Repeated reads that could not have returned anything new, first ones excluded."""
    ctx = Context(bundle, DetectorConfig())
    return [s for group in ctx.redundant_groups for s in group[1:]]


def _config(config: DetectorConfig | Mapping[str, Any] | None) -> DetectorConfig:
    if isinstance(config, DetectorConfig):
        return config
    try:
        parsed = DetectorConfig.model_validate(dict(config or {}))
    except ValidationError as exc:
        first = exc.errors()[0]
        key = ".".join(map(str, first["loc"]))
        raise ConfigError(
            f"Detector configuration, {key}: {first['msg']}",
            hint=suggest(key, DetectorConfig.model_fields) if first["type"] == "extra_forbidden" else None,
        ) from None
    for name in parsed.disabled:
        if name not in DETECTORS:
            raise ConfigError(f"Unknown detector {name!r} in 'disabled'", hint=suggest(name, DETECTORS))
    return parsed


def detect(bundle: TraceBundle, *, config: DetectorConfig | Mapping[str, Any] | None = None) -> list[Finding]:
    """Run every detector. Most severe findings first."""
    ctx = Context(bundle, _config(config))
    findings: list[Finding] = []
    for d in DETECTORS.values():
        if d.name in ctx.config.disabled:
            continue
        try:
            hits = list(d.run(ctx))
        except Exception as exc:
            findings.append(
                Finding(
                    detector=d.name, severity="info", title=f"The {d.name} detector could not run",
                    explanation=f"It failed with {type(exc).__name__}: {exc}. Other detectors were not affected.",
                    evidence=[f"{type(exc).__name__}: {exc}"], confidence="high",
                    remediation="Report this trace as a FAULTLINE bug.",
                    limitations="Problems of this kind in the trace were not checked.",
                )
            )  # fmt: skip
            continue
        findings += [
            Finding(
                detector=d.name, severity=h.severity, title=h.title, explanation=h.explanation, evidence=h.evidence,
                span_ids=[s.span_id for s in h.spans], confidence=h.confidence,
                remediation=h.remediation or d.remediation, limitations=d.limitations,
            )
            for h in hits
        ]  # fmt: skip
    return sorted(findings, key=lambda f: (_SEVERITY[f.severity], _CONFIDENCE[f.confidence]))


class Diagnosis(Model):
    trace_id: str
    findings: list[Finding] = []
    evaluation: EvaluationResult | None = None
    summary: str
    unknown: bool
    """The run failed and nothing here explains why."""


#: Rules about the result: they establish that a run failed, not why.
_RESULT_RULES = frozenset(
    {"output_equals", "output_schema", "output_number", "output_matches", "outcome_success", "state_equals",
     "sqlite_query", "file_exists", "file_contains", "python"}
)  # fmt: skip


def diagnose(
    bundle: TraceBundle,
    rules: Sequence[Any] | None = None,
    *,
    config: DetectorConfig | Mapping[str, Any] | None = None,
) -> Diagnosis:
    """Collect what the trace itself shows about a failure, or say it shows nothing."""
    findings = detect(bundle, config=config)
    evaluation = evaluate(bundle=bundle, rules=rules) if rules else None
    broken = [r for r in evaluation.results if r.status == "fail"] if evaluation else []
    outcome = bundle.trace.outcome
    run_failed = (
        bool(broken) or bundle.trace.status is Status.ERROR or outcome.status is OutcomeStatus.FAILURE
    )
    process = [r for r in broken if r.rule not in _RESULT_RULES]
    causes = [f for f in findings if _SEVERITY[f.severity] <= _SEVERITY["medium"]]
    unknown = run_failed and not causes and not process

    parts = []
    if run_failed:
        reason = outcome.detail or (broken[0].message if broken else "")
        parts.append(f"The run failed{f': {reason}' if reason else ''}.")
    elif outcome.status is OutcomeStatus.SUCCESS or (evaluation and evaluation.passed):
        parts.append("The run succeeded.")
    else:
        parts.append("The trace does not say whether the run succeeded.")
    parts += [f"Rule {r.rule} failed: {r.message}." for r in process[:3]]
    if causes:
        parts.append(f"Most important finding: {causes[0].title}.")
        if len(causes) > 1:
            parts.append(f"{len(causes) - 1} more findings of medium severity or higher.")
    if unknown:
        parts.append(
            "Cause unknown: no detector or process rule explains the failure. "
            "Compare this run with a successful one to locate where they diverge."
        )
    return Diagnosis(
        trace_id=bundle.trace.trace_id, findings=findings, evaluation=evaluation, summary=" ".join(parts),
        unknown=unknown,
    )  # fmt: skip
