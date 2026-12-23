import { useSyncExternalStore } from "react";

export type ThemeChoice = "system" | "light" | "dark";
const KEY = "faultline.theme";
const media = window.matchMedia("(prefers-color-scheme: dark)");
const listeners = new Set<() => void>();

function read(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "system";
  } catch {
    return "system";
  }
}
let choice = read();

function apply(): void {
  document.documentElement.dataset.theme = choice === "system" ? (media.matches ? "dark" : "light") : choice;
  listeners.forEach((l) => l());
}
media.addEventListener("change", apply);

export function setTheme(next: ThemeChoice): void {
  choice = next;
  try {
    if (next === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, next);
  } catch {
    // Not persisted when storage is blocked.
  }
  apply();
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => void listeners.delete(l);
};
export const useThemeChoice = () => useSyncExternalStore(subscribe, () => choice);
export const useResolvedTheme = () => useSyncExternalStore(subscribe, () => document.documentElement.dataset.theme as "light" | "dark");
