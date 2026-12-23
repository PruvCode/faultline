import { Check, CircleHelp, X } from "lucide-react";
import { Link, useParams } from "react-router";
import { useExperiment } from "../lib/api";
import { count, duration, percent, plural, preview, sentence, usd, words } from "../lib/format";
import type { ExperimentReport, ExperimentRun, Metric, MetricComparison } from "../lib/types";
import { cx, Load, Notice, Page, Section, VerdictMark } from "../ui/primitives";

const RATES = new Set(["success_rate", "first_attempt_success", "pass_at_k", "recovery_rate"]);
const METRICS = ["success_rate", "first_attempt_success", "pass_at_k", "recovery_rate", "outcome_variance", "tool_calls", "redundant_tool_calls", "input_tokens", "output_tokens", "cached_tokens", "cost_usd", "cost_per_success", "latency_p50", "latency_p95", "latency_p99"];
const SOURCE: Record<Metric["source"], string> = { measured: "measured", provider: "from provider", estimated: "estimated", mixed: "partly estimated", missing: "not reported" };

function show(metric: string, v: number | null, signed = false): string {
  if (v === null) return "not reported";
  const sign = signed && v > 0 ? "+" : "";
  if (RATES.has(metric)) return `${sign}${signed ? `${(v * 100).toFixed(0)} pts` : percent(v)}`;
  if (metric.startsWith("cost")) return sign + usd(v);
  if (metric.startsWith("latency") || metric.includes("duration")) return sign + duration(v);
  return sign + (Number.isInteger(v) ? count(v) : v.toFixed(Math.abs(v) < 1 ? 3 : 1));
}
const label = (m: string) => ({ latency_p50: "Latency, median", latency_p95: "Latency, 95th", latency_p99: "Latency, 99th", cost_per_success: "Cost per success" })[m] ?? sentence(m);

