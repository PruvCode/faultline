import { ArrowLeftRight } from "lucide-react";
import { useSearchParams } from "react-router";
import { Link } from "react-router";
import { useReports, useTraces } from "../lib/api";
import { Button, buttonClass, cx, Empty, Load, Page, Section } from "../ui/primitives";
import { ReportTable } from "../ui/reports";
import { TracePicker } from "../ui/traces";

export default function CompareStartPage() {
  const [params, setParams] = useSearchParams();
  const baseline = params.get("baseline") ?? "";
  const candidate = params.get("candidate") ?? "";
  const set = (next: Record<string, string>) => setParams((p) => { for (const [k, v] of Object.entries(next)) if (v) p.set(k, v); else p.delete(k); return p; }, { replace: true });
  const any = useTraces({}, 1);
  const reports = useReports("comparison");
  const ready = baseline && candidate && baseline !== candidate;
  if (any.data?.pages[0]?.items.length === 0) {
    return (
      <Page title="Compare">
        <Empty title="You need two runs to compare" command="faultline demo">Record a run that worked and one that did not. The demo gives you both.</Empty>
      </Page>
    );
  }
  return (
    <Page title="Compare" lede="Choose a run that worked and one that did not. The comparison shows the first step where they meaningfully part.">
      <div className="mb-10 grid items-end gap-3 md:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)_auto]">
        <TracePicker label="Baseline, the run to trust" value={baseline} outcome="success" exclude={candidate} onChange={(v) => set({ baseline: v })} />
        <Button aria-label="Swap baseline and candidate" className="md:mb-3" disabled={!baseline && !candidate} onClick={() => set({ baseline: candidate, candidate: baseline })}><ArrowLeftRight aria-hidden size={14} /></Button>
        <TracePicker label="Candidate, the run to question" value={candidate} exclude={baseline} onChange={(v) => set({ candidate: v })} />
        {ready ? <Link className={cx(buttonClass("primary"), "md:mb-3")} to={`/compare/${baseline}/${candidate}`}>Compare runs</Link> : <Button variant="primary" className="md:mb-3" disabled>Compare runs</Button>}
      </div>
      <Section title="Saved comparisons">
        <Load query={reports}>
          {(r) => r.length ? <ReportTable items={r} /> : <Empty title="No comparison saved yet">Open a comparison and choose Save report to keep it here.</Empty>}
        </Load>
      </Section>
    </Page>
  );
}
