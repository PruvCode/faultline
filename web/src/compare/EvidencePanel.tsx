import { Check, CircleHelp, X } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { plural, sentence, words } from "../lib/format";
import type { Divergence, EvidenceKind } from "../lib/types";
import { Chip, ConfidenceMark, cx } from "../ui/primitives";
import { BASIS, step, type Index } from "./model";

const KINDS: Record<EvidenceKind, string> = {
  rule: "Rule", diff: "Difference", propagation: "Spread", outcome: "Outcome", intervention: "Intervention", similarity: "Similarity", note: "Note",
};

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-5">
      <h4 className="mb-1.5 text-sm font-semibold">{title}</h4>
      <div className="space-y-1.5 text-sm text-ink-2 [overflow-wrap:anywhere]">{children}</div>
    </section>
  );
}

export function EvidencePanel({ ix, selected, onSelect }: { ix: Index; selected: Divergence | null; onSelect: (id: string) => void }) {
  const { report } = ix;
  if (!selected) {
    return (
      <div className="text-sm text-ink-2">
        <h3 className="text-base font-semibold text-ink">Nothing to explain</h3>
        <p className="mt-1">No differences were found between these runs.</p>
        <Reasons ix={ix} />
      </div>
    );
  }
  const origin = report.origin?.divergence_id === selected.id ? report.origin : null;
  const isFault = selected.id === ix.fault?.id;
  const tests = report.interventions.filter((x) => x.divergence_id === selected.id);
  return (
    <div data-testid="evidence">
      <p className={cx("text-xs font-medium", isFault ? "text-fault" : "text-ink-3")}>
        {isFault ? "First meaningful divergence" : `${sentence(selected.significance)} difference`}{selected.row !== null && `, ${step(selected.row)}`}
      </p>
      <h3 className="mt-0.5 text-base font-semibold [overflow-wrap:anywhere]">{selected.title}</h3>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <Chip>{words(selected.category)}</Chip>
        <ConfidenceMark level={selected.confidence} />
      </div>
      <p className="mt-2 text-sm text-ink-2 [overflow-wrap:anywhere]">{selected.explanation}</p>

      {selected.evidence.length > 0 && (
        <Block title="Evidence">
          <ul className="space-y-1.5">
            {selected.evidence.map((e, i) => (
              <li key={i} className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-2">
                <span className="text-ink-3">{KINDS[e.kind] ?? sentence(e.kind)}</span>
                <span className="text-ink">{e.text}</span>
              </li>
            ))}
          </ul>
        </Block>
      )}

      {origin && (
        <Block title="Why this is the suspected origin">
          <p className="text-ink">{origin.statement}</p>
          <p><span className="font-medium text-ink">{BASIS[origin.basis].label}.</span> {BASIS[origin.basis].caveat}</p>
          {origin.basis !== "intervention" && (
            <p>
              Only an intervention tests cause.{" "}
              <Link className="link text-ink" to={`/replay?trace=${report.candidate_id}&mode=counterfactual`}>Re-run the candidate with this step changed</Link>
            </p>
          )}
        </Block>
      )}

      {tests.length > 0 && (
        <Block title="Interventions">
          {tests.map((t, i) => {
            const [Icon, text, tone] =
              t.supports_cause === true ? [Check, "Supports this as the cause", "text-good"] as const
              : t.supports_cause === false ? [X, "Does not support this as the cause", "text-bad"] as const
              : [CircleHelp, "Inconclusive", "text-ink-2"] as const;
            return (
              <div key={i}>
                <p className="text-ink">{t.description}</p>
                <p>Outcome before: {words(t.outcome_before)}. After: {words(t.outcome_after)}.</p>
                <p className={cx("flex items-center gap-1.5 font-medium", tone)}><Icon aria-hidden size={14} strokeWidth={2.5} />{text}</p>
                {t.detail && <p>{t.detail}</p>}
              </div>
            );
          })}
        </Block>
      )}

      {isFault && report.affected.length > 0 && (
        <Block title="Effect downstream">
          <p>
            {plural(report.affected.length, "later step")} affected
            {report.affected.length <= 12 && <>: {report.affected.map((r) => r + 1).join(", ")}</>}.
          </p>
        </Block>
      )}
      {isFault && report.remediation && <Block title="What to try"><p className="text-ink">{report.remediation}</p></Block>}
      {isFault && report.alternatives.length > 0 && (
        <Block title="Other explanations">
          <ul className="space-y-1.5">
            {report.alternatives.map((a, i) => {
              // The report may name another divergence by id or give a sentence.
              const d = ix.byId.get(a);
              return <li key={i}>{d ? <button type="button" className="link text-left text-ink" onClick={() => onSelect(d.id)}>{d.title}</button> : a}</li>;
            })}
          </ul>
        </Block>
      )}
      {isFault && <Reasons ix={ix} />}

      {report.divergences.length > 1 && (
        <Block title={`All ${report.divergences.length} differences, in order`}>
          <ol className="-mx-2">
            {report.divergences.slice(0, 200).map((d) => (
              <li key={d.id}>
                <button
                  type="button"
                  aria-current={d.id === selected.id || undefined}
                  onClick={() => onSelect(d.id)}
                  className={cx("grid w-full grid-cols-[3.25rem_minmax(0,1fr)] gap-1 rounded-sm px-2 py-1 text-left hover:bg-raised", d.id === selected.id && "bg-raised")}
                >
                  <span className="num text-ink-3">{d.row === null ? "Run" : `Step ${d.row + 1}`}</span>
                  <span>
                    <span className={cx("block truncate", d.significance === "benign" ? "text-ink-2" : "text-ink")}>{d.title}</span>
                    <span className="text-xs text-ink-3">{d.id === ix.fault?.id ? "first meaningful" : d.significance}</span>
                  </span>
                </button>
              </li>
            ))}
          </ol>
          {report.divergences.length > 200 && <p className="text-xs text-ink-3">First 200 of {report.divergences.length}. Use n and p to step through the rest.</p>}
        </Block>
      )}
    </div>
  );
}

function Reasons({ ix: { report } }: { ix: Index }) {
  if (!report.confidence_reasons.length) return null;
  return (
    <Block title={`Why confidence is ${report.confidence}`}>
      <ul className="list-disc space-y-1 pl-4">{report.confidence_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
    </Block>
  );
}
