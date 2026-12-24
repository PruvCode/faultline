import type { ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { useOverview } from "../lib/api";
import { count, duration, percent, plural, tokens, usd } from "../lib/format";
import { CategoryBars, DailyRuns } from "../ui/charts";
import { cx, Empty, Load, Page, Section } from "../ui/primitives";
import { ExperimentTable, ReportTable } from "../ui/reports";
import { TraceTable } from "../ui/traces";

function Stat({ label, value, note }: { label: string; value: string; note?: ReactNode }) {
  return (
    <div className="min-w-0 border-t border-line-strong pt-2">
      <dt className="text-sm text-ink-2">{label}</dt>
      <dd>
        <span className={cx("block font-semibold", value === "not reported" ? "text-lg text-ink-3" : "text-xl")}>{value}</span>
        <span className="text-xs text-ink-3">{note}</span>
      </dd>
    </div>
  );
}

export default function OverviewPage() {
  const [params, setParams] = useSearchParams();
  const days = Number(params.get("days")) || 30;
  const query = useOverview(days);
  const all = (to: string, text: string) => <Link to={to} className="link">{text}</Link>;
  return (
    <Page
      title="Overview"
      actions={
        <div role="group" aria-label="Time range" className="flex rounded-md border border-line-strong p-0.5">
          {[7, 30, 90].map((d) => (
            <button key={d} type="button" aria-pressed={days === d} onClick={() => setParams({ days: String(d) }, { replace: true })}
              className={cx("h-6.5 rounded-sm px-2.5 text-sm", days === d ? "bg-raised font-medium" : "text-ink-2 hover:text-ink")}>{d} days</button>
          ))}
        </div>
      }
    >
      <Load query={query} rows={12}>
        {(o) =>
          o.traces === 0 && !o.recent_traces.length ? (
            <Empty title="No agent runs recorded yet" command="faultline demo">
              Run the demo to record a working agent and a broken one, then compare them. It needs no API key and no network.
            </Empty>
          ) : (
            <div className={query.isPlaceholderData ? "opacity-60" : undefined}>
              <dl className="mb-10 grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-3 lg:grid-cols-6">
                <Stat label="Runs" value={count(o.traces)} note={o.errors ? `${plural(o.errors, "run")} with errors` : "none with errors"} />
                <Stat label="Success rate" value={o.success_rate ? percent(o.success_rate.value) : "not reported"}
                  note={o.success_rate ? `of ${plural(o.success_rate.n, "run")} with an outcome${o.unknown_outcomes ? `, ${count(o.unknown_outcomes)} unknown` : ""}` : "no run has an outcome"} />
                <Stat label="Latency, median" value={duration(o.latency_ms?.p50)} note="half of runs finish sooner" />
                <Stat label="Latency, 95th" value={duration(o.latency_ms?.p95)} note="19 of 20 finish sooner" />
                <Stat label="Tokens" value={tokens(o.tokens)} />
                <Stat label="Cost" value={usd(o.cost_usd)} note={o.cost_missing ? `not reported for ${plural(o.cost_missing, "run")}` : undefined} />
              </dl>
              <div className="grid gap-x-12 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
                <Section title="Runs per day">
                  {o.daily.length ? <DailyRuns daily={o.daily} /> : <p className="text-ink-3">No runs in the last {o.window_days} days.</p>}
                </Section>
                <div>
                  <Section title="Where runs part" aside="comparisons" className="mb-6">
                    {o.divergence_categories.length ? <CategoryBars items={o.divergence_categories.slice(0, 5)} unit="comparison" /> : (
                      <p className="text-sm text-ink-3">No saved comparison yet. {all("/compare", "Compare two runs")}</p>
                    )}
                  </Section>
                  <Section title="Errors in steps" aside="by type">
                    {o.failure_categories.length ? <CategoryBars items={o.failure_categories.slice(0, 5)} unit="error" /> : <p className="text-sm text-ink-3">No step raised an error in this window.</p>}
                  </Section>
                </div>
              </div>
              {o.recent_reports.length > 0 && <Section title="Recent reports" aside={all("/compare", "All comparisons")}><ReportTable items={o.recent_reports} /></Section>}
              <Section title="Recent traces" aside={all("/traces", "All traces")}><TraceTable compact items={o.recent_traces} /></Section>
              {o.recent_experiments.length > 0 && <Section title="Recent experiments" aside={all("/experiments", "All experiments")}><ExperimentTable items={o.recent_experiments} /></Section>}
            </div>
          )
        }
      </Load>
    </Page>
  );
}
