import dagre from "@dagrejs/dagre";
import { Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { X } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useGraph, useTrace } from "../lib/api";
import { duration, plural, words } from "../lib/format";
import { useResolvedTheme } from "../lib/theme";
import type { EdgeType, Graph as GraphData, GraphNode } from "../lib/types";
import { KindIcon } from "../ui/kinds";
import { buttonClass, Chip, cx, Empty, Load, Notice, Page, StatusMark } from "../ui/primitives";

const W = 196;
const H = 46;
const EDGES: Record<EdgeType, { label: string; dash?: string; color: string; width: number }> = {
  sequence: { label: "Then", color: "var(--line-strong)", width: 1.25 },
  data: { label: "Uses the result of", color: "var(--ink)", width: 1.75 },
  declared: { label: "Declared dependency", color: "var(--ink)", width: 1.75, dash: "6 3" },
  handoff: { label: "Hands off to", color: "var(--ink)", width: 3 },
  nested: { label: "Contains", color: "var(--line-strong)", width: 1, dash: "2 3" },
};

type StepNode = Node<{ n: GraphNode }, "step">;

function Step({ data: { n }, selected }: NodeProps<StepNode>) {
  const bad = n.status === "error";
  const group = ["task", "agent", "custom"].includes(n.kind);
  return (
    <div style={{ width: W, height: H }}
      className={cx("flex items-center gap-2 border px-2.5 text-left", group ? "rounded-full bg-chrome" : "rounded-sm bg-bg", bad ? "border-2 border-bad" : "border-line-strong", selected && "outline-2 outline-offset-2 outline-fault")}>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!size-0 !min-w-0 !border-0 !bg-transparent" />
      <KindIcon kind={n.kind} />
      <span className="min-w-0 flex-1 leading-tight">
        <span className={cx("mono block truncate text-sm", bad && "font-bold")}>{n.name}</span>
        <span className="block text-xs text-ink-3">{n.status === "interrupted" ? "interrupted" : n.status === "running" ? "running" : n.duration_ms === null ? "no end" : duration(n.duration_ms)}</span>
      </span>
      {bad && <span className="flex items-center gap-0.5 text-xs font-semibold text-bad"><X aria-hidden size={13} strokeWidth={2.75} />Error</span>}
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!size-0 !min-w-0 !border-0 !bg-transparent" />
    </div>
  );
}
const nodeTypes = { step: Step };

function layout(g: GraphData, shown: ReadonlySet<EdgeType>): { nodes: StepNode[]; edges: Edge[] } {
  const d = new dagre.graphlib.Graph({ multigraph: true });
  d.setGraph({ rankdir: "TB", nodesep: 28, ranksep: 38 });
  d.setDefaultEdgeLabel(() => ({}));
  for (const n of g.nodes) d.setNode(n.id, { width: W, height: H });
  const known = new Set(g.nodes.map((n) => n.id));
  const edges = g.edges.filter((e) => known.has(e.source) && known.has(e.target));
  edges.forEach((e, i) => d.setEdge(e.source, e.target, { weight: e.type === "nested" ? 1 : 3 }, `${i}`));
  dagre.layout(d);
  return {
    nodes: g.nodes.map((n) => {
      const p = d.node(n.id) as unknown as { x: number; y: number };
      return { id: n.id, type: "step", position: { x: p.x - W / 2, y: p.y - H / 2 }, data: { n }, ariaLabel: `${words(n.kind)} ${n.name}, ${n.status}` };
    }),
    edges: edges.map((e, i) => {
      const s = EDGES[e.type];
      return {
        id: `${i}`, source: e.source, target: e.target, hidden: !shown.has(e.type), focusable: false,
        style: { stroke: s.color, strokeWidth: s.width, strokeDasharray: s.dash },
        markerEnd: e.type === "nested" ? undefined : { type: MarkerType.ArrowClosed, width: 12, height: 12, color: s.color, markerUnits: "userSpaceOnUse" },
      };
    }),
  };
}

