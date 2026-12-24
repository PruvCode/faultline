import { ChevronsDown, ChevronsUp, Equal, OctagonAlert, type LucideIcon } from "lucide-react";
import { Link, useParams } from "react-router";
import { BASIS, step } from "../compare/model";
import { useDiagnosis, useReport, useSpans, useTrace } from "../lib/api";
import { plural, sentence, shortId } from "../lib/format";
import type { DivergenceReport, Finding, Severity, Span } from "../lib/types";
import { KindIcon } from "../ui/kinds";
import { buttonClass, ConfidenceMark, cx, Empty, ErrorState, Load, Notice, Page, Section, Skeleton } from "../ui/primitives";
import { RuleResults } from "../ui/rules";
import { TraceState } from "../ui/traces";

const SEVERITY: Record<Severity, { Icon: LucideIcon; className: string }> = {
  critical: { Icon: OctagonAlert, className: "text-bad" }, high: { Icon: ChevronsUp, className: "text-bad" }, medium: { Icon: Equal, className: "text-warn" },
  low: { Icon: ChevronsDown, className: "text-ink-2" }, info: { Icon: ChevronsDown, className: "text-ink-3" },
};
const ORDER: Severity[] = ["critical", "high", "medium", "low", "info"];

export default function FailurePage() {
  const { id = "" } = useParams();
  const trace = useTrace(id);
  const diagnosis = useDiagnosis(id);
  const spans = useSpans(id, false);
  const byId = new Map(spans.data?.pages.flatMap((p) => p.items).map((s) => [s.span_id, s]));
  // The run is only the suspect in comparisons where it is the candidate.
  const comparison = diagnosis.data?.comparisons.find((c) => c.candidate_id === diagnosis.data.trace_id);
  const report = useReport(comparison?.id);

  if (trace.error && !trace.data) return <Page title="Failure"><ErrorState error={trace.error} retry={() => void trace.refetch()} /></Page>;
  if (!trace.data) return <Page title="Failure"><Skeleton rows={10} /></Page>;
  const t = trace.data.trace;
  return (
    <Page title={t.name}
      lede={<span className="flex flex-wrap items-center gap-x-4 gap-y-1"><TraceState t={trace.data.row} />{t.outcome.detail && <span className="[overflow-wrap:anywhere]">{t.outcome.detail}</span>}<span className="mono text-sm text-ink-3">{shortId(t.trace_id)}</span></span>}
      actions={
        <>
          <Link className={buttonClass()} to={`/traces/${id}`}>Timeline</Link>
          <Link className={buttonClass()} to={`/replay?trace=${id}`}>Replay</Link>
          <Link className={buttonClass(comparison ? "plain" : "primary")} to={`/compare?candidate=${id}`}>Compare with another run</Link>
        </>
      }>
      {t.status === "running" && <Notice tone="ink" title="This run is still going">Findings may change when it ends.</Notice>}
      {t.status === "interrupted" && <Notice tone="warn" title="This run was interrupted">Findings cover only what was recorded before it stopped.</Notice>}
      <Section title="Suspected origin">
        {comparison ? (
          <Load query={report} rows={4}>
            {(r) => r.row.kind === "comparison" ? <Origin report={r.data as DivergenceReport} href={`/reports/${encodeURIComponent(comparison.id)}`} /> : null}
          </Load>
        ) : diagnosis.data ? (
          <Empty title="No comparison saved for this run" action={<Link className={buttonClass("primary")} to={`/compare?candidate=${id}`}>Choose a baseline</Link>}>
            An origin can only be suggested by comparing this run with one that worked.
          </Empty>
        ) : diagnosis.error ? null : <Skeleton rows={3} />}
      </Section>
      <Load query={diagnosis} rows={8}>
        {(d) => (
          <>
            <Section title={`Findings${d.findings.length ? ` (${d.findings.length})` : ""}`}>
              {d.findings.length ? (
                <ol className="border-t border-line-strong">
                  {[...d.findings].sort((a, b) => ORDER.indexOf(a.severity) - ORDER.indexOf(b.severity)).map((f, i) => <FindingItem key={i} f={f} trace={id} spans={byId} />)}
                </ol>
              ) : <p className="text-ink-2">No detector recognised a known failure pattern. That does not mean nothing went wrong.</p>}
            </Section>
            {d.evaluations.map((e, i) => <Section key={i} title="Rules" aside={e.passed ? "all passed" : "not all passed"}><RuleResults e={e} /></Section>)}
          </>
        )}
      </Load>
    </Page>
  );
}

