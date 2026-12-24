"""Rules, judges, statistics, experiments, datasets, configuration and simulation."""

from __future__ import annotations

import json
import sqlite3
from statistics import fmean

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline import record_state, tool
from faultline.core.config import load_config
from faultline.core.errors import ConfigError, NotFoundError, PermissionDeniedError
from faultline.datasets import Dataset, DatasetItem, load_dataset, load_jsonl, save_jsonl, save_to_store
from faultline.evaluation import evaluate, load_rules
from faultline.evaluation.judge import Judge
from faultline.experiments import Variant, run_experiment, stats
from faultline.simulation import (
    Change,
    Correction,
    Fault,
    Sandbox,
    SimulatedInterrupt,
    SimulatedUser,
    inject_faults,
    simulate,
)
from tests.helpers import bundle, quietly


@tool
def look(key):
    return {"value": key}


@tool(side_effect=True)
def pay(order, amount):
    return "ok"


def good(t):
    look(key="A-1")
    pay(order="A-1", amount=5)
    record_state("ledger", {"A-1": {"paid": 5}})
    t.outcome(True)
    return {"text": "Paid 5.00 euros", "total": 5.0, "items": [1, 2]}


RULES = [
    # rule that holds for `good`, the same rule made false
    ({"output_equals": {"expected": 5, "path": "total"}}, {"output_equals": {"expected": 6, "path": "total"}}),
    ({"output_schema": {"schema": {"type": "object", "required": ["total"]}}}, {"output_schema": {"schema": {"type": "array"}}}),
    ({"output_number": {"path": "total", "expected": 5.001, "abs_tol": 0.01}}, {"output_number": {"path": "total", "expected": 5.1}}),
    ({"output_matches": {"regex": r"Paid \d", "path": "text"}}, {"output_matches": {"regex": "^Refund", "path": "text"}}),
    ({"require_tool": "look"}, {"require_tool": {"name": "look", "min_calls": 2}}),
    ({"forbid_tool": "delete_*"}, {"forbid_tool": "pa*"}),
    ({"tool_order": ["look", "pay"]}, {"tool_order": ["pay", "look"]}),
    ({"before": {"first": "look", "then": "pay"}}, {"before": {"first": "verify", "then": "pay"}}),
    ({"max_tool_calls": 2}, {"max_tool_calls": 1}),
    ({"state_equals": {"name": "ledger", "path": "A-1.paid", "expected": 5}}, {"state_equals": {"name": "ledger", "path": "A-1.paid", "expected": 9}}),
    ({"max_latency_ms": 60_000}, {"max_latency_ms": 0}),
]  # fmt: skip


@pytest.mark.parametrize(("holds", "broken"), RULES, ids=[next(iter(r[0])) for r in RULES])
def test_rules(holds, broken):
    b = bundle(good)
    assert evaluate(bundle=b, rules=[holds]).passed
    result = evaluate(bundle=b, rules=[broken]).results[0]
    assert result.status == "fail" and result.message


def test_missing_data_is_unknown_not_zero():
    from faultline import llm

    ask = llm(name="chat", model="m")(lambda p: "text")
    b = bundle(lambda t: ask(p="x"))
    for rule in ({"max_tokens": 10}, {"max_cost_usd": 1.0}):
        r = evaluate(bundle=b, rules=[rule])
        assert r.results[0].status == "unknown" and not r.passed


def test_duplicate_side_effects():
    b = bundle(lambda t: [pay(order="A", amount=1) for _ in range(2)])
    assert not evaluate(bundle=b, rules=["no_duplicate_side_effects"]).passed
    b = bundle(lambda t: [pay(order=o, amount=1) for o in "AB"])
    assert evaluate(bundle=b, rules=["no_duplicate_side_effects"]).passed


def test_sqlite_rule_reads_only(tmp_path):
    db = tmp_path / "a.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE t (x)"), c.execute("INSERT INTO t VALUES (7)")
    b = bundle(good)

    def q(sql, want):
        return evaluate(
            bundle=b, rules=[{"sqlite_query": {"db_path": str(db), "query": sql, "expected": want}}]
        )  # noqa: E731

    assert q("SELECT x FROM t", 7).passed or q("SELECT x FROM t", [[7]]).passed
    for sql in ("DELETE FROM t", "SELECT 1; DELETE FROM t", "PRAGMA writable_schema=1"):
        try:
            assert not q(sql, None).passed
        except ConfigError:
            pass
    assert not q("WITH x AS (SELECT 1) SELECT * FROM missing", 1).passed
    assert sqlite3.connect(db).execute("SELECT count(*) FROM t").fetchone() == (1,)


