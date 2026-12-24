"""Run the benchmark and write results.json, results.csv and REPORT.md.

    uv run python -m benchmarks.run --split dev
    uv run python -m benchmarks.run --split all --write

Held-out scenarios must not be used to change the algorithm. See SCENARIOS.md."""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from benchmarks.baselines import BASELINES
from benchmarks.perf import machine, measure
from benchmarks.report import render
from benchmarks.scenarios.base import (
    DOMAINS,
    PRICING,
    SPLITS,
    Scenario,
    content_hash,
    execute,
    load_scenarios,
)
from benchmarks.scoring import Row, as_dict, faultline_prediction, faultline_report, score, summarize
from faultline import __version__, compare, configure, replay, trace
from faultline.experiments.stats import holm, mcnemar_exact
from faultline.sdk.runner import run_agent

HERE = Path(__file__).parent
METHODS = ("faultline", *BASELINES)


def evaluate_split(split: str) -> tuple[list[Row], list[dict[str, Any]]]:
    rows: list[Row] = []
    details = []
    for s in load_scenarios(split):
        (a, _), (b, _) = execute(s, "baseline"), execute(s, "candidate")
        r = faultline_report(a, b, s.rules)
        mine = score(s, "faultline", *faultline_prediction(r), a, b)
        rows.append(mine)
        rows += [score(s, name, *fn(a, b, s.rules), a, b) for name, fn in BASELINES.items()]
        first = r.get(r.first_meaningful)
        details.append({
            "scenario": s.id, "split": split, "domain": s.domain, "title": s.title, "faulty": s.truth.faulty,
            "verdict": r.verdict, "confidence": r.confidence, "found": first.title if first else None,
            "category": first.category.value if first else None, "accepted_categories": sorted(s.truth.categories),
            "category_ok": first is not None and first.category.value in s.truth.categories if s.truth.faulty else None,
            "top1": mine.top1, "rules": bool(s.rules), "asserts_outcome": s.asserts_outcome, "why": s.truth.why,
        })  # fmt: skip
    return rows, details


def replay_compatibility(split: str) -> dict[str, Any]:
    """Re-run every scenario's own code, both variants, on nothing but its recorded answers."""
    n = completed = same = 0
    failures = []
    for s in load_scenarios(split):
        for variant in ("baseline", "candidate"):

            def agent(_: Any, __: Any, s: Scenario = s, variant: str = variant) -> Any:
                with trace(s.id) as t:  # joins the trace that the runner opened
                    s.run(variant, t)
                    return t.output

            first = run_agent(agent, s.input_for(variant), name=s.id)
            r = replay(first.bundle, agent, mode="fixture")
            n += 1
            completed += r.run.status == "completed"
            same += r.bundle is not None and compare(first.bundle, r.bundle).verdict in (
                "identical",
                "equivalent",
            )
            if r.run.status != "completed":
                failures.append(
                    {"scenario": s.id, "variant": variant, "why": (r.run.reasons or [r.run.error])[0]}
                )
    return {"runs": n, "completed": completed, "same_result": same, "failures": failures}


def _table(rows: Iterable[Row], keep: Callable[[str], bool] = lambda _: True) -> dict[str, Any]:
    rows = [r for r in rows if keep(r.scenario)]
    return {m: summarize([r for r in rows if r.method == m]) for m in METHODS}


def _paired(rows: list[Row]) -> list[dict[str, Any]]:
    """Exact McNemar tests of FAULTLINE against each baseline, scenario by scenario."""
    correct: dict[str, dict[str, dict[str, bool]]] = {"detection": {}, "top1": {}}
    for r in rows:
        if r.faulty is not None:
            correct["detection"].setdefault(r.method, {})[r.scenario] = r.predicted == r.faulty
        if r.faulty:
            correct["top1"].setdefault(r.method, {})[r.scenario] = bool(r.top1)
    out = []
    for metric, by in correct.items():
        for m in BASELINES:
            pairs = [(by["faultline"][s], by[m][s]) for s in by["faultline"]]
            better, worse = sum(x and not y for x, y in pairs), sum(y and not x for x, y in pairs)
            out.append({"metric": metric, "baseline": m, "faultline_only": better, "baseline_only": worse,
                        "n": len(pairs), "p": mcnemar_exact(better, worse)})  # fmt: skip
    for x, p in zip(out, holm([x["p"] for x in out]), strict=True):
        x["p_adjusted"] = p
    return out


def analyse(split: str) -> tuple[dict[str, Any], list[Row]]:
    rows, details = evaluate_split(split)
    meta: dict[str, Scenario] = {s.id: s for s in load_scenarios(split)}
    faulty = [d for d in details if d["faulty"]]
    return {
        "sha256": content_hash(split),
        "scenarios": len(details),
        "overall": _table(rows),
        "no_hints": _table(rows, lambda i: not meta[i].rules and not meta[i].asserts_outcome),
        "by_domain": {d: _table(rows, lambda i, d=d: meta[i].domain == d)["faultline"] for d in DOMAINS},  # type: ignore[misc]
        "category_accuracy": {"k": sum(d["category_ok"] for d in faulty), "n": len(faulty)},
        "paired": _paired(rows),
        "replay": replay_compatibility(split),
        "details": details,
    }, rows


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=HERE, check=False
    ).stdout.strip()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--split", choices=[*SPLITS, "all"], default="dev")
    p.add_argument("--write", action="store_true", help="Write results.json, results.csv and REPORT.md.")
    args = p.parse_args()
    configure(pricing=PRICING, project="benchmark")
    splits = SPLITS if args.split == "all" else (args.split,)
    results: dict[str, Any] = {"splits": {}}
    rows: list[Row] = []
    for split in splits:
        results["splits"][split], r = analyse(split)
        rows += r
        print(f"\n{split}")
        for m, x in results["splits"][split]["overall"].items():
            v = lambda k, x=x: x[k]["value"] or 0  # noqa: E731
            print(f"  {m:<16} precision {v('precision'):.2f}  recall {v('recall'):.2f}  F1 {x['f1']:.2f}  "
                  f"false alarms {v('false_positive_rate'):.2f}  top-1 {v('localization_top1'):.2f}  top-3 {v('localization_top3'):.2f}")  # fmt: skip
        print(
            f"  replayed from fixtures: {results['splits'][split]['replay']['completed']} of {results['splits'][split]['replay']['runs']}"
        )
    if not args.write:
        return
    results |= {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"), "version": __version__, "commit": _git("rev-parse", "HEAD"),
        "engine_modified_since_commit": bool(_git("status", "--porcelain", "--", "../src/faultline/divergence", "scenarios")),
        "machine": machine(), "performance": measure(),
    }  # fmt: skip
    (HERE / "results.json").write_text(json.dumps(results, indent=1) + "\n")
    with (HERE / "results.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(as_dict(rows[0])))
        w.writeheader()
        w.writerows(as_dict(r) for r in rows)
    (HERE / "REPORT.md").write_text(render(results))
    print("\nWrote benchmarks/results.json, results.csv and REPORT.md")


if __name__ == "__main__":
    main()
