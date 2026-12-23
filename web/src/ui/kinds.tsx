import { Bot, Box, BrainCircuit, Database, DatabaseZap, FileSearch, Forward, ListTree, SlidersHorizontal, Wrench, type LucideIcon } from "lucide-react";
import { kindLabel } from "../lib/format";
import type { SpanKind } from "../lib/types";

const ICONS: Record<SpanKind, LucideIcon> = {
  task: ListTree, agent: Bot, tool: Wrench, llm: BrainCircuit, retrieval: FileSearch, memory_read: Database,
  memory_write: DatabaseZap, handoff: Forward, state: SlidersHorizontal, custom: Box,
};
export function KindIcon({ kind, size = 14 }: { kind: SpanKind; size?: number }) {
  const Icon = ICONS[kind] ?? Box;
  return (
    <span title={kindLabel(kind)} className="inline-flex shrink-0 text-ink-3">
      <Icon aria-hidden size={size} strokeWidth={1.75} />
      <span className="sr-only">{kindLabel(kind)}</span>
    </span>
  );
}
