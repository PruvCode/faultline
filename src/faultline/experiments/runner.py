"""Runs agent variants over a dataset and compares them task by task."""

from __future__ import annotations

import contextvars
import copy
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from statistics import fmean, variance
from typing import Any, Literal

from ..core.errors import ConfigError
from ..core.models import (
    ErrorCategory,
    EvaluationResult,
    EventType,
    Model,
    OutcomeStatus,
    Status,
    TraceBundle,
    new_span_id,
)  # fmt: skip
from ..core.values import snapshot
from ..datasets import Dataset, DatasetItem
from ..diagnostics import redundant_calls
from ..evaluation.engine import Rule, evaluate, load_rules, suggest
from ..evaluation.spans import equal, missing_model_data
from ..recorder.recorder import MemorySink
from ..sdk.api import categorize, trace
from ..sdk.context import adopt_var
from ..sdk.runtime import runtime
from ..simulation.faults import SimulatedInterrupt
from ..simulation.invoke import invoke
from ..storage.store import Store
from . import stats

Agent = Callable[[Any, dict[str, Any]], Any]
Evaluator = Callable[[TraceBundle, DatasetItem], bool | EvaluationResult | None]
Source = Literal["measured", "provider", "estimated", "mixed", "missing"]
ALPHA = 0.05


@dataclass
class Variant:
    """A named configuration, optionally with its own agent function."""

    name: str
    config: dict[str, Any] = field(default_factory=dict)
    agent: Agent | None = None


# -- report contract, see docs/api.md ------------------------------------------------


class Metric(Model):
    value: float | None = None
    low: float | None = None
    high: float | None = None
    n: int = 0
    """Tasks behind the value. Trials of one task are not counted separately."""
    source: Source = "missing"
    unit: str | None = None


class VariantSummary(Model):
    name: str
    config: dict[str, Any]
    metrics: dict[str, Metric]
    failures: dict[str, int] = {}


class Comparison(Model):
    baseline: str
    candidate: str
    metric: str
    difference: float | None = None
    """Mean over tasks of candidate minus baseline."""
    low: float | None = None
    high: float | None = None
    effect_size: float | None = None
    effect_name: str
    p_value: float | None = None
    """Holm-adjusted over the comparisons of this experiment that could be tested."""
    test: str
    n_pairs: int
    verdict: Literal["better", "worse", "no_evidence", "inconclusive"]
    note: str = ""
    regressions: list[str] = []
    fixes: list[str] = []


class ExperimentRun(Model):
    variant: str
    task: str
    trial: int
    trace_id: str
    success: bool | None = None
    error: str | None = None
    duration_ms: float | None = None
    tool_calls: int = 0
    tokens: int | None = None
    cost_usd: float | None = None


class ExperimentReport(Model):
    id: str
    name: str
    status: Literal["running", "completed", "interrupted"]
    seed: int
    trials: int
    tasks: list[str]
    variants: list[VariantSummary] = []
    comparisons: list[Comparison] = []
    runs: list[ExperimentRun] = []
    notes: list[str] = []


@dataclass(frozen=True)
class RunInfo:
    """Which experiment run the current code belongs to."""

    experiment_id: str
    variant: str
    task: str
    trial: int
    seed: int
    """Differs per task and trial but not per variant, so that a simulated agent
    can vary between trials while variants face the same random conditions."""


_run_var: ContextVar[RunInfo | None] = ContextVar("faultline_experiment_run", default=None)


def current_run() -> RunInfo | None:
    return _run_var.get()


# -- one run ----------------------------------------------------------------------------


@dataclass
class _Observed:
    run: ExperimentRun
    values: dict[str, float | None]
    cost_source: str
    had_error: bool
    failure: str | None
    problems: list[str]
    sink: MemorySink
    evaluation: EvaluationResult | None


