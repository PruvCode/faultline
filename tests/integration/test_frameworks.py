"""Adapters against the real libraries, with a local stand-in for each provider."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import faultline
from faultline import tool, trace
from faultline.core.models import SpanKind, Status
from faultline.divergence import compare
from faultline.recorder.recorder import MemorySink
from faultline.replay import replay
from faultline.sdk.runner import run_agent

CHAT = {
    "id": "c1", "object": "chat.completion", "created": 1, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Hello"}}],
    "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9},
}  # fmt: skip
RESPONSE = {
    "id": "r1", "object": "response", "created_at": 1, "model": "m", "status": "completed", "parallel_tool_calls": False,
    "tool_choice": "auto", "tools": [], "error": None, "incomplete_details": None, "instructions": None, "metadata": {},
    "output": [{"id": "o1", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "Hello", "annotations": []}]}],
    "usage": {"input_tokens": 7, "output_tokens": 2, "total_tokens": 9, "input_tokens_details": {"cached_tokens": 3},
              "output_tokens_details": {"reasoning_tokens": 0}},
}  # fmt: skip
MESSAGE = {
    "id": "m1", "type": "message", "role": "assistant", "model": "claude", "stop_reason": "end_turn", "stop_sequence": None,
    "content": [{"type": "thinking", "thinking": "private thoughts", "signature": "s"}, {"type": "text", "text": "Hello"}],
    "usage": {"input_tokens": 5, "output_tokens": 2, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 0},
}  # fmt: skip


def _chunk(delta, usage=None, finish=None):
    choices = [{"index": 0, "delta": delta, "finish_reason": finish}] if usage is None else []
    return {
        "id": "c1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": choices,
        "usage": usage,
    }


CHAT_STREAM = [
    _chunk({"content": "Hel"}),
    _chunk({"content": "lo"}, finish="stop"),
    _chunk({}, CHAT["usage"]),
]
MESSAGE_STREAM = [
    {
        "type": "message_start",
        "message": {**MESSAGE, "content": [], "usage": {**MESSAGE["usage"], "output_tokens": 1}},
    },
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hello"}},
    {"type": "content_block_stop", "index": 0},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"output_tokens": 2},
    },
    {"type": "message_stop"},
]


@pytest.fixture
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            anthropic = self.path.endswith("/messages")
            if body.get("model") == "broken":
                return self.reply(
                    400, "application/json", json.dumps({"error": {"message": "bad model", "type": "x"}})
                )
            if body.get("stream"):
                items = MESSAGE_STREAM if anthropic else CHAT_STREAM
                text = "".join(
                    f"event: {x.get('type', 'x')}\ndata: {json.dumps(x)}\n\n"
                    if anthropic
                    else f"data: {json.dumps(x)}\n\n"
                    for x in items
                )
                return self.reply(200, "text/event-stream", text + ("" if anthropic else "data: [DONE]\n\n"))
            self.reply(
                200,
                "application/json",
                json.dumps(MESSAGE if anthropic else RESPONSE if self.path.endswith("/responses") else CHAT),
            )

        def reply(self, status, kind, text):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    httpd.server_close()


ASK = {"model": "m", "messages": [{"role": "user", "content": "Hi"}]}


def check_replay(agent, seen, output):
    """Record once, then replay without a single request, with the same result."""
    a = run_agent(agent, None)
    assert a.error is None, a.error
    assert a.output == output
    n = len(seen)
    assert n > 0
    r = replay(a.bundle, agent, mode="fixture")
    assert r.run.status == "completed", (r.run.error, r.run.reasons)
    assert len(seen) == n and compare(a.bundle, r.bundle).verdict == "identical"
    return a.bundle


def test_openai(server):
    openai = pytest.importorskip("openai")
    from faultline.integrations.openai import wrap_openai

    url, seen = server
    client = wrap_openai(
        wrap_openai(openai.OpenAI(base_url=url, api_key="sk-very-secret-key-000000", max_retries=0))
    )

    def agent(_, cfg):
        one = client.chat.completions.create(**ASK).choices[0].message.content
        with client.chat.completions.create(**ASK, stream=True) as s:
            two = "".join(c.choices[0].delta.content or "" for c in s if c.choices)
        three = client.responses.create(model="m", input="Hi").output_text
        return [one, two, three]

    b = check_replay(agent, seen, ["Hello"] * 3)
    assert [s.usage.input_tokens for s in b.llms] == [7, 7, 7] and b.llms[2].usage.cached_tokens == 3
    assert b.llms[0].model.provider == "openai" and b.llms[1].streamed
    assert "very-secret" not in b.model_dump_json()


async def test_openai_async_and_errors(server):
    openai = pytest.importorskip("openai")
    from faultline.integrations.openai import wrap_openai

    url, seen = server
    client = wrap_openai(openai.AsyncOpenAI(base_url=url, api_key="x", max_retries=0))
    sink = MemorySink()
    with trace("t", sink=sink):
        text = ""
        async for c in await client.chat.completions.create(**ASK, stream=True):
            text += (c.choices[0].delta.content or "") if c.choices else ""
        assert text == "Hello" and (await client.chat.completions.create(**ASK)).usage.total_tokens == 9
        with pytest.raises(openai.BadRequestError):
            await client.chat.completions.create(**{**ASK, "model": "broken"})
    assert [s.status for s in sink.bundle().llms] == [Status.OK, Status.OK, Status.ERROR]
    assert (await client.chat.completions.create(**ASK)).id == "c1", "works without a trace"


def test_anthropic(server):
    anthropic = pytest.importorskip("anthropic")
    from faultline.integrations.anthropic import wrap_anthropic

    url, seen = server
    client = wrap_anthropic(anthropic.Anthropic(base_url=url, api_key="x", max_retries=0))

    def agent(_, cfg):
        one = client.messages.create(max_tokens=9, **ASK)
        two = "".join(
            e.delta.text
            for e in client.messages.create(max_tokens=9, stream=True, **ASK)
            if e.type == "content_block_delta"
        )
        return [next(b.text for b in one.content if b.type == "text"), two]

    b = check_replay(agent, seen, ["Hello", "Hello"])
    assert [(s.usage.input_tokens, s.usage.cached_tokens, s.usage.output_tokens) for s in b.llms] == [
        (7, 2, 2)
    ] * 2
    assert "private thoughts" not in b.model_dump_json()


def test_langgraph():
    pytest.importorskip("langgraph")
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool as lc_tool
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    from faultline.integrations.langgraph import FaultlineCallbackHandler

    ran = []

    @lc_tool
    def refund(order: str) -> str:
        """Refund an order."""

        @tool(side_effect=True)
        def pay(order):
            ran.append(order)
            return "paid"

        return pay(order)

    def agent(_, cfg):
        model = GenericFakeChatModel(messages=iter([
            AIMessage("", tool_calls=[{"name": "refund", "args": {"order": "A-1"}, "id": "1"}],
                      usage_metadata={"input_tokens": 4, "output_tokens": 1, "total_tokens": 5}),
            AIMessage("Done"),
        ]))  # fmt: skip
        g = StateGraph(MessagesState)
        g.add_node("model", lambda s: {"messages": [model.invoke(s["messages"])]})
        g.add_node("tools", ToolNode([refund]))
        g.add_edge(START, "model")
        g.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].tool_calls else END)
        g.add_edge("tools", "model")
        out = g.compile().invoke(
            {"messages": [("user", "refund A-1")]},
            config={"callbacks": [FaultlineCallbackHandler(side_effects={"refund"})]},
        )
        return out["messages"][-1].content

    a = run_agent(agent, None)
    assert a.error is None and a.output == "Done"
    b = a.bundle
    assert [s.usage and s.usage.input_tokens for s in b.llms] == [4, None]
    refund_span = next(s for s in b.spans if s.name == "refund")
    assert refund_span.side_effect and refund_span.input == {"order": "A-1"} and refund_span.output == "paid"
    names = {s.span_id: s.name for s in b.spans}
    assert names[refund_span.parent_id] == "tools" and names[b.llms[0].parent_id] == "model"
    assert all(s.status is Status.OK for s in b.spans)
    r = replay(b, agent, mode="fixture")
    assert r.run.status == "completed" and ran == ["A-1"], "the payment is served from the recording"


def test_pydantic_ai():
    pytest.importorskip("pydantic_ai")
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    from faultline.integrations.pydantic_ai import FaultlineCapability

    seen, paid = [], []

    def model(messages, info):
        seen.append(messages)
        return ModelResponse(
            parts=[ToolCallPart("pay", {"order": "A-1"}, "id1")] if len(messages) == 1 else [TextPart("Done")]
        )

    a = Agent(FunctionModel(model), capabilities=[FaultlineCapability(side_effects={"pay"})])

    @a.tool_plain
    def pay(order: str) -> str:
        paid.append(order)
        return "paid"

    async def agent(_, cfg):
        return (await a.run("refund A-1")).output

    b = check_replay(agent, seen, "Done")
    assert paid == ["A-1"] and [s.name for s in b.tools] == ["pay"] and b.tools[0].side_effect
    assert b.llms[0].usage.input_tokens


def test_openai_agents_records_locally_and_stops_the_upload(store):
    pytest.importorskip("agents")
    from agents import Agent, Runner, function_tool
    from agents.tracing import get_trace_provider

    from faultline.integrations.openai_agents import install

    openai = pytest.importorskip("openai")
    from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel

    @function_tool
    def pay(order: str) -> str:
        """Pay."""
        return f"paid {order}"

    replies = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "pay", "arguments": '{"order": "A-1"}'}}]},
        {"role": "assistant", "content": "Done"},
    ]  # fmt: skip
    from openai.types.chat import ChatCompletion

    client = openai.AsyncOpenAI(api_key="x", base_url="http://127.0.0.1:9")

    async def create(**_):
        return ChatCompletion.model_validate(
            {**CHAT, "choices": [{"index": 0, "finish_reason": "stop", "message": replies.pop(0)}]}
        )

    client.chat.completions.create = create
    p = install(store)
    try:
        r = asyncio.run(
            Runner.run(
                Agent(name="helper", tools=[pay], model=OpenAIChatCompletionsModel("m", client)), "refund A-1"
            )
        )
        processors = get_trace_provider()._multi_processor._processors
        assert tuple(processors) == (p,), "the uploading processor is gone"
    finally:
        from agents.tracing import set_trace_processors

        set_trace_processors([])
    assert r.final_output == "Done"
    b = store.load(store.list_traces().items[0].trace_id)
    assert (
        [s.name for s in b.tools] == ["pay"]
        and b.tools[0].input == {"order": "A-1"}
        and b.tools[0].output == "paid A-1"
    )
    assert (
        len(b.llms) == 2
        and b.llms[0].usage.input_tokens == 7
        and b.of_kind(SpanKind.AGENT)[0].name == "helper"
    )
    assert not b.problems


def test_mcp_against_a_real_server():
    pytest.importorskip("mcp")
    from mcp import Client
    from mcp.server.mcpserver import MCPServer

    from faultline.integrations.mcp import wrap_mcp

    ran = []
    server = MCPServer("shop")

    @server.tool()
    def pay(order: str) -> str:
        ran.append(order)
        if order == "bad":
            raise ValueError("no such order")
        return f"paid {order}"

    async def agent(_, cfg):
        async with Client(server) as c:
            c = wrap_mcp(c)
            ok = await c.call_tool("pay", {"order": "A-1"})
            bad = await c.call_tool("pay", {"order": "bad"})
            return [ok.content[0].text, bad.is_error]

    b = check_replay(agent, ran, ["paid A-1", True])
    assert [s.side_effect for s in b.tools] == [True, True] and b.tools[0].input == {"order": "A-1"}


def test_memory():
    from faultline.integrations.memory import wrap_memory

    class Store:
        def __init__(self):
            self.items, self.writes = [], 0

        def add(self, text):
            self.items.append(text)
            self.writes += 1
            return len(self.items)

        async def search(self, query):
            return [x for x in self.items if query in x]

    raw = Store()
    m = wrap_memory(raw, name="mem", reads=["search"], writes=["add"])

    async def agent(_, cfg):
        m.add("likes tea")
        return await m.search("tea")

    a = run_agent(agent, None)
    assert [s.kind for s in a.bundle.spans] == [SpanKind.MEMORY_WRITE, SpanKind.MEMORY_READ]
    assert replay(a.bundle, agent, mode="fixture").run.status == "completed" and raw.writes == 1
    with pytest.raises(faultline.core.errors.ConfigError):
        wrap_memory(Store(), name="mem", reads=["nope"])


def test_pytest_plugin(tmp_path, store):
    import subprocess
    import sys

    exe = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q"]
    cli = [sys.executable, "-m", "faultline"]
    subprocess.run(
        [*cli, "demo", "--quick", "--directory", "faultline_tests"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    bad = subprocess.run(
        [*exe, "--faultline", "faultline_tests"], cwd=tmp_path, capture_output=True, text=True
    )
    assert (
        bad.returncode == 1
        and "check_refund_eligibility was not called" in bad.stdout
        and "Traceback" not in bad.stdout
    )
    spec = tmp_path / "faultline_tests/refund-policy.yaml"
    spec.write_text(spec.read_text().replace("prompt: v2", "prompt: v3"))
    good = subprocess.run(
        [*exe, "--faultline", "faultline_tests"], cwd=tmp_path, capture_output=True, text=True
    )
    assert good.returncode == 0 and "1 passed" in good.stdout, good.stdout
    (tmp_path / "test_x.py").write_text(
        "from faultline.demo import refund_agent\n"
        "T = {'customer_id': 'C-7', 'order_id': 'ORD-1042', 'message': 'refund'}\n"
        "def test_ok(faultline):\n    faultline.check(faultline.run(refund_agent, T, {'prompt': 'v1'}), rules=['outcome_success'])\n"
        "def test_bad(faultline):\n    faultline.check(faultline.run(refund_agent, T, {'prompt': 'v2'}), rules=['outcome_success'])\n"
    )
    r = subprocess.run([*exe, "test_x.py"], cwd=tmp_path, capture_output=True, text=True)
    assert "1 failed, 1 passed" in r.stdout, r.stdout
