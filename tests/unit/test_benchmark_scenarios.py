"""The benchmark's own promises: scenarios run, are deterministic, and their labels are true."""

from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT))

from benchmarks.scenarios import (  # noqa: E402
    DOMAINS,
    PRICING,
    SPLITS,
    content_hash,
    execute,
    load_scenarios,
    resolve_marker,
)

from faultline.core.models import OutcomeStatus  # noqa: E402
from faultline.core.reports import DivergenceCategory  # noqa: E402

ALL = load_scenarios()
CASES = [pytest.param(s, id=f"{s.split}-{s.domain}-{i}") for i, s in enumerate(ALL)]
_runs: dict = {}


def runs(s):
    """Both variants, executed once per scenario: ((baseline, verdict), (candidate, verdict))."""
    if s.id not in _runs:
        _runs[s.id] = (execute(s, "baseline"), execute(s, "candidate"))
    return _runs[s.id]


def content(bundle, mask):
    spans = [
        [
            s.name,
            s.kind,
            s.status,
            s.attempt,
            s.side_effect,
            s.input,
            s.output,
            s.error and s.error.model_dump(),
        ]
        for s in bundle.spans
    ]
    t = bundle.trace
    text = json.dumps([t.input, t.output, t.outcome.model_dump(), spans], sort_keys=True, default=str)
    if mask:
        text = re.sub(r"[0-9a-f]{8}-?(?:[0-9a-f]{4}-?){3}[0-9a-f]{12}", "<id>", text)
        text = re.sub(r"\b1\d{9}\.\d+", "<time>", text)
    return text


def cost(bundle):
    return sum(
        (
            s.usage.input_tokens * PRICING[s.model.model]["input"]
            + s.usage.output_tokens * PRICING[s.model.model]["output"]
        )
        / 1e6
        for s in bundle.llms
        if s.usage and s.model
    )


def violated(rules, bundle):
    """Reference semantics of the rule forms the scenarios use."""
    names = [s.name for s in bundle.tools]
    for rule in rules:
        ((kind, arg),) = rule.items()
        if kind == "before":
            first, then = arg
            bad = then in names and first not in names[: names.index(then)]
        elif kind == "forbid":
            bad = arg in names
        elif kind == "max_calls":
            bad = names.count(arg[0]) > arg[1]
        elif kind == "required":
            bad = not set(arg) <= set(names)
        elif kind == "max_cost_usd":
            bad = cost(bundle) > arg
        else:
            raise AssertionError(f"undocumented rule form {kind!r}")
        if bad:
            return rule
    return None


def test_counts_and_stratification():
    assert len(ALL) >= 120
    assert len({s.id for s in ALL}) == len(ALL)
    by_domain = Counter(s.domain for s in ALL)
    assert set(by_domain) == set(DOMAINS) and min(by_domain.values()) >= 10
    labels = Counter(s.truth.faulty for s in ALL)
    assert labels[False] >= 40 and labels[None] == 6
    asserted = sum(s.asserts_outcome for s in ALL) / len(ALL)
    assert 0.4 <= asserted <= 0.6
    assert sum(not s.rules for s in ALL) > len(ALL) / 2
    for split in SPLITS:
        mine = load_scenarios(split)
        assert {s.split for s in mine} == {split}
        assert 0.45 <= len(mine) / len(ALL) <= 0.55
        for domain in DOMAINS:
            found = Counter(s.truth.faulty for s in mine if s.domain == domain)
            assert found[True] >= 3 and found[False] >= 2, (split, domain)


def test_splits_do_not_share_workflows():
    """A reskinned twin would keep the sequence of operation kinds and tool names; none do across the splits."""
    shapes: dict = {}
    for s in ALL:
        (b, _), (c, _) = runs(s)
        shapes.setdefault((tuple(x.name for x in b.spans), tuple(x.name for x in c.spans)), []).append(s)
    for group in shapes.values():
        assert len({s.split for s in group}) == 1, [s.id for s in group]
    titles = Counter(s.title for s in ALL)
    assert max(titles.values()) == 1


def test_long_traces_are_covered():
    longest = [max(len(b.spans), len(c.spans)) for (b, _), (c, _) in map(runs, ALL)]
    assert sum(50 <= n <= 300 for n in longest) >= 6


