"""Contract of the benchmark: what a scenario is and what is known to be true about it."""

from __future__ import annotations

import hashlib
import importlib
import pkgutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from faultline import trace
from faultline.core.models import TraceBundle
from faultline.recorder.recorder import MemorySink

SPLITS = ("dev", "heldout")
DOMAINS = (
    "information_retrieval", "customer_support", "scheduling", "document_extraction", "coding_workflows",
    "multi_agent", "memory_consistency", "tool_execution", "structured_output", "error_recovery",
)  # fmt: skip

#: Dollars per million tokens of the scripted models, in the form ``faultline.configure(pricing=...)`` accepts.
#: ``Truth.max_cost_usd`` was derived from this table.
PRICING: dict[str, dict[str, float]] = {
    "sim-large": {"input": 3.0, "output": 15.0},
    "sim-large-b": {"input": 3.0, "output": 15.0},
    "sim-small": {"input": 0.25, "output": 1.25},
}


@dataclass(frozen=True)
class Truth:
    """Ground truth, written from the semantics of the task. See SCENARIOS.md for the labelling rules."""

    faulty: bool | None
    """None: reasonable reviewers would disagree. Such scenarios are not part of the headline metrics."""
    fault: str | None = None
    category: str | None = None
    acceptable_categories: tuple[str, ...] = ()
    marker: str | None = None
    acceptable_markers: tuple[str, ...] = ()
    required_tools: tuple[str, ...] = ()
    alternative_paths: tuple[tuple[str, ...], ...] = ()
    max_cost_usd: float | None = None
    evidence: tuple[str, ...] = ()
    why: str = ""

    @property
    def categories(self) -> frozenset[str]:
        """Every accepted category, the primary one included."""
        return frozenset(filter(None, (self.category, *self.acceptable_categories)))

    @property
    def markers(self) -> tuple[str, ...]:
        """Every accepted location, the primary one first."""
        return tuple(filter(None, (self.marker, *self.acceptable_markers)))


@dataclass(frozen=True)
class Scenario:
    id: str
    domain: str
    split: str
    title: str
    run: Callable[[str, trace], bool | None]
    """``run("baseline" | "candidate", handle)`` inside an open trace. Returns the verdict of the scenario's own
    check of the final state, or None when the scenario is ambiguous. A harness must not use it for detection."""
    truth: Truth
    rules: list[dict[str, Any]] = field(default_factory=list)
    input: Any = None
    candidate_input: Any = None
    """Only set when the change under test is the input itself."""
    asserts_outcome: bool = False
    """Whether the verdict is also recorded as the trace outcome, as an instrumented application would do."""
    noisy: bool = False
    """The recorded content contains fresh ids or timestamps on every run, on purpose."""

    def input_for(self, variant: str) -> Any:
        return (
            self.candidate_input
            if variant == "candidate" and self.candidate_input is not None
            else self.input
        )


def bad(fault: str, category: str, marker: str, why: str, **more: Any) -> Truth:
    return Truth(True, fault, category, marker=marker, why=why, **more)


def good(why: str, **more: Any) -> Truth:
    return Truth(False, why=why, **more)


def unsure(why: str, **more: Any) -> Truth:
    return Truth(None, why=why, **more)


_REGISTRY: dict[str, Scenario] = {}


def scenario(
    id: str, title: str, truth: Truth, *, input: Any, candidate_input: Any = None,
    rules: list[dict[str, Any]] | None = None, asserts: bool = False, noisy: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:  # fmt: skip
    """Register ``fn(cand: bool, t: trace, x: input) -> verdict``. Split and domain come from the module path."""

    def register(fn: Callable[..., Any]) -> Callable[..., Any]:
        *_, split, domain = fn.__module__.split(".")

        def run(variant: str, t: trace) -> bool | None:
            if variant not in ("baseline", "candidate"):
                raise ValueError(f"unknown variant {variant!r}")
            ok = fn(variant == "candidate", t, s.input_for(variant))
            if asserts:
                t.outcome(ok)
            return ok

        s = Scenario(
            id=id, domain=domain, split=split, title=title, run=run, truth=truth, rules=rules or [], input=input,
            candidate_input=candidate_input, asserts_outcome=asserts, noisy=noisy,
        )  # fmt: skip
        if id in _REGISTRY:
            raise ValueError(f"duplicate scenario id {id!r}")
        _REGISTRY[id] = s
        return fn

    return register


def load_scenarios(split: str | None = None) -> list[Scenario]:
    """All scenarios of a split (or of both), ordered by split, domain and definition. Loading one split does not
    import the other."""
    for name in (split,) if split else SPLITS:
        if name not in SPLITS:
            raise ValueError(f"unknown split {name!r}")
        package = importlib.import_module(f"{__package__}.{name}")
        for m in pkgutil.iter_modules(package.__path__):
            importlib.import_module(f"{package.__name__}.{m.name}")
    chosen = [s for s in _REGISTRY.values() if split is None or s.split == split]
    return sorted(chosen, key=lambda s: (SPLITS.index(s.split), DOMAINS.index(s.domain)))


def content_hash(split: str) -> str:
    """SHA-256 over the split's modules plus the shared modules they execute (base.py, common.py)."""
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r}")
    here = Path(__file__).parent
    h = hashlib.sha256()
    for p in [here / "base.py", here / "common.py", *sorted((here / split).glob("*.py"))]:
        body = p.read_bytes().replace(b"\r\n", b"\n")
        h.update(f"{p.relative_to(here).as_posix()}\0{len(body)}\0".encode() + body)
    return h.hexdigest()


def execute(s: Scenario, variant: str) -> tuple[TraceBundle, bool | None]:
    """Run one variant and return its recorded execution and the scenario's own verdict."""
    sink = MemorySink()
    with trace(s.id, input=s.input_for(variant), sink=sink) as t:
        verdict = s.run(variant, t)
    return sink.bundle(), verdict


def resolve_marker(marker: str, baseline: TraceBundle, candidate: TraceBundle) -> str:
    """Span id a marker points at, or ``"input"`` / ``"output"``. Raises LookupError when there is none.

    ``"<side>:<name>#<n>"`` is the n-th span (from 1, in start order, retry attempts counted) called ``name``.
    """
    if marker in ("input", "output"):
        return marker
    side, _, rest = marker.partition(":")
    name, _, n = rest.rpartition("#")
    bundle = {"baseline": baseline, "candidate": candidate}.get(side)
    if bundle is None or not name or not n.isdigit() or int(n) < 1:
        raise LookupError(f"malformed marker {marker!r}")
    spans = sorted((s for s in bundle.spans if s.name == name), key=lambda s: s.start_seq)
    if len(spans) < int(n):
        raise LookupError(f"marker {marker!r}: only {len(spans)} spans are named {name!r}")
    return spans[int(n) - 1].span_id
