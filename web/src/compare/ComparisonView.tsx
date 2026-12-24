import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, ChevronRight, Split } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { count, duration, shortId, tokens, usd } from "../lib/format";
import { useKeys } from "../lib/keyboard";
import type { DivergenceReport, SideTotals } from "../lib/types";
import { Button, ConfidenceMark, cx, Dialog, Notice, OutcomeMark } from "../ui/primitives";
import { EvidencePanel } from "./EvidencePanel";
import { BASIS, buildItems, headline, indexReport, type Index, type Item } from "./model";
import { FaultHead, OutcomeRow, RunRow, StepRow } from "./Rows";

function useWide(query: string): boolean {
  const [wide, setWide] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setWide(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, [query]);
  return wide;
}

export function ComparisonView({ report, actions, embedded }: { report: DivergenceReport; actions?: ReactNode; embedded?: boolean }) {
  const ix = useMemo(() => indexReport(report), [report]);
  const [params, setParams] = useSearchParams();
  const [showBenign, setShowBenign] = useState(true);
  const [expandAll, setExpandAll] = useState(false);
  const [openRuns, setOpenRuns] = useState<ReadonlySet<string>>(new Set());
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(new Set());
  const [selected, setSelected] = useState<string | null>(null);
  const [drawer, setDrawer] = useState(false);
  const [crack, setCrack] = useState(true);
  const wide = useWide("(min-width: 1280px)");

  const items = useMemo(() => buildItems(ix, { hideBenign: !showBenign, openRuns, expandAll }), [ix, showBenign, openRuns, expandAll]);
  const at = useRef(-1);

  const listRef = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  useLayoutEffect(() => {
    const measure = () => {
      if (listRef.current) setTop(Math.round(listRef.current.getBoundingClientRect().top + window.scrollY));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(document.body);
    return () => ro.disconnect();
  }, []);

  const virtual = useWindowVirtualizer({
    count: items.length,
    getItemKey: (i) => items[i]!.key,
    estimateSize: (i) => {
      const it = items[i]!;
      return it.type === "run" ? 40 : it.type === "outcome" ? 120 : it.type === "fault" || it.fault ? 260 : it.row.relation === "same" ? 34 : 84;
    },
    overscan: 10,
    scrollMargin: top,
    scrollPaddingStart: 120,
    scrollPaddingEnd: 80,
  });

  const focusItem = useCallback(
    (i: number, align: "auto" | "center" = "auto") => {
      at.current = i;
      const key = items[i]?.key;
      virtual.scrollToIndex(i, { align });
      let tries = 0;
      const find = () => {
        const el = listRef.current?.querySelector<HTMLElement>(`[data-item="${key}"] [data-row-button]`);
        if (el) el.focus({ preventScroll: true });
        else if (tries++ < 20) requestAnimationFrame(find);
      };
      requestAnimationFrame(find);
    },
    [items, virtual],
  );

  const goToRow = useCallback(
    (row: number) => {
      const i = items.findIndex((x) => (x.type === "row" && x.row.row === row) || (x.type === "run" && x.rows.some((r) => r.row === row)));
      if (i < 0) return;
      const it = items[i]!;
      if (it.type === "run") setOpenRuns((s) => new Set(s).add(it.key));
      focusItem(i, "center");
    },
    [items, focusItem],
  );

  // Open at a linked step once.
  const linked = params.get("step");
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || !linked || !top) return;
    opened.current = true;
    const row = Number(linked) - 1;
    // The rows only exist once the report has loaded, so the link cannot be applied during render.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (Number.isInteger(row)) goToRow(row);
  }, [linked, top, goToRow]);

  const select = (id: string, jump = true) => {
    setSelected(id);
    const row = ix.byId.get(id)?.row;
    if (jump && row !== null && row !== undefined) goToRow(row);
    if (!wide) setDrawer(!jump);
  };

  const stops = useMemo(
    () =>
      items.flatMap((x, i) => {
        if (x.type === "fault") return [i];
        if (x.type !== "row") return [];
        const s = ix.significance(x.row);
        return s === "meaningful" || s === "uncertain" ? [i] : [];
      }),
    [items, ix],
  );
  const jump = (dir: 1 | -1) => {
    const focused = document.activeElement?.closest<HTMLElement>("[data-index]");
    const here = focused && listRef.current?.contains(focused) ? Number(focused.dataset.index) : at.current;
    const next = dir > 0 ? stops.find((i) => i > here) ?? stops[0] : stops.findLast((i) => i < here) ?? stops.at(-1);
    if (next === undefined) return;
    const it = items[next]!;
    const d = it.type === "fault" ? it.fault.id : it.type === "row" ? it.row.divergence_ids[0] : undefined;
    if (d) setSelected(d);
    focusItem(next, "center");
  };
  const toggle = (row: number) =>
    setExpanded((s) => {
      const n = new Set(s);
      if (!n.delete(row)) n.add(row);
      return n;
    });
  const move = (d: number) => focusItem(Math.max(0, Math.min(items.length - 1, at.current + d)));

  useKeys({
    n: () => jump(1),
    p: () => jump(-1),
    j: () => move(1),
    k: () => move(-1),
    b: () => setShowBenign(!showBenign),
    e: () => (wide ? document.getElementById("evidence")?.focus() : setDrawer(true)),
  });

  const share = (row: number) => {
    const p = new URLSearchParams(params);
    p.set("step", String(row + 1));
    opened.current = true;
    setParams(p, { replace: true, preventScrollReset: true });
  };

  const counts = { meaningful: 0, uncertain: 0, benign: 0 };
  for (const d of report.divergences) counts[d.significance]++;
  const panel = (
    <EvidencePanel ix={ix} selected={(selected && ix.byId.get(selected)) || ix.fault || report.divergences[0] || null} onSelect={(id) => select(id)} />
  );

  const renderItem = (it: Item) => {
    if (it.type === "outcome") return <OutcomeRow ix={ix} />;
    if (it.type === "run") return <RunRow ix={ix} run={it} onOpen={() => setOpenRuns((s) => new Set(s).add(it.key))} />;
    const open = () => {
      setSelected(it.fault?.id ?? null);
      if (wide) document.getElementById("evidence")?.focus();
      else setDrawer(true);
    };
    if (it.type === "fault") return <div data-testid="first-divergence"><FaultHead ix={ix} fault={it.fault} animate={crack} onEvidence={open} focusable /></div>;
    const row = (
      <StepRow
        ix={ix}
        row={it.row}
        expanded={expanded.has(it.row.row)}
        isFault={!!it.fault}
        onToggle={() => {
          toggle(it.row.row);
          share(it.row.row);
          const d = it.row.divergence_ids[0];
          if (d) setSelected(d);
        }}
        onGoTo={goToRow}
      />
    );
    return it.fault ? (
      <div data-testid="first-divergence" className="bg-fault-wash">
        <FaultHead ix={ix} fault={it.fault} animate={crack} onEvidence={open} />
        {row}
      </div>
    ) : row;
  };

  return (
    <div className={embedded ? "" : "px-4 py-6 md:px-8"}>
      <VerdictHeader ix={ix} actions={actions} embedded={embedded} />
      {report.warnings.length > 0 && (
        <Notice tone="warn" title={report.warnings.length === 1 ? "One caution about this comparison" : `${report.warnings.length} cautions about this comparison`}>
          <ul>{report.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
        </Notice>
      )}
      <DeltaStrip report={report} />

      <div className={cx("grid gap-x-8", wide && "grid-cols-[minmax(0,1fr)_336px]")}>
        <section aria-label="Aligned steps" className="min-w-0">
          <div className="sticky top-12 z-20 bg-bg md:top-0">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 py-2 text-sm">
              <span className="text-ink-2">
                {report.divergences.length === 0 ? "No differences" : [
                  counts.meaningful && `${counts.meaningful} meaningful`,
                  counts.uncertain && `${counts.uncertain} uncertain`,
                  counts.benign && `${counts.benign} benign`,
                ].filter(Boolean).join(", ") + (report.divergences.length === 1 ? " difference" : " differences")}
              </span>
              <span className="ml-auto flex items-center gap-1">
                <Button className="px-2" disabled={!stops.length} onClick={() => jump(-1)} aria-label="Previous divergence" title="Previous divergence (p)"><ArrowUp aria-hidden size={14} /></Button>
                <Button className="px-2" disabled={!stops.length} onClick={() => jump(1)} aria-label="Next divergence" title="Next divergence (n)"><ArrowDown aria-hidden size={14} /></Button>
                {!wide && <Button onClick={() => setDrawer(true)}><Split aria-hidden size={14} />Evidence</Button>}
              </span>
              <Check label="Benign differences" checked={showBenign} onChange={setShowBenign} />
              <Check label="Every identical step" checked={expandAll} onChange={setExpandAll} />
            </div>
            <div className="cmp-head border-b border-t border-line-strong py-1.5">
              <SideHead which="Baseline" id={report.baseline_id} side={report.baseline} />
              <SideHead which="Candidate" id={report.candidate_id} side={report.candidate} />
            </div>
          </div>
          <div ref={listRef} role="list" aria-label="Steps, baseline beside candidate" className="relative" style={{ height: virtual.getTotalSize() }}>
            {virtual.getVirtualItems().map((v) => (
              <div
                key={v.key}
                role="listitem"
                data-index={v.index}
                data-item={items[v.index]!.key}
                ref={virtual.measureElement}
                onFocus={() => { at.current = v.index; }}
                onAnimationEnd={() => setCrack(false)}
                className="absolute inset-x-0 top-0"
                style={{ transform: `translateY(${v.start - virtual.options.scrollMargin}px)` }}
              >
                {renderItem(items[v.index]!)}
              </div>
            ))}
          </div>
        </section>
        {wide && (
          <aside id="evidence" tabIndex={-1} aria-label="Evidence" className="sticky top-0 max-h-screen self-start overflow-y-auto border-l border-line py-3 pl-6">
            {panel}
          </aside>
        )}
      </div>
      {!wide && (
        <Dialog side open={drawer} onOpenChange={setDrawer} title="Evidence">
          {panel}
        </Dialog>
      )}
    </div>
  );
}

