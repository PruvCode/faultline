import { ChevronRight, X } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { duration, plural, preview, words } from "../lib/format";
import type { AlignedRow, Divergence, FieldDiff, Operation, SideTotals } from "../lib/types";
import { DiffTable, DiffValue } from "../ui/Diff";
import { JsonView } from "../ui/JsonView";
import { KindIcon } from "../ui/kinds";
import { Button, Chip, ConfidenceMark, cx, OutcomeMark } from "../ui/primitives";
import { RELATIONS, step, type Index, type Item } from "./model";

/**
 * The spine. One line while the runs agree. Past the fault it is two lines that have slipped apart, and a side's
 * line stops wherever that side did nothing.
 */
function Spine({ split, row, glyph, label, loud, end }: {
  split: boolean; row?: AlignedRow; glyph?: string; label?: string; loud?: boolean; end?: boolean;
}) {
  const line = cx("absolute w-0 -translate-x-1/2", end ? "top-0 h-1/2" : "inset-y-0");
  return (
    <div className="cmp-spine relative self-stretch">
      {!split ? (
        <span aria-hidden className={cx(line, "left-1/2 border-l-2 border-line-strong")} />
      ) : (
        <>
          {!(row && !row.baseline) && <span aria-hidden className={cx(line, "left-[calc(50%-8px)] border-l-2 border-line-strong")} />}
          {!(row && !row.candidate) && (
            <span aria-hidden className={cx(line, "left-[calc(50%+8px)] border-fault", row?.affected ? "border-l-4" : "border-l-2")} />
          )}
        </>
      )}
      {glyph && (
        <span className="absolute inset-x-0 top-[7px] flex flex-col items-center">
          <span
            title={label}
            className={cx(
              "mono flex h-5 min-w-5 items-center justify-center rounded-full border px-1 text-xs leading-none",
              loud ? "border-fault-fill bg-fault-fill font-bold text-white" : "border-line-strong bg-bg text-ink-2",
            )}
          >
            <span aria-hidden>{glyph}</span>
            <span className="sr-only">{label}</span>
          </span>
          {row?.affected && <span className="mt-0.5 hidden bg-bg px-0.5 text-xs text-fault md:block">affected</span>}
        </span>
      )}
    </div>
  );
}

function DiffLines({ diffs, side, word }: { diffs: FieldDiff[]; side: "baseline" | "candidate"; word: string }) {
  if (!diffs.length) return null;
  return (
    <>
      {diffs.slice(0, 3).map((d, i) => (
        <p key={i} className="text-xs text-ink-2">
          <span className="text-ink-3">{word} </span>
          <span className="mono">{d.path || "value"}</span>{" "}
          <DiffValue diff={d} side={side} clip={120} />
        </p>
      ))}
      {diffs.length > 3 && <p className="text-xs text-ink-3">and {plural(diffs.length - 3, "more field")}</p>}
    </>
  );
}

function Side({ op, row, side, calm }: { op: Operation; row: AlignedRow; side: "baseline" | "candidate"; calm: boolean }) {
  const diffs = row.input_diffs.length + row.output_diffs.length > 0;
  return (
    <div className="min-w-0">
      <div className="flex min-w-0 items-center gap-2">
        <KindIcon kind={op.kind} />
        <span className={cx("mono min-w-0 truncate", calm ? "text-ink-2" : "font-bold")} title={[...op.scope, op.name].join(" / ")}>{op.name}</span>
        {op.attempt > 1 && <Chip>attempt {op.attempt}</Chip>}
        {op.side_effect && !calm && <Chip title="This step changes something outside the run">side effect</Chip>}
        {op.parallel_group !== null && op.parallel_group !== undefined && !calm && <Chip title="Overlapped in time with other steps in this group">parallel</Chip>}
        {calm && <span className="mono hidden min-w-0 flex-1 truncate text-xs text-ink-3 lg:block">{preview(op.input, 90)}</span>}
        <span className="num ml-auto shrink-0 text-xs text-ink-3">{op.duration_ms === null ? "" : duration(op.duration_ms)}</span>
      </div>
      {op.status === "error" && (
        <p className="mt-0.5 flex items-start gap-1.5 text-xs text-bad">
          <X aria-hidden size={13} strokeWidth={2.5} className="mt-0.5 shrink-0" />
          <span className="line-clamp-2 min-w-0 [overflow-wrap:anywhere]">
            {op.error ? `${words(op.error.category)}: ${op.error.message || op.error.type}` : "error"}
          </span>
        </p>
      )}
      {op.status === "interrupted" && <p className="text-xs text-warn">Interrupted before it finished</p>}
      {!calm && !diffs && <p className="mono line-clamp-2 text-xs text-ink-3 [overflow-wrap:anywhere]">{preview(op.input)}</p>}
      {!calm && diffs && row.baseline && row.candidate && (
        <div className="mt-0.5 space-y-0.5">
          <DiffLines diffs={row.input_diffs} side={side} word="sent" />
          <DiffLines diffs={row.output_diffs} side={side} word="returned" />
        </div>
      )}
    </div>
  );
}

