"""First meaningful divergence between two executions.

``compare`` runs the layers in order: canonical operations, alignment, move
detection, structural diff, lexical comparison. It then decides which of the
differences matter (``significance``) and writes the report.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core.canonical import Normalizer
from ..core.models import EvaluationResult, SpanKind, Trace, TraceBundle
from ..core.reports import (
    AlignedRow,
    AlignmentStats,
    Divergence,
    DivergenceReport,
    FieldDiff,
    Origin,
    SideTotals,
)  # fmt: skip
from .align import DEFAULT_BUDGET, Alignment, align
from .operations import Execution, Op, extract
from .significance import Assessment, Difference, assess
from .structural import Differ, IdMap, SemanticFn, Window, bundle_ids

if TYPE_CHECKING:
    from ..evaluation import Rule
    from ..storage.store import Store


@dataclass
class CompareOptions:
    normalizer: Normalizer = field(default_factory=Normalizer)
    budget: int = DEFAULT_BUDGET
    """Upper bound on alignment cells; larger blocks use a band."""
    semantic: SemanticFn | None = None
    """Optional text similarity in [0, 1]. Supporting evidence only."""
    cost_ratio: float = 2.0
    """Report a cost divergence when one side uses this many times more."""


@dataclass
class Row:
    n: int
    b: Op | None
    c: Op | None
    moved_to: int | None = None
    inputs: list[FieldDiff] = field(default_factory=list)
    outputs: list[FieldDiff] = field(default_factory=list)

    @property
    def op(self) -> Op:
        op = self.c or self.b
        assert op is not None
        return op

    @property
    def differs(self) -> bool:
        return self.b is None or self.c is None or bool(self.inputs or self.outputs) or not self.same_status

    @property
    def same_status(self) -> bool:
        return self.b is not None and self.c is not None and self.b.failed == self.c.failed


def compare(
    baseline: TraceBundle | str, candidate: TraceBundle | str, *, rules: Sequence[Rule | dict[str, Any] | str] = (),
    options: CompareOptions | None = None, store: Store | None = None, save: bool = False,
) -> DivergenceReport:  # fmt: skip
    """Align two executions and locate where they first meaningfully differ.

    ``rules`` are evaluated on both sides. One that only the candidate breaks is
    the strongest available evidence that a difference matters.
    """
    opts = options or CompareOptions()
    if store is None and (save or isinstance(baseline, str) or isinstance(candidate, str)):
        from ..sdk.runtime import runtime

        runtime.flush()
        store = runtime.store
    a = store.load(baseline) if store and isinstance(baseline, str) else baseline
    b = store.load(candidate) if store and isinstance(candidate, str) else candidate
    assert isinstance(a, TraceBundle) and isinstance(b, TraceBundle)

    started = time.perf_counter()
    norm = opts.normalizer
    left, right = extract(a, norm), extract(b, norm)
    alignment = align(left.ops, right.ops, opts.budget)
    rows = _rows(left, right, alignment)
    ids = IdMap(known_a=bundle_ids(a), known_b=bundle_ids(b))
    differ = Differ(norm, ids, clocks(a, b))
    trace_input = differ.diff(a.trace.input, b.trace.input)
    for r in rows:
        other = rows[r.moved_to] if r.moved_to is not None else None
        x, y = r.b or (other.b if other else None), r.c or (other.c if other else None)
        if x and y and (r.b is not None or other is None):
            r.inputs = differ.diff(x.span.input, y.span.input)
            r.outputs = differ.diff(x.span.output, y.span.output)
    output = differ.diff(a.trace.output, b.trace.output)

    verdicts = _evaluate(a, b, rules)
    result = assess(left, right, rows, trace_input, output, verdicts, opts)
    report = _report(left, right, rows, alignment, result, started)
    if save:
        assert store is not None
        report.id = store.save_document(
            "regression_reports", report, baseline_id=report.baseline_id, candidate_id=report.candidate_id,
            kind="comparison", verdict=report.verdict,
        )  # fmt: skip
    return report


def clocks(a: TraceBundle, b: TraceBundle) -> tuple[Window, Window] | None:
    def window(t: Trace) -> Window | None:
        if t.duration_ms is None:
            return None
        return t.started_at - 1, t.started_at + t.duration_ms / 1000 + 1

    x, y = window(a.trace), window(b.trace)
    return (x, y) if x and y else None


def _evaluate(
    a: TraceBundle, b: TraceBundle, rules: Sequence[Any]
) -> tuple[EvaluationResult, EvaluationResult] | None:
    if not rules:
        return None
    from ..evaluation import evaluate, load_rules

    parsed = [r if not isinstance(r, dict | str) else load_rules([r])[0] for r in rules]
    return evaluate(bundle=a, rules=parsed), evaluate(bundle=b, rules=parsed)


def _rows(left: Execution, right: Execution, alignment: Alignment) -> list[Row]:
    rows = [
        Row(n, left.ops[i] if i is not None else None, right.ops[j] if j is not None else None)
        for n, (i, j) in enumerate(alignment.pairs)
    ]
    # Layer 3: the same call missing here and extra there has moved.
    missing: dict[str, list[Row]] = {}
    for r in rows:
        if r.b is not None and r.c is None:
            missing.setdefault(r.b.key, []).append(r)
    for r in rows:
        if (
            r.b is None
            and r.c is not None
            and r.c.kind is not SpanKind.LLM
            and (found := missing.get(r.c.key))
        ):
            twin = found.pop(0)
            r.moved_to, twin.moved_to = twin.n, r.n
    return rows


def _relation(r: Row) -> str:
    if r.moved_to is not None:
        return "moved"
    if r.b is None:
        return "added"
    if r.c is None:
        return "removed"
    if r.inputs or r.outputs or not r.same_status:
        return "changed"
    if r.b.span.input == r.c.span.input and r.b.span.output == r.c.span.output:
        return "same" if len(r.b.attempts) == len(r.c.attempts) else "equivalent"
    return "equivalent"


def _side(ex: Execution) -> SideTotals:
    t = ex.bundle.totals
    tr = ex.bundle.trace
    return SideTotals(
        outcome=tr.outcome, output=tr.output, operations=len(ex.ops), tool_calls=t.tool_calls, llm_calls=t.llm_calls,
        tokens=t.total_tokens, cost_usd=t.cost_usd, duration_ms=tr.duration_ms,
    )  # fmt: skip


def _report(
    left: Execution,
    right: Execution,
    rows: list[Row],
    alignment: Alignment,
    result: Assessment,
    started: float,
) -> DivergenceReport:
    divergences = [_divergence(n, d) for n, d in enumerate(result.differences)]
    by_diff = {id(d): v for d, v in zip(result.differences, divergences, strict=True)}
    first = by_diff[id(result.first)] if result.first else None
    ids_at: dict[int, list[str]] = {}
    for d, v in zip(result.differences, divergences, strict=True):
        for n in d.rows:
            ids_at.setdefault(n, []).append(v.id)

    affected = result.affected
    out_rows = [
        AlignedRow(
            row=r.n, relation=_relation(r), baseline=r.b.view() if r.b else None,  # type: ignore[arg-type]
            candidate=r.c.view() if r.c else None, moved_to=r.moved_to, input_diffs=r.inputs, output_diffs=r.outputs,
            divergence_ids=ids_at.get(r.n, []), affected=r.n in affected,
        )
        for r in rows
    ]  # fmt: skip
    warnings = []
    for label, ex in (("Baseline", left), ("Candidate", right)):
        if ex.bundle.trace.dropped_events:
            warnings.append(
                f"{label} lost {ex.bundle.trace.dropped_events} events while recording; steps may be missing."
            )
        if ex.bundle.problems:
            warnings.append(f"{label} trace has integrity problems: {ex.bundle.problems[0]}")
        if ex.bundle.trace.status in ("running", "interrupted"):
            warnings.append(f"{label} execution did not finish ({ex.bundle.trace.status.value}).")
    if alignment.approximate:
        warnings.append("The traces exceed the alignment budget; the alignment is approximate.")
    if a_name := (left.bundle.trace.name != right.bundle.trace.name):
        assert a_name
        warnings.append(
            f"The traces have different names: {left.bundle.trace.name!r} and {right.bundle.trace.name!r}."
        )

    confidence, reasons = result.confidence, list(result.confidence_reasons)
    if warnings and confidence == "high":
        confidence = "medium"
        reasons.append("Lowered because of the warnings on this comparison.")
    report = DivergenceReport(
        baseline_id=left.bundle.trace.trace_id, candidate_id=right.bundle.trace.trace_id,
        task=right.bundle.trace.name, verdict=result.verdict, outcome_changed=result.outcome_changed,
        earliest_observable=divergences[0].id if divergences else None, first_meaningful=first.id if first else None,
        divergences=divergences, ranking=[by_diff[id(d)].id for d in result.ranked],
        origin=Origin(divergence_id=first.id, basis=result.basis, statement=result.origin_statement) if first else None,
        affected=sorted(affected), alternatives=result.alternatives, confidence=confidence, confidence_reasons=reasons,
        remediation=result.remediation, baseline=_side(left), candidate=_side(right), rows=out_rows,
        stats=AlignmentStats(
            baseline_ops=len(left.ops), candidate_ops=len(right.ops), strategy=alignment.strategy,
            cells=alignment.cells, approximate=alignment.approximate,
            elapsed_ms=(time.perf_counter() - started) * 1e3,
        ),
        warnings=warnings,
    )  # fmt: skip
    report.summary = _summary(report, first)
    return report


def _divergence(n: int, d: Difference) -> Divergence:
    return Divergence(
        id=f"d{n + 1}", category=d.category, row=d.rows[0] if d.rows else None, title=d.title,
        explanation=d.explanation, significance=d.significance, confidence=d.confidence,
        baseline_span=d.b.span.span_id if d.b else None, candidate_span=d.c.span.span_id if d.c else None,
        baseline_decision=d.decision[0] if d.decision else None,
        candidate_decision=d.decision[1] if d.decision else None,
        diffs=d.diffs[:50], evidence=d.strongest_first(), score=round(d.score, 2),
    )  # fmt: skip


def _summary(r: DivergenceReport, first: Divergence | None) -> str:
    if r.verdict == "identical":
        return "Both executions performed the same operations with the same results."
    if r.verdict == "equivalent":
        n = len(r.divergences)
        return f"The executions took different paths ({n} difference{'s' * (n != 1)}), but nothing that affects the result changed."
    if first is None:
        return (
            "The executions differ, but there is not enough evidence to say whether the difference matters."
        )
    tail = ""
    if r.affected:
        tail = f" {len(r.affected)} later operation{'s' * (len(r.affected) != 1)} may be affected."
    return f"First meaningful divergence: {first.title}.{tail}"