function Origin({ report, href }: { report: DivergenceReport; href: string }) {
  const by = new Map(report.divergences.map((d) => [d.id, d]));
  const d = by.get(report.origin?.divergence_id ?? report.first_meaningful ?? "");
  if (!d) return <p className="text-ink-2">The saved comparison found no meaningful difference. <Link className="link" to={href}>Open it</Link></p>;
  const affected = report.rows.filter((r) => report.affected.includes(r.row));
  return (
    <div className="border-l-4 border-fault-fill pl-4">
      <h3 className="text-lg font-semibold [overflow-wrap:anywhere]">{d.title}</h3>
      <p className="mt-0.5 flex flex-wrap items-center gap-x-4 text-sm text-ink-2">{d.row !== null && sentence(step(d.row))}<ConfidenceMark level={report.confidence} /></p>
      <p className="mt-2 max-w-[76ch] text-ink-2 [overflow-wrap:anywhere]">{report.origin?.statement ?? d.explanation}</p>
      {report.origin && <p className="mt-1 max-w-[76ch] text-sm text-ink-3">{BASIS[report.origin.basis].label}. {BASIS[report.origin.basis].caveat}</p>}
      <div className="mt-4 grid gap-x-10 gap-y-4 text-sm md:grid-cols-2">
        <div>
          <h4 className="font-semibold">Affected steps</h4>
          {affected.length ? (
            <ul className="mt-1 space-y-0.5">
              {affected.slice(0, 8).map((r) => {
                const op = r.candidate ?? r.baseline!;
                return <li key={r.row} className="flex items-center gap-2"><span className="num w-6 text-right text-ink-3">{r.row + 1}</span><KindIcon kind={op.kind} /><span className="mono truncate">{op.name}</span>{!r.candidate && <span className="text-ink-3">not executed</span>}</li>;
              })}
              {affected.length > 8 && <li className="text-ink-3">and {plural(affected.length - 8, "more step")}</li>}
            </ul>
          ) : <p className="text-ink-2">None found.</p>}
        </div>
        <div>
          <h4 className="font-semibold">Other explanations</h4>
          {report.alternatives.length ? <ul className="mt-1 list-disc space-y-1 pl-4 text-ink-2">{report.alternatives.map((a, i) => <li key={i} className="[overflow-wrap:anywhere]">{by.get(a)?.title ?? a}</li>)}</ul> : <p className="text-ink-2">None were found.</p>}
        </div>
      </div>
      <Link className={`${buttonClass("primary")} mt-4`} to={href}>Open the comparison</Link>
    </div>
  );
}

function FindingItem({ f, trace, spans }: { f: Finding; trace: string; spans: Map<string, Span> }) {
  const s = SEVERITY[f.severity] ?? SEVERITY.info;
  return (
    <li className="grid gap-x-6 gap-y-2 border-b border-line py-4 md:grid-cols-[8.5rem_minmax(0,1fr)]">
      <div className="text-sm">
        <p className={cx("flex items-center gap-1.5 font-semibold", s.className)}><s.Icon aria-hidden size={15} strokeWidth={2.25} />{sentence(f.severity)}</p>
        <p className="mono mt-1 text-xs text-ink-3">{f.detector}</p>
      </div>
      <div className="min-w-0 max-w-[80ch] [overflow-wrap:anywhere]">
        <h3 className="font-semibold">{f.title}</h3>
        <p className="mt-0.5 text-ink-2">{f.explanation}</p>
        {f.evidence.length > 0 && <ul className="mt-2 list-disc space-y-0.5 pl-4 text-sm">{f.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
        {f.span_ids.length > 0 && (
          <p className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
            <span className="text-ink-3">Steps</span>
            {f.span_ids.slice(0, 8).map((x) => <Link key={x} className="link mono" to={`/traces/${trace}?span=${x}`}>{spans.get(x)?.name ?? shortId(x)}</Link>)}
            {f.span_ids.length > 8 && <span className="text-ink-3">and {f.span_ids.length - 8} more</span>}
          </p>
        )}
        {f.remediation && <p className="mt-2 text-sm"><span className="font-semibold">What to try.</span> {f.remediation}</p>}
        <p className="mt-2 flex flex-wrap items-center gap-x-4 text-sm"><ConfidenceMark level={f.confidence} />{f.limitations && <span className="text-ink-3">{f.limitations}</span>}</p>
      </div>
    </li>
  );
}
