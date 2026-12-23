import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { useFacets, useTraces, type TraceFilters } from "../lib/api";
import { plural } from "../lib/format";
import { useKeys } from "../lib/keyboard";
import { Button, Empty, ErrorState, Page, Skeleton } from "../ui/primitives";
import { Select } from "../ui/Select";
import { TraceTable } from "../ui/traces";

const KEYS = ["search", "status", "outcome", "tool", "model", "experiment_id"] as const;
const RANGES: Record<string, number> = { "1": 1, "7": 7, "30": 30, "90": 90 };

export default function TracesPage() {
  const [params, setParams] = useSearchParams();
  const range = params.get("range") ?? "";
  // Rounded to the minute so the query key is stable between renders.
  const [now] = useState(() => Math.floor(Date.now() / 60_000) * 60);
  const filters: TraceFilters = Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? undefined]));
  if (RANGES[range]) filters.since = String(now - RANGES[range] * 86_400);
  const active = KEYS.some((k) => params.get(k)) || range !== "";

  const set = (k: string, v: string) =>
    setParams((p) => {
      if (v) p.set(k, v);
      else p.delete(k);
      return p;
    }, { replace: true });

  const [text, setText] = useState(params.get("search") ?? "");
  useEffect(() => {
    const t = setTimeout(() => {
      if (text !== (params.get("search") ?? "")) set("search", text);
    }, 250);
    return () => clearTimeout(t);
  });
  useKeys({ "/": () => document.getElementById("trace-search")?.focus() });

  const facets = useFacets();
  const q = useTraces(filters);
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  const any = (label: string) => ({ value: "", label });

  return (
    <Page title="Traces" lede="Every recorded agent run, newest first.">
      <div role="search" className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-[minmax(0,2fr)_repeat(5,minmax(0,1fr))]">
        <input id="trace-search" type="search" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search traces"
          placeholder="Search name, label or id" className="col-span-2 h-8 rounded-md border border-line-strong bg-bg px-2.5 text-sm placeholder:text-ink-3 md:col-span-1" />
        <Select hideLabel label="Time" value={range} onChange={(v) => set("range", v)} options={[any("Any time"), { value: "1", label: "Last day" }, { value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }]} />
        <Select hideLabel label="Outcome" value={params.get("outcome") ?? ""} onChange={(v) => set("outcome", v)} options={[any("Any outcome"), { value: "success", label: "Success" }, { value: "failure", label: "Failure" }, { value: "unknown", label: "Unknown" }]} />
        <Select hideLabel label="Status" value={params.get("status") ?? ""} onChange={(v) => set("status", v)} options={[any("Any status"), { value: "ok", label: "OK" }, { value: "error", label: "Error" }, { value: "running", label: "Running" }, { value: "interrupted", label: "Interrupted" }]} />
        <Select hideLabel label="Tool" value={params.get("tool") ?? ""} onChange={(v) => set("tool", v)} options={[any("Any tool"), ...(facets.data?.tools ?? []).filter(Boolean).map((x) => ({ value: x, label: x }))]} />
        <Select hideLabel label="Model" value={params.get("model") ?? ""} onChange={(v) => set("model", v)} options={[any("Any model"), ...(facets.data?.models ?? []).filter(Boolean).map((x) => ({ value: x, label: x }))]} />
      </div>
      {q.data ? (
        items.length ? (
          <div className={q.isPlaceholderData ? "opacity-60" : undefined}>
            <TraceTable items={items} />
            <div className="mt-4 flex items-center gap-4 text-sm text-ink-3">
              <span>{plural(items.length, "trace")} shown</span>
              {q.hasNextPage && <Button data-nav-item disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>{q.isFetchingNextPage ? "Loading" : "Load more"}</Button>}
              {q.isFetchNextPageError && <span role="alert" className="text-bad">The next page did not load. Try again.</span>}
            </div>
          </div>
        ) : active ? (
          <Empty title="No trace matches these filters" action={<Button onClick={() => { setText(""); setParams({}, { replace: true }); }}>Clear filters</Button>} />
        ) : (
          <Empty title="No traces in this project" command="faultline demo">
            Record your own agent by wrapping it in a trace, or run the demo to see two finished runs right away.
          </Empty>
        )
      ) : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : <Skeleton rows={12} label="Loading traces" />}
    </Page>
  );
}