/** Point estimate and its interval on a scale shared by the row. */
function Interval({ v, low, high, min, max, zero }: { v: number; low: number | null; high: number | null; min: number; max: number; zero?: boolean }) {
  const x = (n: number) => (max === min ? 50 : 4 + ((n - min) / (max - min)) * 92);
  return (
    <svg aria-hidden viewBox="0 0 100 12" preserveAspectRatio="none" className="mt-1 h-3 w-full max-w-44 overflow-visible">
      <line x1="0" x2="100" y1="6" y2="6" stroke="var(--line)" vectorEffect="non-scaling-stroke" />
      {zero && <line x1={x(0)} x2={x(0)} y1="0" y2="12" stroke="var(--line-strong)" vectorEffect="non-scaling-stroke" />}
      {low !== null && high !== null && <line x1={x(low)} x2={x(high)} y1="6" y2="6" stroke="var(--ink-3)" strokeWidth="2" vectorEffect="non-scaling-stroke" />}
      <line x1={x(v)} x2={x(v)} y1="6" y2="6.01" stroke="var(--ink)" strokeWidth="8" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

export default function ExperimentPage() {
  const { id = "" } = useParams();
  const q = useExperiment(id);
  return (
    <Page wide title={q.data?.name ?? "Experiment"}
      lede={q.data && <span className="flex flex-wrap items-center gap-x-4"><VerdictMark value={q.data.status} />{plural(q.data.tasks.length, "task")}, {plural(q.data.trials, "trial")} each, {plural(q.data.variants.length, "variant")}{q.data.seed !== null && <span className="text-ink-3">seed {q.data.seed}</span>}</span>}>
      <Load query={q} rows={14}>
        {(x) => (
          <>
            {x.status === "running" && <Notice tone="ink" title="This experiment is still running">Numbers will change as runs finish.</Notice>}
            {x.notes.length > 0 && <Notice tone="ink" title="Read this first"><ul>{x.notes.map((n, i) => <li key={i}>{n}</li>)}</ul></Notice>}
            <Comparisons x={x} />
            <Matrix x={x} />
            <Metrics x={x} />
          </>
        )}
      </Load>
    </Page>
  );
}

function Comparisons({ x }: { x: ExperimentReport }) {
  if (!x.comparisons.length) return null;
  const scale = new Map<string, number>();
  for (const c of x.comparisons) scale.set(c.metric, Math.max(scale.get(c.metric) ?? 0, ...[c.difference, c.low, c.high].map((n) => Math.abs(n ?? 0))));
  return (
    <Section title="Paired comparisons" aside="difference with its 95% interval; the tick marks zero">
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label="Paired comparisons table">
        <table className="table min-w-[760px]">
          <thead><tr><th scope="col">Variant</th><th scope="col">Metric</th><th scope="col">Difference</th><th scope="col">Verdict</th><th scope="col">Evidence</th><th scope="col">Tasks that changed</th></tr></thead>
          <tbody>
            {x.comparisons.map((c, i) => {
              const m = scale.get(c.metric) || 1;
              return (
                <tr key={i}>
                  <td><span className="font-medium">{c.candidate}</span><span className="block text-xs text-ink-3">against {c.baseline}</span></td>
                  <td>{label(c.metric)}</td>
                  <td className="num w-52">
                    {c.difference === null ? <span className="text-ink-3">not reported</span> : (
                      <>
                        <span className="font-semibold">{show(c.metric, c.difference, true)}</span>
                        {c.low !== null && c.high !== null && <span className="ml-2 text-xs text-ink-3">{show(c.metric, c.low, true)} to {show(c.metric, c.high, true)}</span>}
                        <Interval v={c.difference} low={c.low} high={c.high} min={-m} max={m} zero />
                      </>
                    )}
                  </td>
                  <td><Verdict v={c.verdict} />{c.note && <span className="block max-w-60 text-xs text-ink-3">{c.note}</span>}</td>
                  <td className="num text-xs text-ink-2">
                    {plural(c.n_pairs, "pair")}
                    {c.p_value !== null && <span className="block">p {c.p_value < 0.001 ? "< 0.001" : `= ${c.p_value.toFixed(3)}`}{c.test && `, ${words(c.test)}`}</span>}
                    {c.effect_size !== null && <span className="block">{c.effect_name ? sentence(c.effect_name) : "Effect"} {c.effect_size.toFixed(2)}</span>}
                  </td>
                  <td className="max-w-64 text-xs">
                    {c.regressions.length > 0 && <p className="text-bad">Broke {c.regressions.slice(0, 5).join(", ")}{c.regressions.length > 5 && ` and ${c.regressions.length - 5} more`}</p>}
                    {c.fixes.length > 0 && <p className="text-good">Fixed {c.fixes.slice(0, 5).join(", ")}{c.fixes.length > 5 && ` and ${c.fixes.length - 5} more`}</p>}
                    {!c.regressions.length && !c.fixes.length && <span className="text-ink-3">none</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Section>
  );
}
const Verdict = ({ v }: { v: MetricComparison["verdict"] }) => v === "no_evidence" ? <span className="text-ink-2">No evidence of a difference</span> : <VerdictMark value={v} />;

function Matrix({ x }: { x: ExperimentReport }) {
  const cell = new Map<string, ExperimentRun[]>();
  for (const r of x.runs) cell.set(`${r.task}\0${r.variant}`, [...(cell.get(`${r.task}\0${r.variant}`) ?? []), r]);
  if (!x.runs.length) return null;
  return (
    <Section title="Every task, every variant" aside="each mark is one trial; choose one to open its trace">
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label="Task matrix">
        <table className="table">
          <thead><tr><th scope="col">Task</th>{x.variants.map((v) => <th scope="col" key={v.name}>{v.name}</th>)}<th scope="col" className="!pr-0 text-right">Success against failure</th></tr></thead>
          <tbody>
            {x.tasks.map((task) => {
              const runs = x.variants.flatMap((v) => cell.get(`${task}\0${v.name}`) ?? []);
              const good = runs.find((r) => r.success === true && r.trace_id);
              const bad = runs.find((r) => r.success === false && r.trace_id && r.variant !== good?.variant) ?? runs.find((r) => r.success === false && r.trace_id);
              return (
                <tr key={task}>
                  <th scope="row" className="mono !text-sm !font-normal !text-ink">{task}</th>
                  {x.variants.map((v) => (
                    <td key={v.name}><span className="flex flex-wrap gap-1">{(cell.get(`${task}\0${v.name}`) ?? []).map((r) => <Trial key={r.trial} r={r} />)}</span></td>
                  ))}
                  <td className="whitespace-nowrap !pr-0 text-right text-sm">{good && bad ? <Link className="link" to={`/compare/${good.trace_id}/${bad.trace_id}`}>Compare</Link> : <span className="text-ink-3">no such pair</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function Trial({ r }: { r: ExperimentRun }) {
  const [Icon, word, tone] = r.success === true ? [Check, "succeeded", "border-line-strong text-good"] as const : r.success === false ? [X, "failed", "border-bad bg-bad-wash text-bad"] as const : [CircleHelp, "no outcome", "border-dashed border-line-strong text-ink-3"] as const;
  const text = `${r.variant}, ${r.task}, trial ${r.trial + 1}: ${word}${r.error ? `, ${preview(r.error, 120)}` : ""}`;
  const cls = cx("flex size-6 items-center justify-center rounded-sm border", tone);
  const icon = <Icon aria-hidden size={14} strokeWidth={2.75} />;
  return r.trace_id ? <Link to={`/traces/${r.trace_id}`} aria-label={text} title={text} className={cx(cls, "hover:bg-raised")}>{icon}</Link> : <span role="img" aria-label={text} title={text} className={cls}>{icon}</span>;
}

function Metrics({ x }: { x: ExperimentReport }) {
  const names = [...new Set([...METRICS, ...x.variants.flatMap((v) => Object.keys(v.metrics))])].filter((m) => x.variants.some((v) => v.metrics[m]));
  const failures = [...new Set(x.variants.flatMap((v) => Object.keys(v.failures)))];
  return (
    <Section title="Metrics by variant" aside="value, 95% interval, and where the number comes from">
      <div className="overflow-x-auto" tabIndex={0} role="group" aria-label="Metrics table">
        <table className="table">
          <thead>
            <tr><th scope="col">Metric</th>{x.variants.map((v) => <th scope="col" key={v.name} className="min-w-44"><span className="text-sm font-semibold text-ink">{v.name}</span>{Object.keys(v.config).length > 0 && <span className="mono block max-w-72 truncate font-normal" title={preview(v.config, 800)}>{preview(v.config, 80)}</span>}</th>)}</tr>
          </thead>
          <tbody>
            {names.map((m) => {
              const nums = x.variants.flatMap((v) => { const k = v.metrics[m]; return k ? [k.value, k.low, k.high].filter((n): n is number => n !== null) : []; });
              const [min, max] = RATES.has(m) ? [0, 1] : [Math.min(...nums), Math.max(...nums)];
              return (
                <tr key={m}>
                  <th scope="row" className="!text-sm !font-normal !text-ink">{label(m)}</th>
                  {x.variants.map((v) => {
                    const k = v.metrics[m];
                    if (!k || k.value === null) return <td key={v.name} className="text-ink-3">not reported</td>;
                    return (
                      <td key={v.name} className="num">
                        <span className="font-semibold">{show(m, k.value)}</span>
                        <span className="ml-2 text-xs text-ink-3">{k.low !== null && k.high !== null && `${show(m, k.low)} to ${show(m, k.high)}`}</span>
                        <Interval v={k.value} low={k.low} high={k.high} min={min} max={max} />
                        <span className="text-xs text-ink-3">{SOURCE[k.source]}, n = {count(k.n)}</span>
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            {failures.map((f) => <tr key={f}><th scope="row" className="!text-sm !font-normal !text-ink">Failures: {words(f)}</th>{x.variants.map((v) => <td key={v.name} className="num">{v.failures[f] ?? 0}</td>)}</tr>)}
          </tbody>
        </table>
      </div>
    </Section>
  );
}
