import {
  Activity, Bug, ChartNoAxesColumn, Database, FlaskConical, GitCompareArrows, ListChecks, Menu, Monitor, Moon, Repeat2, Search, Settings, Sun, type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, ScrollRestoration, useLocation, useNavigate, useNavigation } from "react-router";
import { CommandPalette } from "./CommandPalette";
import { currentProject, setProject, useHealth, useProjects } from "./lib/api";
import { useKeys, useListNavigation } from "./lib/keyboard";
import { setTheme, useThemeChoice, type ThemeChoice } from "./lib/theme";
import { cx, Dialog, Kbd } from "./ui/primitives";
import { Select } from "./ui/Select";

export const NAV: { to: string; label: string; key: string; Icon: LucideIcon }[] = [
  { to: "/", label: "Overview", key: "o", Icon: Activity },
  { to: "/traces", label: "Traces", key: "t", Icon: ChartNoAxesColumn },
  { to: "/compare", label: "Compare", key: "c", Icon: GitCompareArrows },
  { to: "/failures", label: "Failures", key: "f", Icon: Bug },
  { to: "/replay", label: "Replay", key: "r", Icon: Repeat2 },
  { to: "/datasets", label: "Datasets", key: "d", Icon: Database },
  { to: "/experiments", label: "Experiments", key: "e", Icon: FlaskConical },
  { to: "/tests", label: "Tests", key: "s", Icon: ListChecks },
  { to: "/settings", label: "Settings", key: ",", Icon: Settings },
];

function Mark() {
  return (
    <NavLink to="/" className="flex items-center gap-2 rounded-sm" aria-label="FAULTLINE, overview">
      <svg aria-hidden viewBox="0 0 22 18" className="h-[18px] w-[22px]" fill="none" strokeWidth="2.25">
        <path d="M0 6.5h9.5l3 5H22" stroke="var(--ink)" />
        <path d="M13.5 1L8.5 17" stroke="var(--fault)" />
      </svg>
      <span className="font-bold tracking-tight [font-stretch:112%]">FAULTLINE</span>
    </NavLink>
  );
}

const THEMES: [ThemeChoice, string, LucideIcon][] = [["system", "System theme", Monitor], ["light", "Light theme", Sun], ["dark", "Dark theme", Moon]];
export function ThemeToggle() {
  const choice = useThemeChoice();
  return (
    <div role="group" aria-label="Theme" className="flex gap-0.5">
      {THEMES.map(([value, label, Icon]) => (
        <button key={value} type="button" aria-label={label} title={label} aria-pressed={choice === value} onClick={() => setTheme(value)}
          className={cx("rounded-sm p-1.5", choice === value ? "bg-raised text-ink" : "text-ink-3 hover:text-ink")}>
          <Icon aria-hidden size={14} />
        </button>
      ))}
    </div>
  );
}

