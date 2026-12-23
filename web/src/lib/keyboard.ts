import { useEffect, useRef } from "react";

function typing(t: EventTarget | null): boolean {
  return t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));
}
const overlayOpen = () => document.querySelector('[role="dialog"], [role="listbox"]') !== null;

/** Single-key shortcuts. Ignored while typing, with modifiers held, or under an open overlay. */
export function useKeys(map: Record<string, (e: KeyboardEvent) => void>, enabled = true): void {
  const ref = useRef(map);
  useEffect(() => {
    ref.current = map;
  });
  useEffect(() => {
    if (!enabled) return;
    const on = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || typing(e.target) || overlayOpen()) return;
      const f = ref.current[e.key];
      if (!f) return;
      e.preventDefault();
      f(e);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [enabled]);
}

/** j/k move real focus through elements marked `data-nav-item`, so Enter and screen readers just work. */
export function useListNavigation(enabled = true): void {
  const move = (delta: number) => {
    const items = [...document.querySelectorAll<HTMLElement>("main [data-nav-item]")];
    if (!items.length) return;
    const at = items.findIndex((x) => x === document.activeElement);
    const next = items[at < 0 ? (delta > 0 ? 0 : items.length - 1) : Math.max(0, Math.min(items.length - 1, at + delta))]!;
    next.focus();
    next.scrollIntoView({ block: "nearest" });
  };
  useKeys({ j: () => move(1), k: () => move(-1) }, enabled);
}
