import { Link, useParams } from "react-router";
import { ComparisonView } from "../compare/ComparisonView";
import { useReport } from "../lib/api";
import { duration, whenFull } from "../lib/format";
import type { DivergenceReport, RegressionTestReport } from "../lib/types";
import { buttonClass, CopyButton, ErrorState, Notice, Page, Section, Skeleton, VerdictMark } from "../ui/primitives";
import { ReplayResult } from "../ui/replay";
import { RuleResults } from "../ui/rules";

export default function ReportPage() {
  const { id = "" } = useParams();
  const q = useReport(id);
  if (q.error && !q.data) return <Page title="Report"><ErrorState error={q.error} retry={() => void q.refetch()} /></Page>;
  if (!q.data) return <Page title="Report"><Skeleton rows={14} /></Page>;
  const { row, data } = q.data;
  const actions = (
    <>
      <span className="text-sm text-ink-3">Saved {whenFull(row.created_at)}</span>
      <CopyButton label="Copy link" text={window.location.href} />
    </>
  );
  if (row.kind === "comparison") return <ComparisonView key={id} report={data as DivergenceReport} actions={actions} />;
  return <TestReport t={data as RegressionTestReport} actions={actions} />;
}

const MEANING: Record<RegressionTestReport["status"], string> = {
  passed: "The agent still behaves as recorded.",
  failed: "The agent no longer meets what this test requires.",
  invalid: "The replay could not be compared with the recording, so this is neither a pass nor a fail.",
  error: "The test itself did not run to the end.",
};

function TestReport({ t, actions }: { t: RegressionTestReport; actions: React.ReactNode }) {
  return (
    <>
      <Page wide title={t.name} actions={actions} lede={<span className="flex flex-wrap items-center gap-x-4"><VerdictMark value={t.status} />{MEANING[t.status]}</span>}>
        {t.message && <Notice tone={t.status === "passed" ? "ink" : t.status === "invalid" ? "warn" : "bad"} title={t.status === "passed" ? "Note" : "What happened"}>{t.message}</Notice>}
        <p className="mb-8 flex flex-wrap gap-3 text-sm">
          {t.trace_id && <Link className={buttonClass()} to={`/traces/${t.trace_id}`}>Open the tested run</Link>}
          {t.baseline_id && <Link className={buttonClass()} to={`/traces/${t.baseline_id}`}>Open the baseline</Link>}
          <span className="self-center text-ink-3">Took {duration(t.duration_ms)}</span>
        </p>
        {t.evaluation && <Section title="Rules"><RuleResults e={t.evaluation} /></Section>}
        {t.replay && <Section title="Replay"><ReplayResult run={t.replay} /></Section>}
      </Page>
      {t.divergence && <div className="border-t border-line-strong px-4 pt-8 md:px-8"><ComparisonView embedded report={t.divergence} /></div>}
    </>
  );
}