function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-center gap-1.5 text-ink-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-3.5 accent-ink" />
      {label}
    </label>
  );
}

function SideHead({ which, id, side }: { which: "Baseline" | "Candidate"; id: string; side: SideTotals }) {
  return (
    <div className={cx("flex min-w-0 flex-wrap items-center gap-x-3", which === "Baseline" ? "cmp-base" : "cmp-cand")}>
      <span className="font-semibold">{which}</span>
      <OutcomeMark outcome={side.outcome.status} />
      <Link to={`/traces/${id}`} className="link mono text-xs text-ink-2">{shortId(id)}</Link>
    </div>
  );
}

function VerdictHeader({ ix, actions, embedded }: { ix: Index; actions?: ReactNode; embedded?: boolean }) {
  const { report, fault } = ix;
  const H = embedded ? "h2" : "h1";
  const basis = report.origin && report.origin.divergence_id === fault?.id ? BASIS[report.origin.basis] : null;
  return (
    <header data-testid="verdict" className="mb-6">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <p className="min-w-0 text-sm text-ink-2 [overflow-wrap:anywhere]">{report.task}</p>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      <H className="max-w-[30ch] text-2xl font-semibold tracking-tight">{headline(ix)}</H>
      {fault && <p className="mt-2 max-w-[70ch] text-lg text-fault [overflow-wrap:anywhere]">{fault.title}</p>}
      {report.summary && <p className="mt-2 max-w-[76ch] text-ink-2 [overflow-wrap:anywhere]">{report.summary}</p>}
      <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm">
        <ConfidenceMark level={report.confidence} />
        {basis && (
          <span className="text-ink-2">
            Basis: {basis.label.toLowerCase()}{report.origin?.basis !== "intervention" && ". Cause not tested"}
          </span>
        )}
        {report.stats.approximate && <span className="text-warn">Alignment is approximate because the runs are very long</span>}
      </div>
    </header>
  );
}

