"""Each detector fires on its failure and stays silent on the innocent look-alike."""

from __future__ import annotations

import itertools

import pytest

from faultline import call, llm, outcome, record_state, retrieval, tool
from faultline.core.models import SpanKind
from faultline.diagnostics import detect, diagnose
from faultline.diagnostics.engine import DETECTORS
from faultline.simulation import FAULT_KINDS
from tests.helpers import boom, bundle, quietly


def t(name, fn=lambda **kw: {"value": 1}, **options):
    return tool(name=name, **options)(fn)


def r(name, fn):
    return retrieval(name=name)(fn)


def m(fn, model="m", **options):
    return llm(name="chat", model=model, **options)(fn)


class Fail(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.status_code = code


def raises(exc):
    return lambda **kw: boom(exc)


CASES = {}


def case(name, *, config=None, **run):
    """Register (faulty, innocent) scenarios for a detector."""

    def add(fn):
        CASES[name] = (fn, config or {}, run)
        return fn

    return add


@case("infinite_loop")
def _(bad):
    n = itertools.count()
    look = t("look", lambda q: {"page": 1 if bad else next(n)})
    for _ in range(8):
        look(q="x")


@case("repeated_tool_calls")
def _(bad):
    read, write = (
        t("read_file", lambda p: {"text": "content"}),
        t("write_file", lambda p: "ok", side_effect=True),
    )
    read(p="a")
    if not bad:
        write(p="a")
    read(p="a")


@case("retry_storm")
def _(bad):
    f = t("fetch", raises(TimeoutError("slow")))
    for _ in range(6 if bad else 2):
        quietly(f, u="x")


@case("redundant_search")
def _(bad):
    s = r("search", lambda q: [{"id": "d1"}])
    s(q="Refund policy")
    s(q="refund  policy?" if bad else "shipping policy")


@case("duplicate_model_request")
def _(bad):
    n = itertools.count()
    ask = m(lambda prompt: "same" if bad else f"sample {next(n)}")
    ask(prompt="hi"), ask(prompt="hi")


@case("excessive_context", config={"max_context_tokens": 1000})
def _(bad):
    m(lambda prompt: {"text": "x", "usage": {"input_tokens": 5000 if bad else 500, "output_tokens": 1}})(
        prompt="p"
    )


@case("stale_context")
def _(bad):
    prices = iter([1250, 1875])
    get, order = (
        t("get_price", lambda sku: {"price": next(prices)}),
        t("order", lambda sku, price: "ok", side_effect=True),
    )
    old, new = get(sku="a")["price"], get(sku="a")["price"]
    order(sku="a", price=old if bad else new)


@case("invalid_tool_arguments")
def _(bad):
    f = t(
        "lookup",
        lambda order_id: (
            boom(ValueError("invalid order_id: expected digits")) if order_id == "x" else {"v": 1}
        ),
    )
    quietly(f, order_id="x")
    if not bad:
        f(order_id="1")


@case("tool_timeout")
def _(bad):
    outcomes = iter([True, bad])
    f = t("slow", lambda q: boom(TimeoutError("30 s")) if next(outcomes) else {"v": 1})
    quietly(f, q=1), quietly(f, q=1)


@case("provider_failure")
def _(bad):
    outcomes = iter([True, bad])
    ask = m(lambda prompt: boom(Fail("overloaded", 503)) if next(outcomes) else "hello")
    quietly(ask, prompt="x"), quietly(ask, prompt="x")


@case("unhandled_exception")
def _(bad):
    f = t("parse", raises(KeyError("total")))
    f() if bad else quietly(f)


@case("budget_exhaustion", config={"budgets": {"max_tool_calls": 3}})
def _(bad):
    f = t("step", lambda i: {"i": i})
    for i in range(5 if bad else 2):
        f(i=i)


@case(
    "missing_prerequisite", config={"prerequisites": {"refund": [{"tool": "check", "same_args": ["order"]}]}}
)
def _(bad):
    check, refund = (
        t("check", lambda order: {"ok": True}),
        t("refund", lambda order: "done", side_effect=True),
    )
    check(order="A-2" if bad else "A-1")
    refund(order="A-1")


@case(
    "incorrect_state_transition",
    config={"transitions": {"order": {"path": "status", "allowed": {"open": ["paid"]}}}},
)
def _(bad):
    record_state("order", {"status": "open"})
    record_state("order", {"status": "shipped" if bad else "paid"})


@case("premature_completion")
def _(bad):
    record_state(
        "plan", {"steps": [{"id": 1, "status": "done"}, {"id": 2, "status": "pending" if bad else "done"}]}
    )


@case("unsupported_completion_claim")
def _(bad):
    refund = t("refund_order", raises(Fail("declined", 400)) if bad else lambda order: "ok", side_effect=True)
    quietly(refund, order="A-1")
    return "I have refunded your order."


@case("missing_evidence")
def _(bad):
    r("search", lambda q: [{"id": "doc-1"}])(q="x")
    return {"answer": "yes", "citations": ["doc-9" if bad else "doc-1"]}


@case("invalid_structured_output")
def _(bad):
    ask = m(lambda prompt, response_format: '{"a": 1' if bad else '{"a": 1}')
    ask(prompt="x", response_format={"type": "json_object"})


@case("unnecessary_model_escalation", config={"model_tiers": ["small", "large"]})
def _(bad):
    for model in ("small", "large"):
        call(SpanKind.LLM, "chat", lambda prompt, model: "42" if bad or model == "small" else "43",
             prompt="6*7", model=model)  # fmt: skip


def test_every_detector_is_covered():
    assert set(CASES) == set(DETECTORS) and len(DETECTORS) == 19


@pytest.mark.parametrize("name", sorted(CASES))
def test_detector(name):
    fn, config, run = CASES[name]
    found = [f for f in detect(bundle(lambda _: fn(True), **run), config=config) if f.detector == name]
    assert found, "the failure was missed"
    f = found[0]
    assert f.evidence and f.explanation and f.remediation and f.limitations and f.confidence
    innocent = detect(bundle(lambda _: fn(False), **run), config=config)
    assert [x.title for x in innocent if x.detector == name] == []


def test_healthy_run_has_no_findings():
    def good(tr):
        ask, look = m(lambda messages: {"text": "ok"}), t("look", lambda q: {"q": q})
        for q in ("a", "b", "c"):
            ask(messages=[q])
            look(q=q)
        tr.outcome(True)
        return "Here is what I found."

    assert detect(bundle(good)) == []


def test_unexplained_failure_is_called_unknown():
    d = diagnose(bundle(lambda tr: tr.outcome(False, "wrong total")))
    assert d.unknown and "Cause unknown" in d.summary


def test_a_crashing_detector_does_not_hide_the_others(monkeypatch):
    import dataclasses

    broken = dataclasses.replace(DETECTORS["infinite_loop"], run=lambda ctx: boom(RuntimeError("bug")))
    monkeypatch.setitem(DETECTORS, "infinite_loop", broken)
    fn = CASES["unhandled_exception"][0]
    names = {f.detector for f in detect(bundle(lambda _: fn(True)))}
    assert {"infinite_loop", "unhandled_exception"} <= names


def test_detectors_survive_every_injected_fault():
    from faultline.demo import refund_agent
    from faultline.sdk.runner import run_agent
    from faultline.simulation import Fault, inject_faults

    task = {"customer_id": "C-7", "order_id": "ORD-1042", "message": "refund"}
    for kind in FAULT_KINDS:
        for target in ("get_order", "check_refund_eligibility", "scripted_model"):
            with inject_faults(Fault(kind, target)):
                try:
                    b = run_agent(refund_agent, task, {"prompt": "v1"}).bundle
                except BaseException as exc:  # a simulated kill is not an Exception
                    assert kind == "interrupt", exc
                    continue
            assert not [f for f in detect(b) if "could not run" in f.title], (kind, target)


_ = outcome
