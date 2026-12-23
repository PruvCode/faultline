import { useState } from "react";
import type { FieldDiff, Json } from "../lib/types";
import { cx } from "./primitives";

const LIMIT = 280;
const asText = (v: Json): string => (v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v) ?? String(v));

/** Shared head and tail of two strings, so only the part that differs is emphasised. */
function split(a: string, b: string): [number, number] {
  const max = Math.min(a.length, b.length);
  let head = 0;
  while (head < max && a[head] === b[head]) head++;
  let tail = 0;
  while (tail < max - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  // Nothing worth isolating when almost everything differs.
  return head + tail < max * 0.3 ? [0, 0] : [head, tail];
}

/** One side of a field difference. */
export function DiffValue({ diff, side, clip = LIMIT }: { diff: FieldDiff; side: "baseline" | "candidate"; clip?: number }) {
  const [open, setOpen] = useState(false);
  const absent = (side === "baseline" && diff.op === "added") || (side === "candidate" && diff.op === "removed");
  if (absent) return <span className="italic text-ink-3">not present</span>;
  const a = asText(diff.baseline);
  const b = asText(diff.candidate);
  const mine = side === "baseline" ? a : b;
  const [head, tail] = diff.op === "changed" ? split(a, b) : [0, 0];
  const mid = mine.slice(head, mine.length - tail);
  const Tag = side === "baseline" ? "del" : "ins";
  const cut = !open && mine.length > clip;
  const from = cut ? Math.max(0, head - 40) : 0;
  return (
    <span className="mono [overflow-wrap:anywhere]">
      {from > 0 && "…"}
      {mine.slice(from, head)}
      <Tag className={cx("rounded-sm px-0.5 font-bold no-underline", side === "baseline" ? "bg-raised text-ink" : "bg-fault-wash text-fault")}>
        {mid === "" ? "(empty)" : cut ? mid.slice(0, clip) : mid}
      </Tag>
      {cut ? (mid.length > clip ? "…" : mine.slice(mine.length - tail, mine.length - tail + 40)) : mine.slice(mine.length - tail)}
      {mine.length > clip && (
        <button type="button" className="link ml-2 font-sans text-xs text-ink-2" onClick={(e) => { e.stopPropagation(); setOpen(!open); }}>
          {open ? "less" : `all ${mine.length.toLocaleString("en-US")} characters`}
        </button>
      )}
    </span>
  );
}

export function DiffTable({ title, diffs }: { title: string; diffs: FieldDiff[] }) {
  const [all, setAll] = useState(false);
  if (!diffs.length) return null;
  const shown = all ? diffs : diffs.slice(0, 20);
  return (
    <div className="min-w-0">
      <h4 className="mb-1 text-sm font-semibold">{title}</h4>
      <ul className="divide-y divide-line border-y border-line text-sm">
        {shown.map((d, i) => (
          <li key={`${d.path}-${i}`} className="grid gap-x-4 gap-y-0.5 py-1.5 md:grid-cols-[minmax(6rem,1fr)_minmax(0,2fr)_minmax(0,2fr)]">
            <span className="mono text-ink-2 [overflow-wrap:anywhere]">
              {d.path || "(value)"}
              {d.op !== "changed" && <span className="ml-1.5 font-sans text-xs text-ink-3">{d.op}</span>}
            </span>
            <span><span className="mr-2 text-xs text-ink-3 md:sr-only">Baseline</span><DiffValue diff={d} side="baseline" /></span>
            <span><span className="mr-2 text-xs text-ink-3 md:sr-only">Candidate</span><DiffValue diff={d} side="candidate" /></span>
            {d.note && <span className="text-xs text-ink-3 md:col-span-3">{d.note}</span>}
          </li>
        ))}
      </ul>
      {diffs.length > shown.length && (
        <button type="button" className="link mt-1 text-xs text-ink-2" onClick={() => setAll(true)}>Show all {diffs.length} fields</button>
      )}
    </div>
  );
}
