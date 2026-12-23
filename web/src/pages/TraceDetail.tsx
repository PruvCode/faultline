import { useMutation, useQueryClient } from "@tanstack/react-query";
import * as Tabs from "@radix-ui/react-tabs";
import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { ChevronRight, X } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { deleteTrace, labelTrace, useSpans, useTrace } from "../lib/api";
import { count, duration, plural, shortId, sumTokens, tokens, usd, whenFull, words } from "../lib/format";
import type { Span, TraceDetail } from "../lib/types";
import { JsonView } from "../ui/JsonView";
import { KindIcon } from "../ui/kinds";
import { Button, buttonClass, Chip, cx, Dialog, Empty, ErrorState, Facts, Notice, Page, Skeleton, StatusMark } from "../ui/primitives";
import { TraceState } from "../ui/traces";

interface Node { span: Span; depth: number; kids: number }

function flatten(spans: Span[], closed: ReadonlySet<string>): Node[] {
  const ids = new Set(spans.map((s) => s.span_id));
  const children = new Map<string | null, Span[]>();
  for (const s of spans) {
    const p = s.parent_id && ids.has(s.parent_id) && s.parent_id !== s.span_id ? s.parent_id : null;
    const list = children.get(p);
    if (list) list.push(s);
    else children.set(p, [s]);
  }
  const out: Node[] = [];
  const seen = new Set<string>();
  // An explicit stack: recorded nesting can be deeper than the call stack, and parent links can be cyclic.
  const stack = (children.get(null) ?? []).map((span) => ({ span, depth: 0 })).reverse();
  while (stack.length) {
    const { span, depth } = stack.pop()!;
    if (seen.has(span.span_id)) continue;
    seen.add(span.span_id);
    const kids = children.get(span.span_id) ?? [];
    out.push({ span, depth, kids: kids.length });
    if (!closed.has(span.span_id)) for (let i = kids.length - 1; i >= 0; i--) stack.push({ span: kids[i]!, depth: depth + 1 });
  }
  return out;
}

export default function TraceDetailPage() {
  const { id = "" } = useParams();
  const q = useTrace(id);
  if (q.error && !q.data) return <Page title="Trace"><ErrorState error={q.error} retry={() => void q.refetch()} /></Page>;
  if (!q.data) return <Page title="Trace"><Skeleton rows={12} /></Page>;
  return <Detail key={id} d={q.data} />;
}