def _execute(agent: Agent, variant: Variant, item: DatasetItem, info: RunInfo, checks: _Checks) -> _Observed:
    sink = MemorySink(runtime.policy, strict=False)
    error: BaseException | None = None
    metadata = {"variant": variant.name, "task": item.id, "trial": info.trial}
    _run_var.set(info)
    try:
        with trace(
            item.id, input=item.input, experiment_id=info.experiment_id, metadata=metadata, sink=sink
        ) as t:
            adopted = adopt_var.set(True)
            try:
                result = invoke(agent, copy.deepcopy(item.input), copy.deepcopy(variant.config))
            finally:
                adopt_var.reset(adopted)
            if result is not None or t.output is None:
                t.output = result
            assert t._active is not None
            t._active.metadata["agent_returned"] = True
    except (Exception, SimulatedInterrupt) as exc:
        error = exc
    bundle = sink.bundle()
    success, failure, evaluation, problems = checks.decide(bundle, item, error)
    _record_outcome(sink, bundle, success, failure)
    totals = bundle.totals
    unreported = {f: bool(missing_model_data(bundle, f)) for f in ("usage", "cost")}
    tokens = None if unreported["usage"] else totals.total_tokens
    cost = None if unreported["cost"] else totals.cost_usd
    run = ExperimentRun(
        variant=variant.name, task=item.id, trial=info.trial, trace_id=bundle.trace.trace_id, success=success,
        error=f"{type(error).__name__}: {error}" if error else None, duration_ms=bundle.trace.duration_ms,
        tool_calls=totals.tool_calls, tokens=tokens, cost_usd=cost,
    )  # fmt: skip
    return _Observed(
        run=run,
        values={
            "success": None if success is None else float(success), "tool_calls": totals.tool_calls,
            "redundant_tool_calls": len(redundant_calls(bundle)), "latency": bundle.trace.duration_ms, "cost_usd": cost,
            **{f: None if unreported["usage"] else getattr(totals, f)
               for f in ("input_tokens", "output_tokens", "cached_tokens")},
        },
        cost_source=totals.cost_source,
        had_error=any(s.status is Status.ERROR and s.is_boundary for s in bundle.spans),
        failure=failure,
        problems=[*problems, *(f"instrumentation: {e}" for e in sink.errors)],
        sink=sink,
        evaluation=evaluation,
    )  # fmt: skip


@dataclass
class _Checks:
    """Decides whether a run succeeded. Rules are parsed before anything runs."""

    rules: dict[str, list[Rule]]
    evaluator: Evaluator | None

    def decide(
        self, bundle: TraceBundle, item: DatasetItem, error: BaseException | None
    ) -> tuple[bool | None, str | None, EvaluationResult | None, list[str]]:
        rules = self.rules[item.id]
        evaluation = evaluate(bundle=bundle, rules=rules) if rules else None
        if error is not None:
            return False, f"error:{_failed_with(bundle, error)}", evaluation, []
        answers: list[bool | None] = []
        reasons: list[str] = []
        problems: list[str] = []
        if evaluation is not None:
            broken = [r for r in evaluation.results if r.status == "fail"]
            answers.append(True if evaluation.passed else False if broken else None)
            reasons += [f"rule:{r.rule}" for r in broken]
            problems += [f"rule {r.rule}: {r.message}" for r in evaluation.results if r.status == "error"]
        if item.has_expected:
            same = equal(bundle.trace.output, snapshot(item.expected)[0])
            answers.append(same)
            reasons += ["wrong_output"] if same is False else []
        if self.evaluator is not None:
            try:
                answer = self.evaluator(bundle, item)
                if answer is not None and not isinstance(answer, bool | EvaluationResult):
                    raise TypeError(
                        f"it returned {type(answer).__name__}, not bool, EvaluationResult or None"
                    )
            except Exception as exc:  # the evaluator's fault, not the agent's
                answer = None
                problems.append(f"evaluator failed on {item.id}: {type(exc).__name__}: {exc}")
            if isinstance(answer, EvaluationResult):
                answer = answer.passed or (False if any(r.status == "fail" for r in answer.results) else None)
            answers.append(answer)
            reasons += ["evaluator"] if answer is False else []
        outcome = bundle.trace.outcome
        if not answers and outcome.source == "asserted" and outcome.status is not OutcomeStatus.UNKNOWN:
            answers.append(outcome.status is OutcomeStatus.SUCCESS)
            reasons.append("reported_by_agent")
        if False in answers:
            return False, reasons[0], evaluation, problems
        return (None if None in answers or not answers else True), None, evaluation, problems


def _failed_with(bundle: TraceBundle, error: BaseException) -> ErrorCategory:
    """The category the failing step recorded, else that of the exception."""
    for s in reversed(bundle.spans):
        if s.error and s.error.type == type(error).__name__:
            return s.error.category
    return categorize(error)


