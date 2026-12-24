import { ChevronDown } from "lucide-react";
import { useDeferredValue, useId, useState } from "react";
import { Link } from "react-router";
import { useTrace, useTraces } from "../lib/api";
import { ago, count, duration, shortId, sumTokens, tokens, usd, whenFull } from "../lib/format";
import type { OutcomeStatus, TraceRow } from "../lib/types";
import { Chip, cx, Dialog, ErrorState, OutcomeMark, Skeleton, StatusMark } from "./primitives";

export function TraceState({ t }: { t: Pick<TraceRow, "status" | "outcome"> }) {
  return t.status === "running" || t.status === "interrupted" ? <StatusMark status={t.status} /> : <OutcomeMark outcome={t.outcome} />;
}

const muted = (s: string) => (s === "not reported" ? <span className="text-ink-3">{s}</span> : s);

export function TraceTable({ items, compact, to = (t) => `/traces/${t.trace_id}` }: {
  items: TraceRow[]; compact?: boolean; to?: (t: TraceRow) => string;
}) {
  return (
    <table className="table">
      <thead>
        <tr>
          <th scope="col">Trace</th>
          <th scope="col">Result</th>
          <th scope="col" className="hidden text-right sm:table-cell">Duration</th>
          {!compact && <th scope="col" className="hidden text-right lg:table-cell">Steps</th>}
          {!compact && <th scope="col" className="hidden text-right lg:table-cell">Errors</th>}
          <th scope="col" className="hidden text-right md:table-cell">Tokens</th>
          <th scope="col" className="hidden text-right md:table-cell">Cost</th>
          <th scope="col" className="!pr-0 text-right">Started</th>
        </tr>
      </thead>
      <tbody>
        {items.map((t) => (
          <tr key={t.trace_id} className="relative">
            <td className="max-w-0" style={{ width: "42%" }}>
              <Link data-nav-item to={to(t)} className="block truncate font-medium outline-none after:absolute after:inset-0">{t.name}</Link>
              <span className="flex items-center gap-2 text-xs text-ink-3">
                <span className="mono">{shortId(t.trace_id)}</span>
                {t.label && <span className="min-w-0 truncate">{t.label}</span>}
                {t.replay_of && <Chip>replay</Chip>}
                {!compact && t.tags.filter((x) => x !== "replay" || !t.replay_of).slice(0, 2).map((x) => <span key={x} className="hidden sm:inline"><Chip>{x}</Chip></span>)}
                {t.dropped_events > 0 && <span className="text-warn">{count(t.dropped_events)} events lost</span>}
              </span>
            </td>
            <td>
              <TraceState t={t} />
              {t.outcome_detail && !compact && <span className="line-clamp-1 hidden max-w-60 text-xs text-ink-3 xl:block" title={t.outcome_detail}>{t.outcome_detail}</span>}
            </td>
            <td className="num hidden text-right sm:table-cell">{muted(duration(t.duration_ms))}</td>
            {!compact && <td className="num hidden text-right lg:table-cell">{count(t.span_count)}</td>}
            {!compact && <td className="num hidden text-right lg:table-cell">{t.error_count ? count(t.error_count) : <span className="text-ink-3">0</span>}</td>}
            <td className="num hidden text-right md:table-cell">{muted(tokens(sumTokens(t.input_tokens, t.output_tokens)))}</td>
            <td className="num hidden text-right md:table-cell">{muted(usd(t.cost_usd))}</td>
            <td className="num whitespace-nowrap !pr-0 text-right text-ink-2" title={whenFull(t.started_at)}>{ago(t.started_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Button that shows the chosen trace and opens a searchable list. */
export function TracePicker({ label, value, onChange, outcome, exclude }: {
  label: string; value: string; onChange: (id: string) => void; outcome?: OutcomeStatus; exclude?: string;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const [text, setText] = useState("");
  const search = useDeferredValue(text.trim());
  const chosen = useTrace(value || undefined);
  const list = useTraces({ search, outcome: search ? undefined : outcome }, 30);
  const items = (list.data?.pages.flatMap((p) => p.items) ?? []).filter((t) => t.trace_id !== exclude);
  const row = chosen.data?.row;
  return (
    <div className="min-w-0">
      <span id={`${id}-label`} className="mb-1 block text-sm text-ink-2">{label}</span>
      <button type="button" id={id} aria-labelledby={`${id}-label ${id}`} aria-haspopup="dialog" onClick={() => setOpen(true)}
        className="flex min-h-14 w-full items-center gap-3 rounded-md border border-line-strong bg-bg px-3 py-2 text-left hover:bg-raised">
        {row ? (
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">{row.name}</span>
            <span className="flex flex-wrap items-center gap-x-3 text-xs text-ink-3">
              <TraceState t={row} /><span className="mono">{shortId(row.trace_id)}</span>{ago(row.started_at)}
            </span>
          </span>
        ) : (
          <span className="flex-1 text-ink-3">{value ? (chosen.error ? `Trace ${shortId(value)} could not be loaded` : "Loading") : "Choose a trace"}</span>
        )}
        <ChevronDown aria-hidden size={16} className="shrink-0 text-ink-3" />
      </button>
      <Dialog open={open} onOpenChange={setOpen} title={label}>
        <input autoFocus type="search" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search traces" placeholder="Search by name, label or id"
          className="mb-2 h-9 w-full rounded-md border border-line-strong bg-bg px-3 text-sm placeholder:text-ink-3" />
        {list.error ? <ErrorState error={list.error} retry={() => void list.refetch()} /> : !list.data ? <Skeleton /> : !items.length ? (
          <p className="py-4 text-sm text-ink-3">No trace matches.</p>
        ) : (
          <ul className="-mx-2">
            {items.map((t) => (
              <li key={t.trace_id}>
                <button type="button" onClick={() => { onChange(t.trace_id); setOpen(false); }}
                  className={cx("flex w-full items-center gap-3 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-raised", t.trace_id === value && "bg-raised")}>
                  <span className="min-w-0 flex-1 truncate">{t.name}{t.label && <span className="text-ink-3"> {t.label}</span>}</span>
                  <TraceState t={t} />
                  <span className="mono text-xs text-ink-3">{shortId(t.trace_id)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Dialog>
    </div>
  );
}
