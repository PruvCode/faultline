"""Metrics, and FAULTLINE's own predictions in the same form as the baselines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from benchmarks.baselines import Prediction
from benchmarks.scenarios.base import Scenario, resolve_marker
from faultline.core.models import TraceBundle
from faultline.core.reports import DivergenceReport
from faultline.divergence import compare
from faultline.evaluation import load_rules
from faultline.experiments.stats import wilson_interval


def faultline_report(a: TraceBundle, b: TraceBundle, rules: Sequence[Any]) -> DivergenceReport:
    return compare(a, b, rules=load_rules(list(rules)))


def locations(r: DivergenceReport, i: str) -> list[str]:
    """Every name for the place a divergence points at: a replaced step can be
    named by what is missing or by what ran instead."""
    d = r.get(i)
    if d is None:
        return []
    if d.category == "input":
        return ["input"]
    spans = [s for s in (d.candidate_span, d.baseline_span) if s]
    return spans or ["output"]


def faultline_prediction(r: DivergenceReport) -> tuple[bool, list[list[str]]]:
    return r.verdict == "diverged", [locations(r, i) for i in r.ranking]


@dataclass
class Row:
    """One method on one scenario."""

    method: str
    scenario: str
    domain: str
    split: str
    faulty: bool | None
    predicted: bool
    top1: bool | None
    top3: bool | None


def score(
    s: Scenario,
    method: str,
    predicted: bool,
    ranked: Sequence[str | list[str]],
    a: TraceBundle,
    b: TraceBundle,
) -> Row:
    top1 = top3 = None
    if s.truth.faulty:
        truth = {resolve_marker(m, a, b) for m in s.truth.markers}
        hits = [bool(truth & set([x] if isinstance(x, str) else x)) for x in ranked[:3]]
        # A location only counts if the fault was reported in the first place.
        top1, top3 = predicted and any(hits[:1]), predicted and any(hits)
    return Row(method, s.id, s.domain, s.split, s.truth.faulty, predicted, top1, top3)


def summarize(rows: Sequence[Row]) -> dict[str, Any]:
    rows = [r for r in rows if r.faulty is not None]
    tp = sum(r.predicted and bool(r.faulty) for r in rows)
    fp = sum(r.predicted and not r.faulty for r in rows)
    fn = sum(not r.predicted and bool(r.faulty) for r in rows)
    tn = len(rows) - tp - fp - fn
    positives = tp + fn

    def rate(k: int, n: int) -> dict[str, Any]:
        if n == 0:
            return {"value": None, "low": None, "high": None, "k": k, "n": n}
        low, high = wilson_interval(k, n)
        return {"value": k / n, "low": low, "high": high, "k": k, "n": n}

    return {
        "scenarios": len(rows), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": rate(tp, tp + fp), "recall": rate(tp, positives), "false_positive_rate": rate(fp, fp + tn),
        "f1": 2 * tp / (2 * tp + fp + fn) if tp else 0.0,
        "localization_top1": rate(sum(bool(r.top1) for r in rows), positives),
        "localization_top3": rate(sum(bool(r.top3) for r in rows), positives),
    }  # fmt: skip


def as_dict(r: Row) -> dict[str, Any]:
    return asdict(r)


__all__ = [
    "Prediction",
    "Row",
    "as_dict",
    "faultline_prediction",
    "faultline_report",
    "locations",
    "score",
    "summarize",
]