@pytest.mark.parametrize("s", CASES)
def test_label_is_true(s):
    (_, ok_b), (_, ok_c) = runs(s)
    if s.truth.faulty is None:
        assert ok_b is None and ok_c is None
        assert not s.asserts_outcome
    else:
        assert ok_b is True, "the baseline must succeed"
        assert ok_c is not s.truth.faulty


@pytest.mark.parametrize("s", CASES)
def test_truth_is_well_formed(s):
    t = s.truth
    (b, _), (c, _) = runs(s)
    assert len(t.why) > 40
    if t.faulty:
        assert t.fault and t.marker
        assert t.category
        assert t.categories <= {str(x) for x in DivergenceCategory}
        assert t.evidence
    else:
        assert t.fault is None and t.category is None and t.marker is None and not t.markers
    for marker in (*t.markers, *t.evidence):
        resolve_marker(marker, b, c)
    if t.required_tools:
        names = iter(s_.name for s_ in b.tools)
        assert all(n in names for n in t.required_tools), "the baseline must contain the required sequence"
    if t.max_cost_usd is not None:
        assert cost(b) <= t.max_cost_usd < cost(c)


@pytest.mark.parametrize("s", CASES)
def test_marked_operation_really_differs(s):
    """The primary location is new, gone, changed or moved. Nothing is labelled that a reader could not see."""
    t = s.truth
    if not t.faulty:
        return
    (b, _), (c, _) = runs(s)
    if t.marker in ("input", "output"):
        assert getattr(b.trace, t.marker) != getattr(c.trace, t.marker)
        return
    here, there = (b, c) if t.marker.startswith("baseline:") else (c, b)
    span = here.by_id[resolve_marker(t.marker, b, c)]
    n = int(t.marker.rsplit("#", 1)[1])
    twins = [x for x in there.spans if x.name == span.name]
    if len(twins) >= n:
        twin = twins[n - 1]
        same = (span.input, span.output, span.status) == (twin.input, twin.output, twin.status)
        assert not same or here.spans.index(span) != there.spans.index(twin)


@pytest.mark.parametrize("s", CASES)
def test_rules_hold_wherever_the_run_is_correct(s):
    (b, _), (c, _) = runs(s)
    assert violated(s.rules, b) is None
    if not s.truth.faulty:
        assert violated(s.rules, c) is None


@pytest.mark.parametrize("s", CASES)
def test_deterministic_and_fast(s):
    for i, variant in enumerate(("baseline", "candidate")):
        first = runs(s)[i][0]
        best = 1.0
        for _ in range(2):
            start = time.perf_counter()
            again, _ = execute(s, variant)
            best = min(best, time.perf_counter() - start)
        assert content(first, s.noisy) == content(again, s.noisy)
        assert best < 0.1
        assert first.trace.input == s.input_for(variant) and first.trace.output is not None
        assert not first.problems
        assert "[REDACTED]" not in content(first, False)
        status = first.trace.outcome.status
        if s.asserts_outcome:
            assert status == (OutcomeStatus.SUCCESS if runs(s)[i][1] else OutcomeStatus.FAILURE)
        else:
            assert status == OutcomeStatus.UNKNOWN


def test_noise_is_declared():
    for s in ALL:
        again, _ = execute(s, "baseline")
        assert (content(runs(s)[0][0], False) != content(again, False)) == s.noisy, s.id


def test_unknown_markers_raise():
    (b, _), (c, _) = runs(ALL[0])
    for marker in (
        "candidate:no_such_tool#1",
        f"candidate:{c.spans[0].name}#99",
        "nonsense",
        "baseline:#1",
        "candidate:x#0",
    ):
        with pytest.raises(LookupError):
            resolve_marker(marker, b, c)
    assert resolve_marker("output", b, c) == "output"


def test_unknown_split_raises():
    with pytest.raises(ValueError):
        load_scenarios("test")
    with pytest.raises(ValueError):
        content_hash("test")


def test_published_hashes_match_the_sources():
    """An edit to a scenario must be visible: update SCENARIOS.md, and re-run every published result."""
    text = (ROOT / "benchmarks" / "SCENARIOS.md").read_text()
    for split in SPLITS:
        assert content_hash(split) in text, f"{split} changed since its hash was published"