def _record_outcome(sink: MemorySink, bundle: TraceBundle, success: bool | None, failure: str | None) -> None:
    """Write the verdict into the trace's end event before the trace is stored."""
    if success is None or bundle.trace.outcome.source == "exception":
        return
    status = OutcomeStatus.SUCCESS if success else OutcomeStatus.FAILURE
    for e in sink.events:
        if e.type is EventType.TRACE_END:
            e.data["outcome"] = {"status": status.value, "detail": failure, "source": "rules"}


# -- the experiment -------------------------------------------------------------------------


def run_experiment(
    name: str,
    agent: Agent | None,
    dataset: Dataset,
    variants: Sequence[Variant],
    *,
    trials: int = 1,
    seed: int = 0,
    evaluator: Evaluator | None = None,
    store: Store | None = None,
    baseline: str | None = None,
    concurrency: int = 1,
    allow_python: bool = False,
) -> ExperimentReport:
    """Run every variant on every task ``trials`` times and compare with ``baseline``
    (default: the first variant).

    A run succeeds when the task's rules pass, its ``expected`` output matches and
    ``evaluator(bundle, item)`` returns True, as far as each is given. When none
    is given, the outcome asserted by the agent counts, else success is unknown.
    ``allow_python`` lets dataset rules run code; see ``load_rules``.
    """
    names = [v.name for v in variants]
    if not variants or len(set(names)) != len(names):
        raise ConfigError("An experiment needs at least one variant, with distinct names")
    if not dataset.items:
        raise ConfigError(f"Dataset {dataset.name!r} has no items")
    if trials < 1 or concurrency < 1:
        raise ConfigError("trials and concurrency must be at least 1")
    if baseline is not None and baseline not in names:
        raise ConfigError(f"Unknown baseline variant {baseline!r}", hint=suggest(baseline, names))
    agents = {v.name: v.agent or agent for v in variants}
    if missing := [n for n, a in agents.items() if a is None]:
        raise ConfigError(f"No agent for variant {', '.join(missing)}")
    checks = _Checks({i.id: load_rules(i.rules, allow_python=allow_python) for i in dataset.items}, evaluator)

    report = ExperimentReport(
        id=new_span_id(),
        name=name,
        status="running",
        seed=seed,
        trials=trials,
        tasks=[i.id for i in dataset.items],
    )
    _save(store, report)
    jobs = [
        (v, item, RunInfo(report.id, v.name, item.id, trial, _run_seed(seed, item.id, trial)))
        for trial in range(trials)
        for item in dataset.items
        for v in variants
    ]
    # Shuffled, so that drift over time does not favour one variant.
    random.Random(seed).shuffle(jobs)  # noqa: S311
    observed: list[_Observed] = []
    try:
        with ThreadPoolExecutor(concurrency) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, _execute, agents[v.name], v, item, info, checks)  # type: ignore[arg-type]
                for v, item, info in jobs
            ]
            try:
                for f in futures:
                    o = f.result()
                    if store is not None:
                        store.save_events(o.sink.events)
                        if o.evaluation is not None:
                            store.save_evaluation(o.evaluation)
                    o.sink.events = []
                    observed.append(o)
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
    except BaseException:
        report.status = "interrupted"
        report.runs = [o.run for o in observed]
        _save(store, report)
        raise
    order = {(v, t): (i, j) for i, v in enumerate(names) for j, t in enumerate(report.tasks)}
    observed.sort(key=lambda o: (*order[o.run.variant, o.run.task], o.run.trial))
    _summarise(report, variants, observed, baseline or names[0])
    report.status = "completed"
    _save(store, report)
    return report


def _run_seed(seed: int, task: str, trial: int) -> int:
    return random.Random(f"{seed}:{task}:{trial}").getrandbits(31)  # noqa: S311


def _save(store: Store | None, report: ExperimentReport) -> None:
    if store is not None:
        store.save_document("experiments", report, id=report.id, name=report.name, status=report.status)


# -- analysis -----------------------------------------------------------------------------------

_TASK_MEANS: dict[str, tuple[str, Source]] = {
    "tool_calls": ("calls", "measured"), "redundant_tool_calls": ("calls", "measured"),
    "input_tokens": ("tokens", "provider"), "output_tokens": ("tokens", "provider"),
    "cached_tokens": ("tokens", "provider"),
}  # fmt: skip
#: Metrics tested against the baseline. Lower is better, except for success.
_COMPARED = ("success_rate", "tool_calls", "redundant_tool_calls", "input_tokens", "output_tokens", "cost_usd",
             "latency_p50")  # fmt: skip
_FIELD = {"success_rate": "success", "latency_p50": "latency"}
Trials = dict[str, list[_Observed]]