function Nav({ onNavigate, onSearch }: { onNavigate?: () => void; onSearch: () => void }) {
  const health = useHealth();
  const projects = useProjects();
  const project = currentProject() ?? health.data?.project ?? "";
  const names = [...new Set([...(projects.data ?? []), ...(project ? [project] : [])])];
  return (
    <div className="flex h-full flex-col gap-4 p-3">
      <div className="hidden px-2 pt-1.5 md:block"><Mark /></div>
      <button type="button" onClick={onSearch} className="flex h-8 items-center gap-2 rounded-md border border-line-strong bg-bg px-2 text-sm text-ink-3 hover:text-ink">
        <Search aria-hidden size={14} />
        <span className="flex-1 text-left">Go to</span>
        <span aria-hidden className="text-xs">{/Mac|iPhone|iPad/.test(navigator.userAgent) ? "⌘K" : "Ctrl K"}</span>
      </button>
      <nav aria-label="Main">
        <ul className="space-y-px">
          {NAV.map(({ to, label, Icon }) => (
            <li key={to}>
              <NavLink to={to} end={to === "/"} onClick={onNavigate}
                className={({ isActive }) => cx("flex h-8 items-center gap-2.5 rounded-md px-2 text-sm", isActive ? "bg-raised font-semibold text-ink" : "text-ink-2 hover:bg-raised hover:text-ink")}>
                <Icon aria-hidden size={15} strokeWidth={1.75} />
                {label}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <div className="mt-auto space-y-2">
        {names.length > 1 && (
          <Select label="Project" value={project} onChange={setProject} options={names.map((n) => ({ value: n, label: n }))} />
        )}
        <div className="flex items-center justify-between px-1">
          <ThemeToggle />
          <span className="text-xs text-ink-3">{health.data ? `v${health.data.version}` : health.error ? "Server unreachable" : ""}</span>
        </div>
      </div>
    </div>
  );
}

const HELP: [string, [string[], string][]][] = [
  ["Everywhere", [[["⌘ K", "Ctrl K"], "Go to a page or trace"], [["?"], "Show this help"], [["j", "k"], "Next and previous row"], [["Enter"], "Open the focused row"]]],
  ["In a comparison", [[["n", "p"], "Next and previous divergence"], [["b"], "Show or fold benign differences"], [["e"], "Go to the evidence"]]],
];

export function Shell() {
  const [palette, setPalette] = useState(false);
  const [help, setHelp] = useState(false);
  const [menu, setMenu] = useState(false);
  const navigate = useNavigate();
  const navigation = useNavigation();
  const { pathname } = useLocation();
  const chord = useRef(0);
  const inComparison = /^\/(compare\/.|reports\/|replay)/.test(pathname);

  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((o) => !o);
      }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);

  // `g` then a page letter. Runs in the capture phase so the letter does not also trigger a page shortcut.
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (Date.now() - chord.current > 1200 || e.metaKey || e.ctrlKey || e.altKey) return;
      chord.current = 0;
      const page = NAV.find((n) => n.key === e.key);
      if (page) {
        e.preventDefault();
        e.stopPropagation();
        void navigate(page.to);
      }
    };
    window.addEventListener("keydown", on, true);
    return () => window.removeEventListener("keydown", on, true);
  }, [navigate]);
  useKeys({ g: () => { chord.current = Date.now(); }, "?": () => setHelp(true) });
  useListNavigation(!inComparison);

  useEffect(() => {
    const h = document.querySelector("main h1")?.textContent;
    document.title = h ? `${h} | FAULTLINE` : "FAULTLINE";
  }, [pathname, navigation.state]);

  return (
    <div className="min-h-screen md:grid md:grid-cols-[204px_minmax(0,1fr)]">
      <a href="#main" className="sr-only z-50 rounded-md bg-ink px-3 py-2 text-bg focus:not-sr-only focus:fixed focus:left-3 focus:top-3">Skip to content</a>
      <header className="sticky top-0 z-30 flex h-12 items-center justify-between border-b border-line bg-chrome px-4 md:hidden">
        <Mark />
        <button type="button" aria-label="Open menu" onClick={() => setMenu(true)} className="-mr-2 rounded-md p-2"><Menu aria-hidden size={20} /></button>
      </header>
      <div className="hidden border-r border-line bg-chrome md:block">
        <div className="sticky top-0 h-screen overflow-y-auto"><Nav onSearch={() => setPalette(true)} /></div>
      </div>
      <main id="main" tabIndex={-1} className="min-w-0" aria-busy={navigation.state === "loading"}>
        <Outlet />
      </main>
      <Dialog side open={menu} onOpenChange={setMenu} title="Menu">
        <Nav onNavigate={() => setMenu(false)} onSearch={() => { setMenu(false); setPalette(true); }} />
      </Dialog>
      {palette && <CommandPalette onClose={() => setPalette(false)} />}
      <Dialog open={help} onOpenChange={setHelp} title="Keyboard shortcuts">
        <div className="grid gap-6 sm:grid-cols-2">
          <div className="space-y-5">
            {HELP.map(([title, rows]) => (
              <section key={title}>
                <h3 className="mb-1.5 text-sm font-semibold">{title}</h3>
                <dl className="space-y-1.5 text-sm">
                  {rows.map(([keys, what]) => (
                    <div key={what} className="flex justify-between gap-3">
                      <dt className="text-ink-2">{what}</dt>
                      <dd className="flex shrink-0 gap-1">{keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            ))}
          </div>
          <section>
            <h3 className="mb-1.5 text-sm font-semibold">Go to a page</h3>
            <dl className="space-y-1.5 text-sm">
              {NAV.map((n) => (
                <div key={n.to} className="flex justify-between gap-3">
                  <dt className="text-ink-2">{n.label}</dt>
                  <dd className="flex gap-1"><Kbd>g</Kbd><Kbd>{n.key}</Kbd></dd>
                </div>
              ))}
            </dl>
          </section>
        </div>
      </Dialog>
      <ScrollRestoration />
    </div>
  );
}
