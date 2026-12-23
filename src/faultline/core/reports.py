"""Result contracts of the comparison and replay engines."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field

from .models import Confidence, ErrorInfo, Model, Outcome, SpanKind, Status


class DivergenceCategory(StrEnum):
    INPUT = "input"
    CONTEXT = "context"
    RETRIEVAL = "retrieval"
    MODEL_DECISION = "model_decision"
    TOOL_SELECTION = "tool_selection"
    TOOL_ARGUMENT = "tool_argument"
    TOOL_OUTPUT = "tool_output"
    STATE = "state"
    RETRY = "retry"
    COST = "cost"
    OUTCOME = "outcome"
    UNKNOWN = "unknown"


Significance = Literal["meaningful", "uncertain", "benign"]
Relation = Literal["same", "equivalent", "changed", "removed", "added", "moved"]


class FieldDiff(Model):
    path: str
    op: Literal["changed", "added", "removed"]
    baseline: Any = None
    candidate: Any = None
    note: str | None = None


class Operation(Model):
    """One observable step of an execution, as shown in a comparison."""

    index: int
    span_id: str
    kind: SpanKind
    name: str
    scope: list[str] = Field(default_factory=list)
    status: Status = Status.OK
    attempt: int = 1
    side_effect: bool = False
    parallel_group: int | None = None
    """Operations sharing a group overlapped in time."""
    input: Any = None
    output: Any = None
    error: ErrorInfo | None = None
    model: str | None = None
    tokens: int | None = None
    cost_usd: float | None = None
    duration_ms: float | None = None


class AlignedRow(Model):
    row: int
    relation: Relation
    baseline: Operation | None = None
    candidate: Operation | None = None
    moved_to: int | None = None
    """For ``moved``: the row holding the other half of the pair."""
    input_diffs: list[FieldDiff] = Field(default_factory=list)
    output_diffs: list[FieldDiff] = Field(default_factory=list)
    divergence_ids: list[str] = Field(default_factory=list)
    affected: bool = False
    """Downstream of the first meaningful divergence."""


class Evidence(Model):
    kind: Literal["rule", "diff", "propagation", "outcome", "intervention", "similarity", "note"]
    text: str
    span_ids: list[str] = Field(default_factory=list)


class Divergence(Model):
    id: str
    category: DivergenceCategory
    row: int | None = None
    title: str
    explanation: str
    significance: Significance
    confidence: Confidence
    baseline_span: str | None = None
    candidate_span: str | None = None
    baseline_decision: str | None = None
    """Model request that led to this step, when its answer also changed."""
    candidate_decision: str | None = None
    diffs: list[FieldDiff] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    score: float = 0.0


class Origin(Model):
    divergence_id: str
    basis: Literal["temporal", "dependency", "rule", "intervention"]
    """What supports calling this the origin. Only ``intervention`` tests cause."""
    statement: str


class Intervention(Model):
    """A controlled re-execution that changed only the suspected step."""

    divergence_id: str
    description: str
    outcome_before: str
    outcome_after: str
    supports_cause: bool | None = None
    """None: the experiment could not be completed or was inconclusive."""
    detail: str | None = None


class AlignmentStats(Model):
    baseline_ops: int
    candidate_ops: int
    strategy: str
    cells: int = 0
    elapsed_ms: float = 0.0
    approximate: bool = False
    """The size budget forced a banded alignment, which may be suboptimal."""


class SideTotals(Model):
    outcome: Outcome
    output: Any = None
    operations: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    tokens: int | None = None
    cost_usd: float | None = None
    duration_ms: float | None = None


class DivergenceReport(Model):
    id: str | None = None
    baseline_id: str
    candidate_id: str
    task: str
    verdict: Literal["identical", "equivalent", "diverged", "inconclusive"]
    """``equivalent``: the paths differ but nothing meaningful changed."""
    outcome_changed: bool | None = None
    earliest_observable: str | None = None
    first_meaningful: str | None = None
    divergences: list[Divergence] = Field(default_factory=list)
    """In execution order."""
    ranking: list[str] = Field(default_factory=list)
    """Divergence ids, most likely origin first."""
    origin: Origin | None = None
    affected: list[int] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    confidence: Confidence = "low"
    confidence_reasons: list[str] = Field(default_factory=list)
    interventions: list[Intervention] = Field(default_factory=list)
    remediation: str | None = None
    summary: str = ""
    baseline: SideTotals
    candidate: SideTotals
    rows: list[AlignedRow] = Field(default_factory=list)
    stats: AlignmentStats
    warnings: list[str] = Field(default_factory=list)

    def get(self, divergence_id: str | None) -> Divergence | None:
        return next((d for d in self.divergences if d.id == divergence_id), None)


class ReplayMode(StrEnum):
    PLAYBACK = "playback"
    FIXTURE = "fixture"
    COUNTERFACTUAL = "counterfactual"
    LIVE = "live"


class CallMatch(Model):
    span_id: str
    name: str
    kind: SpanKind
    how: Literal["exact", "canonical", "override", "live", "unmatched", "blocked"]
    fixture_span_id: str | None = None
    note: str | None = None


class ReplayRun(Model):
    id: str | None = None
    mode: ReplayMode
    source_trace_id: str
    result_trace_id: str | None = None
    status: Literal["completed", "agent_error", "invalid", "limit_exceeded"]
    comparability: Literal["comparable", "degraded", "incomparable"]
    guarantee: Literal["recorded", "reproducible_orchestration", "controlled", "stochastic"]
    reasons: list[str] = Field(default_factory=list)
    changes: dict[str, Any] = Field(default_factory=dict)
    matches: list[CallMatch] = Field(default_factory=list)
    unused_fixtures: list[str] = Field(default_factory=list)
    error: str | None = None
    output: Any = None
    duration_ms: float = 0.0
