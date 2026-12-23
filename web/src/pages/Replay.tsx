import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router";
import { ComparisonView } from "../compare/ComparisonView";
import { replay, useAgents, useReplays, useSpans, type ReplayRequest } from "../lib/api";
import { ago, plural, preview, shortId, whenFull } from "../lib/format";
import type { AgentInfo, AgentVariable, ReplayMode } from "../lib/types";
import { Button, cx, Empty, ErrorState, Load, Page, Section, VerdictMark } from "../ui/primitives";
import { ReplayResult } from "../ui/replay";
import { Select } from "../ui/Select";
import { TracePicker } from "../ui/traces";

const MODES: { value: Exclude<ReplayMode, "live">; label: string; text: string }[] = [
  { value: "playback", label: "Playback", text: "Shows the recording again. Runs nothing." },
  { value: "fixture", label: "Fixture", text: "Runs your agent's code against the recorded answers." },
  { value: "counterfactual", label: "Counterfactual", text: "Runs it with something changed, to test what made the difference." },
];
const asText = (v: unknown) => (typeof v === "string" ? v : v === null || v === undefined ? "" : JSON.stringify(v));

type Parsed = { ok: true; value: unknown } | { ok: false; message: string };
function parse(v: AgentVariable, text: string): Parsed {
  const t = v.type.toLowerCase();
  if (/^(str|string)/.test(t)) return { ok: true, value: text };
  if (text.trim() === "") return { ok: false, message: "Give a value." };
  if (/^(int|integer)/.test(t)) return /^-?\d+$/.test(text.trim()) ? { ok: true, value: Number(text) } : { ok: false, message: "Needs a whole number." };
  if (/^(float|number)/.test(t)) return Number.isFinite(Number(text)) ? { ok: true, value: Number(text) } : { ok: false, message: "Needs a number." };
  return json(text);
}
function json(text: string): Parsed {
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch (e) {
    return { ok: false, message: `Not valid JSON: ${e instanceof Error ? e.message : "cannot be read"}` };
  }
}

const input = "h-8 w-full rounded-md border border-line-strong bg-bg px-2.5 text-sm text-ink aria-invalid:border-bad";

function VariableField({ name, v, value, onChange }: { name: string; v: AgentVariable; value: string; onChange: (t: string) => void }) {
  const initial = asText(v.default);
  const changed = value !== initial;
  const result = parse(v, value);
  const id = `var-${name}`;
  let control;
  if (v.choices?.length) control = <Select hideLabel label={name} value={value} onChange={onChange} options={v.choices.map((c) => ({ value: asText(c), label: asText(c) || "(empty)" }))} />;
  else if (/^bool/.test(v.type.toLowerCase())) control = <Select hideLabel label={name} value={value} onChange={onChange} options={[{ value: "true", label: "true" }, { value: "false", label: "false" }]} />;
  else if (/^(str|string)/.test(v.type.toLowerCase()) && initial.length > 60) control = <textarea id={id} aria-label={name} rows={4} value={value} onChange={(e) => onChange(e.target.value)} className={cx(input, "h-auto py-1.5")} />;
  else control = <input id={id} aria-label={name} aria-invalid={!result.ok} value={value} onChange={(e) => onChange(e.target.value)} className={input} />;
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between gap-2 text-sm">
        <span className={cx("mono", changed ? "font-bold" : "text-ink-2")}>{name}</span>
        {changed ? <button type="button" className="link text-xs text-ink-2" onClick={() => onChange(initial)}>Back to {preview(v.default, 24) || "default"}</button> : <span className="text-xs text-ink-3">{v.type}</span>}
      </div>
      {control}
      {!result.ok && <p className="mt-0.5 text-xs text-bad">{result.message}</p>}
    </div>
  );
}

