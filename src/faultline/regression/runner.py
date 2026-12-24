"""Regression tests: re-run an agent and require that nothing important changed."""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml

from ..core.config import FaultlineConfig, RegressionCase, load_agent
from ..core.errors import ConfigError, FaultlineError, StorageError
from ..core.models import EvaluationResult, Model, TraceBundle
from ..core.reports import DivergenceReport, ReplayRun
from ..divergence import compare
from ..evaluation import evaluate, load_rules
from ..replay import MatchPolicy, replay
from ..sdk.runner import run_agent
from ..sdk.runtime import runtime
from ..security.network import restrict_network
from ..storage.store import Store
from ..storage.transfer import export_traces, load_file


class RegressionTestReport(Model):
    name: str
    passed: bool
    status: Literal["passed", "failed", "invalid", "error"]
    """``invalid``: the test could not decide, for example because a recorded
    answer is missing. It does not pass."""
    trace_id: str | None = None
    baseline_id: str | None = None
    evaluation: EvaluationResult | None = None
    divergence: DivergenceReport | None = None
    replay: ReplayRun | None = None
    message: str = ""
    duration_ms: float = 0.0


def run_case(
    case: RegressionCase, cfg: FaultlineConfig, *, store: Store | None = None
) -> RegressionTestReport:
    started = time.perf_counter()
    try:
        report = _run(case, cfg, store)
    except FaultlineError as e:
        report = RegressionTestReport(
            name=case.name, passed=False, status="error", message=f"{e.message} {e.hint or ''}".strip()
        )
    report.duration_ms = (time.perf_counter() - started) * 1e3
    if store is not None:
        store.save_document(
            "regression_reports", report, baseline_id=report.baseline_id, candidate_id=report.trace_id,
            kind="regression_test", verdict=report.status,
        )  # fmt: skip
    return report


def _run(case: RegressionCase, cfg: FaultlineConfig, store: Store | None) -> RegressionTestReport:
    agent = load_agent(cfg, case.agent)
    rules = load_rules(case.rules, allow_python=True)  # rules come from the user's own config
    baseline = _baseline(case)
    replayed: ReplayRun | None = None
    if case.mode == "run":
        given = case.input if case.input is not None else baseline.trace.input if baseline else None
        recorded = baseline.trace.metadata.get("config") if baseline else None
        config = {**(recorded if isinstance(recorded, dict) else {}), **case.config}
        with restrict_network(case.allow_hosts):
            run = run_agent(
                agent, given, config, name=baseline.trace.name if baseline else case.name, tags=["test"]
            )
        bundle, events = run.bundle, run.events
        problem = f"The agent raised {type(run.error).__name__}: {run.error}" if run.error else None
    else:
        assert baseline is not None
        match = MatchPolicy(case.match.mode, case.match.order, tuple(case.match.volatile))
        r = replay(baseline, agent, mode=case.mode, changes=case.config or None, match=match)
        assert r.bundle is not None
        bundle, events, replayed = r.bundle, r.events, r.run
        problem = r.run.error if r.run.status == "agent_error" else None
    if store is not None:
        store.save_events(events)
    report = RegressionTestReport(
        name=case.name, passed=False, status="failed", trace_id=bundle.trace.trace_id,
        baseline_id=baseline.trace.trace_id if baseline else None, replay=replayed,
    )  # fmt: skip
    if replayed is not None and replayed.status in ("invalid", "limit_exceeded"):
        report.status, report.message = (
            "invalid",
            replayed.reasons[0] if replayed.reasons else "The replay could not finish.",
        )
        return report
    report.evaluation = evaluate(bundle=bundle, rules=rules) if rules else None
    if baseline is not None:
        report.divergence = compare(baseline, bundle, rules=rules)
    if problem:
        report.message = problem
    elif report.evaluation and not report.evaluation.passed:
        bad = report.evaluation.failures
        report.message = "; ".join(f"{b.rule}: {b.message}" for b in bad[:3])
        if all(b.status == "unknown" for b in bad):
            report.status = "invalid"
    elif report.divergence and not _acceptable(report.divergence, case.allow_divergence):
        report.message = report.divergence.summary
        if report.divergence.verdict == "inconclusive":
            report.status = "invalid"
    elif not rules and baseline is None:
        report.status, report.message = (
            "invalid",
            "The test has neither rules nor a baseline, so there is nothing to check.",
        )
    else:
        report.passed, report.status = True, "passed"
        report.message = report.divergence.summary if report.divergence else "All rules passed."
    return report


def _acceptable(d: DivergenceReport, allow: str) -> bool:
    return (
        allow == "any"
        or d.verdict in ("identical", "equivalent")
        or (allow == "uncertain" and d.verdict == "inconclusive")
    )


def _baseline(case: RegressionCase) -> TraceBundle | None:
    if case.baseline is None:
        return None
    try:
        return load_file(case.baseline)
    except FileNotFoundError:
        raise ConfigError(f"Test {case.name!r}: baseline {case.baseline} does not exist.") from None


def exit_code(reports: Iterable[RegressionTestReport]) -> int:
    """0 all passed, 1 a regression, 2 a broken test, 3 undecided."""
    statuses = {r.status for r in reports}
    return 1 if "failed" in statuses else 2 if "error" in statuses else 3 if "invalid" in statuses else 0


def promote(
    store: Store, name: str, baseline: str, agent: str, directory: Path, *, candidate: str | None = None,
    rules: Sequence[Any] = (), mode: str = "run", config: dict[str, Any] | None = None, force: bool = False,
) -> tuple[Path, Path]:  # fmt: skip
    """Turn an observed failure into files a CI job can run.

    The baseline trace is exported next to a small YAML test. When a failing
    ``candidate`` is given, its configuration becomes the one under test, so the
    test fails until the regression is fixed."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", name):
        raise ConfigError("Test names may contain letters, digits, '-' and '_'.")
    fixture, spec = directory / f"{name}.baseline.jsonl", directory / f"{name}.yaml"
    if not force and (fixture.exists() or spec.exists()):
        raise StorageError(f"{spec} already exists.", hint="Use --force to replace it.")
    under_test = config
    if under_test is None and candidate is not None:
        recorded = store.load(candidate).trace.metadata.get("config")
        if not isinstance(recorded, dict):
            raise ConfigError(
                f"{candidate} does not record the configuration it ran with, so the test could not reproduce it.",
                hint="Name it with --set name=value, or record with trace(..., config={...}).",
            )
        under_test = recorded
    directory.mkdir(parents=True, exist_ok=True)
    with fixture.open("w", encoding="utf-8") as f:
        export_traces(store, [baseline], f, sanitize=runtime.policy)
    body = {
        "name": name,
        "agent": agent,
        "mode": mode,
        "baseline": fixture.name,
        "config": under_test or {},
        "rules": list(rules),
    }
    spec.write_text("# Run with: faultline test\n" + yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    return spec, fixture
