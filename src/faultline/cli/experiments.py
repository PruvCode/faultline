"""Experiment and simulation helpers shared by the CLI and the demo."""

from __future__ import annotations

from importlib import resources
from typing import Any, cast

from rich.console import Group
from rich.table import Table
from rich.text import Text

from ..core.errors import ConfigError
from ..core.models import Finding
from ..core.reports import DivergenceReport
from ..datasets import Dataset, load_dataset
from ..diagnostics import detect
from ..divergence import compare
from ..experiments import ExperimentReport, Metric, Variant
from ..sdk.runner import AgentFn, run_agent
from ..storage.store import Store
from .render import DIM, safe

DEMO_VARIANTS = ["v1:prompt=v1", "v2:prompt=v2", "v3:prompt=v3"]


def demo_dataset() -> Dataset:
    with resources.as_file(resources.files("faultline.demo") / "dataset.jsonl") as p:
        data = load_dataset(str(p))
    data.name = "local-demo"
    data.description = "Refund requests covering each branch of the demo shop's policy"
    return data


def parse_variants(specs: list[str]) -> list[Variant]:
    from .main import pairs

    out = []
    for v in specs:
        name, _, settings = v.partition(":")
        out.append(Variant(name=name, config=pairs(settings.split(",") if settings else [], "--variant")))
    return out


_COLUMNS = (
    ("success_rate", "success"),
    ("tool_calls", "tool calls"),
    ("input_tokens", "input tokens"),
    ("cost_usd", "cost"),
    ("cost_per_success", "cost / success"),
    ("latency_p50", "p50"),
)


def experiment_table(r: ExperimentReport) -> Group:
    t = Table(box=None, pad_edge=False, header_style=DIM)
    t.add_column("variant")
    for _, title in _COLUMNS:
        t.add_column(title, justify="right")
    for v in r.variants:
        t.add_row(safe(v.name, 24), *(_metric(v.metrics.get(k)) for k, _ in _COLUMNS))
    parts: list[Any] = [
        Text(f"{r.name}: {len(r.tasks)} tasks, {r.trials} trial(s) each", style="bold"),
        t,
        Text(),
    ]
    for c in r.comparisons:
        if c.metric != "success_rate":
            continue
        style = {"worse": "red", "better": "green"}.get(c.verdict, DIM)
        line = Text(f"{safe(c.candidate, 24)} vs {safe(c.baseline, 24)}: ")
        line.append(c.verdict.replace("_", " "), style=style)
        if c.difference is not None:
            line.append(f", success {c.difference:+.0%}")
            if c.low is not None and c.high is not None:
                line.append(f" (95% interval {c.low:+.0%} to {c.high:+.0%})")
        if c.p_value is not None:
            line.append(f", p={c.p_value:.3f}")
        parts.append(line)
        if c.regressions:
            parts.append(
                Text(f"  tasks that passed and now fail: {safe(', '.join(c.regressions), 200)}", style="red")
            )
        if c.note:
            parts.append(Text(f"  {safe(c.note, 300)}", style=DIM))
    parts += [Text(f"note: {safe(n, 300)}", style=DIM) for n in r.notes]
    return Group(*parts)


def _metric(m: Metric | None) -> Text:
    if m is None or m.value is None:
        return Text("not reported", style=DIM)
    unit = m.unit or ""
    v = m.value
    if unit in ("ratio", "rate", "fraction"):
        text = f"{v:.0%}"
    elif unit in ("usd", "USD", "$"):
        text = f"${v:.5f}"
    elif unit == "ms":
        text = f"{v:.1f} ms"
    else:
        text = f"{v:,.1f}"
    return Text(text + (" est." if m.source == "estimated" else ""))


def fault_kinds() -> list[str]:
    from ..simulation import FAULT_KINDS

    return list(FAULT_KINDS)


def simulate_faults(
    agent: AgentFn, task: Any, config: dict[str, Any], specs: list[str], seed: int, store: Store
) -> tuple[str, str, DivergenceReport, list[Finding]]:
    """Run once undisturbed and once with faults; compare the two."""
    from ..simulation import FAULT_KINDS, Fault, FaultKind, inject_faults

    faults = []
    for s in specs:
        kind, _, rest = s.partition(":")
        target, _, nth = rest.partition(":")
        if kind not in FAULT_KINDS or not target:
            raise ConfigError(
                f"--fault must look like kind:tool[:call], not {s!r}. Kinds: {', '.join(FAULT_KINDS)}."
            )
        if nth and not nth.isdigit():
            raise ConfigError(f"--fault {s!r}: the call number must be a positive integer.")
        faults.append(Fault(kind=cast(FaultKind, kind), target=target, on_calls=(int(nth or 1),)))
    clean = run_agent(agent, task, config, tags=["simulation"])
    with inject_faults(*faults, seed=seed):
        faulty = run_agent(agent, task, config, tags=["simulation", "fault"], metadata={"faults": specs})
    store.save_events(clean.events)
    store.save_events(faulty.events)
    report = compare(clean.bundle, faulty.bundle, store=store, save=True)
    return clean.bundle.trace.trace_id, faulty.bundle.trace.trace_id, report, detect(faulty.bundle)
