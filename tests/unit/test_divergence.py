"""The divergence engine on small cases, large traces, and random programs."""

from __future__ import annotations

import time

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from faultline import handoff, llm, record_state, tool
from faultline.core.canonical import Normalizer
from faultline.core.reports import DivergenceCategory as Cat
from faultline.divergence import compare
from faultline.divergence.align import align
from faultline.divergence.operations import extract
from faultline.divergence.structural import Differ, IdMap, compare_text
from tests.helpers import boom, bundle, quietly


def step(name, result=None, *, effect=False, **args):
    tool(name=name, side_effect=effect)(lambda **kw: result)(**args)


def run(*steps, output=None, **kw):
    def body(t):
        for s in steps:
            s()
        return output

    return bundle(body, **kw)


def s(name, result=None, **kw):
    return lambda: step(name, result, **kw)


def first(r):
    return r.get(r.first_meaningful)


def test_identical_runs():
    a, b = (run(s("a", 1, x=1), s("b", 2), output="done") for _ in range(2))
    r = compare(a, b)
    assert r.verdict == "identical" and r.divergences == [] and r.first_meaningful is None


def test_first_cause_is_named_not_the_first_difference():
    def make(rate, note):
        return run(
            s("log", note),
            s("get_rate", {"rate": rate}, cur="EUR"),
            s("pay", "ok", effect=True, amount=100 * rate),
        )

    r = compare(make(1.25, "started quietly"), make(3.75, "began"))
    assert first(r).title.startswith("get_rate"), [d.title for d in r.divergences]
    assert r.origin.basis == "dependency" and "not been tested" in r.origin.statement


def test_a_change_does_not_travel_through_equal_steps():
    def make(noise, total):
        return run(s("banner", {"text": noise, "session": "S-100"}), s("open", "ok", session="S-100"),
                   s("sum", {"total": total}, items=[1, 2]), s("save", "ok", effect=True, total=total))  # fmt: skip

    r = compare(make("welcome back dear friend", 30.5), make("greetings new visitor today", 99.5))
    assert first(r).title.startswith("sum")


def test_absence_travels_too():
    def make(tz):
        return run(s("profile", {"name": "Ann", "tz": tz}), s("to_utc", "13:00" if tz else "09:00", tz=tz or "UTC"),
                   s("book", "ok", effect=True, at="13:00" if tz else "09:00"))  # fmt: skip

    assert first(compare(make("America/New_York"), make(None))).title.startswith("profile")


def test_hidden_state_between_calls():
    def make(third):
        rows = [10, 20, third, 40]
        out, total = [], 0
        for i, v in enumerate(rows):
            total += v
            out += [
                s("read_page", {"amount": v * 1000 + 7}, page=i),
                s("add", {"running": total}, amount=v * 1000 + 7),
            ]
        return run(*out, output=f"Total {total}")

    r = compare(make(30), make(80))
    assert first(r).title.startswith("read_page") and r.rows[first(r).row].baseline.input == {"page": 2}


def test_reordered_independent_steps_are_equivalent():
    a = run(s("weather", "sun", city="Rome"), s("hotel", "ok", city="Rome"), output="Sunny")
    b = run(s("hotel", "ok", city="Rome"), s("weather", "sun", city="Rome"), output="Sunny")
    assert compare(a, b).verdict == "equivalent"


def test_check_moved_after_the_effect_matters():
    a = run(s("verify_stock", True), s("ship", "ok", effect=True), output="x")
    b = run(s("ship", "ok", effect=True), s("verify_stock", True), output="x")
    r = compare(a, b)
    assert r.verdict == "diverged" and "verify_stock" in first(r).title


def test_skipped_check_matters_even_if_the_result_is_the_same():
    a = run(s("check_limit", {"ok": True}), s("pay", "ok", effect=True, amount=5), output="Paid")
    b = run(s("pay", "ok", effect=True, amount=5), output="Paid")
    assert "check_limit" in first(compare(a, b)).title


def test_recovered_retry_is_harmless():
    def flaky(fail):
        n = iter(fail)
        f = tool(name="fetch")(lambda u: boom(TimeoutError("t")) if next(n) else {"v": 1})
        return lambda: [quietly(f, u="x") for _ in fail]

    r = compare(run(flaky([False]), output="ok"), run(flaky([True, False]), output="ok"))
    assert r.verdict == "equivalent" and r.divergences[0].category is Cat.RETRY


def test_rounding_and_run_clock_are_noise_but_real_times_are_not():
    def make(total, at):
        return run(s("sum", total), s("save", {"opened": time.time(), "at": at}, effect=True))

    assert compare(make(0.1 + 0.2, 1), make(0.3, 1)).verdict in ("identical", "equivalent")
    assert compare(make(0.3, 1_700_000_000), make(0.3, 1_700_003_600)).verdict == "diverged"


