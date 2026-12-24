"""Look at the development split while working on the algorithm.

    uv run python -m benchmarks.dev [--misses]

This never loads held-out scenarios."""

from __future__ import annotations

import sys

from benchmarks.baselines import BASELINES
from benchmarks.scenarios.base import PRICING, execute, load_scenarios, resolve_marker
from benchmarks.scoring import Row, faultline_prediction, faultline_report, score, summarize

from faultline import configure


def main() -> None:
    configure(pricing=PRICING, project="benchmark")
    show = "--misses" in sys.argv
    rows: list[Row] = []
    for s in load_scenarios("dev"):
        (a, _), (b, _) = execute(s, "baseline"), execute(s, "candidate")
        r = faultline_report(a, b, s.rules)
        predicted, ranked = faultline_prediction(r)
        row = score(s, "faultline", predicted, ranked, a, b)
        rows.append(row)
        for name, fn in BASELINES.items():
            rows.append(score(s, name, *fn(a, b, s.rules), a, b))
        if show and (s.truth.faulty is not None) and (predicted != s.truth.faulty or row.top1 is False):
            first = r.get(r.first_meaningful)
            print(
                f"\n{s.id} faulty={s.truth.faulty} verdict={r.verdict} outcome_changed={r.outcome_changed} asserts={s.asserts_outcome} rules={bool(s.rules)}"
            )
            print(f"  truth {s.truth.category} {s.truth.markers}: {s.truth.why}")
            print(f"  found {first and (first.category.value, first.title, first.score)}")
            truth = {resolve_marker(m, a, b) for m in s.truth.markers}
            for d in r.divergences:
                at = "<-- truth" if truth & {d.baseline_span, d.candidate_span} else ""
                print(
                    f"    {d.significance:<10} {d.score:<4} {d.category.value:<15} {d.title[:80]} {[e.text[:60] for e in d.evidence][:3]} {at}"
                )
    print()
    for m in ("faultline", *BASELINES):
        x = summarize([r for r in rows if r.method == m])
        print(
            f"{m:<16} P {x['precision']['value'] or 0:.2f}  R {x['recall']['value'] or 0:.2f}  F1 {x['f1']:.2f}  FPR {x['false_positive_rate']['value'] or 0:.2f}  top1 {x['localization_top1']['value'] or 0:.2f}  top3 {x['localization_top3']['value'] or 0:.2f}  (n={x['scenarios']})"
        )


if __name__ == "__main__":
    main()