function Detail({ d }: { d: TraceDetail }) {
  const { trace, row, totals } = d;
  const [params, setParams] = useSearchParams();
  const spans = useSpans(trace.trace_id, trace.status === "running");
  const all = useMemo(() => spans.data?.pages.flatMap((p) => p.items) ?? [], [spans.data]);
  const selected = all.find((s) => s.span_id === params.get("span")) ?? null;
  const pick = (s: Span | null) => setParams((p) => { if (s) p.set("span", s.span_id); else p.delete("span"); return p; }, { replace: true, preventScrollReset: true });
  const failed = trace.outcome.status === "failure" || trace.status === "error";
  return (
    <Page
      wide
      title={trace.name}
      lede={
        <span className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
          <TraceState t={row} />
          {trace.outcome.detail && <span className="[overflow-wrap:anywhere]">{trace.outcome.detail}</span>}
          <span className="mono text-ink-3">{shortId(trace.trace_id)}</span>
          <span className="text-ink-3">{whenFull(trace.started_at)}</span>
        </span>
      }
      actions={
        <>
          {failed && <Link className={buttonClass("primary")} to={`/failures/${trace.trace_id}`}>Inspect failure</Link>}
          <Link className={buttonClass()} to={`/compare?${failed ? "candidate" : "baseline"}=${trace.trace_id}`}>Compare</Link>
          <Link className={buttonClass()} to={`/traces/${trace.trace_id}/graph`}>Graph</Link>
          <Link className={buttonClass()} to={`/replay?trace=${trace.trace_id}`}>Replay</Link>
          <Manage d={d} />
        </>
      }
    >
      {trace.status === "running" && <Notice tone="ink" title="This run is still going">The timeline updates every two seconds.</Notice>}
      {trace.status === "interrupted" && <Notice tone="warn" title="This run was interrupted">The process stopped before the trace was closed. Steps without an end were never finished.</Notice>}
      {trace.dropped_events > 0 && <Notice tone="warn" title={`${plural(trace.dropped_events, "event")} lost while recording`}>The timeline and totals are incomplete.</Notice>}
      {d.problems.length > 0 && <Notice tone="warn" title="The recording has gaps"><ul>{d.problems.slice(0, 20).map((p, i) => <li key={i}>{p}</li>)}</ul></Notice>}
      <dl className="mb-6 grid grid-cols-2 gap-x-6 gap-y-3 border-y border-line py-3 text-sm sm:grid-cols-3 lg:grid-cols-7">
        {([
          ["Duration", duration(trace.duration_ms)], ["Tool calls", count(totals.tool_calls)], ["Model calls", count(totals.llm_calls)], ["Errors", count(totals.errors)],
          ["Tokens", tokens(sumTokens(totals.input_tokens, totals.output_tokens))], ["Cost", usd(totals.cost_usd)],
          ["Cost source", totals.cost_source === "missing" ? "not reported" : totals.cost_source],
        ] as const).map(([k, v]) => <div key={k}><dt className="text-xs text-ink-3">{k}</dt><dd className={cx("num font-medium", v === "not reported" && "font-normal text-ink-3")}>{v}</dd></div>)}
      </dl>
      {spans.error && !spans.data ? <ErrorState error={spans.error} retry={() => void spans.refetch()} /> : !spans.data ? <Skeleton rows={10} label="Loading steps" /> : all.length === 0 ? (
        <Empty title="No steps were recorded in this trace">The run started and ended without calling a traced tool, model or agent.</Empty>
      ) : (
        <Waterfall d={d} spans={all} selected={selected} onSelect={pick} more={spans.hasNextPage ? { total: spans.data.pages[0]!.total, load: () => void spans.fetchNextPage(), busy: spans.isFetchingNextPage } : null} />
      )}
    </Page>
  );
}

