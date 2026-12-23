import * as S from "@radix-ui/react-select";
import { Check, ChevronDown } from "lucide-react";
import { cx } from "./primitives";

export interface Option { value: string; label: string; hint?: string }

// Radix reserves the empty string, so "no choice" travels as this token.
const NONE = "__none__";

export function Select({ label, value, onChange, options, placeholder, className, hideLabel }: {
  label: string; value: string; onChange: (v: string) => void; options: Option[]; placeholder?: string; className?: string; hideLabel?: boolean;
}) {
  return (
    <label className={cx("block min-w-0", className)}>
      <span className={hideLabel ? "sr-only" : "mb-1 block text-sm text-ink-2"}>{label}</span>
      <S.Root value={value === "" ? (options.some((o) => o.value === "") ? NONE : "") : value} onValueChange={(v) => onChange(v === NONE ? "" : v)}>
        <S.Trigger
          aria-label={label}
          className="flex h-8 w-full items-center justify-between gap-2 rounded-md border border-line-strong bg-bg px-2.5 text-left text-sm hover:bg-raised data-[placeholder]:text-ink-3"
        >
          <span className="min-w-0 truncate"><S.Value placeholder={placeholder ?? "Choose"} /></span>
          <S.Icon><ChevronDown aria-hidden size={14} className="text-ink-3" /></S.Icon>
        </S.Trigger>
        <S.Portal>
          <S.Content position="popper" sideOffset={4} collisionPadding={8} className="overlay z-50 max-h-[min(360px,var(--radix-select-content-available-height))] min-w-[var(--radix-select-trigger-width)] max-w-[calc(100vw-1rem)] overflow-hidden rounded-md border border-line-strong bg-bg">
            <S.Viewport className="p-1">
              {options.map((o) => (
                <S.Item key={o.value} value={o.value === "" ? NONE : o.value} className="flex cursor-pointer select-none items-center gap-2 rounded-sm py-1.5 pl-2 pr-3 text-sm outline-none data-[highlighted]:bg-raised">
                  <span className="w-3.5 shrink-0"><S.ItemIndicator><Check aria-hidden size={14} /></S.ItemIndicator></span>
                  <span className="min-w-0 truncate"><S.ItemText>{o.label}</S.ItemText></span>
                  {o.hint && <span className="ml-auto pl-4 text-xs text-ink-3">{o.hint}</span>}
                </S.Item>
              ))}
            </S.Viewport>
          </S.Content>
        </S.Portal>
      </S.Root>
    </label>
  );
}