def _values(trials: Trials, name: str) -> dict[str, list[float]]:
    """Known values per task. Tasks without any are left out."""
    known = {t: [v for o in obs if (v := o.values[name]) is not None] for t, obs in trials.items()}
    return {t: v for t, v in known.items() if v}


def _summarise(
    report: ExperimentReport, variants: Sequence[Variant], observed: list[_Observed], baseline: str
) -> None:
    by_variant: dict[str, Trials] = {v.name: defaultdict(list) for v in variants}
    for o in observed:
        by_variant[o.run.variant][o.run.task].append(o)
    report.runs = [o.run for o in observed]
    report.variants = [
        VariantSummary(
            name=v.name, config=snapshot(v.config)[0], metrics=_metrics(by_variant[v.name], report.seed),
            failures=dict(Counter(o.failure for o in observed if o.run.variant == v.name and o.failure).most_common()),
        )
        for v in variants
    ]  # fmt: skip
    pairs = [(v.name, m) for v in variants if v.name != baseline for m in _COMPARED]
    compared = [_compare(by_variant[baseline], by_variant[c], baseline, c, m, report.seed) for c, m in pairs]
    report.comparisons = _decide(compared)
    report.notes = _notes(report, observed)


def _metrics(trials: Trials, seed: int) -> dict[str, Metric]:
    success = _values(trials, "success")
    rates = {t: fmean(v) for t, v in success.items()}
    out = {
        "success_rate": _rate(list(rates.values())),
        "first_attempt_success": _rate(
            [v for obs in trials.values() if (v := obs[0].values["success"]) is not None]
        ),
        "pass_at_k": _rate([max(v) for v in success.values()]),
    }
    for name, (unit, source) in _TASK_MEANS.items():
        out[name] = _mean_metric(_values(trials, name), unit, source, seed)
    everything = [o for obs in trials.values() for o in obs]
    sources = {o.cost_source for o in everything if o.values["cost_usd"] is not None}
    cost_source: Any = sources.pop() if len(sources) == 1 else "mixed"
    costs = _values(trials, "cost_usd")
    out["cost_usd"] = _mean_metric(costs, "usd", cost_source, seed)
    wins = sum(o.run.success is True for o in everything)
    complete = all(o.values["cost_usd"] is not None and o.run.success is not None for o in everything)
    out["cost_per_success"] = (
        Metric(value=sum(map(sum, costs.values())) / wins, n=len(costs), source=cost_source, unit="usd")
        if complete and wins
        else Metric(unit="usd")
    )
    latencies = list(_values(trials, "latency").values())
    for q in (50, 95, 99):
        out[f"latency_p{q}"] = _latency(latencies, q, seed)
    troubled = {t: [o for o in obs if o.had_error] for t, obs in trials.items()}
    out["recovery_rate"] = _rate([fmean(v) for v in _values(troubled, "success").values()])
    spread = [variance(v) for v in success.values() if len(v) > 1]
    out["outcome_variance"] = (
        Metric(value=fmean(spread), n=len(spread), source="measured") if spread else Metric()
    )
    return out


def _rate(per_task: Sequence[float]) -> Metric:
    if not per_task:
        return Metric(unit="ratio")
    low, high = stats.wilson_interval(min(sum(per_task), len(per_task)), len(per_task))
    return Metric(value=fmean(per_task), low=low, high=high, n=len(per_task), source="measured", unit="ratio")


def _mean_metric(values: dict[str, list[float]], unit: str, source: Source, seed: int) -> Metric:
    means = [fmean(v) for v in values.values()]
    if not means:
        return Metric(unit=unit)
    low, high = stats.paired_bootstrap_ci(means, seed=seed) or (None, None)
    return Metric(value=fmean(means), low=low, high=high, n=len(means), source=source, unit=unit)


def _latency(tasks: list[list[float]], q: float, seed: int) -> Metric:
    if not tasks:
        return Metric(unit="ms")

    def pooled(sample: Sequence[list[float]]) -> float:
        return stats.percentile([x for t in sample for x in t], q)

    low, high = stats.bootstrap_ci(tasks, pooled, seed=seed) or (None, None)
    return Metric(value=pooled(tasks), low=low, high=high, n=len(tasks), source="measured", unit="ms")


@dataclass
class _Tested:
    comparison: Comparison
    raw_p: float
    informative: int
    """Tasks on which the variants differ: all that these tests can learn from."""


