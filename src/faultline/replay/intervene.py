"""Testing a suspected cause by changing only the suspected step.

The candidate is re-executed twice: once unchanged, as a control, and once with
the baseline's answer substituted at the divergence. If the control repeats the
candidate's result and the substitution brings back the baseline's, the step is
sufficient to explain the change. That is evidence about this step in this
execution, not a general law.
"""

from __future__ import annotations

from typing import Any

from ..core.models import OutcomeStatus, Span, Status, TraceBundle
from ..core.reports import Divergence, DivergenceReport, Intervention, Origin
from ..divergence import compare
from ..sdk.runner import AgentFn
from .engine import Override, Permissions, ReplayResult, replay


def test_cause(
    report: DivergenceReport, baseline: TraceBundle, candidate: TraceBundle, agent: AgentFn, *,
    permissions: Permissions | None = None,
) -> DivergenceReport:  # fmt: skip
    """Run the experiment for the first meaningful divergence and update the report."""
    d = report.get(report.first_meaningful)
    if d is None:
        return report
    outcome = _run(d, baseline, candidate, agent, permissions)
    report.interventions.append(outcome)
    if outcome.supports_cause:
        report.origin = Origin(
            divergence_id=d.id, basis="intervention",
            statement="Restoring the baseline's answer at this step restored the baseline's result, and nothing else was changed.",
        )  # fmt: skip
        report.confidence = d.confidence = "high"
        report.confidence_reasons.insert(0, "Confirmed by a controlled re-execution.")
    elif outcome.supports_cause is False:
        report.confidence = "low"
        report.confidence_reasons.insert(
            0, "Restoring this step alone did not restore the result, so something else contributed."
        )
    return report


test_cause.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def _run(
    d: Divergence, base: TraceBundle, cand: TraceBundle, agent: AgentFn, permissions: Permissions | None
) -> Intervention:
    before = _outcome(cand)
    pair = _substitution(d, base, cand)
    if pair is None:
        return Intervention(
            divergence_id=d.id, description="No single recorded answer can be substituted for this divergence.",
            outcome_before=before, outcome_after="not run",
        )  # fmt: skip
    old, new = pair
    nth = sum(
        1 for s in cand.spans if s.kind is new.kind and s.name == new.name and s.start_seq <= new.start_seq
    )
    text = f"Re-ran the candidate with the baseline's answer from {old.name} (call {nth})."
    # The control answers the call with what the candidate already received.
    runs: list[ReplayResult] = []
    for answer in (new, old):
        o = Override(new.name, answer.output, call=nth, kind=new.kind)
        runs.append(replay(cand, agent, mode="counterfactual", overrides=[o], permissions=permissions))
    control, treated = runs
    for name, r in (("control", control), ("re-execution", treated)):
        if r.run.status not in ("completed", "agent_error"):
            return Intervention(divergence_id=d.id, description=text, outcome_before=before, outcome_after="not reached",
                                detail=f"The {name} could not finish: {r.run.reasons[0] if r.run.reasons else r.run.error}")  # fmt: skip
    assert control.bundle and treated.bundle
    after = _outcome(treated.bundle)
    if not _same_result(control.bundle, cand):
        return Intervention(divergence_id=d.id, description=text, outcome_before=before, outcome_after=after,
                            detail="The unchanged control did not repeat the candidate's result, so the experiment proves nothing.")  # fmt: skip
    return Intervention(
        divergence_id=d.id, description=text, outcome_before=before, outcome_after=after,
        supports_cause=_same_result(treated.bundle, base),
        detail="The unchanged control repeated the candidate's result.",
    )  # fmt: skip


def _substitution(d: Divergence, base: TraceBundle, cand: TraceBundle) -> tuple[Span, Span] | None:
    pairs = [(d.baseline_decision, d.candidate_decision), (d.baseline_span, d.candidate_span)]
    for x, y in pairs:
        a, b = base.by_id.get(x or ""), cand.by_id.get(y or "")
        if a and b and a.kind is b.kind and a.name == b.name and a.is_boundary and not b.side_effect:
            if a.status is Status.OK and a.output_fidelity == "exact" and not a.streamed:
                return a, b
    return None


def _same_result(x: TraceBundle, y: TraceBundle) -> bool:
    if OutcomeStatus.UNKNOWN not in (x.trace.outcome.status, y.trace.outcome.status):
        if x.trace.outcome.status is not y.trace.outcome.status:
            return False
    r = compare(y, x)
    return not r.outcome_changed


def _outcome(b: TraceBundle) -> str:
    o: Any = b.trace.outcome
    text = o.status.value if o.status is not OutcomeStatus.UNKNOWN else b.trace.status.value
    return f"{text} ({o.detail})" if o.detail else text
