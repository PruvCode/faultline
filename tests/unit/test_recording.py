"""What the SDK records, and that recording never changes the application."""

from __future__ import annotations

import asyncio
import threading

import pytest

import faultline
from faultline import CapturePolicy, configure, flush, llm, span, task, tool, trace
from faultline.core.models import OutcomeStatus, SpanKind, Status
from faultline.recorder.recorder import MemorySink
from faultline.sdk.runtime import runtime


def record(fn, *args, **kwargs):
    sink = MemorySink(runtime.policy)
    with trace("t", sink=sink) as t:
        t.output = fn(*args, **kwargs)
    return sink.bundle()


def by_name(b, name):
    return [s for s in b.spans if s.name == name]


def test_nested_calls_keep_their_parents():
    @tool
    def inner(x):
        return x + 1

    @task
    def outer(x):
        return inner(x) * 2

    b = record(outer, 1)
    (o,), (i,) = by_name(b, "outer"), by_name(b, "inner")
    assert i.parent_id == o.span_id and o.parent_id is None
    assert (i.input, i.output, b.trace.output) == ({"x": 1}, 2, 4)
    assert b.trace.status is Status.OK and not b.problems


def test_no_trace_means_no_recording(store):
    @tool
    def add(a, b):
        return a + b

    assert add(1, 2) == 3
    flush()
    assert store.list_traces().items == []


def test_exceptions_are_recorded_and_still_raised():
    @tool
    def broken():
        raise ValueError("no such order")

    sink = MemorySink(runtime.policy)
    with pytest.raises(ValueError, match="no such order"), trace("t", sink=sink):
        broken()
    b = sink.bundle()
    assert b.spans[0].status is Status.ERROR
    assert b.spans[0].error.type.endswith("ValueError") and b.spans[0].error.message == "no such order"
    assert b.trace.status is Status.ERROR and b.trace.outcome.status is OutcomeStatus.FAILURE


def test_input_is_recorded_as_it_was_before_the_call():
    @tool
    def consume(items):
        items.clear()
        return "done"

    assert by_name(record(consume, [1, 2]), "consume")[0].input == {"items": [1, 2]}


def test_unserializable_values_do_not_break_the_call():
    class Odd:
        def __repr__(self):
            raise RuntimeError("no repr")

    @tool
    def f(x):
        return x

    loop: list = []
    loop.append(loop)
    odd = Odd()
    assert record(f, odd).spans[0].status is Status.OK
    assert record(f, loop).spans[0].status is Status.OK
    assert record(f, float("nan")).spans[0].status is Status.OK
    assert record(f, {1: object(), (2, 3): b"\xff"}).spans[0].status is Status.OK


async def test_async_parallel_calls_belong_to_their_own_parent():
    @tool
    async def fetch(n):
        await asyncio.sleep(0.01 / (n + 1))
        return n

    @faultline.agent
    async def worker(n):
        return await fetch(n)

    sink = MemorySink(runtime.policy)
    async with trace("t", sink=sink):
        assert await asyncio.gather(*(worker(n) for n in range(5))) == list(range(5))
    b = sink.bundle()
    for s in by_name(b, "fetch"):
        parent = next(p for p in b.spans if p.span_id == s.parent_id)
        assert parent.name == "worker" and parent.input == s.input


async def test_cancellation_is_recorded_and_propagates():
    @tool
    async def slow():
        await asyncio.sleep(10)

    sink = MemorySink(runtime.policy)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01), trace("t", sink=sink):
            await slow()
    s = sink.bundle().spans[0]
    assert s.status is not Status.OK and s.end_seq is not None