function Gap({ row, side, onGoTo }: { row: AlignedRow; side: "baseline" | "candidate"; onGoTo: (row: number) => void }) {
  if (row.relation === "moved" && row.moved_to !== null) {
    const to = row.moved_to;
    return (
      <button type="button" onClick={(e) => { e.stopPropagation(); onGoTo(to); }} className="w-full rounded-sm border border-dashed border-line-strong px-2 py-1 text-left text-xs text-ink-2 hover:bg-raised">
        Ran at <span className="link">{step(to)}</span> instead
      </button>
    );
  }
  return (
    <p className="rounded-sm border border-dashed border-line-strong px-2 py-1 text-xs text-ink-3">Not executed in the {side}</p>
  );
}

export function StepRow({ ix, row, expanded, isFault, onToggle, onGoTo }: {
  ix: Index; row: AlignedRow; expanded: boolean; isFault: boolean; onToggle: () => void; onGoTo: (row: number) => void;
}) {
  const sig = ix.significance(row);
  const same = row.relation === "same";
  const calm = same || (sig === "benign" && row.relation !== "moved");
  const rel = RELATIONS[row.relation];
  const op = row.candidate ?? row.baseline;
  return (
    <div data-testid={`row-${row.row}`} data-relation={row.relation} data-affected={row.affected}>
      <div
        onClick={(e) => {
          if (!(e.target as HTMLElement).closest("a,button") && !window.getSelection()?.toString()) onToggle();
        }}
        className={cx("cmp-row cursor-pointer border-b border-line", same && "cmp-same", !isFault && "hover:bg-chrome", expanded && !isFault && "bg-chrome")}
      >
        <button
          type="button"
          data-row-button
          aria-expanded={expanded}
          aria-label={`Step ${row.row + 1}, ${op?.name ?? ""}, ${rel.label.toLowerCase()}${sig && sig !== "meaningful" ? `, ${sig}` : ""}${row.affected ? ", affected" : ""}`}
          onClick={onToggle}
          className="cmp-step num flex items-center gap-0.5 self-start rounded-sm py-0.5 text-xs text-ink-3 hover:text-ink"
        >
          <ChevronRight aria-hidden size={12} className={cx("transition-transform", expanded && "rotate-90")} />
          {row.row + 1}
          {!same && <span className="ml-2 font-sans text-ink-2 md:hidden">{rel.label}{row.affected && ", affected"}</span>}
        </button>
        <div className="cmp-base min-w-0">
          {!same && <span className="block text-xs text-ink-3 md:hidden">Baseline</span>}
          {row.baseline ? <Side op={row.baseline} row={row} side="baseline" calm={calm} /> : <Gap row={row} side="baseline" onGoTo={onGoTo} />}
        </div>
        <Spine split={row.row >= ix.faultRow} row={row} glyph={rel.glyph} label={rel.label} loud={sig === "meaningful"} />
        <div className={cx("cmp-cand min-w-0", same && "hidden md:block")}>
          {!same && <span className="block text-xs text-ink-3 md:hidden">Candidate</span>}
          {row.candidate ? <Side op={row.candidate} row={row} side="candidate" calm={calm} /> : <Gap row={row} side="candidate" onGoTo={onGoTo} />}
          {sig === "uncertain" && <p className="mt-0.5 text-xs text-warn">Uncertain: this may or may not matter</p>}
          {sig === "benign" && !same && <p className="mt-0.5 text-xs text-ink-3">Benign difference</p>}
        </div>
      </div>
      {expanded && <Detail ix={ix} row={row} />}
    </div>
  );
}

function Detail({ ix, row }: { ix: Index; row: AlignedRow }) {
  const { baseline: b, candidate: c } = row;
  const same = row.relation === "same";
  const col = (op: Operation | null, which: string, trace: string) =>
    op && (
      <div className="min-w-0 space-y-3">
        <p className="flex items-baseline justify-between gap-3 text-sm font-semibold">
          {which}
          <Link className="link text-xs font-normal text-ink-2" to={`/traces/${trace}?span=${op.span_id}`}>Open in trace</Link>
        </p>
        {op.model && <p className="text-xs text-ink-2">Model <span className="mono">{op.model}</span></p>}
        <JsonView label={`${which} input`} value={op.input} />
        {op.error ? <JsonView label={`${which} error`} value={op.error} /> : <JsonView label={`${which} output`} value={op.output} />}
      </div>
    );
  return (
    <div className="space-y-5 border-b border-line-strong bg-bg px-2 py-4 md:pl-11">
      <DiffTable title="What was sent" diffs={row.input_diffs} />
      <DiffTable title="What came back" diffs={row.output_diffs} />
      {!row.input_diffs.length && !row.output_diffs.length && b && c && (
        <p className="text-sm text-ink-2">{same ? "Both runs sent and received the same values." : "No field-level difference was recorded for this step."}</p>
      )}
      <div className="grid gap-x-6 gap-y-5 md:grid-cols-2">
        {same ? col(c ?? b, "Both", ix.report.candidate_id) : (
          <>
            {col(b, "Baseline", ix.report.baseline_id)}
            {col(c, "Candidate", ix.report.candidate_id)}
          </>
        )}
      </div>
    </div>
  );
}

