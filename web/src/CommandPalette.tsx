import * as D from "@radix-ui/react-dialog";
import { useDeferredValue, useState } from "react";
import { useNavigate } from "react-router";
import { NAV } from "./Shell";
import { useTraces } from "./lib/api";
import { ago, shortId } from "./lib/format";
import { cx, OutcomeMark } from "./ui/primitives";

export function CommandPalette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const search = useDeferredValue(text.trim());
  const traces = useTraces({ search }, 8);
  // Enter can arrive before the deferred search does, so never offer results for older text.
  const pages = NAV.filter((n) => n.label.toLowerCase().includes(text.trim().toLowerCase()));
  const found = search === text.trim() && !traces.isPlaceholderData ? (traces.data?.pages[0]?.items ?? []) : [];
  const items = [
    ...pages.map((p) => ({ id: p.to, to: p.to, page: p, trace: null })),
    ...found.map((t) => ({ id: t.trace_id, to: `/traces/${t.trace_id}`, page: null, trace: t })),
  ];
  const active = Math.min(at, Math.max(0, items.length - 1));
  const go = (to: string) => {
    onClose();
    void navigate(to);
  };
  return (
    <D.Root open onOpenChange={(o) => !o && onClose()}>
      <D.Portal>
        <D.Overlay className="overlay fixed inset-0 z-40 bg-[rgb(0_0_0/0.5)]" />
        <D.Content aria-describedby={undefined} className="overlay fixed left-1/2 top-[12vh] z-50 w-[min(600px,calc(100vw-2rem))] -translate-x-1/2 overflow-hidden rounded-md border border-line-strong bg-bg">
          <D.Title className="sr-only">Go to a page or trace</D.Title>
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls="palette-list"
            aria-activedescendant={items[active] ? `palette-${active}` : undefined}
            aria-label="Go to a page or trace"
            placeholder="Page, trace name or id"
            value={text}
            onChange={(e) => { setText(e.target.value); setAt(0); }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                const next = Math.max(0, Math.min(items.length - 1, active + (e.key === "ArrowDown" ? 1 : -1)));
                setAt(next);
                document.getElementById(`palette-${next}`)?.scrollIntoView({ block: "nearest" });
              } else if (e.key === "Enter" && items[active]) {
                e.preventDefault();
                go(items[active].to);
              }
            }}
            className="h-12 w-full border-b border-line bg-transparent px-4 text-base outline-none placeholder:text-ink-3"
          />
          <ul id="palette-list" role="listbox" aria-label="Results" className="max-h-[50vh] overflow-y-auto p-1.5">
            {items.map((it, i) => (
              <li key={it.id} id={`palette-${i}`} role="option" aria-selected={i === active} onPointerMove={() => setAt(i)} onClick={() => go(it.to)}
                className={cx("flex h-9 cursor-pointer items-center gap-2.5 rounded-sm px-2.5 text-sm", i === active && "bg-raised")}>
                {it.page ? (
                  <><it.page.Icon aria-hidden size={15} strokeWidth={1.75} className="text-ink-3" />{it.page.label}</>
                ) : it.trace && (
                  <>
                    <span className="min-w-0 flex-1 truncate">{it.trace.name}{it.trace.label && <span className="text-ink-3"> {it.trace.label}</span>}</span>
                    <OutcomeMark outcome={it.trace.outcome} />
                    <span className="mono text-xs text-ink-3">{shortId(it.trace.trace_id)}</span>
                    <span className="hidden w-20 text-right text-xs text-ink-3 sm:block">{ago(it.trace.started_at)}</span>
                  </>
                )}
              </li>
            ))}
          </ul>
          {!items.length && <p role="status" className="px-4 pb-4 text-sm text-ink-3">{traces.isFetching ? "Searching" : traces.error ? "Traces could not be searched." : "No page or trace matches."}</p>}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