function delta(a: number | null, b: number | null): string {
  if (a === null || b === null) return "no difference can be given";
  if (a === b) return "no change";
  if (a === 0) return `up from 0`;
  const p = ((b - a) / a) * 100;
  return `${p > 0 ? "+" : "−"}${Math.abs(p) < 1 ? "<1" : Math.abs(p) >= 1000 ? count(Math.round(Math.abs(p))) : Math.round(Math.abs(p))}%`;
}

function DeltaStrip({ report: { baseline: b, candidate: c } }: { report: DivergenceReport }) {
  const cells: [string, number | null, number | null, (n: number | null) => string][] = [
    ["Cost", b.cost_usd, c.cost_usd, usd],
    ["Tokens", b.tokens, c.tokens, tokens],
    ["Duration", b.duration_ms, c.duration_ms, duration],
    ["Steps", b.operations, c.operations, (n) => count(n ?? 0)],
    ["Tool calls", b.tool_calls, c.tool_calls, (n) => count(n ?? 0)],
    ["Model calls", b.llm_calls, c.llm_calls, (n) => count(n ?? 0)],
  ];
  return (
    <dl data-testid="deltas" className="mb-6 grid grid-cols-2 gap-x-6 gap-y-3 border-t border-line pt-3 sm:grid-cols-3 lg:grid-cols-6">
      {cells.map(([name, x, y, f]) => (
        <div key={name} className="min-w-0">
          <dt className="text-xs text-ink-3">{name}</dt>
          <dd className="num text-sm">
            <span className="text-ink-2">{f(x)}</span>
            <ChevronRight aria-label="then" size={12} className="mx-0.5 inline text-ink-3" />
            <span className="font-semibold">{f(y)}</span>
            <span className="block text-xs text-ink-3">{delta(x, y)}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