def test_concurrent_traces_do_not_mix(store):
    @tool
    def step(n, i):
        return n

    def run(n):
        with trace(f"t{n}"):
            for i in range(20):
                step(n, i)

    threads = [threading.Thread(target=run, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    flush()
    for n in range(8):
        b = store.load(f"t{n}")
        assert [s.output for s in b.spans] == [n] * 20 and not b.problems


def test_streams_pass_through_and_are_recorded():
    @llm(model="m")
    def stream():
        yield "Hel"
        yield "lo"

    b = record(lambda: "".join(stream()))
    assert b.trace.output == "Hello"
    s = b.spans[0]
    assert s.kind is SpanKind.LLM and s.status is Status.OK and "Hel" in str(s.output)


def test_abandoned_stream_is_closed():
    @llm(model="m")
    def stream():
        yield from "abc"

    def first():
        g = stream()
        x = next(g)
        g.close()
        return x

    b = record(first)
    assert b.trace.output == "a" and b.spans[0].end_seq is not None


def test_usage_and_cost():
    configure(pricing={"m": {"input": 2.0, "output": 10.0}})

    @llm(model="m")
    def ask():
        return {"text": "x", "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000}}

    @llm(model="unpriced")
    def other():
        return {"text": "x"}

    b = record(lambda: (ask(), other()) and None)
    a, o = b.spans
    assert a.usage.total == 1_100_000 and a.cost.usd == pytest.approx(3.0) and a.cost.source == "estimated"
    assert o.usage is None or o.usage.total is None
    assert o.cost is None or o.cost.usd is None, "an unknown price must not become zero"


@pytest.mark.parametrize(
    "secret",
    [
        "sk-abcdefghijklmnopqrstuv", "ghp_" + "a1" * 18, "AKIAABCDEFGHIJKLMNOP", "Bearer abcdefghijklmnop1234",
        "postgres://admin:hunter22@db/prod", "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
    ],
)  # fmt: skip
def test_secrets_never_reach_the_disk(store, tmp_path, secret):
    @tool
    def use(text, api_key):
        raise RuntimeError(f"rejected {text}")

    with pytest.raises(RuntimeError), trace("t", input={"nested": [secret]}, metadata={"m": secret}):
        use(secret, api_key="plain-looking-value")
    flush()
    dump = "".join(e.model_dump_json() for e in store.events("t"))
    hidden = (
        "hunter22" if "hunter22" in secret else secret.split("\n")[0] if "BEGIN" in secret else secret[7:]
    )
    store.close()
    raw = b"".join(p.read_bytes() for p in (tmp_path / "home").rglob("*") if p.is_file())
    for text in (hidden, "plain-looking-value"):
        assert text not in dump and text.encode() not in raw
    assert "[REDACTED]" in dump


def test_model_reasoning_is_never_stored():
    configure(policy=CapturePolicy(redact=False))

    @llm(model="m")
    def think():
        return {
            "content": [
                {"type": "thinking", "thinking": "private", "signature": "s"},
                {"type": "text", "text": "hi"},
            ],
            "reasoning_content": "private",
        }

    b = record(think)
    dump = b.model_dump_json() if hasattr(b, "model_dump_json") else str(b.spans) + str(b.trace)
    assert "private" not in dump and "hi" in dump


def test_skip_names_records_that_the_call_happened_but_not_its_content():
    configure(policy=CapturePolicy(skip_names=("salary",)))

    @tool
    def salary(who):
        return 99_123

    b = record(salary, "ada")
    assert len(b.spans) == 1 and "99123" not in str(b.spans[0]) and "ada" not in str(b.spans[0])


def test_storage_failure_never_reaches_the_application(monkeypatch, tmp_path):
    configure(strict=False)
    (tmp_path / "file").write_text("not a directory")
    configure(home=tmp_path / "file")

    @tool
    def f():
        return 1

    with trace("t"):
        assert f() == 1


def test_batches_the_database_refuses_are_spilled(store, monkeypatch, tmp_path):
    runtime.recorder.strict = False
    monkeypatch.setattr(
        runtime.recorder._writer, "write", lambda batch: (_ for _ in ()).throw(OSError("disk full"))
    )
    with trace("t") as t:
        tid = t.trace_id
        with span(SpanKind.TOOL, "x"):
            pass
    flush()
    assert (tmp_path / "home" / "spill" / f"{tid}.jsonl").read_text().count("\n") == 4
    assert runtime.recorder.stats.spilled == 4


def test_drop_mode_counts_what_it_lost(store):
    configure(strict=False, queue_size=1, backpressure="drop")

    @tool
    def f(i):
        return "x" * 1000

    with trace("busy"):
        for i in range(3000):
            f(i)
    flush()
    b = runtime.store.load("busy")
    stats = runtime.recorder.stats
    assert stats.dropped == b.trace.dropped_events
    assert stats.dropped > 0, "a queue of one cannot keep up with this loop"