def test_file_rules_stay_inside_their_root(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root/a.txt").write_text("hello")
    (tmp_path / "secret").write_text("x")
    b = bundle(good)

    def check(p):
        return evaluate(bundle=b, rules=[{"file_exists": {"path": p, "root": str(tmp_path / "root")}}]).passed  # noqa: E731

    assert check("a.txt") and not check("../secret")


@pytest.mark.parametrize(
    ("rules", "hint"),
    [
        ([{"max_token": 5}], "max_tokens"), ([{"max_tokens": -1}], "max_tokens"), ([{"before": {"first": "a"}}], "then"),
        ([{"a": 1, "b": 2}], "one level"), ({"max_tokens": 1}, "list"), ([{"python": "os:system"}], "allow"), ([{"output_matches": "("}], ""),
    ],
)  # fmt: skip
def test_bad_rules_are_explained(rules, hint):
    with pytest.raises(ConfigError) as e:
        load_rules(rules)
    assert hint in f"{e.value.message} {e.value.hint}"


# -- judge ----------------------------------------------------------------------------------------


def judge(reply):
    return Judge(
        lambda prompt: reply if isinstance(reply, str) else json.dumps(reply), "Was the refund correct?"
    )


def test_judge_verdicts_need_real_quotes():
    b = bundle(good)
    span = b.spans[0].span_id
    ok = {"score": 1, "label": "pass", "reasoning": "r", "evidence": [{"span_id": span, "quote": "A-1"}]}
    v = judge(ok).evaluate(b)
    assert v.label == "pass" and not v.uncertain and v.warning, "an unvalidated judge carries a warning"
    assert judge({**ok, "evidence": [{"span_id": span, "quote": "invented quote"}]}).evaluate(b).uncertain
    assert judge({**ok, "label": "excellent"}).evaluate(b).uncertain
    assert judge({**ok, "score": 7}).evaluate(b).uncertain
    assert judge("I think it was fine!").evaluate(b).uncertain


def test_position_bias_is_not_a_preference():
    a, b = bundle(good), bundle(good)
    v = judge({"winner": 1, "reasoning": "first looks better"}).compare(a, b)
    assert v.winner in (None, "tie") and v.order_consistent is False and v.uncertain


# -- statistics ---------------------------------------------------------------------------------------


def test_against_published_values():
    low, high = stats.wilson_interval(81, 263)  # Newcombe 1998, table I
    assert (round(low, 4), round(high, 4)) == (0.2553, 0.3662)
    assert stats.mcnemar_exact(0, 5) == 0.0625 and stats.mcnemar_exact(0, 6) == 0.03125
    assert stats.sign_flip_test([1, 1, 1, 1, 1, 1]) == pytest.approx(2 / 64)
    assert stats.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert stats.MIN_PAIRS == 6


@given(st.lists(st.floats(-100, 100), min_size=2, max_size=12))
def test_statistic_bounds(d):
    assert 0 < stats.sign_flip_test(d) <= 1
    assert stats.sign_flip_test(d) == pytest.approx(stats.sign_flip_test([-x for x in d]))
    assert -1 <= stats.rank_biserial(d) <= 1
    low, high = stats.paired_bootstrap_ci(d, resamples=200)
    assert min(d) - 1e-9 <= low <= high <= max(d) + 1e-9


def test_bootstrap_is_reproducible():
    x = [0.1, 0.4, 0.2, 0.9]
    assert stats.bootstrap_ci(x, fmean, seed=3) == stats.bootstrap_ci(x, fmean, seed=3)


# -- experiments -----------------------------------------------------------------------------------------


def data(n=8):
    return Dataset(name="d", items=[DatasetItem(id=f"t{i}", input=i, expected=i * 2) for i in range(n)])


def test_experiment_finds_a_clear_regression(store):
    agent = lambda x, cfg: x * 2 + (1 if cfg.get("bad") and x else 0)  # noqa: E731
    r = run_experiment("e", agent, data(), [Variant("a"), Variant("b", {"bad": True})], trials=2, store=store)
    a, b = r.variants
    assert a.metrics["success_rate" if "success_rate" in a.metrics else "success"].value == 1.0
    c = next(c for c in r.comparisons if "success" in c.metric)
    assert c.verdict == "worse" and c.n_pairs == 8 and len(c.regressions) == 7 and c.p_value < 0.05
    assert len(store.list_traces(limit=100).items) == 32


def test_few_tasks_are_inconclusive_and_trials_do_not_count_as_tasks():
    agent = lambda x, cfg: x * 2 + bool(cfg.get("bad"))  # noqa: E731
    r = run_experiment("e", agent, data(3), [Variant("a"), Variant("b", {"bad": True})], trials=50)
    c = next(c for c in r.comparisons if "success" in c.metric)
    assert c.verdict == "inconclusive" and c.n_pairs == 3 and "6" in c.note


def test_a_crashing_agent_is_a_failure_not_the_end():
    def agent(x, cfg):
        if x == 1:
            raise RuntimeError("bug")
        return x * 2

    r = run_experiment("e", agent, data(3), [Variant("a")])
    assert [run.success for run in sorted(r.runs, key=lambda q: q.task)] == [True, False, True]
    assert sum(r.variants[0].failures.values()) == 1


def test_runs_cannot_change_each_others_input():
    items = Dataset(name="d", items=[DatasetItem(id="x", input={"l": [1]}, expected=1)])

    def agent(x, cfg):
        x["l"].append(2)
        return len(x["l"]) - 1

    r = run_experiment("e", agent, items, [Variant("a")], trials=5, concurrency=3)
    assert all(run.success for run in r.runs)


# -- datasets and configuration ------------------------------------------------------------------------------


def test_datasets_round_trip(store, tmp_path):
    d = Dataset(name="d", items=[DatasetItem(id="a", input=1), DatasetItem(id="b", input=2, expected=None)])
    p = save_jsonl(d, tmp_path / "d.jsonl")
    back = load_jsonl(p)
    assert [i.has_expected for i in back.items] == [False, True]
    save_to_store(d, store)
    assert [i.model_dump() for i in load_dataset("d", store).items] == [i.model_dump() for i in d.items]
    (tmp_path / "bad.jsonl").write_text('{"id": "a"}\n{"id": "a"}\n')
    with pytest.raises(ConfigError, match="bad.jsonl:2"):
        load_jsonl(tmp_path / "bad.jsonl")
    with pytest.raises(NotFoundError):
        load_dataset("missing", store)


@pytest.mark.parametrize(
    "text",
    ["project: [", "projct: x", "!!python/object/apply:os.system ['true']", "pricing: {m: {input: free}}"],
)
def test_bad_configuration_is_a_clear_error(tmp_path, text):
    (tmp_path / "faultline.yaml").write_text(text)
    with pytest.raises(ConfigError):
        load_config(tmp_path / "faultline.yaml")


# -- faults, users, sandbox ------------------------------------------------------------------------------------


@tool
def fetch(q):
    return {"items": [1, 2, 3, 4], "ok": True, "n": 4}


def under(*faults, n=1, seed=0):
    out = []
    with inject_faults(*faults, seed=seed) as injector:
        bundle(lambda t: [out.append(quietly(fetch, q="x")) for _ in range(n)])
    return out, injector.injected


def test_faults_change_results_as_described():
    assert under(Fault("empty_result"))[0] == [{}]
    assert under(Fault("partial_result"))[0] == [{"items": [1, 2, 3, 4]}]
    with pytest.raises(ValueError):
        json.loads(under(Fault("malformed_json"))[0][0])
    assert under(Fault("conflicting_result"))[0][0]["ok"] is False
    assert under(Fault("duplicate_result"))[0][0]["items"] == [1, 1, 2, 2, 3, 3, 4, 4]
    assert under(Fault("custom", value=9))[0] == [9]
    out, injected = under(Fault("timeout", on_calls=(2,)), n=3)
    assert [x is None for x in out] == [False, True, False] and [i.call_number for i in injected] == [2]


def test_faults_are_reproducible_and_scoped():
    pattern = lambda seed: [x is None for x in under(Fault("timeout", probability=0.5), n=30, seed=seed)[0]]  # noqa: E731
    assert pattern(1) == pattern(1) != pattern(2)
    assert under(Fault("timeout", target="other"))[1] == []
    assert under()[0][0]["n"] == 4


def test_a_simulated_kill_is_not_caught_by_the_agent():
    with pytest.raises(SimulatedInterrupt), inject_faults(Fault("interrupt")):
        bundle(lambda t: quietly(fetch, q=1))


def test_simulated_user():
    booked = {}

    def agent(message, history):
        text = " ".join([*(h["text"] for h in history), message])
        if "city is" not in text:
            return "Which city?"
        booked["city"] = "Oslo" if "Oslo" in text else "Rome"
        return f"Booked {booked['city']}"

    user = SimulatedUser("Book a trip", success=lambda c: booked.get("city") == c.facts["city"], facts={"city": "Rome"},
                         changes=(Change(2, "Actually, Oslo.", {"city": "Oslo"}),))  # fmt: skip
    r = simulate(agent, user)
    assert r.success and r.revealed == ["city"] and booked == {"city": "Oslo"}
    booked.clear()
    assert not simulate(lambda m, h: "Hello!", user).success


def test_correction_and_agent_error():
    user = SimulatedUser(
        "x", success=lambda c: "blue" in c.last_reply, corrections=(Correction("red", "No, blue."),)
    )
    assert simulate(lambda m, h: "blue" if "blue" in m else "red", user).success
    assert simulate(lambda m, h: 1 / 0, user).reason == "agent_error"


def test_sandbox_restores_and_confines():
    with Sandbox(files={"a.txt": "1"}, schema="CREATE TABLE t (x)", rows={"t": [{"x": 1}]}, seed=4) as box:
        root, before, draw = box.root, box.snapshot(), box.rng.random()
        box.write("a.txt", "2"), box.write("d/b.txt", "3"), box.query("DELETE FROM t"), box.clock.advance(60)
        box.restore(before)
        assert (
            box.read("a.txt") == "1"
            and box.query("SELECT x FROM t") == [{"x": 1}]
            and box.rng.random() == draw
        )
        assert not (root / "d").exists() and box.clock.now() == before.now
        for p in ("../x", "/etc/passwd"):
            with pytest.raises(PermissionDeniedError):
                box.path(p)
    assert not root.exists()