export default function GraphPage() {
  const { id = "" } = useParams();
  const q = useGraph(id);
  const trace = useTrace(id);
  const [view, setView] = useState<"graph" | "list">("graph");
  return (
    <Page wide title={trace.data ? `${trace.data.trace.name}, graph` : "Execution graph"}
      lede="Which steps ran side by side, what each one depended on, and where one agent handed over to another."
      actions={
        <>
          <div role="group" aria-label="View" className="flex rounded-md border border-line-strong p-0.5">
            {(["graph", "list"] as const).map((v) => (
              <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)} className={cx("h-6.5 rounded-sm px-2.5 text-sm", view === v ? "bg-raised font-medium" : "text-ink-2 hover:text-ink")}>{v === "graph" ? "Graph" : "List"}</button>
            ))}
          </div>
          <Link className={buttonClass()} to={`/traces/${id}`}>Timeline</Link>
        </>
      }>
      <Load query={q}>
        {(g) => !g.nodes.length ? <Empty title="No steps to draw">This trace has no recorded steps.</Empty> : (
          <>
            {g.truncated && <Notice tone="warn" title="Only part of this run is drawn">The run has more steps than the graph can show. The timeline has all of them.</Notice>}
            {view === "graph" ? <Canvas g={g} id={id} /> : <List g={g} id={id} />}
          </>
        )}
      </Load>
    </Page>
  );
}

function Canvas({ g, id }: { g: GraphData; id: string }) {
  const present = [...new Set(g.edges.map((e) => e.type))];
  const [hidden, setHidden] = useState<ReadonlySet<EdgeType>>(new Set());
  const theme = useResolvedTheme();
  const navigate = useNavigate();
  const { nodes, edges } = useMemo(() => layout(g, new Set((Object.keys(EDGES) as EdgeType[]).filter((t) => !hidden.has(t)))), [g, hidden]);
  const errors = g.nodes.filter((n) => n.status === "error").length;
  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-sm text-ink-2">
        <span>{plural(g.nodes.length, "step")}, {errors ? <span className="font-medium text-bad">{plural(errors, "error")}</span> : "no errors"}</span>
        {present.map((t) => (
          <label key={t} className="flex cursor-pointer items-center gap-1.5">
            <input type="checkbox" className="size-3.5 accent-ink" checked={!hidden.has(t)} onChange={() => setHidden((h) => { const n = new Set(h); if (!n.delete(t)) n.add(t); return n; })} />
            <svg aria-hidden width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke={EDGES[t].color} strokeWidth={EDGES[t].width} strokeDasharray={EDGES[t].dash} /></svg>
            {EDGES[t].label}
          </label>
        ))}
      </div>
      <div className="h-[max(440px,calc(100vh-230px))] border border-line" data-testid="graph">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} forceColorMode={theme} fitView fitViewOptions={{ maxZoom: 1, minZoom: 0.45, padding: 0.08 }} minZoom={0.1}
          onlyRenderVisibleElements nodesDraggable={false} nodesConnectable={false} edgesFocusable={false} preventScrolling={false}
          onNodeClick={(_, n) => void navigate(`/traces/${id}?span=${n.id}`)}
          onKeyDown={(e) => {
            const node = (e.target as HTMLElement).closest<HTMLElement>(".react-flow__node");
            if (e.key === "Enter" && node?.dataset.id) void navigate(`/traces/${id}?span=${node.dataset.id}`);
          }}>
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
    </>
  );
}

function List({ g, id }: { g: GraphData; id: string }) {
  const name = new Map(g.nodes.map((n) => [n.id, n.name]));
  const incoming = new Map<string, { source: string; type: EdgeType }[]>();
  for (const e of g.edges) if (e.type !== "nested") incoming.set(e.target, [...(incoming.get(e.target) ?? []), e]);
  const phrase: Partial<Record<EdgeType, string>> = { sequence: "after", data: "uses", declared: "depends on", handoff: "handed off from" };
  return (
    <table className="table">
      <thead><tr><th scope="col">Step</th><th scope="col">Status</th><th scope="col" className="hidden sm:table-cell">Follows</th><th scope="col" className="!pr-0 text-right">Duration</th></tr></thead>
      <tbody>
        {g.nodes.slice(0, 1000).map((n) => (
          <tr key={n.id} className="relative">
            <td className="max-w-0" style={{ width: "40%" }}>
              <Link data-nav-item to={`/traces/${id}?span=${n.id}`} className="flex items-center gap-2 outline-none after:absolute after:inset-0"><KindIcon kind={n.kind} /><span className="mono truncate">{n.name}</span></Link>
            </td>
            <td><StatusMark status={n.status} /></td>
            <td className="hidden text-ink-2 sm:table-cell">
              {(incoming.get(n.id) ?? []).slice(0, 4).map((e, i) => <span key={i} className="mr-3 inline-block">{phrase[e.type]} <span className="mono">{name.get(e.source)}</span></span>)}
              {n.side_effect && <Chip>side effect</Chip>}
            </td>
            <td className="num !pr-0 text-right">{n.duration_ms === null ? "no end" : duration(n.duration_ms)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
