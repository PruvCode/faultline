import type { AlignedRow, Divergence, DivergenceReport, OriginBasis, Relation, Significance } from "../lib/types";

export type Item =
  | { type: "row"; key: string; row: AlignedRow; fault: Divergence | null }
  /** The first meaningful divergence when it does not belong to any single step. */
  | { type: "fault"; key: string; fault: Divergence }
  | { type: "run"; key: string; rows: AlignedRow[]; exact: boolean }
  | { type: "outcome"; key: string };

export const RELATIONS: Record<Relation, { glyph: string; label: string }> = {
  same: { glyph: "=", label: "Same" },
  equivalent: { glyph: "≈", label: "Equivalent" },
  changed: { glyph: "≠", label: "Changed" },
  removed: { glyph: "−", label: "Only in baseline" },
  added: { glyph: "+", label: "Only in candidate" },
  moved: { glyph: "⇅", label: "Moved" },
};

export const BASIS: Record<OriginBasis, { label: string; caveat: string }> = {
  temporal: {
    label: "Order in time",
    caveat: "It is the earliest meaningful difference. Being first does not show that it caused what followed.",
  },
  dependency: {
    label: "Data dependency",
    caveat: "Later steps used what this step produced. That shows how the change could have spread, not that it caused the result.",
  },
  rule: {
    label: "Rule violation",
    caveat: "A rule was broken here. That locates a violation, not the cause of the result.",
  },
  intervention: {
    label: "Tested by intervention",
    caveat: "The run was repeated with only this step changed. This is the only basis that tests cause.",
  },
};

const RANK: Record<Significance, number> = { benign: 0, uncertain: 1, meaningful: 2 };

export interface Index {
  report: DivergenceReport;
  byId: Map<string, Divergence>;
  fault: Divergence | null;
  /** Position of the fault in `rows`: rows from here on belong to the split. Infinity when nothing splits. */
  faultRow: number;
  significance: (row: AlignedRow) => Significance | null;
}

export function indexReport(report: DivergenceReport): Index {
  const byId = new Map(report.divergences.map((d) => [d.id, d]));
  const fault = (report.first_meaningful && byId.get(report.first_meaningful)) || null;
  let faultRow = Infinity;
  if (fault) {
    const last = report.rows.at(-1)?.row ?? -1;
    faultRow = fault.row ?? (["outcome", "cost"].includes(fault.category) ? last + 1 : -1);
  }
  const significance = (row: AlignedRow) => {
    let best: Significance | null = row.relation === "equivalent" ? "benign" : null;
    for (const id of row.divergence_ids) {
      const s = byId.get(id)?.significance;
      if (s && (best === null || RANK[s] > RANK[best])) best = s;
    }
    return best;
  };
  return { report, byId, fault, faultRow, significance };
}

const MIN_RUN = 3;

export function buildItems(ix: Index, opts: { hideBenign: boolean; openRuns: ReadonlySet<string>; expandAll: boolean }): Item[] {
  const { report, fault, faultRow } = ix;
  const items: Item[] = [];
  const quiet = (r: AlignedRow) =>
    r.row !== fault?.row && (r.relation === "same" || (opts.hideBenign && r.relation !== "moved" && ix.significance(r) === "benign"));

  let run: AlignedRow[] = [];
  const flush = (beforeChange: boolean) => {
    if (!run.length) return;
    // Keep the last calm step before a change visible: it is the context for what follows.
    const kept = beforeChange && run.at(-1)!.relation === "same" ? run.pop()! : null;
    const key = `run-${run[0]?.row}`;
    if (run.length >= MIN_RUN && !opts.expandAll && !opts.openRuns.has(key)) {
      items.push({ type: "run", key, rows: run, exact: run.every((r) => r.relation === "same") });
    } else for (const r of run) items.push({ type: "row", key: `row-${r.row}`, row: r, fault: null });
    if (kept) items.push({ type: "row", key: `row-${kept.row}`, row: kept, fault: null });
    run = [];
  };

  if (fault && fault.row === null && faultRow < 0) items.push({ type: "fault", key: "fault", fault });
  for (const r of report.rows) {
    if (quiet(r)) {
      if (run.length && run[0]!.affected !== r.affected) flush(false);
      run.push(r);
      continue;
    }
    flush(true);
    items.push({ type: "row", key: `row-${r.row}`, row: r, fault: fault && fault.row === r.row ? fault : null });
  }
  flush(false);
  if (fault && fault.row === null && faultRow >= 0) items.push({ type: "fault", key: "fault", fault });
  items.push({ type: "outcome", key: "outcome" });
  return items;
}

export const step = (row: number) => `step ${row + 1}`;

const DID = { success: "succeeded", failure: "failed", unknown: "ended with no recorded outcome" } as const;

/** The one-sentence answer, built only from fields in the report. */
export function headline(ix: Index): string {
  const { report, fault } = ix;
  const b = report.baseline.outcome.status;
  const c = report.candidate.outcome.status;
  const at = fault ? (fault.row !== null ? `at ${step(fault.row)}` : faultRowWord(ix)) : "";
  if (report.verdict === "identical") return b === "failure" ? "Both runs failed in the same way, step for step." : "Both runs took the same steps.";
  if (report.verdict === "inconclusive") return fault ? `The runs may part ${at}, but the evidence is not conclusive.` : "There is not enough evidence to say where these runs part.";
  if (!fault) {
    return b === c
      ? `The paths differ, but nothing meaningful changed. Both runs ${DID[b]}.`
      : `The baseline ${DID[b]} and the candidate ${DID[c]}, with no meaningful difference found in their steps.`;
  }
  if (b === "success" && c === "failure") return `The candidate failed. The runs part ${at}.`;
  if (b === "failure" && c === "success") return `The candidate succeeded where the baseline failed. The runs part ${at}.`;
  if (b === c) return `The runs part ${at}. Both ${DID[b]}.`;
  return `The runs part ${at}. The baseline ${DID[b]}; the candidate ${DID[c]}.`;
}
const faultRowWord = (ix: Index) => (ix.faultRow < 0 ? "before the first step" : "after the last step");
