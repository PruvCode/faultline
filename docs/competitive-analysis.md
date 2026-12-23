# Competitive analysis

Checked 2026-12-23 against PyPI/npm metadata, official docs and public repositories. Versions are the
latest published on that date. "Unverified" means we did not find or did not check a source for the claim;
it does not mean the feature is absent. Competitor claims are taken from their own docs and were not
reproduced by running the tools, except where stated.

## Summary

The core FAULTLINE loop (record, replay from fixtures, find the first divergence, gate CI, export a pytest
test) **already exists in small open-source projects**: offtrack, shadow-diff, retrace-ai and stepfork.
FAULTLINE must not claim to have invented it. What is left to compete on is correctness of the
implementation, published measurements, explicit replay semantics, and an integrated local product.

## Comparison: direct competitors

These are the closest tools. All are local-first and early-stage: GitHub stars on the check date ranged from 0 to 9.

| Tool (version, licence) | Trace format | Divergence method | Replay, and its limits | Evaluation / CI |
|---|---|---|---|---|
| [offtrack](https://pypi.org/project/offtrack/) 0.4.0, MIT | SQLite; git-committed `baselines/*.json`; ingests JSONL, OTel GenAI (old and new names), OpenInference | Needleman-Wunsch over steps with tool-name gating and argument similarity; reports first divergent step and whether runs resync | Re-runs the agent. Fixture-served replay not described in its README | N baseline runs, exact Fisher test plus effect size, `PASS`/`FAIL`/`INCONCLUSIVE`; pytest plugin; GitHub Action; `bisect` |
| [shadow-diff](https://pypi.org/project/shadow-diff/) 3.2.5, Apache-2.0 | Content-addressed `.agentlog`, published spec | Needleman-Wunsch with Gotoh affine gaps; first divergence typed as style, decision or structural ([source](https://github.com/manav8498/Shadow/blob/main/crates/shadow-core/src/diff/alignment.rs)) | Replays a baseline through a new config, with a locked prefix via `--partial --branch-at N`; sandboxed tool execution | Nine-axis diff, config-change attribution, bootstrap intervals, PR gate |
| [retrace-ai](https://pypi.org/project/retrace-ai/) 0.1.1, Apache-2.0 | Hash-linked `.flight` log, published spec and JSON Schema | LCS on structural keys; earliest differing event is the root; typed cause plus carrier chain ([docs](https://github.com/arnpal961/retrace/blob/main/docs/diffing.md)) | Serves recorded HTTP, tool, clock and RNG values. Parallel calls are best-effort; non-httpx traffic is not captured ([limits](https://github.com/arnpal961/retrace/blob/main/docs/limitations.md)) | `diff` exit code; pytest plugin |
| [stepfork](https://pypi.org/project/stepfork/) 0.3.0, Apache-2.0 | Local `.sftrace` bundle with integrity hashes | Behaviour-level diff; alignment algorithm unverified | Strict frozen replay of wrapped boundaries. Unwrapped calls are not intercepted; no streaming in adapters | Exports pytest tests, named baselines, trace minimisation, fork at a step |
| [faultline](https://pypi.org/project/faultline/) 0.4.2, MIT | JSON file | Compares consequential outputs and actions, not aligned trajectories | Re-executes the task live ([source](https://github.com/aaravanmay/faultline/blob/main/faultline/replay.py)) | Fault injection, fuzzing, learned invariants, runtime guard; exit codes |
| [agent-observability-trace-cli](https://pypi.org/project/agent-observability-trace-cli/) 0.1.11, Apache-2.0 | Unverified | Unverified | Offline replay of recorded LLM HTTP calls for LangGraph and OpenAI Agents SDK | Positioned for zero-cost CI replay |

Also seen: [agentest](https://pypi.org/project/agentest/) 1.0.2 (MIT; record, replay, tool mocking, evaluators),
[loupe-agent](https://pypi.org/project/loupe-agent/) 0.2.0 (Apache-2.0; recording, causal graph, deterministic
evaluation), [replay-agent](https://pypi.org/project/replay-agent/) 0.4.0 (MIT; pytest-native record/replay)
and the [agrepl paper](https://arxiv.org/abs/2607.16200) (MITM proxy replay with no outbound network).

## Comparison: platforms and frameworks

Cells marked † are general orientation that we did not re-check against a source on this date.

| Tool (version, licence) | Main features | Trace format | Evaluation methods | Replay capability and limits | Vendor dependency | Local execution |
|---|---|---|---|---|---|---|
| LangSmith (SDK 0.18.2, MIT; platform proprietary) | Tracing, evaluation, prompt engineering | LangSmith runs† | `agentevals` trajectory match and LLM judge | Playground; fixture replay of a whole run unverified | LangChain account; self-hosting is an Enterprise add-on | Kubernetes with licence key |
| Langfuse (SDK 5.3.0, MIT) | Tracing, scores, evaluations, playground | Own model; OTLP/HTTP ingest | Scores and LLM evaluations | Playground; whole-run fixture replay unverified | None required when self-hosted; some EE features need a key | Yes: Postgres, ClickHouse, Redis/Valkey, S3 plus two containers |
| Arize Phoenix (23.2.0, Elastic-2.0) | Tracing, evals, datasets, experiments | OpenInference over OTLP | Evals; code/LLM split† | Span Replay re-runs **one** LLM span live | None required | Yes: one service, SQLite or PostgreSQL |
| Braintrust (SDK 0.59.0, MIT; platform proprietary) | Evals, logging† | Braintrust spans† | Code scorers and LLM judges† | Unverified | Braintrust runs the control plane | Data plane only, Enterprise plan |
| Inspect AI (0.3.298, MIT) | Evaluation harness, scorers, logs | `.eval` or `.json` logs with event transcript | Scorers, including model-graded; rescoring of logs | `eval-retry` reuses completed samples; model-output cache. Tool-result caching not documented | None required | Yes |
| Promptfoo (0.128.0, MIT) | Prompt/agent evals, red teaming | OTLP into SQLite | Assertions, including trajectory and span checks; LLM judges | Unverified | None required | Yes |
| DeepEval (4.3.7, Apache-2.0) | LLM and agent metrics | Own test cases† | LLM-judged metrics†; tool correctness has a deterministic step | Unverified | Optional Confident AI platform† | Yes; LLM metrics need a judge model |
| OpenAI Agents SDK (0.29.0, MIT) | Agent framework, built-in tracing | SDK traces and spans | None built into tracing | None documented for traces | Exports to OpenAI **by default** | Yes, with replaced processors |
| Pydantic AI (2.84.0, MIT) | Agent framework, Pydantic Evals | OTel GenAI spans | Deterministic, span-based, LLM judge | Unverified | Logfire optional | Yes |
| LangGraph (1.3.6, MIT) | Graph runtime, checkpoints | Checkpoints | None built in | Time travel **re-executes** nodes after the checkpoint, including LLM and tool calls | None required | Yes |
| Microsoft Agent Framework (1.29.0, licence unverified) | Agent and workflow framework | OTel GenAI, latest-experimental or v1.36 | Unverified | Unverified | No exporter by default | Yes |
| OTel GenAI conventions (v0.1.0) | Naming standard, not a tool | `gen_ai.*`, `mcp.*` | Defines an evaluation result event | Not applicable | None | Not applicable |

## Notes per tool

**LangSmith.** The self-hosted platform needs an Enterprise licence, Kubernetes, ClickHouse (or SmithDB), PostgreSQL,
Redis and blob storage. Its open-source `agentevals` package compares a run with a reference in `strict`,
`unordered`, `subset` or `superset` mode. That yields a match result; localisation of a divergence is not described.
Sources: [self-hosted](https://docs.langchain.com/langsmith/self-hosted),
[trajectory evals](https://docs.langchain.com/langsmith/trajectory-evals).

**Langfuse.** Accepts OTLP over HTTP (JSON and protobuf, not gRPC) at `/api/public/otel` and maps `gen_ai.*`, OpenInference and
other conventions. This makes it a good export target for FAULTLINE. Sources:
[OTel](https://langfuse.com/docs/opentelemetry/get-started), [self-hosting](https://langfuse.com/self-hosting).

**Arize Phoenix.** The strongest local tracing UI in this list: one service with SQLite. Elastic-2.0 is source-available
rather than an OSI-approved licence, so do not vendor its code. Sources:
[self-hosting](https://arize.com/docs/phoenix/self-hosting),
[span replay](https://arize.com/docs/phoenix/prompt-engineering/overview-prompts/span-replay),
[PyPI](https://pypi.org/project/arize-phoenix/).

**Braintrust.** Self-hosting covers the data plane; the UI, authentication and metadata stay with Braintrust.
Read from search summaries of the official docs, not the full pages. Sources:
[self-hosting](https://www.braintrust.dev/docs/admin/self-hosting/architecture),
[deployment](https://docs.braintrust.dev/admin/deployment), [PyPI](https://pypi.org/project/braintrust/).

**Inspect AI.** Its log format records an event transcript per sample and can be rescored without re-running the model. Its cache key
includes model, base URL, messages, epoch, config and tools: a useful precedent for FAULTLINE request keys. Sources:
[logs](https://inspect.aisi.org.uk/eval-logs.html), [caching](https://inspect.aisi.org.uk/caching.html).

**Promptfoo.** Has a loopback OTLP receiver, SQLite trace storage and assertions such as `trajectory:tool-sequence`,
`trajectory:tool-args-match` and `trace-error-spans`. Deterministic trajectory rules are therefore not new. Source:
[tracing](https://www.promptfoo.dev/docs/tracing/).

**DeepEval.** `ToolCorrectnessMetric` compares called and expected tools deterministically, with optional ordering and exact match; an
LLM step runs only when `available_tools` is given. Source: [tool correctness](https://deepeval.com/docs/metrics-tool-correctness).

**OpenTelemetry GenAI.** The conventions moved out of the main repository and had a first standalone release, v0.1.0, on 2026-11-21.
Every attribute is still at Development stability. Source:
[repository](https://github.com/open-telemetry/semantic-conventions-genai). Details are in
[research-decisions.md](research-decisions.md).

**OpenAI Agents SDK.** Tracing is on by default, exports to OpenAI and includes inputs and outputs.
`add_trace_processor` keeps that export; `set_trace_processors` replaces it. Source:
[tracing](https://openai.github.io/openai-agents-python/tracing/).

**Pydantic AI.** Capability hooks can wrap model requests and tool execution, so an adapter can both record and substitute results.
Pydantic Evals adds span-based checks that run locally. Sources:
[hooks source](https://github.com/pydantic/pydantic-ai/blob/v2.84.0/pydantic_ai_slim/pydantic_ai/capabilities/hooks.py),
[evals](https://pydantic.dev/docs/ai/evals/evals/).

**LangGraph.** `get_state_history` plus `invoke(None, checkpoint.config)` replays; `update_state` forks. Nodes before the checkpoint are
not re-run; later nodes are, with live calls and re-triggered interrupts. FAULTLINE fixture replay is complementary. Source:
[time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel).

**Microsoft Agent Framework.** Emits `invoke_agent`, `chat` and `execute_tool` spans. It uses the latest experimental conventions
unless `OTEL_SEMCONV_STABILITY_OPT_IN` is set without `gen_ai_latest_experimental`, which selects v1.36 names. Content is off
unless `ENABLE_SENSITIVE_DATA=true`. Source:
[observability](https://learn.microsoft.com/en-us/agent-framework/agents/observability).

## What is already solved, and what FAULTLINE must not claim is novel

- **First meaningful divergence.** offtrack, shadow-diff and retrace-ai all report it. Two use Needleman-Wunsch.
- **Separating meaningful from cosmetic change.** shadow-diff types it; offtrack masks volatile fields; retrace-ai ignores benign clock and RNG differences.
- **Offline replay from recordings.** retrace-ai, stepfork, agent-observability-trace-cli and agrepl.
- **Failure to pytest test.** stepfork exports one.
- **Trace minimisation.** stepfork has it.
- **Statistical CI verdicts.** offtrack and shadow-diff.
- **Deterministic trajectory rules.** Promptfoo, `agentevals`, DeepEval and Pydantic Evals.
- **Local storage, OTel import, a local UI.** Common.

Do not write "first", "only" or "no other tool". The accurate description is: "an integrated, local-first implementation of record,
fixture replay, trajectory alignment, deterministic rules and regression tests, with published accuracy and performance measurements".
Even "integrated" is a matter of degree against stepfork and shadow-diff.

Defensible differences, **only if built and measured**:

1. A labelled divergence benchmark with precision, localisation error and failure cases. We did not find one in the four closest tools' READMEs, but did not search their repositories exhaustively.
2. Explicit replay outcomes: hit, miss, argument mismatch, unused fixture, and never a silent live call.
3. Partial-order handling of concurrent tool calls, which retrace-ai lists as a non-goal.
4. Missing data shown as missing (tokens, cost, content), not as zero.

## Unresolved engineering problems

1. **Causality.** The first divergence is not necessarily the cause of failure. In the
   [Who&When study](https://arxiv.org/abs/2505.00212), the best automated method named the decisive step only 14.2% of the time. Report evidence, not proof.
2. **Semantic equivalence.** Two differently worded messages may mean the same thing. Deterministic normalisation misses this; embeddings and judges add cost and variance.
3. **Replay after a change.** Once the new agent takes an unrecorded path, fixtures cannot answer. The run must stop or be marked as mixed.
4. **Concurrency.** Completion order varies between runs, so a total order creates false divergences.
5. **Uninstrumented side effects.** Files, raw sockets, subprocesses, clocks and native RNG escape SDK-level recording. Replay is not a sandbox.
6. **Unstable conventions.** `gen_ai.*` names are still changing and producers emit several generations at once.
7. **Redaction against fidelity.** Removing a secret can change the request key or the behaviour being reproduced.
8. **Small samples.** A handful of runs per case gives wide intervals; "inconclusive" has to be a normal result.
9. **Long traces.** Full dynamic programming is quadratic in time and memory.

## Name conflict

| Name | What it is | Conflict |
|---|---|---|
| PyPI [`faultline`](https://pypi.org/project/faultline/) 0.4.2, 2026-06-11, MIT ([repo](https://github.com/aaravanmay/faultline)) | Silent-failure testing for AI agents | **Direct**: same import package `faultline`, same CLI `faultline`, same field, a `replay` feature. CLI commands include `demo`, `init`, `run`, `check`, `scan`, `doctor`, `attest`, `verify` |
| npm [`faultline`](https://www.npmjs.com/package/faultline) 0.3.0, MIT | Typed errors for TypeScript | Name and `faultline` binary |
| GitHub [faultline/faultline](https://github.com/faultline/faultline) | AWS error tracker; last push 2022-08 | Name |
| GitHub [Faultline-lab/faultline](https://github.com/Faultline-lab/faultline), MIT | Research on AI-agent failures; active in 2026-12 | Name and field |

**Decision:** distribution `faultline-ai`; import package and CLI `faultline`. This avoids a PyPI name clash, but **not** an
environment clash. `faultline-ai` and `faultline` cannot be installed together:

- Both write `site-packages/faultline/__init__.py` and `bin/faultline`. The later install overwrites the earlier one, and
  installers do not treat this as a dependency conflict.
- The other project has modules `cli.py` and `replay.py`; FAULTLINE has packages `cli/` and `replay/`. Python prefers the package. If the
  other project's `__init__.py` is on disk, its imports from `.replay` hit our package and fail. Its script imports
  `faultline.cli:main`, which also resolves to our package. We confirmed this resolution order with a minimal local layout, not by installing both.
- Uninstalling either one deletes the shared files and breaks the other. Recovery is to uninstall both and reinstall one.
- A globally installed npm `faultline` can shadow the command on `PATH`. `python -m faultline` avoids that case only, and only if FAULTLINE ships a `__main__.py`.

Mitigations: state the conflict at the top of the install docs; recommend a dedicated environment or `pipx`/`uv tool`; have
`faultline doctor` check `importlib.metadata.packages_distributions()["faultline"]` for more than one owner. A distinct import
name would be the only complete fix, and is cheapest before the first public release. There is also a reputational risk: users
may confuse the two projects, so the README should link to the other one and say they are unrelated. This is not a trademark review.