export default function ReplayPage() {
  const [params, setParams] = useSearchParams();
  const trace = params.get("trace") ?? "";
  const mode = (MODES.find((m) => m.value === params.get("mode"))?.value ?? "fixture") as (typeof MODES)[number]["value"];
  const set = (k: string, v: string) => setParams((p) => { if (v) p.set(k, v); else p.delete(k); return p; }, { replace: true, preventScrollReset: true });
  const agents = useAgents();
  const [agentName, setAgentName] = useState("");
  const agent: AgentInfo | undefined = agents.data?.find((a) => a.name === agentName) ?? (agents.data?.length === 1 ? agents.data[0] : undefined);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [overrides, setOverrides] = useState<{ tool: string; text: string }[]>([]);
  const client = useQueryClient();
  const run = useMutation({ mutationFn: replay, onSettled: () => client.invalidateQueries({ queryKey: ["replays"] }) });
  const history = useReplays();
  const [openRun, setOpenRun] = useState<string | null>(null);

  const changes: Record<string, unknown> = {};
  let invalid = false;
  if (mode === "counterfactual" && agent) {
    for (const [name, v] of Object.entries(agent.variables)) {
      const text = edits[name];
      if (text === undefined || text === asText(v.default)) continue;
      const r = parse(v, text);
      if (r.ok) changes[name] = r.value;
      else invalid = true;
    }
  }
  const tools: Record<string, unknown> = {};
  if (mode === "counterfactual") for (const o of overrides) {
    const r = json(o.text);
    if (o.tool && r.ok) tools[o.tool] = r.value;
    else invalid = true;
  }
  const altered = Object.keys(changes).length + Object.keys(tools).length;
  const needsAgent = mode !== "playback" && !agent;
  const why = !trace ? "Choose a run to replay." : needsAgent ? "Choose which agent to run." : invalid ? "Fix the values marked above." : mode === "counterfactual" && !altered ? "Change at least one thing." : null;
  const go = () => {
    const body: ReplayRequest = { trace, mode };
    if (mode !== "playback" && agent) body.agent = agent.name;
    if (mode === "counterfactual") { body.changes = changes; body.tool_overrides = tools; }
    run.mutate(body);
  };

  return (
    <>
      <Page wide title="Replay" lede="Run a recorded task again, with everything held still except what you choose to change. Live replay, which calls real tools and models, is only available from the command line.">
        <div className="grid gap-x-12 gap-y-8 lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)]">
          <form className="space-y-6" onSubmit={(e) => { e.preventDefault(); if (!why) go(); }}>
            <TracePicker label="Recorded run" value={trace} onChange={(v) => set("trace", v)} />
            <fieldset>
              <legend className="mb-1 text-sm text-ink-2">How to replay it</legend>
              <div className="divide-y divide-line border-y border-line">
                {MODES.map((m) => (
                  <label key={m.value} className="flex cursor-pointer items-start gap-2.5 py-2">
                    <input type="radio" name="mode" checked={mode === m.value} onChange={() => set("mode", m.value)} className="mt-1 accent-ink" />
                    <span className="text-sm"><span className="block font-medium">{m.label}</span><span className="text-ink-2">{m.text}</span></span>
                  </label>
                ))}
              </div>
            </fieldset>
            {mode !== "playback" && (
              <Load query={agents} rows={2}>
                {(list) => list.length ? (
                  <div>
                    <Select label="Agent to run" value={agent?.name ?? ""} onChange={(v) => { setAgentName(v); setEdits({}); }} options={list.map((a) => ({ value: a.name, label: a.name }))} placeholder="Choose an agent" />
                    {agent && <p className="mt-1 text-xs text-ink-3 [overflow-wrap:anywhere]">{agent.description} <span className="mono">{agent.target}</span></p>}
                  </div>
                ) : <Empty title="No agent is registered">List your agent in <code>faultline.yaml</code> so it can be run again.</Empty>}
              </Load>
            )}
            {mode === "counterfactual" && agent && (
              <fieldset className="space-y-3">
                <legend className="mb-2 font-semibold">What to change</legend>
                {Object.entries(agent.variables).map(([name, v]) => <VariableField key={name} name={name} v={v} value={edits[name] ?? asText(v.default)} onChange={(t) => setEdits((x) => ({ ...x, [name]: t }))} />)}
                {!Object.keys(agent.variables).length && <p className="text-sm text-ink-3">This agent declares no variables. You can still change what a tool answers.</p>}
              </fieldset>
            )}
            {mode === "counterfactual" && (
              <fieldset className="space-y-3">
                <legend className="mb-1 font-semibold">Tool answers</legend>
                {overrides.map((o, i) => (
                  <Override key={i} o={o} trace={trace} onChange={(n) => setOverrides((x) => x.map((y, j) => (j === i ? n : y)))} onRemove={() => setOverrides((x) => x.filter((_, j) => j !== i))} />
                ))}
                <Button onClick={() => setOverrides((x) => [...x, { tool: "", text: "" }])}><Plus aria-hidden size={14} />Replace a tool's answer</Button>
              </fieldset>
            )}
            <div className="flex flex-wrap items-center gap-3 border-t border-line pt-4">
              <Button type="submit" variant="primary" disabled={!!why || run.isPending}>{run.isPending ? "Replaying" : "Replay run"}</Button>
              <span className="text-sm text-ink-3">{why ?? (mode === "counterfactual" ? `${plural(altered, "change")}, everything else as recorded` : "Uses no network and no paid model")}</span>
            </div>
          </form>
          <div className="min-w-0">
            {run.error ? <ErrorState error={run.error} retry={go} /> : run.data ? (
              <Section title="Result"><ReplayResult run={run.data.run} /></Section>
            ) : (
              <Section title="Earlier replays">
                <Load query={history} rows={4}>
                  {(h) => h.length ? (
                    <ul className="border-t border-line-strong">
                      {h.map((x) => (
                        <li key={x.id} className="border-b border-line">
                          <button type="button" data-nav-item aria-expanded={openRun === x.id} onClick={() => setOpenRun(openRun === x.id ? null : x.id)} className="flex w-full flex-wrap items-center gap-x-4 gap-y-0.5 py-2 text-left text-sm hover:bg-chrome">
                            <span className="w-28 font-medium">{MODES.find((m) => m.value === x.run.mode)?.label ?? "Live"}</span>
                            <VerdictMark value={x.run.status === "invalid" ? "invalid" : x.run.comparability} />
                            <span className="mono text-xs text-ink-3">{shortId(x.run.source_trace_id)}</span>
                            <span className="ml-auto text-ink-3" title={whenFull(x.created_at)}>{ago(x.created_at)}</span>
                          </button>
                          {openRun === x.id && <div className="pb-6 pt-2"><ReplayResult run={x.run} /></div>}
                        </li>
                      ))}
                    </ul>
                  ) : <Empty title="Nothing replayed yet">Choose a recorded run and replay it. The result appears here.</Empty>}
                </Load>
              </Section>
            )}
          </div>
        </div>
      </Page>
      {run.data?.report && !run.isPending && (
        <div className="border-t border-line-strong px-4 pt-8 md:px-8">
          <ComparisonView key={run.data.run.id ?? run.submittedAt} embedded report={run.data.report} />
        </div>
      )}
    </>
  );
}