def test_generated_ids_must_correspond():
    ids = ["3f2a9c1e5b7d4a60", "9b1c7e2f4d6a8035", "c4d5e6f7a8b90123", "77aa88bb99cc00dd"]
    norm = Normalizer()
    same = Differ(norm, IdMap())
    assert not same.diff({"a": ids[0], "b": ids[0]}, {"a": ids[1], "b": ids[1]})
    assert Differ(norm, IdMap()).diff({"a": ids[0], "b": ids[0]}, {"a": ids[1], "b": ids[2]}), (
        "another record"
    )


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Your order ships on Monday.", "The order will ship Monday.", True),
        ("The refund was approved.", "The refund was not approved.", False),
        ("Pay 100 euros by Friday.", "Pay 1000 euros by Friday.", False),
        ("Three seats are left.", "3 seats left.", True),
    ],
)
def test_wording(a, b, same):
    assert compare_text(a, b).likely_equivalent is same


def test_different_task_is_the_first_divergence():
    r = compare(run(s("f", 1), input={"q": 1}, output=1), run(s("f", 2), input={"q": 2}, output=2))
    assert first(r).category is Cat.INPUT


def test_handoff_that_loses_a_fact():
    def make(payload, dish):
        def body(t):
            handoff("planner", "cook", payload)
            step("order", "ok", effect=True, dish=dish)

        return bundle(body)

    r = compare(make({"avoid": "almond"}, "risotto"), make({}, "almond trout"))
    assert r.verdict == "diverged"


def test_growth_is_blamed_on_the_call_that_grew():
    def make(sizes):
        def body(t):
            for i, n in enumerate(sizes):
                llm(name="chat", model="m")(
                    lambda i: {"text": "x", "usage": {"input_tokens": n, "output_tokens": 1}}
                )(i=i)

        return bundle(body)

    r = compare(make([100] * 6), make([100, 100, 2000, 2000, 2000, 2000]), rules=[{"max_tokens": 1000}])
    assert first(r).category is Cat.COST and r.rows[2].candidate.span_id == first(r).candidate_span


def test_incomplete_traces_lower_confidence():
    a, b = run(s("check_x", 1), s("pay", 1, effect=True)), run(s("pay", 2, effect=True))
    b.trace.dropped_events = 3
    r = compare(a, b)
    assert any("lost 3 events" in w for w in r.warnings) and r.confidence != "high"


def test_empty_traces():
    assert compare(run(), run()).verdict == "identical"
    assert compare(run(), run(s("a", 1))).divergences


@pytest.mark.performance
@pytest.mark.parametrize("change", [0, 5000, 9999])
def test_ten_thousand_operations(change):
    def make(bad):
        return run(*(s("step", {"v": i * (7 if i == bad else 1)}, i=i) for i in range(10_000)))

    a, b = make(None), make(change or 1)
    t0 = time.perf_counter()
    r = compare(a, b)
    took = time.perf_counter() - t0
    assert r.rows[r.get(r.earliest_observable).row].baseline.input == {"i": change or 1}
    assert took < 10, f"{took:.1f} s"


@pytest.mark.performance
def test_unrelated_large_traces_stay_within_budget():
    a = run(*(s(f"a{i % 7}", i, i=i) for i in range(5000)))
    b = run(*(s(f"a{i % 5}", -i, i=-i) for i in range(5000)))
    t0 = time.perf_counter()
    r = compare(a, b)
    assert (
        time.perf_counter() - t0 < 30 and r.stats.approximate and any("approximate" in w for w in r.warnings)
    )


# -- properties --------------------------------------------------------------------------------------

programs = st.lists(st.tuples(st.sampled_from("abcd"), st.integers(0, 3), st.booleans()), max_size=14)
relaxed = settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)


def execute(p, output="o"):
    return run(*(s(n, v, effect=e, v=v) for n, v, e in p), output=output)


@relaxed
@given(programs)
def test_a_program_never_diverges_from_itself(p):
    assert compare(execute(p), execute(p)).verdict == "identical"


@relaxed
@given(programs, programs)
def test_alignment_uses_every_operation_once_and_in_order(p, q):
    left, right = (extract(execute(x), Normalizer()).ops for x in (p, q))
    pairs = align(left, right).pairs
    assert [i for i, _ in pairs if i is not None] == list(range(len(left)))
    assert [j for _, j in pairs if j is not None] == list(range(len(right)))
    assert all(left[i].name == right[j].name for i, j in pairs if i is not None and j is not None)


@relaxed
@given(programs, programs)
def test_reports_are_consistent_and_deterministic(p, q):
    a, b = execute(p), execute(q)
    x, y = compare(a, b), compare(a, b)
    drop = {"stats", "id", "created_at"}
    assert x.model_dump(exclude=drop) == y.model_dump(exclude=drop)
    ids = {d.id for d in x.divergences}
    assert set(x.ranking) == ids and (x.first_meaningful is None or x.first_meaningful in ids)
    assert (x.verdict == "diverged") == (x.first_meaningful is not None)
    assert x.verdict == "identical" or x.divergences or p == q


@relaxed
@given(programs, st.integers(0, 13), st.integers(100, 200))
def test_one_changed_effect_is_found(p, at, value):
    if at >= len(p):
        return
    q = list(p)
    q[at] = (q[at][0], value, True)
    p = list(p)
    p[at] = (p[at][0], p[at][1], True)
    r = compare(execute(p), execute(q))
    assert r.verdict == "diverged"
    assert any(
        value == row.candidate.input["v"]
        for row in r.rows
        if row.candidate and first(r).row == row.row or row.divergence_ids and row.candidate
    )


_ = record_state
