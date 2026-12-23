// Mirrors docs/api.md, core/models.py, core/reports.py and storage/store.py. `Json` is untrusted trace content.

export type Json = unknown;

export type SpanKind =
  | "task" | "agent" | "tool" | "llm" | "retrieval" | "memory_read" | "memory_write" | "handoff" | "state" | "custom";
export type Status = "running" | "ok" | "error" | "interrupted";
export type OutcomeStatus = "success" | "failure" | "unknown";
export type Confidence = "low" | "medium" | "high";
export type Severity = "info" | "low" | "medium" | "high" | "critical";

export interface Outcome {
  status: OutcomeStatus;
  detail: string | null;
  source: "asserted" | "exception" | "rules" | "imported" | "none";
}
export interface ErrorInfo {
  type: string;
  message: string;
  category: string;
  handled: boolean | null;
}
export interface TraceRow {
  trace_id: string;
  project: string;
  name: string;
  label: string | null;
  session_id: string | null;
  experiment_id: string | null;
  replay_of: string | null;
  status: Status;
  outcome: OutcomeStatus;
  outcome_detail: string | null;
  started_at: number;
  duration_ms: number | null;
  span_count: number;
  tool_calls: number;
  llm_calls: number;
  error_count: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  dropped_events: number;
  tags: string[];
}
export interface Trace {
  schema_version: number;
  trace_id: string;
  project: string;
  name: string;
  label: string | null;
  session_id: string | null;
  experiment_id: string | null;
  started_at: number;
  ended_at: number | null;
  duration_ms: number | null;
  status: Status;
  outcome: Outcome;
  input: Json;
  output: Json;
  environment: Record<string, Json>;
  metadata: Record<string, Json>;
  tags: string[];
  dropped_events: number;
  replay_of: string | null;
}
export interface Totals {
  spans: number;
  tool_calls: number;
  llm_calls: number;
  errors: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  reasoning_tokens: number | null;
  cost_usd: number | null;
  cost_source: "provider" | "estimated" | "mixed" | "missing";
}
export interface Usage {
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  reasoning_tokens: number | null;
}
export interface Span {
  span_id: string;
  trace_id: string;
  parent_id: string | null;
  kind: SpanKind;
  name: string;
  start_seq: number;
  end_seq: number | null;
  started_at: number;
  duration_ms: number | null;
  status: Status;
  input: Json;
  output: Json;
  output_fidelity: "exact" | "typed" | "lossy";
  streamed: boolean;
  error: ErrorInfo | null;
  model: { provider: string | null; model: string | null; config: Record<string, Json>; prompt_version: string | null } | null;
  usage: Usage | null;
  cost: { usd: number | null; source: "provider" | "estimated" | "missing" } | null;
  side_effect: boolean;
  attempt: number;
  depends_on: string[];
  attributes: Record<string, Json>;
  events: { seq: number; name: string; mono_ns: number; data: Json }[];
}

export interface TraceDetail { row: TraceRow; trace: Trace; totals: Totals; problems: string[] }
export interface TracePage { items: TraceRow[]; next_cursor: string | null }
export interface SpanPage { items: Span[]; total: number }

export interface GraphNode {
  id: string;
  kind: SpanKind;
  name: string;
  status: Status;
  side_effect: boolean;
  parent_id: string | null;
  lane: number | string | null;
  start_ms: number | null;
  duration_ms: number | null;
}
export type EdgeType = "sequence" | "data" | "declared" | "handoff" | "nested";
export interface Graph {
  nodes: GraphNode[];
  edges: { source: string; target: string; type: EdgeType }[];
  truncated: boolean;
}

export interface Finding {
  detector: string;
  severity: Severity;
  title: string;
  explanation: string;
  evidence: string[];
  span_ids: string[];
  confidence: Confidence;
  remediation: string;
  limitations: string;
}
export interface RuleResult {
  rule: string;
  status: "pass" | "fail" | "unknown" | "error";
  message: string;
  expected: Json;
  measured: Json;
  span_ids: string[];
}
export interface EvaluationResult { trace_id: string; passed: boolean; results: RuleResult[] }

export interface FieldDiff {
  path: string;
  op: "changed" | "added" | "removed";
  baseline: Json;
  candidate: Json;
  note: string | null;
}
export interface Operation {
  index: number;
  span_id: string;
  kind: SpanKind;
  name: string;
  scope: string[];
  status: Status;
  attempt: number;
  side_effect: boolean;
  parallel_group: number | null;
  input: Json;
  output: Json;
  error: ErrorInfo | null;
  model: string | null;
  tokens: number | null;
  cost_usd: number | null;
  duration_ms: number | null;
}
export type Relation = "same" | "equivalent" | "changed" | "removed" | "added" | "moved";
export interface AlignedRow {
  row: number;
  relation: Relation;
  baseline: Operation | null;
  candidate: Operation | null;
  moved_to: number | null;
  input_diffs: FieldDiff[];
  output_diffs: FieldDiff[];
  divergence_ids: string[];
  affected: boolean;
}
export type EvidenceKind = "rule" | "diff" | "propagation" | "outcome" | "intervention" | "similarity" | "note";
export type Significance = "meaningful" | "uncertain" | "benign";
export interface Divergence {
  id: string;
  category: string;
  row: number | null;
  title: string;
  explanation: string;
  significance: Significance;
  confidence: Confidence;
  baseline_span: string | null;
  candidate_span: string | null;
  diffs: FieldDiff[];
  evidence: { kind: EvidenceKind; text: string; span_ids: string[] }[];
  score: number;
}
export type OriginBasis = "temporal" | "dependency" | "rule" | "intervention";
export interface Intervention {
  divergence_id: string;
  description: string;
  outcome_before: string;
  outcome_after: string;
  supports_cause: boolean | null;
  detail: string | null;
}
export interface SideTotals {
  outcome: Outcome;
  output: Json;
  operations: number;
  tool_calls: number;
  llm_calls: number;
  tokens: number | null;
  cost_usd: number | null;
  duration_ms: number | null;
}
export interface DivergenceReport {
  id: string | null;
  baseline_id: string;
  candidate_id: string;
  task: string;
  verdict: "identical" | "equivalent" | "diverged" | "inconclusive";
  outcome_changed: boolean | null;
  earliest_observable: string | null;
  first_meaningful: string | null;
  divergences: Divergence[];
  ranking: string[];
  origin: { divergence_id: string; basis: OriginBasis; statement: string } | null;
  affected: number[];
  alternatives: string[];
  confidence: Confidence;
  confidence_reasons: string[];
  interventions: Intervention[];
  remediation: string | null;
  summary: string;
  baseline: SideTotals;
  candidate: SideTotals;
  rows: AlignedRow[];
  stats: { baseline_ops: number; candidate_ops: number; strategy: string; cells: number; elapsed_ms: number; approximate: boolean };
  warnings: string[];
}

