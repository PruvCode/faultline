import type { Json, SpanKind } from "./types";

export const NOT_REPORTED = "not reported";

const int = new Intl.NumberFormat("en-US");
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

export const count = (n: number) => int.format(n);
export const plural = (n: number, one: string, many = `${one}s`) => `${int.format(n)} ${n === 1 ? one : many}`;

/** Missing data is never shown as 0. */
export const tokens = (n: number | null | undefined) =>
  n === null || n === undefined ? NOT_REPORTED : n >= 100_000 ? compact.format(n) : int.format(n);

export const sumTokens = (input: number | null | undefined, output: number | null | undefined): number | null =>
  (input ?? null) === null && (output ?? null) === null ? null : (input ?? 0) + (output ?? 0);

export function usd(n: number | null | undefined): string {
  if (n === null || n === undefined) return NOT_REPORTED;
  if (n === 0) return "$0";
  const a = Math.abs(n);
  if (a < 0.0001) return n < 0 ? "-<$0.0001" : "<$0.0001";
  const digits = a >= 1 ? 2 : a >= 0.01 ? 3 : 4;
  return `${n < 0 ? "-" : ""}$${a.toFixed(digits)}`;
}

export function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return NOT_REPORTED;
  const a = Math.abs(ms);
  const sign = ms < 0 ? "-" : "";
  if (a === 0) return "0 ms";
  if (a < 1) return `${sign}${a.toFixed(2)} ms`;
  if (a < 1000) return `${sign}${a < 10 ? a.toFixed(1) : Math.round(a)} ms`;
  if (a < 60_000) return `${sign}${(a / 1000).toFixed(a < 10_000 ? 2 : 1)} s`;
  const m = Math.floor(a / 60_000);
  return `${sign}${m} m ${Math.round((a % 60_000) / 1000)} s`;
}

export const percent = (v: number, digits = 0) => `${(v * 100).toFixed(digits)}%`;

/** Timestamps are epoch seconds in trace rows; other rows may carry ISO strings. */
export function toDate(t: number | string): Date {
  return typeof t === "number" ? new Date(t * 1000) : new Date(t);
}
const dateTime = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const fullDateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });
export function when(t: number | string): string {
  const d = toDate(t);
  return Number.isNaN(d.getTime()) ? String(t) : dateTime.format(d);
}
export function whenFull(t: number | string): string {
  const d = toDate(t);
  return Number.isNaN(d.getTime()) ? String(t) : fullDateTime.format(d);
}
export function ago(t: number | string): string {
  const s = (Date.now() - toDate(t).getTime()) / 1000;
  if (!Number.isFinite(s)) return String(t);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86_400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 7 * 86_400) return `${Math.floor(s / 86_400)} d ago`;
  return when(t);
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let v = n;
  let i = -1;
  do {
    v /= 1024;
    i++;
  } while (v >= 1024 && i < units.length - 1);
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

export const shortId = (id: string) => id.slice(0, 8);

const WORDS: Record<string, string> = {
  llm: "model call", memory_read: "memory read", memory_write: "memory write",
  model_decision: "model decision", tool_selection: "tool selection", tool_argument: "tool argument", tool_output: "tool output",
  cost_usd: "cost", llm_calls: "model calls", pass_at_k: "pass at k",
};
/** `tool_argument` -> `tool argument` */
export const words = (s: string) => WORDS[s] ?? s.replaceAll("_", " ");
export const sentence = (s: string) => {
  const w = words(s);
  return w.charAt(0).toUpperCase() + w.slice(1);
};
export const kindLabel = (k: SpanKind) => words(k);

/** One line of JSON for previews. Bounded work even for very large values. */
export function preview(v: Json, max = 160): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v.length > max ? `${v.slice(0, max)}…` : v;
  let out = "";
  const walk = (x: Json, depth: number): void => {
    if (out.length > max) return;
    if (typeof x === "string") out += JSON.stringify(x.slice(0, max));
    else if (x === null || typeof x !== "object") out += String(x);
    else if (Array.isArray(x)) {
      if (depth > 3) return void (out += "[…]");
      out += "[";
      for (let i = 0; i < x.length && out.length <= max; i++) {
        if (i) out += ", ";
        walk(x[i], depth + 1);
      }
      out += "]";
    } else {
      if (depth > 3) return void (out += "{…}");
      const entries = Object.entries(x);
      if (depth > 0) out += "{";
      for (let i = 0; i < entries.length && out.length <= max; i++) {
        if (i) out += depth > 0 ? ", " : "  ";
        out += `${entries[i]![0]}: `;
        walk(entries[i]![1], depth + 1);
      }
      if (depth > 0) out += "}";
    }
  };
  walk(v, 0);
  return out.length > max ? `${out.slice(0, max)}…` : out;
}
