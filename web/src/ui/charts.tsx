import { useState } from "react";
import { count, plural, sentence, usd } from "../lib/format";
import type { Overview } from "../lib/types";

const H = 132;
const dayLabel = (d: string) => new Date(`${d}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

function ticks(max: number): number[] {
  if (max <= 4) return Array.from({ length: max + 1 }, (_, i) => i);
  const raw = max / 3;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const s = [1, 2, 5, 10].map((m) => m * mag).find((m) => m >= raw) ?? raw;
  const out = [];
  for (let v = 0; v <= max + s * 0.999; v += s) out.push(v);
  return out;
}

/** Runs per day. Failures sit on the baseline so their count can be read directly. */
export function DailyRuns({ daily }: { daily: Overview["daily"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const max = Math.max(1, ...daily.map((d) => d.success + d.failure + d.unknown));
  const ys = ticks(max);
  const top = ys.at(-1)!;
  const W = 100 / daily.length;
  const y = (v: number) => (v / top) * H;
  const d = hover === null ? null : daily[hover];
  const every = Math.ceil(daily.length / 6);
  return (
    <figure>
      <div className="mb-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-ink-2">
        <span className="flex items-center gap-1.5"><i className="size-2.5 rounded-[2px] bg-[var(--mark-bad)]" />Failure</span>
        <span className="flex items-center gap-1.5"><i className="size-2.5 rounded-[2px] bg-[var(--mark-good)]" />Success</span>
        <span className="flex items-center gap-1.5"><i className="size-2.5 rounded-[2px] border border-line-strong" />Unknown</span>
        <button type="button" className="link ml-auto" aria-pressed={table} onClick={() => setTable(!table)}>{table ? "Show chart" : "Show table"}</button>
      </div>
      {table ? (
        <div className="max-h-52 overflow-y-auto" tabIndex={0} role="group" aria-label="Runs per day, table">
          <table className="table num text-xs">
            <thead><tr>{["Day", "Failure", "Success", "Unknown", "Cost"].map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{daily.map((x) => <tr key={x.date}><td>{dayLabel(x.date)}</td><td>{x.failure}</td><td>{x.success}</td><td>{x.unknown}</td><td>{usd(x.cost_usd)}</td></tr>)}</tbody>
          </table>
        </div>
      ) : (
        <div className="relative pl-8" onPointerLeave={() => setHover(null)}>
          <div className="relative" style={{ height: H }}>
            {ys.map((v) => (
              <div key={v} className={v ? "absolute inset-x-0 border-t border-line" : "absolute inset-x-0 border-t border-line-strong"} style={{ bottom: y(v) }}>
                <span className="num absolute -left-8 -top-2 w-6 text-right text-xs leading-4 text-ink-3">{count(v)}</span>
              </div>
            ))}
            {daily.map((x, i) => {
              const total = x.success + x.failure + x.unknown;
              return (
                <button key={x.date} type="button" onPointerEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)}
                  aria-label={`${dayLabel(x.date)}: ${plural(x.failure, "failure")}, ${x.success} succeeded, ${x.unknown} unknown`}
                  className="absolute bottom-0 flex h-full flex-col-reverse items-center gap-[2px] hover:bg-chrome"
                  style={{ left: `${i * W}%`, width: `${W}%` }}>
                  {([["failure", "var(--mark-bad)"], ["success", "var(--mark-good)"], ["unknown", ""]] as const).map(([k, fill]) =>
                    x[k] > 0 && (
                      <span key={k} className={fill ? "w-[62%] max-w-6 last:rounded-t-[4px]" : "w-[62%] max-w-6 rounded-t-[4px] border border-line-strong"}
                        style={{ height: Math.max(2, y(x[k]) - 2), background: fill || undefined }} />
                    ))}
                  {total === 0 && <span className="sr-only">No runs</span>}
                </button>
              );
            })}
            {d && hover !== null && (
              <div role="tooltip" className="pointer-events-none absolute -top-2 z-10 -translate-y-full whitespace-nowrap rounded-md bg-ink px-2.5 py-1.5 text-xs text-bg"
                style={{ left: `clamp(0px, calc(${(hover + 0.5) * W}% - 60px), calc(100% - 130px))` }}>
                <span className="font-semibold">{dayLabel(d.date)}</span>
                <span className="block">{d.failure} failed, {d.success} succeeded{d.unknown > 0 && `, ${d.unknown} unknown`}</span>
                <span className="block">Cost {usd(d.cost_usd)}</span>
              </div>
            )}
          </div>
          <div aria-hidden className="num relative mt-1 h-4 text-xs text-ink-3">
            {daily.map((x, i) => i % every === 0 && (
              <span key={x.date} className="absolute whitespace-nowrap" style={{ left: `${i * W}%` }}>{dayLabel(x.date)}</span>
            ))}
          </div>
        </div>
      )}
      <figcaption className="sr-only">Runs per day by outcome</figcaption>
    </figure>
  );
}

export function CategoryBars({ items, unit }: { items: { category: string; count: number }[]; unit: string }) {
  const max = Math.max(1, ...items.map((i) => i.count));
  return (
    <ul className="space-y-1.5 text-sm">
      {items.map((i) => (
        <li key={i.category} className="grid grid-cols-[minmax(0,9.5rem)_minmax(0,1fr)] items-center gap-3">
          <span className="truncate" title={sentence(i.category)}>{sentence(i.category)}</span>
          <span className="flex items-center gap-2">
            <span aria-hidden className="h-3 rounded-r-[4px] bg-[var(--mark-good)]" style={{ width: `calc((100% - 3rem) * ${i.count / max})`, minWidth: 2 }} />
            <span className="num text-ink-2" aria-label={plural(i.count, unit)}>{count(i.count)}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