export interface ReportRow {
  id: string;
  created_at: number | string;
  kind: "comparison" | "regression_test";
  verdict: string;
  baseline_id: string | null;
  candidate_id: string | null;
  title: string;
}
export type ReplayMode = "playback" | "fixture" | "counterfactual" | "live";
export interface ReplayRun {
  id: string | null;
  mode: ReplayMode;
  source_trace_id: string;
  result_trace_id: string | null;
  status: "completed" | "agent_error" | "invalid" | "limit_exceeded";
  comparability: "comparable" | "degraded" | "incomparable";
  guarantee: "recorded" | "reproducible_orchestration" | "controlled" | "stochastic";
  reasons: string[];
  changes: Record<string, Json>;
  matches: {
    span_id: string;
    name: string;
    kind: SpanKind;
    how: "exact" | "canonical" | "override" | "live" | "unmatched" | "blocked";
    fixture_span_id: string | null;
    note: string | null;
  }[];
  unused_fixtures: string[];
  error: string | null;
  output: Json;
  duration_ms: number;
}
export interface RegressionTestReport {
  name: string;
  passed: boolean;
  status: "passed" | "failed" | "invalid" | "error";
  trace_id: string | null;
  baseline_id: string | null;
  evaluation: EvaluationResult | null;
  divergence: DivergenceReport | null;
  replay: ReplayRun | null;
  message: string | null;
  duration_ms: number | null;
}
export type StoredReport =
  | { row: ReportRow & { kind: "comparison" }; data: DivergenceReport }
  | { row: ReportRow & { kind: "regression_test" }; data: RegressionTestReport };

export interface AgentVariable { type: string; default: Json; choices?: Json[] | null }
export interface AgentInfo {
  name: string;
  target: string;
  description: string | null;
  variables: Record<string, AgentVariable>;
  live_allowed: boolean;
}

export interface ExperimentRow {
  id: string;
  created_at: number | string;
  name: string;
  status: string;
  variants: string[];
  tasks: number;
  trials: number;
}
export type MetricSource = "measured" | "provider" | "estimated" | "mixed" | "missing";
export interface Metric { value: number | null; low: number | null; high: number | null; n: number; source: MetricSource; unit: string | null }
export interface VariantSummary {
  name: string;
  config: Record<string, Json>;
  metrics: Record<string, Metric>;
  failures: Record<string, number>;
}
export interface MetricComparison {
  baseline: string;
  candidate: string;
  metric: string;
  difference: number | null;
  low: number | null;
  high: number | null;
  effect_size: number | null;
  effect_name: string | null;
  p_value: number | null;
  test: string | null;
  n_pairs: number;
  verdict: "better" | "worse" | "no_evidence" | "inconclusive";
  note: string | null;
  regressions: string[];
  fixes: string[];
}
export interface ExperimentRun {
  variant: string;
  task: string;
  trial: number;
  trace_id: string | null;
  success: boolean | null;
  error: string | null;
  duration_ms: number | null;
  tool_calls: number | null;
  tokens: number | null;
  cost_usd: number | null;
}
export interface ExperimentReport {
  id: string;
  name: string;
  status: string;
  seed: number | null;
  trials: number;
  tasks: string[];
  variants: VariantSummary[];
  comparisons: MetricComparison[];
  runs: ExperimentRun[];
  notes: string[];
}

export interface Overview {
  window_days: number;
  traces: number;
  success_rate: { value: number; n: number } | null;
  unknown_outcomes: number;
  errors: number;
  tokens: number | null;
  cost_usd: number | null;
  cost_missing: number;
  latency_ms: { p50: number; p95: number } | null;
  daily: { date: string; success: number; failure: number; unknown: number; cost_usd: number | null }[];
  failure_categories: { category: string; count: number }[];
  divergence_categories: { category: string; count: number }[];
  recent_experiments: ExperimentRow[];
  recent_reports: ReportRow[];
  recent_traces: TraceRow[];
}
export interface DatasetRow { name: string; created_at: number | string; description: string | null; items: number }
export interface Dataset {
  name: string;
  description: string | null;
  items: { id: string; input: Json; expected: Json; rules: Json[]; metadata: Record<string, Json> | null }[];
}
export interface Settings {
  home: string;
  project: string;
  database: string;
  policy: Record<string, Json>;
  stats: Record<string, Json>;
  retention: Json;
  server: { host: string; port: number; remote: boolean };
  offline: boolean;
}
export interface Health { status: string; version: string; project: string; home: string; offline: boolean }
export interface Diagnosis {
  trace_id: string;
  findings: Finding[];
  evaluations: EvaluationResult[];
  comparisons: ReportRow[];
}
