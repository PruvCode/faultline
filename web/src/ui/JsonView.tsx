import { useMemo, useState } from "react";
import { bytes } from "../lib/format";
import type { Json } from "../lib/types";
import { CopyButton, cx } from "./primitives";

const TEXT_LIMIT = 4000;
const DEPTH_LIMIT = 40;

function render(v: Json): string {
  if (typeof v === "string") return v;
  let depth = 0;
  const seen: unknown[] = [];
  try {
    return (
      JSON.stringify(
        v,
        function (this: unknown, _key, val: unknown) {
          while (seen.length && seen[seen.length - 1] !== this) seen.pop();
          if (val && typeof val === "object") seen.push(val);
          depth = seen.length;
          return depth > DEPTH_LIMIT ? "[nested too deeply to show]" : val;
        },
        2,
      ) ?? String(v)
    );
  } catch {
    return String(v);
  }
}

interface ArtifactRef { $artifact: string; name?: string; size?: number; media_type?: string }
const isArtifact = (v: Json): v is ArtifactRef =>
  typeof v === "object" && v !== null && typeof (v as { $artifact?: unknown }).$artifact === "string";

/** Untrusted content: always a text node, cut to a limit until the reader asks for more. */
export function JsonView({ value, label, className }: { value: Json; label: string; className?: string }) {
  const [open, setOpen] = useState(false);
  const text = useMemo(() => render(value), [value]);
  if (value === null || value === undefined) return <p className="text-sm text-ink-3">{label}: none recorded</p>;
  if (isArtifact(value) && /^[0-9a-f]{64}$/.test(value.$artifact)) {
    return (
      <p className="text-sm">
        <a className="link" href={`/api/artifacts/${value.$artifact}`} download>
          Download {value.name ?? label.toLowerCase()}
        </a>
        <span className="text-ink-3">{typeof value.size === "number" && ` (${bytes(value.size)})`}, stored as a separate artifact because it is large</span>
      </p>
    );
  }
  const long = text.length > TEXT_LIMIT;
  return (
    <figure className={cx("min-w-0", className)}>
      <figcaption className="mb-1 flex items-center justify-between text-xs text-ink-3">
        <span>{label}</span>
        <CopyButton plain text={text} label={`Copy ${label.toLowerCase()}`} />
      </figcaption>
      <pre tabIndex={0} role="group" aria-label={label} className="max-h-96 overflow-auto whitespace-pre-wrap rounded-sm bg-chrome p-2.5 text-xs leading-relaxed text-ink [overflow-wrap:anywhere] dark:bg-chrome">
        {long && !open ? `${text.slice(0, TEXT_LIMIT)}…` : text}
      </pre>
      {long && (
        <button type="button" className="link mt-1 text-xs text-ink-2" onClick={() => setOpen(!open)}>
          {open ? "Show less" : `Show all ${text.length.toLocaleString("en-US")} characters`}
        </button>
      )}
    </figure>
  );
}
