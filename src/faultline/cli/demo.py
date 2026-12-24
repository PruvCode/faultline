"""``faultline demo``: the product in one run, without credentials.

Every line printed here comes from executing the agent; nothing is canned."""

from __future__ import annotations

import tempfile
from pathlib import Path

from rich.rule import Rule
from rich.text import Text

from ..core.config import BUILTIN_AGENTS, FaultlineConfig, RegressionCase
from ..demo import PROMPTS, RULES, TASK, refund_agent
from ..divergence import compare
from ..regression import promote, run_case
from ..replay import replay, test_cause
from ..sdk.runner import run_agent
from ..storage.store import Store
from .experiments import DEMO_VARIANTS, demo_dataset, experiment_table, parse_variants
from .main import _demo_pricing
from .render import DIM, comparison, console, replay_run, span_tree, tests


def _step(n: int, title: str, text: str) -> None:
    console.print()
    console.print(Rule(Text(f"{n}  {title}", style="bold"), align="left", style=DIM))
    console.print(text, style=DIM)
    console.print()


def run_demo(store: Store, directory: Path | None, *, quick: bool = False) -> None:
    _demo_pricing()
    from ..sdk.runtime import runtime

    store = runtime.store  # pricing changed, so the runtime was reopened

    _step(
        1,
        "Record",
        "A refund agent handles one request with prompt v1. The model is a small script on this machine.",
    )
    good = run_agent(refund_agent, TASK, {"prompt": "v1"}, label="baseline")
    store.save_events(good.events)
    console.print(span_tree(good.bundle))

    _step(2, "Fail", "Prompt v2 is shorter. It lost one line of the instructions:")
    dropped = [line for line in PROMPTS["v1"].splitlines() if "check_refund_eligibility" in line]
    console.print(Text(f"  - {dropped[0]}", style="red"))
    bad = run_agent(refund_agent, TASK, {"prompt": "v2"}, label="candidate")
    store.save_events(bad.events)
    console.print(f"\n  the agent said  {bad.output}")
    console.print(f"  the shop says   {bad.bundle.trace.outcome.detail}", style="red")

    _step(
        3,
        "Find the divergence",
        "Align both executions, then re-run the candidate with one answer swapped to test the cause.",
    )
    report = compare(good.bundle, bad.bundle, rules=RULES)
    report = test_cause(report, good.bundle, bad.bundle, refund_agent)
    store.save_document(
        "regression_reports",
        report,
        baseline_id=report.baseline_id,
        candidate_id=report.candidate_id,
        kind="comparison",
        verdict=report.verdict,
    )
    console.print(comparison(report))

    _step(
        4, "Replay", "Re-run the orchestration code against the recorded answers. No model or tool is called."
    )
    fixture = replay(good.bundle, refund_agent, mode="fixture", store=store, save=True)
    console.print(replay_run(fixture.run))

    _step(5, "Turn it into a test", "The baseline becomes a fixture and the policy becomes a rule.")
    where = directory or Path(tempfile.mkdtemp(prefix="faultline-demo-"))
    spec, baseline = promote(
        store,
        "refund-policy",
        good.bundle.trace.trace_id,
        "demo-refund",
        where,
        candidate=bad.bundle.trace.trace_id,
        rules=RULES,
        force=True,
    )
    console.print(f"  {spec}\n  {baseline}\n")
    cfg = FaultlineConfig(agents=dict(BUILTIN_AGENTS))
    case = RegressionCase(
        name="refund-policy",
        agent="demo-refund",
        baseline=str(baseline),
        config={"prompt": "v2"},
        rules=RULES,
    )
    console.print("With prompt v2:")
    console.print(tests([run_case(case, cfg, store=store)]))

    _step(6, "Fix it", "Prompt v3 restores the check. Same test, new prompt.")
    fixed = case.model_copy(update={"config": {"prompt": "v3"}})
    console.print(tests([run_case(fixed, cfg, store=store)]))

    if not quick:
        _step(7, "Compare versions", "All five demo tasks with each prompt.")
        from ..datasets import save_to_store
        from ..experiments import run_experiment

        data = demo_dataset()
        save_to_store(data, store)
        result = run_experiment(
            "refund prompts", refund_agent, data, parse_variants(DEMO_VARIANTS), trials=1, seed=0, store=store
        )
        console.print(experiment_table(result))

    console.print()
    console.print(Rule(style=DIM))
    home = f"--home '{store.home}' " if runtime.home else ""
    console.print("Explore further:")
    console.print(f"  faultline {home}serve                        dashboard at http://127.0.0.1:4400")
    console.print(f"  faultline {home}compare baseline candidate   the comparison above")
    console.print(f"  faultline {home}diagnose candidate           known failure patterns")