function Override({ o, trace, onChange, onRemove }: { o: { tool: string; text: string }; trace: string; onChange: (o: { tool: string; text: string }) => void; onRemove: () => void }) {
  const spans = useSpans(trace, false);
  const recorded = spans.data?.pages.flatMap((p) => p.items).filter((s) => s.kind === "tool" || s.kind === "retrieval") ?? [];
  const names = [...new Set(recorded.map((s) => s.name))];
  const r = json(o.text);
  const choose = (tool: string) => onChange({ tool, text: o.text || JSON.stringify(recorded.find((s) => s.name === tool)?.output ?? null, null, 2) });
  return (
    <div className="space-y-2 border-l-2 border-line-strong pl-3">
      <div className="flex items-center gap-2">
        {names.length ? <Select hideLabel label="Tool" className="flex-1" value={o.tool} onChange={choose} options={names.map((n) => ({ value: n, label: n }))} placeholder="Choose a tool" />
          : <input aria-label="Tool name" placeholder="Tool name" value={o.tool} onChange={(e) => onChange({ ...o, tool: e.target.value })} className={input} />}
        <button type="button" aria-label="Remove this answer" onClick={onRemove} className="rounded-sm p-1.5 text-ink-3 hover:text-ink"><X aria-hidden size={15} /></button>
      </div>
      <textarea aria-label="Answer as JSON" aria-invalid={!r.ok && o.text !== ""} rows={5} spellCheck={false} value={o.text} onChange={(e) => onChange({ ...o, text: e.target.value })}
        className={cx(input, "mono h-auto py-1.5 text-xs")} placeholder='{"status": "delivered"}' />
      {!r.ok && o.text !== "" && <p className="text-xs text-bad">{r.message}</p>}
    </div>
  );
}
