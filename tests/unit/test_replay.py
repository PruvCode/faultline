"""Replay answers from the recording, refuses what it must, and never repeats effects."""

from __future__ import annotations

import random
import socket

import pytest

from faultline import llm, record_state, tool, trace
from faultline.core.errors import ConfigError, PermissionDeniedError, RecordedCallError, UnmatchedCallError
from faultline.demo import refund_agent
from faultline.divergence import compare
from faultline.replay import MatchPolicy, Override, Permissions, replay
from faultline.replay import test_cause as cause_test
from faultline.sdk.runner import run_agent

TASK = {"customer_id": "C-7", "order_id": "ORD-1042", "message": "My headphones stopped working."}
calls: list = []


@pytest.fixture(autouse=True)
def fresh():
    calls.clear()


@tool
def read(key):
    calls.append(("read", key))
    return {"value": key * 2}


@tool(side_effect=True)
def pay(amount):
    calls.append(("pay", amount))
    return {"paid": amount}


@llm(model="m")
def ask(prompt):
    calls.append(("ask", prompt))
    return f"answer to {prompt}"


def agent(x, config):
    v = read(x + config.get("suffix", ""))["value"]
    text = ask(f"{config.get('style', 'plain')}: {v}")
    pay(len(v))
    return text


def recorded(x="ab", config=None, fn=agent):
    b = run_agent(fn, x, config).bundle
    calls.clear()
    return b


def test_fixture_replay_runs_nothing_for_real():
    b = recorded()
    r = replay(b, agent)
    assert calls == [] and r.run.status == "completed" and r.run.comparability == "comparable"
    assert r.run.output == b.trace.output and compare(b, r.bundle).verdict == "identical"
    assert r.run.guarantee == "reproducible_orchestration"


def test_playback_needs_no_code():
    b = recorded()
    r = replay(b, mode="playback")
    assert r.run.guarantee == "recorded" and r.run.output == b.trace.output and calls == []


def test_fixture_replay_accepts_no_changes():
    with pytest.raises(ConfigError):
        replay(recorded(), agent, changes={"style": "x"})
    with pytest.raises(ConfigError):
        replay(recorded(), agent, mode="counterfactual")


def test_unrecorded_request_is_invalid_not_invented():
    r = replay(recorded(), agent, mode="counterfactual", changes={"suffix": "!"})
    assert r.run.status == "invalid" and r.run.comparability == "incomparable" and calls == []
    assert isinstance(r.bundle.trace.output, type(None))


def test_an_agent_that_swallows_errors_cannot_hide_a_missing_answer():
    def careless(x, config):
        try:
            read(x + config.get("suffix", ""))
        except Exception:
            pass
        return "all good"

    r = replay(recorded(fn=careless), careless, mode="counterfactual", changes={"suffix": "!"})
    assert r.run.status == "invalid" and r.run.comparability == "incomparable"


def test_side_effects_need_their_own_permission():
    b = recorded()
    r = replay(b, agent, mode="live", permissions=Permissions(tools=("*",), models=True))
    assert r.run.status == "invalid" and ("pay", 4) not in calls
    calls.clear()
    r = replay(
        b, agent, mode="live", permissions=Permissions(tools=("read",), models=True, side_effects=("pay",))
    )
    assert r.run.status == "completed" and ("pay", 4) in calls and r.run.guarantee == "stochastic"


def test_live_needs_permissions_and_stops_at_limits():
    b = recorded()
    with pytest.raises(PermissionDeniedError):
        replay(b, agent, mode="live")
    r = replay(
        b,
        agent,
        mode="live",
        permissions=Permissions(tools=("*",), models=True, side_effects=("*",), max_calls=1),
    )
    assert r.run.status == "limit_exceeded" and len(calls) == 1


def test_cost_limit_requires_a_known_price():
    p = Permissions(tools=("*",), models=True, side_effects=("*",), max_cost_usd=0.01)
    r = replay(recorded(), agent, mode="live", permissions=p)
    assert r.run.status == "limit_exceeded" and ("pay", 4) not in calls


def test_override_changes_one_answer():
    r = replay(recorded(), agent, mode="counterfactual", overrides=[Override("ask", "other", call=1)])
    assert r.run.output == "other" and r.run.status == "completed" and calls == []


def test_network_is_blocked_in_code_that_was_not_wrapped():
    def sneaky(x, config):
        socket.create_connection(("192.0.2.1", 80), timeout=0.1)

    b = recorded(fn=lambda x, c: None)
    r = replay(b, sneaky)
    assert r.run.status == "invalid" and "192.0.2.1" in r.run.reasons[0]


