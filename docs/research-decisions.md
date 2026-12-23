# Research decisions

Checked 2026-12-23. API signatures were read from source at the tagged versions linked below; we did not run the packages.
Algorithm citations were checked against Crossref for title, author and year. Statements about how an algorithm fits
FAULTLINE are our design reasoning, not claims from those papers. Each decision is a recommendation to the implementation;
this file does not assert that it has been built.

## Interchange format

### 1. Use OTel GenAI conventions v0.1.0 as the export target, not as the storage schema

**Evidence.** The conventions moved to
[semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai); the first standalone release is v0.1.0, 2026-11-21
([changelog](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/CHANGELOG.md)). Every `gen_ai.*` attribute in the
[registry](https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/model/gen-ai/registry.yaml) has stability `development`.

**Consequence.** Keep our own versioned event schema. Put all OTel names in one mapping module, record the convention version on export, and
accept several generations on import.

### 2. Do not import attribute names from the Python semconv package

**Evidence.** In [opentelemetry-python v1.46.2](https://github.com/open-telemetry/opentelemetry-python/blob/v1.46.2/opentelemetry-semantic-conventions/src/opentelemetry/semconv/_incubating/attributes/gen_ai_attributes.py)
the `GEN_AI_*` constants are marked deprecated because the conventions moved. That file still has `cache_creation` and lacks `cache_write`.

**Consequence.** Define string constants ourselves, from the v0.1.0 registry.

### 3. Attribute names to use

All are in v0.1.0 with stability **Development**, except where noted.

| Purpose | Attributes |
|---|---|
| Operation, provider | `gen_ai.operation.name`, `gen_ai.provider.name` |
| Request | `gen_ai.request.model`, `.max_tokens`, `.temperature`, `.top_p`, `.top_k`, `.seed`, `.stop_sequences`, `.frequency_penalty`, `.presence_penalty`, `.choice.count`, `.stream`, `.reasoning.level`, `.previous_response.id`, `.encoding_formats`, `.stream_cursor` |
| Response | `gen_ai.response.id`, `.model`, `.finish_reasons`, `.status`, `.time_to_first_chunk` |
| Tokens | `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` |
| Cache tokens | `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens` |
| Reasoning tokens | `gen_ai.usage.reasoning.output_tokens` |
| Modality tokens | `gen_ai.usage.{text,image,audio}.input_tokens`, `gen_ai.usage.{text,image,audio}.output_tokens`, `gen_ai.usage.{text,image,audio}.cache_read.input_tokens` |
| Tool | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`, `gen_ai.tool.type`, `gen_ai.tool.description`, `gen_ai.tool.definitions` |
| Agent | `gen_ai.agent.name`, `gen_ai.agent.id`, `gen_ai.agent.description`, `gen_ai.agent.version`, `gen_ai.main_agent.{id,name,description}`, `gen_ai.transfer.mode`, `gen_ai.transfer.target.name` |
| Conversation | `gen_ai.conversation.id`, `gen_ai.conversation.compacted` |
| Content | `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.output.type` |
| Retrieval | `gen_ai.retrieval.query.text`, `gen_ai.retrieval.documents`, `gen_ai.retrieval.top_k`, `gen_ai.data_source.id` |
| Evaluation | `gen_ai.evaluation.name`, `gen_ai.evaluation.score.value`, `gen_ai.evaluation.score.label`, `gen_ai.evaluation.explanation` |
| Errors | `error.type` (**Stable**, from the main conventions) |
| MCP | `mcp.method.name`, `mcp.protocol.version`, `mcp.session.id`, `mcp.resource.uri` |

`gen_ai.operation.name` values: `chat`, `generate_content`, `text_completion`, `embeddings`, `retrieval`, `realtime_inference`,
`user_speech`, `fetch_response`, `create_agent`, `invoke_agent`, `execute_tool`, `invoke_workflow`, `invoke_runner`, `plan`,
`search_memory`, `create_memory`, `update_memory`, `upsert_memory`, `delete_memory`, `create_memory_store`, `delete_memory_store`.

`gen_ai.provider.name` values: `openai`, `anthropic`, `aws.bedrock`, `azure.ai.inference`, `azure.ai.openai`, `gcp.gen_ai`, `gcp.vertex_ai`,
`gcp.gemini`, `cohere`, `ibm.watsonx.ai`, `perplexity`, `x_ai`, `deepseek`, `groq`, `mistral`, `moonshot_ai`, `ollama`.

Only on `main`, not in v0.1.0, so do not emit yet: `gen_ai.agent.invocation.root`, `gen_ai.response.cached`,
`gen_ai.request.service_tier`, `gen_ai.response.service_tier` and the `_ref` variants for tool arguments and results, retrieval, memory and prompt variables.

### 4. Accept old names on import, never emit them

| Old name | Current name | Status |
|---|---|---|
| `gen_ai.system` | `gen_ai.provider.name` | Deprecated |
| `gen_ai.usage.prompt_tokens` | `gen_ai.usage.input_tokens` | Deprecated |
| `gen_ai.usage.completion_tokens` | `gen_ai.usage.output_tokens` | Deprecated |
| `gen_ai.usage.cache_creation.input_tokens` | `gen_ai.usage.cache_write.input_tokens` | Renamed in v0.1.0 |
| `gen_ai.workflow.name` | `gen_ai.agent.name` with operation `invoke_workflow` | Replaced in v0.1.0 |
| `gen_ai.prompt`, `gen_ai.completion` | None official; read into messages where parseable | Removed |
| `gen_ai.openai.request.seed` | `gen_ai.request.seed` | Deprecated |
| `gen_ai.openai.request.response_format` | `gen_ai.output.type` | Deprecated |
| Provider value `mistral_ai` | `mistral` | Renamed in v0.1.0 |
| Metric `gen_ai.client.token.usage`, attribute `gen_ai.token.type` | `gen_ai.client.inference.operation.input_tokens`, `gen_ai.client.inference.operation.output_tokens` | Replaced in v0.1.0 |

**Evidence.** The changelog and constants file above. Mixed generations are normal:
[Agent Framework](https://learn.microsoft.com/en-us/agent-framework/agents/observability) can emit v1.36 or latest names, and
[Pydantic AI 2.84.0](https://github.com/pydantic/pydantic-ai/blob/v2.84.0/pydantic_ai_slim/pydantic_ai/models/instrumented.py)
puts run totals under its own `gen_ai.aggregated_usage.*` by default.

**Consequence.** If a span has both names, prefer the current one. Keep unknown attributes verbatim.

### 5. Follow the structured content shapes

**Evidence.** v0.1.0 requires structured values for schema-defined attributes and removed the JSON-string fallback. Messages are
`{role, parts, name?}`. Part types include `text`, `reasoning`, `tool_call {id, name, arguments}`, `tool_call_response {id, response}`, `blob`, `file`,
`uri`, `compaction` and `server_tool_call`. `gen_ai.tool.call.result` is an object with `value`, `parts` or both. Its description on
`main` includes results that indicate an error
([schemas](https://github.com/open-telemetry/semantic-conventions-genai/tree/v0.1.0/model/gen-ai)).

**Consequence.** Export `{"value": result}`, not a bare result. On import accept objects, JSON strings and bare values. Tool span name is
`execute_tool {gen_ai.tool.name}`, kind `INTERNAL`. If the exporter's SDK cannot carry structured attributes, serialise to JSON and note the deviation.

### 6. Normalise tokens to inclusive totals and never double-count

**Evidence.** In OTel, `input_tokens` SHOULD include cached tokens and `output_tokens` SHOULD include reasoning tokens; the detailed counts are subsets.
The [docs](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/README.md#how-to-aggregate-token-usage) warn against summing usage across all spans.
Anthropic's `input_tokens` excludes cached tokens: an [official example](https://platform.claude.com/docs/en/build-with-claude/fallback-credit)
has `input_tokens: 32` with `cache_read_input_tokens: 100000`.

| Internal field | Anthropic `Usage` ([2.25.0](https://github.com/anthropics/anthropic-sdk-python/blob/v2.25.0/src/anthropic/types/usage.py)) | OpenAI Responses `ResponseUsage` ([3.76.1](https://github.com/openai/openai-python/blob/v3.76.1/src/openai/types/responses/response_usage.py)) | OpenAI Chat `CompletionUsage` ([3.76.1](https://github.com/openai/openai-python/blob/v3.76.1/src/openai/types/completion_usage.py)) |
|---|---|---|---|
| input total | `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` | `input_tokens` | `prompt_tokens` |
| cache read | `cache_read_input_tokens` | `input_tokens_details.cached_tokens` | `prompt_tokens_details.cached_tokens` |
| cache write | `cache_creation_input_tokens` | `input_tokens_details.cache_write_tokens` | `prompt_tokens_details.cache_write_tokens` |
| output total | `output_tokens` | `output_tokens` | `completion_tokens` |
| reasoning | `output_tokens_details.thinking_tokens` | `output_tokens_details.reasoning_tokens` | `completion_tokens_details.reasoning_tokens` |

**Consequence.** Sum tokens only over inference spans (`chat`, `generate_content`, `text_completion`, `realtime_inference`). An absent field is
`null`, not 0. Keep the raw provider usage object beside the normalised one.

### 7. Capture content locally, but make OTel content export opt-in

**Evidence.** The conventions require explicit opt-in, default `NO_CONTENT`, through `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT`
([docs](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/README.md#content-capture-configuration)).

**Consequence.** Replay needs content, so local recording stores it after redaction. OTel export omits it unless asked.

## Integrations

### 8. OpenAI Agents SDK: use `TracingProcessor`, and address the default upload

**Evidence.** Tracing exports to OpenAI by default, with inputs and outputs. `add_trace_processor` keeps that export;
`set_trace_processors` replaces it ([docs](https://openai.github.io/openai-agents-python/tracing/),
[source](https://github.com/openai/openai-agents-python/blob/v0.29.0/src/agents/tracing/processor_interface.py)). Function spans have no call ID; the optional
`on_function_tool_call_id(span, call_id)` callback delivers it.

**Consequence.** The local-first setup uses `set_trace_processors([processor])`. Using `add_` must carry a clear warning. The processor observes only: it cannot
serve fixtures, so replay needs a model and tool wrapper.

### 9. Pydantic AI: use a capability, not the OTel exporter, for replay

**Evidence.** `wrap_model_request` and `wrap_tool_execute` receive a `handler` and return the result
([source](https://github.com/pydantic/pydantic-ai/blob/v2.84.0/pydantic_ai_slim/pydantic_ai/capabilities/abstract.py)). Register with `Agent(..., capabilities=[...])`.

**Consequence.** One adapter can record, by calling the handler, and replay, by not calling it. Whether streaming runs behave the same is unverified.

### 10. LangGraph/LangChain: use `BaseCallbackHandler` to record, wrappers to replay

**Evidence.** Callbacks are keyed by `run_id` and `parent_run_id`
([langchain-core 1.9.6](https://github.com/langchain-ai/langchain/blob/langchain-core%3D%3D1.9.6/libs/core/langchain_core/callbacks/base.py)).
`tool_call_id` reaches `on_tool_start` through `**kwargs`, not a named parameter. LangGraph time travel
[re-executes later nodes](https://docs.langchain.com/oss/python/langgraph/use-time-travel), including LLM and tool calls.

**Consequence.** Describe our replay as fixture-served and theirs as live re-execution. Do not call checkpoints a replay backend.

### 11. MCP: wrap `call_tool`; support v2 names

**Evidence.** mcp 2.4.1 uses `is_error` and `structured_content` on `CallToolResult`, and may return `InputRequiredResult` when the session caller opts in.
`Client(middleware=[...])` takes `async (message, call_next)`. After a successful call, output validation can issue an extra `list_tools`
([session source](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.1/src/mcp/client/session.py)).

**Consequence.** Read `is_error` first and fall back to `isError` for older clients or raw wire data. A tool result with `is_error=True` is a completed call that failed, not a transport
error. Wrapping `call_tool` avoids replay depending on the extra listing request. Middleware may be simpler; parts of that API are marked provisional.

## Replay

### 12. Replay is strict by default

**Evidence.** retrace-ai and stepfork already serve recorded results and state their boundaries
([retrace limits](https://github.com/arnpal961/retrace/blob/main/docs/limitations.md), [stepfork](https://pypi.org/project/stepfork/)).
[Inspect AI](https://inspect.aisi.org.uk/caching.html) keys its cache on model, base URL, messages, epoch, config and tools.

**Consequence.** Key a fixture on boundary kind, name, canonical arguments and occurrence number. For models include all output-affecting settings.
A miss raises an error; it never makes a live call. Report hits, misses, mismatches and unused fixtures. Label any mixed live run as such. Document that
unwrapped side effects still happen.

## Trajectory alignment

### 13. Global alignment with typed costs; Needleman-Wunsch with affine gaps

**Evidence.** Needleman and Wunsch 1970, [doi](https://doi.org/10.1016/0022-2836(70)90057-4); Gotoh 1982, affine gaps,
[doi](https://doi.org/10.1016/0022-2836(82)90398-9). offtrack and shadow-diff already use this approach
([analysis](competitive-analysis.md)).

**Consequence.** Matching different event kinds should cost more than a gap pair. Affine gaps keep one inserted retry loop together. Tie-breaking
must be fixed so output is deterministic. This is established practice and must not be presented as new.

### 14. Trim, then band, then bound memory

**Evidence.** Myers 1986, O(ND) difference, [doi](https://doi.org/10.1007/BF01840446); Hirschberg 1975, linear-space LCS,
[doi](https://doi.org/10.1145/360825.360861); Sakoe and Chiba 1978, band constraint for dynamic programming,
[doi](https://doi.org/10.1109/TASSP.1978.1163055).

**Consequence.** Strip the common prefix and suffix by hash first. Use full DP for small remainders. For larger ones use a band and widen it if the path touches
the edge; a path that stays inside a band is **not** by itself proof of optimality, so mark the result approximate unless a bound is checked. Hirschberg applies directly to linear
gap costs; affine gaps need an extended form. Myers minimises insertions and deletions, so it suits an exact-match first pass, not weighted substitution.

### 15. Treat concurrent calls as a partial order

**Evidence.** Lee, Grasso and Sharlow 2002, partial-order alignment, [doi](https://doi.org/10.1093/bioinformatics/18.3.452).

**Consequence.** Start with the simple version: group sibling calls that overlap in time or share one model turn, and match inside the group as a
minimum-cost assignment. Order changes inside a group are not divergences. Full partial-order alignment is worth adding only if a benchmark shows this fails.

### 16. Report the first meaningful divergence as evidence, not cause

**Evidence.** Who&When: best step-level attribution 14.2%, agent-level 53.5% ([arXiv 2505.00212](https://arxiv.org/abs/2505.00212)). That study covers
automated attribution on multi-agent logs, a harder and different task from comparing two runs.

**Consequence.** Return the step, its type, the field-level difference, what was ignored and why, and whether the runs resynchronise. Never print "root cause" from alignment alone.
Benchmark on injected divergences with known positions, including negative cases.

## Statistics

### 17. Choose the test from the data shape

| Data | Method | Source |
|---|---|---|
| One pass rate | Wilson score interval | Wilson 1927, [doi](https://doi.org/10.1080/01621459.1927.10502953) |
| Pass/fail, two versions, **same cases** | McNemar, exact binomial on discordant pairs | McNemar 1947, [doi](https://doi.org/10.1007/BF02295996) |
| Cost, latency, tokens, same cases | Paired bootstrap on per-case differences | Efron 1979, [doi](https://doi.org/10.1214/aos/1176344552) |
| Conservative bound on a rate | Clopper-Pearson | Clopper and Pearson 1934, [doi](https://doi.org/10.1093/biomet/26.4.404) |

McNemar's 1947 paper gives the paired test; the exact p-value is the two-sided binomial test on discordant counts with p = 0.5.

**Consequence.** Repeated runs of one case are not independent cases: average within a case or resample by case. Fix and record the bootstrap seed. Always show n, the effect and the interval.
With five or fewer discordant pairs an exact two-sided McNemar p-value cannot go below 0.0625, so the result must be `inconclusive`, not `no regression`.

## Failure minimisation

### 18. ddmin over fixtures and configuration changes

**Evidence.** Zeller and Hildebrandt 2002, [doi](https://doi.org/10.1109/32.988498).

**Consequence.** The test function has three outcomes: fail, pass, unresolved. A subset that causes a fixture miss is unresolved, not a pass. The result is 1-minimal, not globally
minimal. Drop tool calls together with their results. Run against fixtures only and cap the number of trials. Stepfork already ships trace minimisation, so do not call this new.

## Naming

### 19. Distribution `faultline-ai`, import and CLI `faultline`

**Evidence.** PyPI [`faultline`](https://pypi.org/project/faultline/) 0.4.2 owns the same import and CLI names.

**Consequence.** The two cannot share an environment. See [Name conflict](competitive-analysis.md#name-conflict) for the failure modes and mitigations.
