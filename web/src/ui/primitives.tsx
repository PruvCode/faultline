import * as D from "@radix-ui/react-dialog";
import * as T from "@radix-ui/react-tooltip";
import { Ban, Check, CircleDashed, CircleHelp, Copy, LoaderCircle, Unplug, X } from "lucide-react";
import { useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { ApiError } from "../lib/api";
import { sentence } from "../lib/format";
import type { Confidence, OutcomeStatus, Status } from "../lib/types";

export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

type Variant = "primary" | "plain" | "danger";
export const buttonClass = (variant: Variant = "plain") =>
  cx(
    "inline-flex h-8 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-3 text-sm font-medium transition-colors disabled:opacity-60",
    variant === "primary" && "bg-ink text-bg hover:bg-ink-2",
    variant === "plain" && "border border-line-strong bg-bg text-ink hover:bg-raised",
    variant === "danger" && "border border-bad bg-bg text-bad hover:bg-bad-wash",
  );
export function Button({ variant, className, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  return <button type="button" className={cx(buttonClass(variant), className)} {...rest} />;
}

export function Page({ title, actions, lede, children, wide }: {
  title: ReactNode; actions?: ReactNode; lede?: ReactNode; children: ReactNode; wide?: boolean;
}) {
  return (
    <div className={cx("px-4 py-6 md:px-8", !wide && "max-w-[1240px]")}>
      <header className="mb-6 flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight [overflow-wrap:anywhere]">{title}</h1>
          {lede && <div className="mt-1 max-w-[72ch] text-ink-2">{lede}</div>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  );
}

export function Section({ title, aside, children, className }: {
  title: ReactNode; aside?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={cx("mb-10", className)}>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 className="text-lg font-semibold">{title}</h2>
        {aside && <div className="text-sm text-ink-3">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

const OUTCOMES = {
  success: { Icon: Check, label: "Success", className: "text-good" },
  failure: { Icon: X, label: "Failure", className: "text-bad" },
  unknown: { Icon: CircleHelp, label: "Unknown", className: "text-ink-3" },
} as const;
export function OutcomeMark({ outcome, label }: { outcome: OutcomeStatus; label?: string }) {
  const o = OUTCOMES[outcome] ?? OUTCOMES.unknown;
  return (
    <span className={cx("inline-flex items-center gap-1.5 whitespace-nowrap font-medium", o.className)}>
      <o.Icon aria-hidden size={14} strokeWidth={2.75} />
      {label ?? o.label}
    </span>
  );
}

const STATUSES = {
  running: { Icon: LoaderCircle, label: "Running", className: "text-ink-2" },
  ok: { Icon: Check, label: "OK", className: "text-ink-3" },
  error: { Icon: X, label: "Error", className: "text-bad" },
  interrupted: { Icon: Unplug, label: "Interrupted", className: "text-warn" },
} as const;
export function StatusMark({ status }: { status: Status }) {
  const s = STATUSES[status];
  return (
    <span className={cx("inline-flex items-center gap-1.5 whitespace-nowrap", s.className)}>
      <s.Icon aria-hidden size={13} strokeWidth={2.5} />
      {s.label}
    </span>
  );
}

/** Any pass/fail-like word from the API, always as glyph plus text. */
export function VerdictMark({ value }: { value: string }) {
  const tone =
    ["passed", "pass", "identical", "equivalent", "completed", "comparable", "better", "exact", "canonical"].includes(value) ? "good"
    : ["failed", "fail", "error", "agent_error", "incomparable", "worse", "blocked", "unmatched"].includes(value) ? "bad"
    : ["invalid", "degraded", "limit_exceeded", "interrupted"].includes(value) ? "warn"
    : "ink";
  const Icon = tone === "good" ? Check : tone === "bad" ? X : tone === "warn" ? Ban : value === "running" ? LoaderCircle : CircleDashed;
  const color = { good: "text-good", bad: "text-bad", warn: "text-warn", ink: "text-ink-2" }[tone];
  return (
    <span className={cx("inline-flex items-center gap-1.5 whitespace-nowrap font-medium", color)}>
      <Icon aria-hidden size={14} strokeWidth={2.5} />
      {sentence(value)}
    </span>
  );
}

export function ConfidenceMark({ level }: { level: Confidence }) {
  const n = { low: 1, medium: 2, high: 3 }[level];
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-ink-2">
      <span aria-hidden className="inline-flex items-end gap-[2px]">
        {[1, 2, 3].map((i) => (
          <span key={i} className={cx("w-[3px]", i <= n ? "bg-ink" : "bg-line-strong opacity-50")} style={{ height: 3 + i * 3 }} />
        ))}
      </span>
      {sentence(level)} confidence
    </span>
  );
}

export function Chip({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span title={title} className="inline-block max-w-full truncate rounded-sm bg-raised px-1.5 py-px align-middle text-xs text-ink-2">
      {children}
    </span>
  );
}

export const Kbd = ({ children }: { children: ReactNode }) => (
  <kbd className="inline-block min-w-5 rounded-sm border border-line-strong bg-bg px-1 text-center text-xs leading-[1.1rem] text-ink-2">{children}</kbd>
);

export function Tip({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <T.Root>
      <T.Trigger asChild>{children}</T.Trigger>
      <T.Portal>
        <T.Content sideOffset={6} collisionPadding={8} className="overlay z-50 max-w-72 rounded-md bg-ink px-2.5 py-1.5 text-xs text-bg">
          {label}
        </T.Content>
      </T.Portal>
    </T.Root>
  );
}

export function Dialog({ open, onOpenChange, title, description, children, side }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; description?: string; children: ReactNode; side?: boolean;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="overlay fixed inset-0 z-40 bg-[rgb(0_0_0/0.5)]" />
        <D.Content
          {...(description ? {} : { "aria-describedby": undefined })}
          className={cx(
            "overlay fixed z-50 flex flex-col overflow-hidden border border-line-strong bg-bg focus:outline-none",
            side
              ? "inset-y-0 right-0 w-[min(480px,100vw)] border-y-0 border-r-0"
              : "left-1/2 top-[14vh] max-h-[72vh] w-[min(560px,calc(100vw-2rem))] -translate-x-1/2 rounded-md",
          )}
        >
          <div className="flex items-center justify-between gap-4 border-b border-line px-4 py-2.5">
            <D.Title className="font-semibold">{title}</D.Title>
            <D.Close className="rounded-sm p-1 text-ink-3 hover:text-ink" aria-label="Close">
              <X size={16} />
            </D.Close>
          </div>
          <div className="min-h-0 overflow-y-auto p-4">
            {description && <D.Description className="mb-4 text-ink-2">{description}</D.Description>}
            {children}
          </div>
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}

export function CopyButton({ text, label, plain }: { text: string; label: string; plain?: boolean }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    setTimeout(() => setState("idle"), 1600);
  };
  const said = state === "copied" ? "Copied" : state === "failed" ? "Copy failed" : null;
  if (plain) {
    return (
      <button type="button" onClick={() => void copy()} aria-label={said ?? label} title={said ?? label} className="rounded-sm p-1 text-ink-3 hover:text-ink">
        {state === "copied" ? <Check size={13} /> : <Copy size={13} />}
      </button>
    );
  }
  return (
    <Button onClick={() => void copy()} aria-live="polite">
      {state === "copied" ? <Check aria-hidden size={14} /> : <Copy aria-hidden size={14} />}
      {said ?? label}
    </Button>
  );
}

export function Command({ children }: { children: string }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-md border border-line-strong bg-chrome py-1 pl-3 pr-1">
      <code className="overflow-x-auto whitespace-nowrap text-sm">{children}</code>
      <CopyButton plain text={children} label="Copy command" />
    </span>
  );
}

export function Empty({ title, children, command, action }: { title: string; children?: ReactNode; command?: string; action?: ReactNode }) {
  return (
    <div data-testid="empty" className="border-y border-line py-10">
      <p className="text-lg font-semibold">{title}</p>
      {children && <div className="mt-1 max-w-[64ch] text-ink-2">{children}</div>}
      {(command || action) && (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          {command && <Command>{command}</Command>}
          {action}
        </div>
      )}
    </div>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const e = error instanceof ApiError ? error : null;
  return (
    <div role="alert" data-testid="error" className="border-y border-bad py-8">
      <p className="flex items-center gap-2 text-lg font-semibold text-bad">
        <X aria-hidden size={18} strokeWidth={2.5} />
        {e?.message ?? (error instanceof Error ? error.message : "Something went wrong.")}
      </p>
      {e?.hint && <p className="mt-1 max-w-[72ch] text-ink-2">{e.hint}</p>}
      <div className="mt-4 flex items-center gap-3">
        {retry && <Button onClick={retry}>Try again</Button>}
        {e && <span className="mono text-xs text-ink-3">{e.code}{e.status ? ` (${e.status})` : ""}</span>}
      </div>
    </div>
  );
}

export function Notice({ tone, title, children }: { tone: "warn" | "bad" | "ink"; title: string; children?: ReactNode }) {
  return (
    <div role="status" className={cx("mb-6 border-l-2 py-1 pl-3", tone === "warn" ? "border-warn" : tone === "bad" ? "border-bad" : "border-line-strong")}>
      <p className={cx("font-semibold", tone === "warn" && "text-warn", tone === "bad" && "text-bad")}>{title}</p>
      {children && <div className="max-w-[80ch] text-sm text-ink-2 [overflow-wrap:anywhere]">{children}</div>}
    </div>
  );
}

export function Skeleton({ rows = 6, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div role="status" aria-label={label} className="space-y-3 py-2">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton h-5" style={{ width: `${92 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

/** Loading, error and data for one query. */
export function Load<T>({ query, rows, children }: {
  query: { data: T | undefined; error: unknown; refetch: () => unknown }; rows?: number; children: (data: T) => ReactNode;
}) {
  if (query.data !== undefined) return <>{children(query.data)}</>;
  if (query.error) return <ErrorState error={query.error} retry={() => void query.refetch()} />;
  return <Skeleton rows={rows} />;
}

export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-6 gap-y-1.5 text-sm">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-3">{k}</dt>
          <dd className="num min-w-0 [overflow-wrap:anywhere]">{v}</dd>
        </div>
      ))}
    </dl>
  );
}
