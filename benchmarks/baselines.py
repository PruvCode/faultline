"""Simple methods to compare against. Each returns (is_faulty, ranked locations).

A location is a span id, or "input"/"output". They get the same two executions
as FAULTLINE and are written to be fair: ids, timestamps and other volatile
fields are normalized for all of them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from difflib import SequenceMatcher
from typing import Any

from faultline.core.canonical import Normalizer, dumps
from faultline.core.models import CONTAINER_KINDS, OutcomeStatus, Span, Status, TraceBundle
from faultline.evaluation import Rule, evaluate, load_rules

Prediction = tuple[bool, list[str]]
_norm = Normalizer()


def _steps(b: TraceBundle) -> list[Span]:
    return [s for s in b.spans if s.kind not in CONTAINER_KINDS or not b.children.get(s.span_id)]


def _print(s: Span) -> str:
    return dumps([s.kind, s.name, s.status, _norm(s.input), _norm(s.output)])


def _outcomes_differ(a: TraceBundle, b: TraceBundle) -> bool:
    x, y = a.trace.outcome.status, b.trace.outcome.status
    return OutcomeStatus.UNKNOWN not in (x, y) and x is not y


def product_rules(rules: Sequence[Any]) -> list[Rule]:
    """The scenarios' rules in the product's spelling. Every method gets the same rules."""
    out: list[Any] = []
    for r in rules:
        ((name, value),) = r.items()
        if name == "max_calls":
            tool, n = value
            out.append({"max_tool_calls": {"n": n, "tool": tool}})
        elif name == "required":
            out += [{"require_tool": tool} for tool in value]
        elif name == "forbid":
            out.append({"forbid_tool": value})
        else:
            out.append(r)
    return load_rules(out)



def exact_equality(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> Prediction:
    """Any difference at all is a fault. Locates nothing."""
    same = [_print(s) for s in _steps(a)] == [_print(s) for s in _steps(b)] and dumps(
        _norm(a.trace.output)
    ) == dumps(_norm(b.trace.output))
    return not same, []


def positional(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> Prediction:
    """Compare the nth step with the nth step."""
    x, y = _steps(a), _steps(b)
    hits = [(t or s).span_id for s, t in zip(x, y, strict=False) if _print(s) != _print(t)]
    longer = x[len(y) :] or y[len(x) :]
    hits += [s.span_id for s in longer]
    if not hits and dumps(_norm(a.trace.output)) != dumps(_norm(b.trace.output)):
        hits = ["output"]
    return bool(hits), hits


def final_output(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> Prediction:
    """Look only at the final answer and, where asserted, the outcome."""
    bad = dumps(_norm(a.trace.output)) != dumps(_norm(b.trace.output)) or _outcomes_differ(a, b)
    return bad, ["output"] if bad else []


def basic_alignment(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> Prediction:
    """Longest matching blocks over step names and arguments; first gap wins."""
    x, y = _steps(a), _steps(b)
    m = SequenceMatcher(None, [_print(s) for s in x], [_print(s) for s in y], autojunk=False)
    hits = []
    for op, i1, i2, j1, j2 in m.get_opcodes():
        if op == "delete":
            hits += [s.span_id for s in x[i1:i2]]
        elif op != "equal":
            hits += [s.span_id for s in y[j1:j2]]
    if not hits and dumps(_norm(a.trace.output)) != dumps(_norm(b.trace.output)):
        hits = ["output"]
    return bool(hits), hits


def rules_only(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> Prediction:
    """The configured rules plus: the run crashed, or the outcome was asserted as failed."""
    failed = (
        [r for r in evaluate(bundle=b, rules=product_rules(rules)).results if r.status == "fail"]
        if rules
        else []
    )
    bad = bool(failed) or b.trace.status is Status.ERROR or b.trace.outcome.status is OutcomeStatus.FAILURE
    return bad, [s for r in failed for s in r.span_ids]


BASELINES: dict[str, Callable[[TraceBundle, TraceBundle, Sequence[Any]], Prediction]] = {
    "exact_equality": exact_equality, "positional": positional, "final_output": final_output,
    "basic_alignment": basic_alignment, "rules_only": rules_only,
}  # fmt: skip