def test_recorded_errors_are_raised_again():
    class Weird(Exception):
        pass

    @tool
    def flaky(kind):
        raise TimeoutError("late") if kind == "std" else Weird("odd")

    def handler(kind, config):
        try:
            flaky(kind)
        except TimeoutError:
            return "timeout"
        except (Weird, RecordedCallError) as e:
            return type(e).__name__

    assert replay(recorded("std", fn=handler), handler).run.output == "timeout"
    r = replay(recorded("own", fn=handler), handler)
    assert r.run.output == "RecordedCallError" and r.run.comparability == "degraded"


def test_repeated_calls_get_their_own_answers_in_order():
    n = iter(range(100))

    @tool
    def poll():
        return next(n)

    def waiting(x, config):
        return [poll() for _ in range(4)]

    b = recorded(fn=waiting)
    assert replay(b, waiting).run.output == b.trace.output == [0, 1, 2, 3]


def test_strict_and_canonical_matching():
    import uuid

    def with_id(x, config):
        return read(str(uuid.uuid4())[:0] + x) and ask(f"request {uuid.uuid4()}")

    b = recorded(fn=with_id)
    assert replay(b, with_id).run.status == "completed"
    assert replay(b, with_id, match=MatchPolicy(mode="strict")).run.status == "invalid"


def test_sequential_order_is_enforced():
    def ab(x, config):
        read("a"), read("b")

    def ba(x, config):
        read("b"), read("a")

    b = recorded(fn=ab)
    assert replay(b, ba).run.status == "completed"
    assert replay(b, ba, match=MatchPolicy(order="sequential")).run.status == "invalid"


def test_local_tools_run_for_real_in_a_counterfactual():
    state = {}

    @tool(local=True)
    def put(k, v):
        state[k] = v
        return "ok"

    @tool(local=True)
    def get(k):
        return state.get(k)

    def keeper(x, config):
        put("k", config.get("v", 1))
        return get("k")

    b = recorded(fn=keeper)
    r = replay(b, keeper, mode="counterfactual", changes={"v": 2})
    assert r.run.output == 2, "the recorded read (1) must not be mixed with the new write"


def test_seed_is_restored():
    random.seed(1)
    expected = random.Random(1).random()
    replay(recorded(), agent, seed=99)
    assert random.random() == expected


def test_redacted_answers_are_flagged():
    @tool
    def token(name):
        return {"api_key": "abc123", "name": name}

    def uses(x, config):
        return token("n")["name"]

    r = replay(recorded(fn=uses), uses)
    assert r.run.comparability == "degraded" and any("redacted" in x for x in r.run.reasons)


# -- testing a cause ---------------------------------------------------------------------------


def test_cause_is_confirmed_only_by_experiment():
    a = run_agent(refund_agent, TASK, {"prompt": "v1"}).bundle
    b = run_agent(refund_agent, TASK, {"prompt": "v2"}).bundle
    report = compare(a, b)
    assert report.origin.basis != "intervention"
    cause_test(report, a, b, refund_agent)
    assert report.origin.basis == "intervention" and report.interventions[0].supports_cause is True


def test_an_unstable_agent_proves_nothing():
    n = iter(range(100))

    @llm(model="m", local=True)
    def choose(q):
        return {"text": "a" if q else "b"}

    @tool(local=True)
    def noise():
        return {"v": next(n)}

    def unstable(x, config):
        choose(config.get("q", True))
        record_state("result", noise()["v"])
        return noise()["v"]

    a, b = (run_agent(unstable, None, {"q": q}).bundle for q in (True, False))
    report = cause_test(compare(a, b), a, b, unstable)
    assert all(i.supports_cause is not True for i in report.interventions)
    assert report.origin is None or report.origin.basis != "intervention"


_ = (trace, UnmatchedCallError)


UUIDS = [f"{n}f3a1c2e-7b6d-4e5f-8a9b-0c1d2e3f4a5b" for n in "1234"]


def _payer(changes_of_input=None):
    from faultline import tool
    from faultline.sdk.runner import run_agent

    @tool
    def accounts():
        return UUIDS[:2]

    @tool
    def balance(account, request=None):
        return {UUIDS[0]: 100}.get(account, 5)

    def agent(task, config):
        listed = accounts()
        return balance(config.get("account") or listed[config["pick"]], config.get("request"))

    return agent, run_agent(agent, None, {"pick": 0}).bundle


@pytest.mark.parametrize(
    "change", [{"pick": 1}, {"account": UUIDS[2]}], ids=["from the recording", "from the configuration"]
)
def test_another_known_record_is_never_taken_for_a_renamed_id(change):
    agent, recorded = _payer()
    r = replay(recorded, agent, mode="counterfactual", changes=change)
    assert r.run.status == "invalid" and "account" in r.run.reasons[0]


def test_compare_sees_the_wrong_record():
    from faultline import compare
    from faultline.sdk.runner import run_agent

    agent, recorded = _payer()
    other = run_agent(agent, None, {"pick": 1}).bundle
    d = compare(recorded, other)
    assert d.verdict == "diverged" and "account" in d.get(d.first_meaningful).title