/** Two strata that no longer meet: the rule on the left sits higher than the one on the right. */
export function FaultHead({ ix, fault, animate, onEvidence, focusable }: {
  ix: Index; fault: Divergence; animate: boolean; onEvidence: () => void; focusable?: boolean;
}) {
  return (
    <div className="cmp-fault relative bg-fault-wash">
      <div aria-hidden className="cmp-slip absolute inset-x-0 top-0 h-5">
        <span className="cmp-slip-left border-t-[3px] border-fault-fill" />
        <svg viewBox="0 0 88 20" className="h-5 w-[88px] shrink-0 overflow-visible">
          <path d="M0 0H88V18.5H60L47 4L39 15L27 1.5H0Z" fill="var(--bg)" />
          <path d="M44 0V9" stroke="var(--line-strong)" strokeWidth="2" />
          <path
            d="M0 1.5H27L39 15L47 4L60 18.5H88"
            pathLength={1}
            strokeDasharray={1}
            className={animate ? "fault-crack" : undefined}
            fill="none" stroke="var(--fault-fill)" strokeWidth="3" strokeLinejoin="miter"
          />
        </svg>
        <span className="flex-1 border-b-[3px] border-fault-fill bg-bg" />
      </div>
      <div className="cmp-row cmp-fault-body pt-7">
        <div className="cmp-base min-w-0">
          <p className="inline-block rounded-sm bg-fault-fill px-1.5 py-0.5 text-xs font-semibold text-white">First meaningful divergence</p>
          <h3 className="mt-1.5 text-lg font-semibold [overflow-wrap:anywhere]">{fault.title}</h3>
          <p className="text-sm text-ink-2">
            {fault.row !== null ? `At ${step(fault.row)}, ` : ""}{words(fault.category)}
          </p>
        </div>
        <Spine split />
        <div className="cmp-cand min-w-0 pb-2">
          <p className="line-clamp-4 text-sm text-ink-2 [overflow-wrap:anywhere]">{fault.explanation}</p>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <ConfidenceMark level={ix.report.origin?.divergence_id === fault.id ? ix.report.confidence : fault.confidence} />
            <Button className="h-7 px-2" onClick={onEvidence} {...(focusable ? { "data-row-button": true } : {})}>See evidence</Button>
          </div>
        </div>
      </div>
    </div>
  );
}

export function RunRow({ ix, run, onOpen }: { ix: Index; run: Extract<Item, { type: "run" }>; onOpen: () => void }) {
  const [a, z] = [run.rows[0]!, run.rows.at(-1)!];
  return (
    <div className="cmp-row cmp-run border-b border-line">
      <span className="cmp-step" />
      <button type="button" data-row-button aria-expanded={false} onClick={onOpen} className="cmp-base group min-w-0 rounded-sm text-left text-sm text-ink-3 hover:text-ink">
        <span className="font-medium text-ink-2 group-hover:text-ink">
          {plural(run.rows.length, run.exact ? "identical step" : "step")}{!run.exact && " with no meaningful difference"}
        </span>
        <span className="num"> ({a.row + 1} to {z.row + 1})</span>
      </button>
      <Spine split={a.row >= ix.faultRow} glyph="⋮" label="Collapsed" row={a.affected ? a : undefined} />
      <button type="button" tabIndex={-1} aria-hidden onClick={onOpen} className="cmp-cand hidden text-left text-sm text-ink-3 hover:text-ink md:block">Show them</button>
    </div>
  );
}

export function OutcomeRow({ ix }: { ix: Index }) {
  const { baseline, candidate, outcome_changed: changed } = ix.report;
  const cell = (s: SideTotals, which: string): ReactNode => (
    <>
      <span className="block text-xs text-ink-3 md:hidden">{which}</span>
      <OutcomeMark outcome={s.outcome.status} label={{ success: "Succeeded", failure: "Failed", unknown: "Outcome unknown" }[s.outcome.status]} />
      {s.outcome.detail && <p className="text-sm text-ink-2 [overflow-wrap:anywhere]">{s.outcome.detail}</p>}
      {s.output !== null && s.output !== undefined && (
        <p className="mono mt-1 line-clamp-4 text-xs text-ink-3 [overflow-wrap:anywhere]">{preview(s.output, 320)}</p>
      )}
    </>
  );
  return (
    <div data-testid="outcome-row" className="cmp-row border-b border-line-strong pb-4 pt-3">
      <span className="cmp-step text-xs font-medium text-ink-3">End</span>
      <div className="cmp-base min-w-0">{cell(baseline, "Baseline")}</div>
      <Spine split={!!ix.fault} end glyph={changed === null ? "?" : changed ? "≠" : "="} label={changed === null ? "Outcome cannot be compared" : changed ? "Outcome changed" : "Same outcome"} loud={!!changed} />
      <div className="cmp-cand min-w-0">{cell(candidate, "Candidate")}</div>
    </div>
  );
}