function Waterfall({ d, spans, selected, onSelect, more }: {
  d: TraceDetail; spans: Span[]; selected: Span | null; onSelect: (s: Span | null) => void; more: { total: number; load: () => void; busy: boolean } | null;
}) {
  const [closed, setClosed] = useState<ReadonlySet<string>>(new Set());
  const nodes = useMemo(() => flatten(spans, closed), [spans, closed]);
  const t0 = d.trace.started_at;
  const total = useMemo(
    () => Math.max(d.trace.duration_ms ?? 0, ...spans.slice(0, 5000).map((s) => (s.started_at - t0) * 1000 + (s.duration_ms ?? 0)), 1),
    [d.trace.duration_ms, spans, t0],
  );
  const ref = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  useLayoutEffect(() => {
    const m = () => { if (ref.current) setTop(Math.round(ref.current.getBoundingClientRect().top + window.scrollY)); };
    m();
    const ro = new ResizeObserver(m);
    ro.observe(document.body);
    return () => ro.disconnect();
  }, []);
  const v = useWindowVirtualizer({ count: nodes.length, estimateSize: () => 32, overscan: 20, scrollMargin: top, scrollPaddingStart: 100, scrollPaddingEnd: 60 });

  // Bring a linked step into view once.
  const linked = useRef(false);
  useEffect(() => {
    if (linked.current || !top || !selected) return;
    linked.current = true;
    const i = nodes.findIndex((n) => n.span.span_id === selected.span_id);
    if (i > 12) v.scrollToIndex(i, { align: "center" });
  }, [top, selected, nodes, v]);

  const [narrow, setNarrow] = useState(() => !window.matchMedia("(min-width: 1100px)").matches);
  useEffect(() => {
    const m = window.matchMedia("(min-width: 1100px)");
    const on = () => setNarrow(!m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);

  const shown = selected ?? (narrow ? null : spans.find((s) => s.status === "error") ?? null);
  return (
    <div className="grid gap-x-8 min-[1100px]:grid-cols-[minmax(0,1fr)_380px]">
      <section aria-label="Timeline" className="min-w-0">
        <div className="sticky top-12 z-10 grid grid-cols-[minmax(0,1fr)_4.5rem] border-b border-line-strong bg-bg py-1.5 text-xs text-ink-3 md:top-0 md:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)_5rem]">
          <span>{plural(spans.length, "step")}{more && ` of ${count(more.total)}`}</span>
          <span className="num relative hidden h-4 md:block">
            {[0, 0.5, 1].map((f) => <span key={f} className={cx("absolute", f === 0.5 && "-translate-x-1/2", f === 1 && "-translate-x-full")} style={{ left: `${f * 100}%` }}>{duration(total * f)}</span>)}
          </span>
          <span className="text-right">Duration</span>
        </div>
        <div ref={ref} role="list" aria-label="Steps" className="relative" style={{ height: v.getTotalSize() }}>
          {v.getVirtualItems().map((it) => {
            const { span: s, depth, kids } = nodes[it.index]!;
            const left = Math.min(99.5, Math.max(0, (((s.started_at - t0) * 1000) / total) * 100));
            const width = s.duration_ms === null ? 100 - left : Math.max(0.4, (s.duration_ms / total) * 100);
            const open = !closed.has(s.span_id);
            return (
              <div key={s.span_id} role="listitem" className={cx("absolute inset-x-0 top-0 grid h-8 grid-cols-[minmax(0,1fr)_4.5rem] items-center border-b border-line hover:bg-chrome md:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)_5rem]", s === shown && "bg-raised")} style={{ transform: `translateY(${it.start - top}px)` }}>
                <div className="flex min-w-0 items-center gap-1" style={{ paddingLeft: Math.min(depth, 12) * 14 }}>
                  {kids > 0 ? (
                    <button type="button" aria-expanded={open} aria-label={`${open ? "Fold" : "Unfold"} ${s.name}`} className="relative z-[1] -ml-0.5 rounded-sm p-0.5 text-ink-3 hover:text-ink"
                      onClick={() => setClosed((c) => { const n = new Set(c); if (!n.delete(s.span_id)) n.add(s.span_id); return n; })}>
                      <ChevronRight aria-hidden size={13} className={cx("transition-transform", open && "rotate-90")} />
                    </button>
                  ) : <span className="w-[15px] shrink-0" />}
                  <button type="button" data-nav-item aria-pressed={s === shown} onClick={() => onSelect(s)} className="flex min-w-0 items-center gap-2 text-left outline-offset-1 after:absolute after:inset-0">
                    <KindIcon kind={s.kind} />
                    <span className={cx("mono truncate", s.status === "error" && "font-bold text-bad")}>{s.name}</span>
                    {s.status === "error" && <X aria-label="Error" size={13} strokeWidth={2.75} className="shrink-0 text-bad" />}
                    {s.status === "running" && <span className="text-xs text-ink-3">running</span>}
                    {s.status === "interrupted" && <span className="text-xs text-warn">interrupted</span>}
                    {s.attempt > 1 && <Chip>attempt {s.attempt}</Chip>}
                  </button>
                </div>
                <div aria-hidden className="relative hidden h-full md:block">
                  <span className={cx("absolute top-1/2 h-2 -translate-y-1/2 rounded-[2px]",
                    s.status === "error" ? "bg-[var(--mark-bad)]" : s.duration_ms === null ? "border border-dashed border-line-strong" : ["task", "agent", "custom"].includes(s.kind) ? "bg-line-strong opacity-45" : s.kind === "llm" ? "bg-ink-2" : "bg-line-strong")}
                    style={{ left: `${left}%`, width: `min(${width}%, ${100 - left}%)`, minWidth: 2 }} />
                </div>
                <span className="num text-right text-xs text-ink-2">{s.duration_ms === null ? "no end" : duration(s.duration_ms)}</span>
              </div>
            );
          })}
        </div>
        {more && <Button className="mt-3" disabled={more.busy} onClick={more.load}>{more.busy ? "Loading" : "Load more steps"}</Button>}
        <section className="mt-8 grid gap-6 md:grid-cols-2">
          <JsonView label="Run input" value={d.trace.input} />
          <JsonView label="Run output" value={d.trace.output} />
          <JsonView label="Environment" value={Object.keys(d.trace.environment).length ? d.trace.environment : null} />
          <JsonView label="Metadata" value={Object.keys(d.trace.metadata).length ? d.trace.metadata : null} />
        </section>
      </section>
      {narrow ? (
        <Dialog side open={!!selected} onOpenChange={(o) => !o && onSelect(null)} title={selected?.name ?? "Step"}>{selected && <SpanPanel s={selected} spans={spans} onSelect={onSelect} />}</Dialog>
      ) : (
        <aside aria-label="Step detail" className="sticky top-0 max-h-screen self-start overflow-y-auto border-l border-line py-2 pl-6">
          {shown ? <><h2 className="mono mb-3 font-bold [overflow-wrap:anywhere]">{shown.name}</h2><SpanPanel key={shown.span_id} s={shown} spans={spans} onSelect={onSelect} /></> : <p className="text-sm text-ink-3">Choose a step to see what went in and what came out.</p>}
        </aside>
      )}
    </div>
  );
}

function SpanPanel({ s, spans, onSelect }: { s: Span; spans: Span[]; onSelect: (s: Span) => void }) {
  const tab = "rounded-sm px-2 py-1 text-sm text-ink-2 hover:text-ink data-[state=active]:bg-raised data-[state=active]:font-medium data-[state=active]:text-ink";
  const deps = s.depends_on.map((id) => [id, spans.find((x) => x.span_id === id)] as const);
  return (
    <Tabs.Root defaultValue="data">
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <Chip>{words(s.kind)}</Chip><StatusMark status={s.status} />
        {s.side_effect && <Chip>side effect</Chip>}{s.streamed && <Chip>streamed</Chip>}
      </div>
      {s.error && (
        <div className="mb-4 border-l-2 border-bad pl-3 text-sm">
          <p className="font-semibold text-bad">{s.error.type} <span className="font-normal">({words(s.error.category)})</span></p>
          <p className="[overflow-wrap:anywhere]">{s.error.message}</p>
          {s.error.handled !== null && <p className="text-ink-3">{s.error.handled ? "The agent handled this error." : "Nothing handled this error."}</p>}
        </div>
      )}
      <Tabs.List aria-label="Step detail" className="mb-3 flex gap-1 border-b border-line pb-2">
        <Tabs.Trigger className={tab} value="data">Data</Tabs.Trigger>
        <Tabs.Trigger className={tab} value="usage">Usage</Tabs.Trigger>
        <Tabs.Trigger className={tab} value="events">Events ({s.events.length})</Tabs.Trigger>
        <Tabs.Trigger className={tab} value="more">Attributes</Tabs.Trigger>
      </Tabs.List>
      <Tabs.Content value="data" className="space-y-4">
        <JsonView label="Input" value={s.input} />
        <JsonView label="Output" value={s.output} />
        {s.output_fidelity === "lossy" && <p className="text-xs text-warn">The output could not be stored exactly, so a replay cannot hand it back unchanged.</p>}
      </Tabs.Content>
      <Tabs.Content value="usage">
        <Facts items={[
          ["Duration", duration(s.duration_ms)], ["Model", s.model?.model ?? "not reported"], ["Provider", s.model?.provider ?? "not reported"],
          ["Prompt version", s.model?.prompt_version ?? "not reported"],
          ["Input tokens", tokens(s.usage?.input_tokens)], ["Output tokens", tokens(s.usage?.output_tokens)], ["Cached tokens", tokens(s.usage?.cached_tokens)], ["Reasoning tokens", tokens(s.usage?.reasoning_tokens)],
          ["Cost", s.cost?.usd != null ? `${usd(s.cost.usd)} (${s.cost.source})` : usd(null)],
        ]} />
        {s.model && Object.keys(s.model.config).length > 0 && <JsonView className="mt-4" label="Model settings" value={s.model.config} />}
      </Tabs.Content>
      <Tabs.Content value="events" className="space-y-3">
        {s.events.length ? s.events.slice(0, 200).map((e) => <div key={e.seq}><p className="mono text-sm">{e.name}</p>{e.data != null && <JsonView label="Event data" value={e.data} />}</div>) : <p className="text-sm text-ink-3">No events were recorded in this step.</p>}
      </Tabs.Content>
      <Tabs.Content value="more" className="space-y-4">
        <Facts items={[
          ["Step id", <span key="i" className="mono">{s.span_id}</span>], ["Attempt", s.attempt], ["Started", whenFull(s.started_at)],
          ["Depends on", deps.length ? <span key="d" className="flex flex-wrap gap-x-2">{deps.map(([id, x]) => x ? <button key={id} type="button" className="link mono" onClick={() => onSelect(x)}>{x.name}</button> : <span key={id} className="mono">{shortId(id)}</span>)}</span> : "nothing declared"],
        ]} />
        <JsonView label="Attributes" value={Object.keys(s.attributes).length ? s.attributes : null} />
      </Tabs.Content>
    </Tabs.Root>
  );
}

function Manage({ d }: { d: TraceDetail }) {
  const [open, setOpen] = useState(false);
  const [label, setLabel] = useState(d.trace.label ?? "");
  const [sure, setSure] = useState(false);
  const client = useQueryClient();
  const navigate = useNavigate();
  const save = useMutation({ mutationFn: () => labelTrace(d.trace.trace_id, label), onSuccess: () => { setOpen(false); return client.invalidateQueries(); } });
  const del = useMutation({
    mutationFn: () => deleteTrace(d.trace.trace_id),
    onSuccess: async () => { await navigate("/traces"); client.removeQueries({ queryKey: ["trace", d.trace.trace_id] }); await client.invalidateQueries(); },
  });
  return (
    <>
      <Button onClick={() => { setOpen(true); setSure(false); }}>Edit</Button>
      <Dialog open={open} onOpenChange={setOpen} title="Edit trace">
        <form onSubmit={(e) => { e.preventDefault(); save.mutate(); }} className="flex items-end gap-2">
          <label className="min-w-0 flex-1 text-sm text-ink-2">Label
            <input value={label} onChange={(e) => setLabel(e.target.value)} className="mt-1 block h-8 w-full rounded-md border border-line-strong bg-bg px-2.5 text-ink" />
          </label>
          <Button type="submit" variant="primary" disabled={save.isPending}>Save label</Button>
        </form>
        <div className="mt-6 border-t border-line pt-4">
          {sure ? (
            <div className="flex flex-wrap items-center gap-2"><p className="mr-auto text-sm">This removes the trace and its events for good.</p><Button variant="danger" disabled={del.isPending} onClick={() => del.mutate()}>Delete for good</Button><Button onClick={() => setSure(false)}>Keep it</Button></div>
          ) : <Button variant="danger" onClick={() => setSure(true)}>Delete trace</Button>}
        </div>
        {(save.error || del.error) && <div className="mt-4"><ErrorState error={save.error ?? del.error} /></div>}
      </Dialog>
    </>
  );
}