def _compare(a: Trials, b: Trials, baseline: str, candidate: str, metric: str, seed: int) -> _Tested:
    name = _FIELD.get(metric, metric)
    left, right = _values(a, name), _values(b, name)

    def centre(v: list[float]) -> float:
        return stats.percentile(v, 50) if metric == "latency_p50" else fmean(v)

    differences = {t: centre(right[t]) - centre(left[t]) for t in left if t in right}
    d = list(differences.values())
    informative = sum(x != 0 for x in d)
    binary = metric == "success_rate" and all(len(v) == 1 for side in (left, right) for v in side.values())
    if binary:
        fixes, regressions = d.count(1.0), d.count(-1.0)
        p, test = stats.mcnemar_exact(fixes, regressions), "mcnemar_exact"
        effect, effect_name = (fmean(d) if d else None), "risk_difference"
    else:
        p, test = stats.sign_flip_test(d, seed=seed), "paired_sign_flip"
        effect, effect_name = (stats.rank_biserial(d) if d else None), "rank_biserial"
    low, high = stats.paired_bootstrap_ci(d, seed=seed) or (None, None)
    changed = differences.items() if metric == "success_rate" else ()
    unpaired = len(a.keys() | b.keys()) - len(d)
    return _Tested(
        Comparison(
            baseline=baseline, candidate=candidate, metric=metric, difference=fmean(d) if d else None, low=low,
            high=high, effect_size=effect, effect_name=effect_name, test=test, n_pairs=len(d), verdict="inconclusive",
            note=f"{unpaired} tasks left out because a value is missing. " if unpaired else "",
            regressions=[t for t, x in changed if x < 0], fixes=[t for t, x in changed if x > 0],
        ),
        p,
        informative,
    )  # fmt: skip


def _decide(tested: list[_Tested]) -> list[Comparison]:
    """Adjust for multiple tests and turn p-values into verdicts.

    A comparison whose test could not reach significance whatever the direction of
    its differences is left out of the correction (Tarone 1990): it cannot
    produce a false positive, so it should not weaken the others.
    """
    family = [t for t in tested if stats.smallest_p(t.informative) <= ALPHA]
    adjusted = stats.holm([t.raw_p for t in family])
    p_values = {id(t): p for t, p in zip(family, adjusted, strict=True)}
    for t in tested:
        c = t.comparison
        p = p_values.get(id(t))
        if c.n_pairs == 0:
            c.note += "No task has a value for both variants."
        elif t.informative == 0 and c.n_pairs >= stats.MIN_PAIRS:
            c.verdict, c.p_value = "no_evidence", 1.0
            c.note += "The variants were identical on every task."
        elif p is None:
            c.p_value = t.raw_p
            c.note += (
                f"Only {t.informative} of {c.n_pairs} tasks differ. At least {stats.MIN_PAIRS} must differ before this "
                "test can detect anything, so this is not evidence of no change."
            )
        else:
            c.p_value = p
            c.note += f"Unadjusted p = {t.raw_p:.3g}, Holm-adjusted over {len(family)} tests."
            if p <= ALPHA:
                improved = (c.difference or 0) > 0 if c.metric == "success_rate" else (c.difference or 0) < 0
                c.verdict = "better" if improved else "worse"
            elif stats.smallest_p(t.informative) * len(family) > ALPHA:
                c.note += " With this many tests, more tasks are needed to detect a change."
            else:
                c.verdict = "no_evidence"
        c.note = c.note.strip()
    return [t.comparison for t in tested]


def _notes(report: ExperimentReport, observed: list[_Observed]) -> list[str]:
    notes = [
        "Values are averaged per task first; intervals (95%) and tests treat tasks, not trials, as independent.",
        f"pass_at_k uses k = {report.trials}. first_attempt_success looks at the first trial only.",
    ]
    undecided = sum(o.run.success is None for o in observed)
    if undecided:
        notes.append(
            f"Success could not be decided for {undecided} of {len(observed)} runs; they are left out of rates."
        )
    if len(report.tasks) < 20:
        notes.append(
            f"With {len(report.tasks)} tasks, bootstrap intervals are too narrow and p95/p99 are close to the maximum."
        )
    crashed = sum(o.run.error is not None for o in observed)
    if crashed:
        notes.append(
            f"{crashed} runs ended with an error. They count as failures, and their cost and latency are partial."
        )
    problems = Counter(p for o in observed for p in o.problems)
    notes += [f"{n} x {p}" for p, n in problems.most_common(10)]
    return notes
