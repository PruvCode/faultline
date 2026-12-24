# Integrations

"Tested" means automated tests run against the real library, with a local stand-in for the provider. "Live" means a real
service was called. No paid API was used, so the hosted providers have **not** been verified live.

| Integration | Records | Replays | Tested with | Live |
|---|---|---|---|---|
| OpenAI and compatible servers | yes | yes | openai 3.76 | Ollama with qwen3:8b |
| Anthropic | yes | yes | anthropic 2.25 | no |
| LangGraph / LangChain | yes | decorated functions | langgraph 1.3 | no |
| Pydantic AI | yes | yes | pydantic-ai-slim 2.84 | no |
| OpenAI Agents SDK | yes | through its client and tools | openai-agents 0.29 | no |
| MCP clients | yes | yes | mcp 2.4, in-process server | no |
| Memory stores (generic) | yes | yes | a test double | no |
| OpenTelemetry | import, export, live exporter | after import | opentelemetry-sdk 1.46 | no |
| pytest, GitHub Actions | | | pytest 9; the generated workflow has not run | no |
| MLX, vLLM, LM Studio | as OpenAI-compatible | same | not tested | no |
| TRACE Memory | through the generic wrapper | same | not tested | no |

## OpenAI, Ollama, MLX and other compatible servers

```python
from openai import OpenAI
from faultline.integrations.openai import wrap_openai

client = wrap_openai(OpenAI(base_url="http://localhost:11434/v1", api_key="unused"), provider="ollama")
```

`chat.completions.create` and `responses.create` are recorded, streaming included. For token counts in streams, ask the
server with `stream_options={"include_usage": True}`. `parse`, `stream` and `with_raw_response` are not recorded.

## Anthropic

```python
from faultline.integrations.anthropic import wrap_anthropic

client = wrap_anthropic(Anthropic())
```

`messages.create` is recorded. Thinking blocks are removed before storage.

## LangGraph

```python
from faultline.integrations.langgraph import FaultlineCallbackHandler

with faultline.trace("support") as t:
    t.output = graph.invoke(state, config={"callbacks": [FaultlineCallbackHandler(side_effects={"refund"})]})
```

Callbacks observe only. For replay, decorate the functions your nodes call. Use either the callback or the decorators for a
given call, or it will appear twice.

## Pydantic AI

```python
from faultline.integrations.pydantic_ai import FaultlineCapability

agent = Agent("openai:gpt-5", capabilities=[FaultlineCapability(side_effects={"send_email"})])
```

## OpenAI Agents SDK

```python
from faultline.integrations.openai_agents import install

install()
```

This replaces the SDK's trace processors. The default one uploads traces, contents included, to OpenAI.

## MCP

```python
from faultline.integrations.mcp import wrap_mcp

session = wrap_mcp(session, read_only={"search"})
```

## Memory stores

```python
from faultline.integrations.memory import wrap_memory

memory = wrap_memory(memory, name="memory", reads=["search"], writes=["add"])
```

## OpenTelemetry

`faultline import spans.json` reads OTLP/JSON, and `faultline export TRACE --format otlp` writes it. To store spans as they end,
add `FaultlineSpanExporter()` from `faultline.integrations.otel` to a span processor.

## pytest

```bash
pytest --faultline faultline_tests
```

runs the YAML tests. The `faultline` fixture is for tests in Python:

```python
def test_refund(faultline):
    run = faultline.run(support_agent, {"order_id": "A-1"}, {"prompt": "v1"})
    faultline.check(run, baseline="baselines/refund.jsonl", rules=["outcome_success"])
```

## GitHub Actions

`faultline init --ci` writes a workflow. It installs `faultline-ai`, so it needs a published package or a changed install line.
