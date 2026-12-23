# HTTP API

Base `/api`. JSON only. Served by `faultline serve` on `127.0.0.1:4400`. Models named below are defined in
`src/faultline/core/models.py`, `core/reports.py` and `storage/store.py` and serialized with Pydantic
(`model_dump(mode="json")`). Errors: `{"error": {"code", "message", "hint"}}` with 4xx/5xx.
The project is chosen by the `X-Faultline-Project` header (default: the server's project).
Mutating requests need `Content-Type: application/json` and header `X-Faultline-Client: 1`.

| Method and path | Returns |
|---|---|
| GET /health | `{status, version, project, home, offline}` |
| GET /projects | `string[]` |
| GET /overview?days=30 | `Overview` |
| GET /traces?limit&cursor&search&status&outcome&tool&model&experiment_id&since | `{items: TraceRow[], next_cursor}` |
| GET /facets | `{tools: string[], models: string[], names: string[]}` |
| GET /traces/{ref} | `{row: TraceRow, trace: Trace, totals: Totals, problems: string[]}` |
| GET /traces/{ref}/spans?offset&limit | `{items: Span[], total}` ordered by start_seq (limit max 2000) |
| GET /traces/{ref}/events?after_seq&limit | `{items: Event[], next_after}` |
| GET /traces/{ref}/graph | `{nodes: [{id, kind, name, status, side_effect, parent_id, lane, start_ms, duration_ms}], edges: [{source, target, type: "sequence"\|"data"\|"declared"\|"handoff"\|"nested"}], truncated}` |
| GET /traces/{ref}/diagnosis | `{trace_id, findings: Finding[], evaluations: EvaluationResult[], comparisons: ReportRow[]}` |
| POST /traces/{ref}/label `{label}` | `TraceRow` |
| DELETE /traces/{ref} | `{deleted: true}` |
| GET /artifacts/{sha256} | bytes, always sent as an attachment |
| POST /compare `{baseline, candidate, rules?: [], save?: bool}` | `DivergenceReport` |
| GET /reports?kind=comparison\|regression_test&limit&offset | `ReportRow[]` = `{id, created_at, kind, verdict, baseline_id, candidate_id, title}` |
| GET /reports/{id} | `{row: ReportRow, data: DivergenceReport \| RegressionTestReport}` |
| GET /agents | `[{name, target, description, variables: {name: {type, default, choices?}}, live_allowed: bool}]` agents registered in faultline.yaml or built in |
| POST /replays `{trace, mode, agent?, changes?: {}, tool_overrides?: {name: value}}` | `{run: ReplayRun, report: DivergenceReport \| null}` mode is playback, fixture or counterfactual; live is CLI only |
| GET /replays?limit | `[{id, created_at, run: ReplayRun}]` |
| POST /evaluate `{trace, rules: []}` | `EvaluationResult` |
| GET /rules | `[{name, signature, doc}]` |
| GET /datasets | `[{name, created_at, description, items}]` |
| GET /datasets/{name} | `{name, description, items: [{id, input, expected, rules, metadata}]}` |
| GET /experiments | `[{id, created_at, name, status, variants: string[], tasks, trials}]` |
| GET /experiments/{id} | `ExperimentReport` |
| GET /settings | `{home, project, database, policy: CapturePolicy, stats, retention, server: {host, port, remote}, offline}` |
| POST /maintenance/prune `{older_than_days?, keep_last?, dry_run}` | `{deleted}` |

`Overview` = `{window_days, traces, success_rate: {value, n} | null, unknown_outcomes, errors, tokens, cost_usd, cost_missing: number,
latency_ms: {p50, p95} | null, daily: [{date, success, failure, unknown, cost_usd}], failure_categories: [{category, count}],
divergence_categories: [{category, count}], recent_experiments: [...as /experiments], recent_reports: ReportRow[], recent_traces: TraceRow[]}`

`RegressionTestReport` = `{name, passed, status: "passed"|"failed"|"invalid"|"error", trace_id, baseline_id, evaluation: EvaluationResult|null,
divergence: DivergenceReport|null, replay: ReplayRun|null, message, duration_ms}`

`ExperimentReport` = `{id, name, status, seed, trials, tasks: string[], variants: [VariantSummary], comparisons: [Comparison],
runs: [{variant, task, trial, trace_id, success: bool|null, error, duration_ms, tool_calls, tokens, cost_usd}], notes: string[]}`

`VariantSummary` = `{name, config, metrics: {metric_name: Metric}, failures: {category: count}}` with
`Metric` = `{value: number|null, low: number|null, high: number|null, n: number, source: "measured"|"provider"|"estimated"|"mixed"|"missing", unit: string|null}`.
Metric names: success_rate, first_attempt_success, pass_at_k, tool_calls, redundant_tool_calls, input_tokens, output_tokens,
cached_tokens, cost_usd, cost_per_success, latency_p50, latency_p95, latency_p99, recovery_rate, outcome_variance.

`Comparison` = `{baseline, candidate, metric, difference, low, high, effect_size, effect_name, p_value, test, n_pairs,
verdict: "better"|"worse"|"no_evidence"|"inconclusive", note, regressions: string[], fixes: string[]}`
